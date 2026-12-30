"""Tests for inklint core models, geometry, crops, rules, CLI, and MCP server."""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from PIL import Image

import inklint
from inklint import cli, crops, geometry, mcp_server
from inklint.models import BBox, Defect, LintConfig, LintResult, PageStats, finalize_result
from inklint.rules import RULES, list_rules

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Helpers to create tiny real PDF & SVG fixtures for end-to-end CLI/MCP tests
# ---------------------------------------------------------------------------


def _make_clean_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "Quarterly Layout Summary", fontsize=18, color=(0.05, 0.05, 0.05))
    page.insert_text(
        (72, 130),
        "All text spans sit cleanly within standard print margins with clear spacing.",
        fontsize=11,
        color=(0.1, 0.1, 0.1),
    )
    page.insert_text(
        (72, 155),
        "No overlapping text blocks or edge clipping defects exist on this page.",
        fontsize=11,
        color=(0.1, 0.1, 0.1),
    )
    doc.save(path)
    doc.close()
    return path


def _make_defective_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    # Deliberate text-overlap right on top of each other
    page.insert_text((72, 120), "Overlapping Headline Alpha", fontsize=16, color=(0.0, 0.0, 0.0))
    page.insert_text((82, 122), "Colliding Subtitle Beta", fontsize=16, color=(0.0, 0.0, 0.0))
    # Deliberate tiny-text warning
    page.insert_text(
        (72, 220),
        "This footnote is far too tiny to read comfortably in print.",
        fontsize=4.5,
        color=(0.0, 0.0, 0.0),
    )
    doc.save(path)
    doc.close()
    return path


def _make_clean_svg(path: Path) -> Path:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 360 140" width="360" height="140">'
        '<rect x="0" y="0" width="360" height="140" fill="#ffffff"/>'
        '<text x="30" y="55" font-size="18" fill="#111111">Clean Diagram</text>'
        '<text x="30" y="95" font-size="13" fill="#222222">Well spaced subtitle</text>'
        "</svg>"
    )
    path.write_text(svg, encoding="utf-8")
    return path


