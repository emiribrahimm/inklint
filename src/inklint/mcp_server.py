"""Optional stdio MCP server for inklint (requires `inklint[mcp]`)."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from inklint import __version__, inspect_file
from inklint import lint_pdf as _lint_pdf
from inklint import lint_svg as _lint_svg
from inklint.cli import CLIError, parse_pages_spec
from inklint.crops import image_to_base64_png
from inklint.models import LintConfig

_MISSING_MCP_HINT = (
    "Install or run with the optional MCP extra: `uvx --from 'inklint[mcp]' inklint mcp` "
    "or `pip install 'inklint[mcp]'`."
)


def _import_mcp() -> tuple[Any, Any, Any]:
    """Import MCP server class and content types, supporting both mcp v2 and v1."""
    try:
        from mcp.types import ImageContent, TextContent
    except ImportError as exc:
        raise ImportError(_MISSING_MCP_HINT) from exc

    try:
        from mcp.server.mcpserver import MCPServer as ServerClass
    except ImportError:
        try:
            from mcp.server.fastmcp import FastMCP as ServerClass
        except ImportError as exc:
            raise ImportError(_MISSING_MCP_HINT) from exc

    return ServerClass, TextContent, ImageContent


def _json_text_block(TextContent: Any, payload: dict[str, Any]) -> Any:
    return TextContent(type="text", text=json.dumps(payload, ensure_ascii=False))


def _error_blocks(TextContent: Any, message: str, hint: str = "") -> list[Any]:
    payload: dict[str, Any] = {"error": message}
    if hint:
        payload["hint"] = hint
    return [_json_text_block(TextContent, payload)]


def _run_lint_with_inline_crops(
    *,
    fmt: str,
    path_str: str,
    strict: bool,
    ignore_rules: list[str] | None,
    pages: str | None,
    include_crops: bool,
    max_crops: int,
    TextContent: Any,
    ImageContent: Any,
) -> list[Any]:
    path = Path(path_str)
    if not path.exists() or not path.is_file():
        return _error_blocks(
            TextContent,
            f"File not found: {path}",
            hint="Pass an absolute or valid path to an existing compiled artifact.",
        )

    try:
        parsed_pages = parse_pages_spec(pages) if (fmt == "pdf" and pages is not None) else None
    except CLIError as exc:
        return _error_blocks(TextContent, exc.message, hint=exc.hint)

    cap_crops = max(0, int(max_crops)) if include_crops else 0
    ignore_set = {r.strip() for r in (ignore_rules or []) if isinstance(r, str) and r.strip()}

    try:
        with tempfile.TemporaryDirectory(prefix="inklint-mcp-") as tmpdir:
            crop_dir = Path(tmpdir) if cap_crops > 0 else None
            config = LintConfig(
                fail_on="warning" if strict else "error",
                ignore_rules=ignore_set,
                crop_dir=crop_dir,
                pages=parsed_pages,
            )

            result = (
                _lint_pdf(path, config=config) if fmt == "pdf" else _lint_svg(path, config=config)
            )
            payload = result.to_dict()

            image_blocks: list[Any] = []
            if cap_crops > 0:
                attached = 0
                for defect_dict in payload.get("defects", []):
                    crop_val = defect_dict.get("crop")
                    if not crop_val:
                        continue
                    crop_path = Path(crop_val)
                    if attached < cap_crops and crop_path.is_file():
                        b64 = image_to_base64_png(crop_path)
                        image_blocks.append(
                            ImageContent(type="image", data=b64, mimeType="image/png")
                        )
                        attached += 1
                        defect_dict["crop"] = f"inline_image_{attached}"
                    else:
                        defect_dict.pop("crop", None)

            return [_json_text_block(TextContent, payload), *image_blocks]
    except Exception as exc:
        return _error_blocks(
            TextContent,
            f"Failed to lint {fmt.upper()} '{path}': {exc}",
            hint=f"Verify that '{path}' is a valid, readable {fmt.upper()} file.",
        )


def create_server() -> Any:
    """Create and configure the inklint MCP server with 3 coarse tools."""
    ServerClass, TextContent, ImageContent = _import_mcp()
    server = ServerClass(
        "inklint",
        instructions=(
            "Visual-geometry and pagination linter for compiled PDFs and SVGs. "
            "Returns compact structured JSON plus cropped red-box PNGs around defects."
        ),
    )

    @server.tool(
        name="lint_pdf",
        description=(
            "Lint a compiled PDF for visual-geometry & pagination defects "
            "(text overlaps, edge clipping, orphan headings, sparse trailing pages, "
            "excessive voids, low contrast, tiny text). Returns compact JSON plus up to "
            "`max_crops` inline red-box cropped PNGs around top defects."
        ),
    )
    def lint_pdf(
        path: str,
        strict: bool = False,
        ignore_rules: list[str] | None = None,
        pages: str | None = None,
        include_crops: bool = True,
        max_crops: int = 4,
    ) -> list[Any]:
        return _run_lint_with_inline_crops(
            fmt="pdf",
            path_str=path,
            strict=strict,
            ignore_rules=ignore_rules,
            pages=pages,
            include_crops=include_crops,
            max_crops=max_crops,
            TextContent=TextContent,
            ImageContent=ImageContent,
        )

    @server.tool(
        name="lint_svg",
        description=(
            "Lint an SVG file for missing viewBox, viewBox clipping, overlapping text, "
            "text-stroke collisions, and low contrast. Returns compact JSON plus up to "
            "`max_crops` inline red-box cropped PNGs around top defects."
        ),
    )
    def lint_svg(
        path: str,
        strict: bool = False,
        ignore_rules: list[str] | None = None,
        include_crops: bool = True,
        max_crops: int = 4,
    ) -> list[Any]:
        return _run_lint_with_inline_crops(
            fmt="svg",
            path_str=path,
            strict=strict,
            ignore_rules=ignore_rules,
            pages=None,
            include_crops=include_crops,
            max_crops=max_crops,
            TextContent=TextContent,
            ImageContent=ImageContent,
        )

    @server.tool(
        name="inspect_document_layout",
        description=(
            "Inspect structural layout metadata of a PDF or SVG file (dimensions, "
            "page count, margins, font sizes, element counts, fill and void ratios)."
        ),
    )
    def inspect_document_layout(
        path: str,
        page: int | None = None,
    ) -> list[Any]:
        target = Path(path)
        if not target.exists() or not target.is_file():
            return _error_blocks(
                TextContent,
                f"File not found: {target}",
                hint="Pass a valid path to an existing .pdf or .svg file.",
            )
        if page is not None and page < 1:
            return _error_blocks(
                TextContent,
                f"Invalid page {page}: page numbers are 1-based.",
                hint="Pass a positive 1-based integer such as page=1.",
            )
        try:
            data = inspect_file(target, page=page)
        except ValueError as exc:
            return _error_blocks(
                TextContent,
                str(exc),
                hint="inspect_document_layout supports .pdf and .svg files.",
            )
        except Exception as exc:
            return _error_blocks(
                TextContent,
                f"Failed to inspect '{target}': {exc}",
                hint="Ensure the file is a valid, non-corrupted PDF or SVG artifact.",
            )
        return [_json_text_block(TextContent, data)]

    return server


def main(as_json: bool = False) -> int:
    """Run the inklint MCP server over stdio."""
    try:
        server = create_server()
    except ImportError:
        msg = f"inklint {__version__} MCP server requires the optional 'mcp' dependency."
        if as_json:
            sys.stderr.write(
                json.dumps({"error": msg, "hint": _MISSING_MCP_HINT}, ensure_ascii=False) + "\n"
            )
        else:
            sys.stderr.write(f"error: {msg}\nhint: {_MISSING_MCP_HINT}\n")
        return 2

    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
