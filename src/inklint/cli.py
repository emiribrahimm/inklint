"""Zero-bloat stdlib CLI for inklint."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from inklint import __version__, inspect_file, lint_file
from inklint.models import LintConfig, LintResult
from inklint.rules import list_rules

EXIT_PASS = 0
EXIT_DEFECTS = 1
EXIT_ERROR = 2


class CLIError(Exception):
    """Structured CLI error carrying a user/agent-actionable hint."""

    def __init__(self, message: str, hint: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint


def parse_rule_list(values: Sequence[str] | None) -> set[str]:
    """Parse repeated/comma-separated rule names into a normalized set."""
    rules: set[str] = set()
    if not values:
        return rules
    for item in values:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                rules.add(cleaned)
    return rules


def parse_pages_spec(spec: str | None) -> list[int] | None:
    """Parse a 1-based page specification like '1,3-5' into a sorted unique list."""
    if spec is None:
        return None
    raw = spec.strip()
    if not raw:
        raise CLIError(
            "Empty --pages specification.",
            hint="Pass 1-based page numbers or ranges such as --pages 1,3-5.",
        )
    pages: set[int] = set()
    for token in raw.split(","):
        part = token.strip()
        if not part:
            continue
        if "-" in part:
            pieces = part.split("-")
            if (
                len(pieces) != 2
                or not pieces[0].strip().isdigit()
                or not pieces[1].strip().isdigit()
            ):
                raise CLIError(
                    f"Invalid page range {part!r} in --pages.",
                    hint="Use positive 1-based ranges like '1-3' or '2,4-6'.",
                )
            start, end = int(pieces[0].strip()), int(pieces[1].strip())
            if start < 1 or end < start:
                raise CLIError(
                    f"Invalid page range {part!r}: start must be >= 1 and <= end.",
                    hint="Use positive ascending 1-based ranges like '1-3'.",
                )
            pages.update(range(start, end + 1))
        else:
            if not part.isdigit():
                raise CLIError(
                    f"Invalid page number {part!r} in --pages.",
                    hint="Use positive 1-based page numbers like '1,3,5'.",
                )
            num = int(part)
            if num < 1:
                raise CLIError(
                    f"Invalid page number {num}: page numbers are 1-based.",
                    hint="Start page numbering at 1 (e.g., --pages 1).",
                )
            pages.add(num)
    if not pages:
        raise CLIError(
            f"No pages parsed from {spec!r}.",
            hint="Pass 1-based page numbers or ranges such as --pages 1,3-5.",
        )
    return sorted(pages)


def _emit_error(message: str, hint: str, as_json: bool) -> None:
    if as_json:
        payload: dict[str, Any] = {"error": message}
        if hint:
            payload["hint"] = hint
        sys.stderr.write(json.dumps(payload, ensure_ascii=False) + "\n")
    else:
        sys.stderr.write(f"error: {message}\n")
        if hint:
            sys.stderr.write(f"hint: {hint}\n")


def _format_human_result(result: LintResult) -> str:
    status = "PASS" if result.passed else "FAIL"
    s = result.summary
    page_word = "page" if result.pages == 1 else "pages"
    err_word = "error" if s["errors"] == 1 else "errors"
    warn_word = "warning" if s["warnings"] == 1 else "warnings"
    lines = [
        f"{status}  {result.artifact} "
        f"({result.pages} {page_word}, {s['errors']} {err_word}, "
        f"{s['warnings']} {warn_word}, {result.elapsed_ms}ms)"
    ]
    for defect in result.defects:
        loc = f"p{defect.page}"
        if defect.bbox is not None:
            b = defect.bbox.to_list()
            loc += f" [{b[0]}, {b[1]}, {b[2]}, {b[3]}]"
        lines.append(f"  {loc} [{defect.severity}] {defect.rule}: {defect.message}")
        if defect.hint:
            lines.append(f"     hint: {defect.hint}")
        if defect.crop:
            lines.append(f"     crop: {defect.crop}")
    if result.truncated:
        lines.append("  (output truncated by --max-defects; increase --max-defects to see more)")
    return "\n".join(lines)


def _format_human_inspect(data: dict[str, Any]) -> str:
    lines: list[str] = []
    artifact = data.get("artifact", "")
    fmt = data.get("format", "")
    header = f"INSPECT  {artifact}" + (f" ({fmt})" if fmt else "")
    lines.append(header)
    for key, val in data.items():
        if key in ("artifact", "format"):
            continue
        if isinstance(val, list):
            lines.append(f"  {key}: ({len(val)} items)")
            for item in val[:10]:
                if isinstance(item, dict):
                    summary = ", ".join(f"{k}={v}" for k, v in item.items())
                    lines.append(f"    - {summary}")
                else:
                    lines.append(f"    - {item}")
            if len(val) > 10:
                lines.append(f"    ... +{len(val) - 10} more")
        elif isinstance(val, dict):
            summary = ", ".join(f"{k}={v}" for k, v in val.items())
            lines.append(f"  {key}: {summary}")
        else:
            lines.append(f"  {key}: {val}")
    return "\n".join(lines)


def _format_human_rules(rules: list[Any]) -> str:
    if not rules:
        return "No matching rules."
    id_w = max(len(r.id) for r in rules)
    fmt_w = max(len(r.format) for r in rules)
    sev_w = max(len(r.default_severity) for r in rules)
    lines = []
    for r in rules:
        lines.append(
            f"{r.id.ljust(id_w)}  {r.format.ljust(fmt_w)}  "
            f"{r.default_severity.ljust(sev_w)}  {r.description}"
        )
    return "\n".join(lines)


def _cmd_check(args: argparse.Namespace) -> int:
    as_json = bool(args.json)
    if args.min_margin < 0:
        raise CLIError(
            f"--min-margin must be >= 0 (got {args.min_margin}).",
            hint="Provide a non-negative margin in points, e.g. --min-margin 18.",
        )
    if args.max_defects < 0:
        raise CLIError(
            f"--max-defects must be >= 0 (got {args.max_defects}).",
            hint="Provide a non-negative integer, e.g. --max-defects 50.",
        )

    ignore_rules = parse_rule_list(args.ignore)
    only_rules = parse_rule_list(args.only) if args.only else None
    pages = parse_pages_spec(args.pages)

    paths = [Path(p) for p in args.paths]
    multi = len(paths) > 1
    results: list[LintResult] = []

    for idx, path in enumerate(paths):
        if not path.exists():
            raise CLIError(
                f"File not found: {path}",
                hint="Verify the file path and ensure the artifact was compiled before linting.",
            )
        if not path.is_file():
            raise CLIError(
                f"Path is not a regular file: {path}",
                hint="Pass one or more .pdf or .svg file paths to 'inklint check'.",
            )

        crop_dir: Path | None = None
        if args.crops is not None:
            base_crops = Path(args.crops)
            crop_dir = base_crops / f"{idx + 1}_{path.stem}" if multi else base_crops

        config = LintConfig(
            fail_on="warning" if args.strict else "error",
            ignore_rules=ignore_rules,
            only_rules=only_rules,
            min_margin_pt=args.min_margin,
            crop_dir=crop_dir,
            max_defects=args.max_defects,
            pages=pages,
        )

        try:
            result = lint_file(path, config=config)
        except ValueError as exc:
            raise CLIError(
                str(exc),
                hint=(
                    "inklint check supports .pdf and .svg files. "
                    "For Matplotlib, use inklint.lint_figure(fig)."
                ),
            ) from exc
        except Exception as exc:
            raise CLIError(
                f"Failed to lint {path}: {exc}",
                hint="Ensure the file is a valid, non-corrupted PDF or SVG artifact.",
            ) from exc

        results.append(result)

    overall_pass = all(r.passed for r in results)

    if as_json:
        if not multi:
            payload: dict[str, Any] = results[0].to_dict()
        else:
            payload = {
                "pass": overall_pass,
                "summary": {
                    "files": len(results),
                    "passed": sum(1 for r in results if r.passed),
                    "failed": sum(1 for r in results if not r.passed),
                    "errors": sum(r.summary["errors"] for r in results),
                    "warnings": sum(r.summary["warnings"] for r in results),
                },
                "files": [r.to_dict() for r in results],
            }
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    else:
        blocks = [_format_human_result(r) for r in results]
        sys.stdout.write("\n".join(blocks) + "\n")
        if multi:
            passed_n = sum(1 for r in results if r.passed)
            sys.stdout.write(
                f"TOTAL  {passed_n}/{len(results)} passed "
                f"({'PASS' if overall_pass else 'FAIL'})\n"
            )

    return EXIT_PASS if overall_pass else EXIT_DEFECTS


def _cmd_inspect(args: argparse.Namespace) -> int:
    path = Path(args.path)
    if not path.exists():
        raise CLIError(
            f"File not found: {path}",
            hint="Check the path to the PDF or SVG file.",
        )
    if args.page is not None and args.page < 1:
        raise CLIError(
            f"Invalid --page {args.page}: page numbers are 1-based.",
            hint="Use a positive integer such as --page 1.",
        )
    try:
        info = inspect_file(path, page=args.page)
    except ValueError as exc:
        raise CLIError(
            str(exc),
            hint="inklint inspect supports .pdf and .svg files.",
        ) from exc
    except Exception as exc:
        raise CLIError(
            f"Failed to inspect {path}: {exc}",
            hint="Ensure the file is a valid, non-corrupted PDF or SVG artifact.",
        ) from exc

    if args.json:
        sys.stdout.write(json.dumps(info, indent=2, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(_format_human_inspect(info) + "\n")
    return EXIT_PASS


def _cmd_rules(args: argparse.Namespace) -> int:
    rules = list_rules(args.format)
    if args.json:
        payload = {"rules": [r.to_dict() for r in rules]}
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    else:
        sys.stdout.write(_format_human_rules(rules) + "\n")
    return EXIT_PASS


def _cmd_mcp(args: argparse.Namespace) -> int:
    from inklint.mcp_server import main as mcp_main

    return int(mcp_main(as_json=bool(getattr(args, "json", False))))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inklint",
        description=(
            "Zero-browser visual-geometry and pagination linter for compiled PDFs, "
            "SVGs, and Matplotlib figures."
        ),
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"inklint {__version__}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    # check
    p_check = subparsers.add_parser(
        "check",
        help="Lint one or more PDF/SVG files and return defects.",
    )
    p_check.add_argument("paths", nargs="+", help="Path(s) to .pdf or .svg artifact(s).")
    p_check.add_argument("--json", action="store_true", help="Emit structured JSON to stdout.")
    p_check.add_argument(
        "--crops",
        metavar="DIR",
        default=None,
        help="Directory to write red-box cropped defect PNGs.",
    )
    p_check.add_argument(
        "--strict",
        action="store_true",
        help="Fail (exit 1) on warnings in addition to errors.",
    )
    p_check.add_argument(
        "--ignore",
        action="append",
        metavar="R1,R2",
        default=None,
        help="Comma-separated rule IDs to skip.",
    )
    p_check.add_argument(
        "--only",
        action="append",
        metavar="R1,R2",
        default=None,
        help="Comma-separated rule IDs to run exclusively.",
    )
    p_check.add_argument(
        "--pages",
        metavar="SPEC",
        default=None,
        help="1-based PDF page filter (e.g. '1,3-5').",
    )
    p_check.add_argument(
        "--min-margin",
        type=float,
        default=18.0,
        metavar="PT",
        help="Minimum safe margin in points for edge-clipping checks (default: 18.0).",
    )
    p_check.add_argument(
        "--max-defects",
        type=int,
        default=50,
        metavar="N",
        help="Maximum defects to emit per file (default: 50).",
    )
    p_check.set_defaults(func=_cmd_check)

    # inspect
    p_inspect = subparsers.add_parser(
        "inspect",
        help="Inspect structural layout, dimensions, fonts, and fill metrics.",
    )
    p_inspect.add_argument("path", help="Path to a .pdf or .svg artifact.")
    p_inspect.add_argument(
        "--page",
        type=int,
        default=None,
        metavar="N",
        help="1-based PDF page number to inspect.",
    )
    p_inspect.add_argument("--json", action="store_true", help="Emit structured JSON to stdout.")
    p_inspect.set_defaults(func=_cmd_inspect)

    # rules
    p_rules = subparsers.add_parser(
        "rules",
        help="List all built-in inklint rules and default severities.",
    )
    p_rules.add_argument(
        "--format",
        choices=("pdf", "svg", "matplotlib"),
        default=None,
        help="Filter rules by artifact format.",
    )
    p_rules.add_argument("--json", action="store_true", help="Emit structured JSON to stdout.")
    p_rules.set_defaults(func=_cmd_rules)

    # mcp
    p_mcp = subparsers.add_parser(
        "mcp",
        help="Start the inklint stdio MCP server (requires inklint[mcp]).",
    )
    p_mcp.add_argument(
        "--json",
        action="store_true",
        help="Format startup errors as structured JSON on stderr.",
    )
    p_mcp.set_defaults(func=_cmd_mcp)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the `inklint` CLI."""
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    as_json_flag = "--json" in raw_argv
    parser = build_parser()

    try:
        args = parser.parse_args(raw_argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else EXIT_ERROR
        return code

    if not getattr(args, "command", None):
        parser.print_help(sys.stderr)
        return EXIT_ERROR

    try:
        return int(args.func(args))
    except CLIError as exc:
        _emit_error(exc.message, exc.hint, as_json=bool(getattr(args, "json", as_json_flag)))
        return EXIT_ERROR
    except Exception as exc:
        _emit_error(
            f"Unexpected error: {exc}",
            hint="Re-run with a valid artifact or report a bug if this persists.",
            as_json=bool(getattr(args, "json", as_json_flag)),
        )
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