def _make_defective_svg(path: Path) -> Path:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 120" width="300" height="120">'
        '<rect x="0" y="0" width="300" height="120" fill="#ffffff"/>'
        '<text x="30" y="60" font-size="20" fill="#111111">Colliding Title</text>'
        '<text x="40" y="62" font-size="20" fill="#111111">Overlapping Text</text>'
        "</svg>"
    )
    path.write_text(svg, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Core models, geometry, crops, and rules unit tests
# ---------------------------------------------------------------------------


def test_models_bbox_and_finalize_result() -> None:
    box = BBox(10.123, 20.456, 50.789, 80.111)
    assert box.is_valid
    assert pytest.approx(box.width, abs=1e-3) == 40.666
    assert pytest.approx(box.height, abs=1e-3) == 59.655
    assert box.to_list() == [10.12, 20.46, 50.79, 80.11]

    invalid = BBox(10, 10, 10, 20)
    assert not invalid.is_valid
    assert invalid.area == 0.0

    defects = [
        Defect(
            rule="orphan-heading",
            severity="warning",
            page=2,
            message="Orphan on p2",
            hint="Use break-after: avoid",
            bbox=BBox(72, 740, 220, 760),
        ),
        Defect(
            rule="text-overlap",
            severity="error",
            page=1,
            message="Overlap on p1",
            hint="Increase spacing",
            bbox=BBox(72, 100, 200, 120),
            metrics={"iom": 0.42},
        ),
        Defect(
            rule="tiny-text",
            severity="warning",
            page=1,
            message="Tiny on p1",
            hint="Use >= 6.5pt",
        ),
    ]
    stats = [
        PageStats(
            page=1,
            width=595,
            height=842,
            text_blocks=5,
            fill_ratio=0.6,
            max_vertical_void_ratio=0.1,
        ),
        PageStats(
            page=2,
            width=595,
            height=842,
            text_blocks=4,
            fill_ratio=0.5,
            max_vertical_void_ratio=0.12,
        ),
    ]

    # Default fail_on="error" with ignore_rules and max_defects=2
    cfg = LintConfig(ignore_rules={"tiny-text"}, max_defects=2)
    assert cfg.rule_enabled("text-overlap")
    assert not cfg.rule_enabled("tiny-text")

    res = finalize_result("doc.pdf", "pdf", 2, defects, stats, cfg, elapsed_ms=15)
    assert not res.passed
    assert not res.truncated
    assert [d.rule for d in res.defects] == ["text-overlap", "orphan-heading"]
    assert res.page_stats[0].defect_count == 1
    assert res.page_stats[1].defect_count == 1
    d = res.to_dict()
    assert d["pass"] is False
    assert d["summary"] == {"total": 2, "errors": 1, "warnings": 1, "info": 0}

    # Warning-only passes under fail_on="error", fails under fail_on="warning"
    warn_only_cfg = LintConfig(only_rules={"orphan-heading"}, fail_on="error")
    res_warn_pass = finalize_result(
        "doc.pdf", "pdf", 2, defects, stats, warn_only_cfg, elapsed_ms=5
    )
    assert res_warn_pass.passed is True

    strict_cfg = LintConfig(only_rules={"orphan-heading"}, fail_on="warning")
    res_warn_fail = finalize_result("doc.pdf", "pdf", 2, defects, stats, strict_cfg, elapsed_ms=5)
    assert res_warn_fail.passed is False

    # Truncation
    trunc_cfg = LintConfig(max_defects=1)
    res_trunc = finalize_result("doc.pdf", "pdf", 2, defects, stats, trunc_cfg, elapsed_ms=5)
    assert res_trunc.truncated is True
    assert len(res_trunc.defects) == 1


def test_geometry_overlaps_and_wcag_contrast() -> None:
    a = BBox(0, 0, 100, 20)
    b = BBox(50, 10, 150, 30)
    inter = geometry.bbox_intersection(a, b)
    assert inter == BBox(50, 10, 100, 20)
    assert pytest.approx(geometry.bbox_intersection_area(a, b)) == 500.0
    assert pytest.approx(geometry.horizontal_overlap_ratio(a, b)) == 0.5
    assert pytest.approx(geometry.vertical_overlap_ratio(a, b)) == 0.5
    assert pytest.approx(geometry.intersection_over_min_area(a, b)) == 0.25
    assert pytest.approx(geometry.bbox_iou(a, b)) == 500.0 / 3500.0

    assert geometry.bbox_intersection(a, BBox(200, 200, 250, 250)) is None
    assert geometry.int_to_rgb(0x112233) == (0x11, 0x22, 0x33)
    assert geometry.hex_to_rgb("#abc") == (0xAA, 0xBB, 0xCC)
    assert geometry.hex_to_rgb("#ffffff") == (255, 255, 255)

    assert pytest.approx(geometry.contrast_ratio((0, 0, 0), (255, 255, 255)), abs=0.01) == 21.0
    assert pytest.approx(geometry.contrast_ratio((255, 255, 255), (255, 255, 255)), abs=0.01) == 1.0
    # Light gray (#cccccc) on white (#ffffff) fails WCAG 4.5:1
    assert geometry.contrast_ratio((204, 204, 204), (255, 255, 255)) < 2.0


def test_crops_draw_save_and_base64(tmp_path: Path) -> None:
    img = Image.new("RGBA", (200, 120), (255, 255, 255, 255))
    out_file = tmp_path / crops.make_crop_filename(1, 0, "text-overlap")
    saved = crops.save_cropped_defect(
        img,
        BBox(40, 30, 120, 70),
        out_file,
        padding_px=20,
        label="text-overlap",
    )
    assert saved.exists()
    assert saved.read_bytes().startswith(PNG_MAGIC)
    b64 = crops.image_to_base64_png(saved)
    assert base64.b64decode(b64).startswith(PNG_MAGIC)

    clip_out = tmp_path / "clip.png"
    crops.save_annotated_clip(img, BBox(10, 10, 80, 40), clip_out, label="edge-clipping")
    assert clip_out.exists()
    assert clip_out.read_bytes().startswith(PNG_MAGIC)


def test_canonical_rules_registry() -> None:
    assert len(RULES) == 15
    assert len(list_rules("pdf")) == 7
    assert len(list_rules("svg")) == 5
    assert len(list_rules("matplotlib")) == 3
    for expected in (
        "text-overlap",
        "edge-clipping",
        "orphan-heading",
        "sparse-trailing-page",
        "excessive-whitespace-void",
        "low-contrast-text",
        "tiny-text",
        "svg-missing-viewbox",
        "svg-viewbox-clipping",
        "svg-text-overlap",
        "svg-text-shape-collision",
        "svg-low-contrast",
        "mpl-text-overlap",
        "mpl-canvas-clipping",
        "mpl-legend-data-overlap",
    ):
        assert expected in RULES


# ---------------------------------------------------------------------------
# CLI unit & contract tests
# ---------------------------------------------------------------------------


def test_parse_pages_spec() -> None:
    assert cli.parse_pages_spec("1,3-5") == [1, 3, 4, 5]
    assert cli.parse_pages_spec("2,2,1") == [1, 2]
    assert cli.parse_pages_spec(None) is None
    with pytest.raises(cli.CLIError):
        cli.parse_pages_spec("0")
    with pytest.raises(cli.CLIError):
        cli.parse_pages_spec("5-3")
    with pytest.raises(cli.CLIError):
        cli.parse_pages_spec("abc")


def test_cli_version_and_rules(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.build_parser().parse_args(["--version"])
    assert excinfo.value.code == 0
    assert inklint.__version__ in capsys.readouterr().out

    rc = cli.main(["rules", "--format", "svg", "--json"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "\x1b[" not in out
    data = json.loads(out)
    assert len(data["rules"]) == 5
    assert all(r["format"] == "svg" for r in data["rules"])

    rc_text = cli.main(["rules"])
    assert rc_text == 0
    text_out = capsys.readouterr().out
    assert "text-overlap" in text_out
    assert "mpl-legend-data-overlap" in text_out
    assert "\x1b[" not in text_out


def test_cli_error_exit_codes_and_json_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Missing file with --json -> exit 2 + JSON on stderr
    missing = tmp_path / "does_not_exist.pdf"
    rc = cli.main(["check", str(missing), "--json"])
    assert rc == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    err_payload = json.loads(captured.err)
    assert "error" in err_payload
    assert "hint" in err_payload

    # Unsupported extension -> exit 2
    txt = tmp_path / "notes.txt"
    txt.write_text("hello", encoding="utf-8")
    rc2 = cli.main(["check", str(txt), "--json"])
    assert rc2 == 2
    err2 = json.loads(capsys.readouterr().err)
    assert "Unsupported file format" in err2["error"]

    # Invalid --pages spec -> exit 2
    rc3 = cli.main(["check", str(txt), "--pages", "5-1", "--json"])
    assert rc3 == 2
    err3 = json.loads(capsys.readouterr().err)
    assert "Invalid page range" in err3["error"]


def test_cli_mcp_missing_dependency_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def _boom() -> tuple[Any, Any, Any]:
        raise ImportError("missing mcp")

    monkeypatch.setattr(mcp_server, "_import_mcp", _boom)
    rc = cli.main(["mcp", "--json"])
    assert rc == 2
    err = json.loads(capsys.readouterr().err)
    assert "uvx --from 'inklint[mcp]' inklint mcp" in err["hint"]


def test_cli_check_multi_file_and_flags_mocked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    f1 = tmp_path / "a.pdf"
    f2 = tmp_path / "b.pdf"
    f1.write_bytes(b"%PDF-1.4\n")
    f2.write_bytes(b"%PDF-1.4\n")

    seen_configs: list[LintConfig] = []

    def fake_lint_file(path: Path, config: LintConfig | None = None) -> LintResult:
        assert config is not None
        seen_configs.append(config)
        defects: list[Defect] = []
        if path.name == "b.pdf":
            crop_str = None
            if config.crop_dir is not None:
                config.crop_dir.mkdir(parents=True, exist_ok=True)
                img = Image.new("RGB", (80, 40), (255, 255, 255))
                saved = crops.save_cropped_defect(
                    img, BBox(5, 5, 60, 30), config.crop_dir / "p1_0_orphan.png"
                )
                crop_str = str(saved)
            defects.append(
                Defect(
                    rule="orphan-heading",
                    severity="warning",
                    page=1,
                    message="Orphan heading at bottom of page 1",
                    hint="Use break-after: avoid",
                    bbox=BBox(72, 740, 200, 760),
                    crop=crop_str,
                )
            )
        return finalize_result(
            artifact=str(path),
            fmt="pdf",
            pages=2,
            defects=defects,
            page_stats=[],
            config=config,
            elapsed_ms=3,
        )

    monkeypatch.setattr(cli, "lint_file", fake_lint_file)
    crops_out = tmp_path / "crops"

    # Non-strict: warning does not fail -> exit 0
    rc = cli.main(
        [
            "check",
            str(f1),
            str(f2),
            "--json",
            "--crops",
            str(crops_out),
            "--pages",
            "1,2",
            "--min-margin",
            "24",
            "--max-defects",
            "10",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pass"] is True
    assert len(payload["files"]) == 2
    assert seen_configs[0].pages == [1, 2]
    assert seen_configs[0].min_margin_pt == 24.0
    assert seen_configs[0].max_defects == 10
    assert Path(payload["files"][1]["defects"][0]["crop"]).exists()

    # Strict: warning fails -> exit 1
    rc_strict = cli.main(["check", str(f2), "--strict", "--json"])
    assert rc_strict == 1
    strict_payload = json.loads(capsys.readouterr().out)
    assert strict_payload["pass"] is False

    # Strict + --ignore orphan-heading -> exit 0
    rc_ignored = cli.main(["check", str(f2), "--strict", "--ignore", "orphan-heading", "--json"])
    assert rc_ignored == 0
    ignored_payload = json.loads(capsys.readouterr().out)
    assert ignored_payload["pass"] is True
    assert ignored_payload["defects"] == []


# ---------------------------------------------------------------------------
# End-to-end CLI & MCP server tests against real PDF and SVG engines
# ---------------------------------------------------------------------------


def _engines_available() -> bool:
    try:
        import inklint.pdf_linter  # noqa: F401
        import inklint.svg_linter  # noqa: F401

        return True
    except ImportError:
        return False


@pytest.mark.skipif(not _engines_available(), reason="Waiting for pdf_linter and svg_linter")
def test_cli_e2e_pdf_and_svg(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    clean_pdf = _make_clean_pdf(tmp_path / "clean.pdf")
    bad_pdf = _make_defective_pdf(tmp_path / "bad.pdf")
    clean_svg = _make_clean_svg(tmp_path / "clean.svg")
    bad_svg = _make_defective_svg(tmp_path / "bad.svg")

    # Clean PDF -> exit 0
    assert cli.main(["check", str(clean_pdf), "--json"]) == 0
    clean_data = json.loads(capsys.readouterr().out)
    assert clean_data["pass"] is True
    assert clean_data["summary"]["errors"] == 0

    # Defective PDF with --crops -> exit 1 + crop PNG written
    crop_dir = tmp_path / "pdf_crops"
    assert cli.main(["check", str(bad_pdf), "--json", "--crops", str(crop_dir)]) == 1
    bad_data = json.loads(capsys.readouterr().out)
    assert bad_data["pass"] is False
    rules_found = {d["rule"] for d in bad_data["defects"]}
    assert "text-overlap" in rules_found
    crop_files = list(crop_dir.glob("*.png"))
    assert len(crop_files) >= 1
    assert crop_files[0].read_bytes().startswith(PNG_MAGIC)

    # Clean SVG -> exit 0
    assert cli.main(["check", str(clean_svg), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pass"] is True

    # Defective SVG -> exit 1
    svg_crops = tmp_path / "svg_crops"
    assert cli.main(["check", str(bad_svg), "--json", "--crops", str(svg_crops)]) == 1
    bad_svg_data = json.loads(capsys.readouterr().out)
    assert bad_svg_data["pass"] is False
    assert any(d["rule"] == "svg-text-overlap" for d in bad_svg_data["defects"])
    assert len(list(svg_crops.glob("*.png"))) >= 1

    # Inspect PDF & SVG
    assert cli.main(["inspect", str(clean_pdf), "--page", "1", "--json"]) == 0
    insp_pdf = json.loads(capsys.readouterr().out)
    assert insp_pdf["page_count"] == 1
    assert len(insp_pdf["pages"]) == 1

    assert cli.main(["inspect", str(clean_svg), "--json"]) == 0
    insp_svg = json.loads(capsys.readouterr().out)
    assert insp_svg["format"] == "svg"


def test_mcp_tool_registration_and_error_handling(tmp_path: Path) -> None:
    server = mcp_server.create_server()

    async def _check() -> None:
        tools = await server.list_tools()
        names = {t.name for t in tools}
        assert names == {"lint_pdf", "lint_svg", "inspect_document_layout"}

        # Missing file returns clean structured JSON error (never unhandled crash)
        res = await server.call_tool("lint_pdf", {"path": str(tmp_path / "missing.pdf")})
        assert len(res.content) == 1
        err_json = json.loads(res.content[0].text)
        assert "error" in err_json
        assert "hint" in err_json

        res_insp = await server.call_tool(
            "inspect_document_layout", {"path": str(tmp_path / "missing.pdf")}
        )
        assert "error" in json.loads(res_insp.content[0].text)

    asyncio.run(_check())


@pytest.mark.skipif(not _engines_available(), reason="Waiting for pdf_linter and svg_linter")
def test_mcp_e2e_lint_and_inline_crops(tmp_path: Path) -> None:
    bad_pdf = _make_defective_pdf(tmp_path / "mcp_bad.pdf")
    bad_svg = _make_defective_svg(tmp_path / "mcp_bad.svg")
    server = mcp_server.create_server()

    async def _run() -> None:
        pdf_res = await server.call_tool(
            "lint_pdf",
            {"path": str(bad_pdf), "include_crops": True, "max_crops": 2},
        )
        assert len(pdf_res.content) >= 2
        payload = json.loads(pdf_res.content[0].text)
        assert payload["pass"] is False
        image_blocks = [b for b in pdf_res.content[1:] if b.type == "image"]
        assert 1 <= len(image_blocks) <= 2
        assert base64.b64decode(image_blocks[0].data).startswith(PNG_MAGIC)

        svg_res = await server.call_tool(
            "lint_svg",
            {"path": str(bad_svg), "include_crops": True, "max_crops": 2},
        )
        assert len(svg_res.content) >= 2
        svg_payload = json.loads(svg_res.content[0].text)
        assert svg_payload["pass"] is False
        svg_images = [b for b in svg_res.content[1:] if b.type == "image"]
        assert len(svg_images) >= 1
        assert base64.b64decode(svg_images[0].data).startswith(PNG_MAGIC)

        insp_res = await server.call_tool(
            "inspect_document_layout", {"path": str(bad_pdf), "page": 1}
        )
        insp_payload = json.loads(insp_res.content[0].text)
        assert insp_payload["page_count"] == 1
        assert len(insp_payload["pages"]) == 1

    asyncio.run(_run())


def test_cli_subprocess_entrypoint() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "inklint.cli", "rules", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "\x1b[" not in proc.stdout
    data = json.loads(proc.stdout)
    assert len(data["rules"]) == 15
