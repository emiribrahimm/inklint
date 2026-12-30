"""Tests for the SVG visual-geometry linting engine."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from inklint.models import LintConfig
from inklint.svg_linter import MAX_ISOLATED_TEXTS, inspect_svg, lint_svg


def _write_svg(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.write_text(content.strip() + "\n", encoding="utf-8")
    return p


CLEAN_DIAGRAM_SVG = """
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360" width="640" height="360">
  <rect x="0" y="0" width="100%" height="100%" fill="#ffffff"/>
  <!-- Main card -->
  <rect x="24" y="24" width="592" height="312" rx="12"
        fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.5"/>
  <!-- Title -->
  <text x="48" y="68" font-family="Helvetica, Arial, sans-serif"
        font-size="22" font-weight="700" fill="#0f172a">
    Quarterly Pipeline Overview
  </text>
  <!-- Bordered pill badge with text cleanly inside -->
  <rect x="470" y="44" width="116" height="32" rx="16"
        fill="#e0e7ff" stroke="#4338ca" stroke-width="1.5"/>
  <text x="528" y="65" text-anchor="middle" font-family="Helvetica, sans-serif"
        font-size="13" font-weight="600" fill="#1e1b4b">
    LIVE STATUS
  </text>
  <!-- Two diagram nodes connected by a line -->
  <rect x="56" y="130" width="150" height="64" rx="8"
        fill="#ffffff" stroke="#334155" stroke-width="1.5"/>
  <text x="131" y="167" text-anchor="middle" font-family="Helvetica, sans-serif"
        font-size="14" fill="#0f172a">
    Ingest Stage
  </text>
  <line x1="206" y1="162" x2="384" y2="162" stroke="#475569" stroke-width="2"/>
  <!-- Label with solid background halo over the connecting line -->
  <rect x="260" y="148" width="70" height="28" rx="4" fill="#f8fafc"/>
  <text x="295" y="167" text-anchor="middle" font-family="Helvetica, sans-serif"
        font-size="12" fill="#0f172a">
    gRPC
  </text>
  <rect x="384" y="130" width="170" height="64" rx="8"
        fill="#ffffff" stroke="#334155" stroke-width="1.5"/>
  <text x="469" y="167" text-anchor="middle" font-family="Helvetica, sans-serif"
        font-size="14" fill="#0f172a">
    Publish Stage
  </text>
  <!-- Well-spaced axis labels below -->
  <line x1="56" y1="270" x2="560" y2="270" stroke="#94a3b8" stroke-width="1.5"/>
  <text x="80" y="300" font-family="Helvetica, sans-serif" font-size="13" fill="#334155">Q1</text>
  <text x="230" y="300" font-family="Helvetica, sans-serif" font-size="13" fill="#334155">Q2</text>
  <text x="380" y="300" font-family="Helvetica, sans-serif" font-size="13" fill="#334155">Q3</text>
  <text x="520" y="300" font-family="Helvetica, sans-serif" font-size="13" fill="#334155">Q4</text>
</svg>
"""


def test_clean_svg_diagram_passes_zero_defects(tmp_path: Path) -> None:
    svg_path = _write_svg(tmp_path, "clean.svg", CLEAN_DIAGRAM_SVG)
    result = lint_svg(svg_path)
    assert result.passed is True
    assert result.format == "svg"
    assert result.pages == 1
    assert result.defects == []
    assert len(result.page_stats) == 1
    assert result.page_stats[0].width == 640.0
    assert result.page_stats[0].height == 360.0
    assert result.page_stats[0].text_blocks == 9


def test_inspect_svg_metadata(tmp_path: Path) -> None:
    svg_path = _write_svg(tmp_path, "clean.svg", CLEAN_DIAGRAM_SVG)
    info = inspect_svg(svg_path)
    assert info["format"] == "svg"
    assert info["has_viewBox"] is True
    assert info["viewBox"] == [0.0, 0.0, 640.0, 360.0]
    assert info["width"] == 640.0
    assert info["height"] == 360.0
    assert info["element_counts"]["text"] == 9
    assert info["element_counts"]["shape"] >= 6
    assert "Helvetica" in info["fonts"]
    assert "sans-serif" in info["fonts"]


def test_inspect_svg_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        inspect_svg(tmp_path / "does_not_exist.svg")
    bad = _write_svg(tmp_path, "bad.svg", "<html><body>not svg</body></html>")
    with pytest.raises(ValueError):
        inspect_svg(bad)


def test_svg_missing_viewbox(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">
      <rect x="0" y="0" width="320" height="120" fill="#ffffff"/>
      <text x="20" y="60" font-family="Helvetica, sans-serif" font-size="16" fill="#111111">
        No ViewBox
      </text>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "no_vb.svg", svg)
    res = lint_svg(svg_path)
    rules = [d.rule for d in res.defects]
    assert "svg-missing-viewbox" in rules
    assert res.passed is True  # warning only by default

    strict_res = lint_svg(svg_path, config=LintConfig(fail_on="warning"))
    assert strict_res.passed is False


def test_svg_viewbox_clipping_and_crop(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 140" width="300" height="140">
      <rect x="0" y="0" width="100%" height="100%" fill="#ffffff"/>
      <text x="220" y="75" font-family="Helvetica, sans-serif"
            font-size="22" font-weight="700" fill="#0f172a">
        ClippedLabelOverflowingRightEdge
      </text>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "clipped.svg", svg)
    crop_dir = tmp_path / "crops"
    res = lint_svg(svg_path, config=LintConfig(crop_dir=crop_dir))

    assert res.passed is False
    clip_defects = [d for d in res.defects if d.rule == "svg-viewbox-clipping"]
    assert len(clip_defects) == 1
    d = clip_defects[0]
    assert d.severity == "error"
    assert "right" in d.metrics["clipped_edges"]
    assert d.metrics["overflow_px"]["right"] > 20.0
    assert d.crop is not None
    crop_path = Path(d.crop)
    assert crop_path.exists()
    with Image.open(crop_path) as im:
        assert im.width > 20 and im.height > 20


def test_svg_viewbox_clipping_left_and_bottom(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 160" width="240" height="160">
      <rect x="0" y="0" width="240" height="160" fill="#ffffff"/>
      <circle cx="-18" cy="80" r="24" fill="#2563eb"/>
      <rect x="60" y="135" width="100" height="50" fill="#0f766e"/>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "clipped_lb.svg", svg)
    res = lint_svg(svg_path)
    assert res.passed is False
    clip_defects = [d for d in res.defects if d.rule == "svg-viewbox-clipping"]
    assert len(clip_defects) == 1
    assert set(clip_defects[0].metrics["clipped_edges"]) == {"left", "bottom"}


def test_svg_text_overlap_with_transforms_and_crop(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 160" width="400" height="160">
      <rect x="0" y="0" width="400" height="160" fill="#ffffff"/>
      <text x="60" y="80" font-family="Helvetica, sans-serif" font-size="20" fill="#111111">
        Revenue Forecast
      </text>
      <g transform="translate(80, 82)">
        <text x="0" y="0" font-family="Helvetica, sans-serif" font-size="20" fill="#b91c1c">
          Operating Costs
        </text>
      </g>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "overlap.svg", svg)
    crop_dir = tmp_path / "crops"
    res = lint_svg(svg_path, config=LintConfig(crop_dir=crop_dir))

    assert res.passed is False
    overlap_defects = [d for d in res.defects if d.rule == "svg-text-overlap"]
    assert len(overlap_defects) == 1
    d = overlap_defects[0]
    assert d.severity == "error"
    assert d.metrics["iom"] >= 0.12
    assert "Revenue Forecast" in d.message
    assert "Operating Costs" in d.message
    assert d.crop is not None and Path(d.crop).exists()


def test_svg_text_shape_collision_and_pill_no_false_positive(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 460 220" width="460" height="220">
      <rect x="0" y="0" width="460" height="220" fill="#ffffff"/>
      <!-- Clean bordered pill badge (must NOT trigger) -->
      <rect x="40" y="30" width="140" height="36" rx="18"
            fill="#f1f5f9" stroke="#334155" stroke-width="2"/>
      <text x="110" y="53" text-anchor="middle" font-family="Helvetica, sans-serif"
            font-size="14" fill="#0f172a">
        Clean Badge
      </text>
      <!-- Broken label with a thick data path cutting straight through its glyphs -->
      <path d="M 30 148 L 320 148" fill="none" stroke="#dc2626" stroke-width="3.5"/>
      <text x="60" y="154" font-family="Helvetica, sans-serif" font-size="20" fill="#0f172a">
        Colliding Metric Label
      </text>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "shape_collision.svg", svg)
    crop_dir = tmp_path / "crops"
    res = lint_svg(svg_path, config=LintConfig(crop_dir=crop_dir))

    collisions = [d for d in res.defects if d.rule == "svg-text-shape-collision"]
    assert len(collisions) == 1
    assert collisions[0].severity == "warning"
    assert collisions[0].text == "Colliding Metric Label"
    assert collisions[0].metrics["glyph_hit_ratio"] >= 0.10
    assert collisions[0].crop is not None and Path(collisions[0].crop).exists()


def test_svg_low_contrast_solid_opacity_and_large_threshold(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 240" width="420" height="240">
      <rect x="0" y="0" width="420" height="240" fill="#ffffff"/>
      <!-- Faint gray on white -->
      <text x="30" y="45" font-family="Helvetica, sans-serif" font-size="16" fill="#d4d4d8">
        Faint Gray Subtitle
      </text>
      <!-- Semi-transparent black on white -->
      <text x="30" y="90" font-family="Helvetica, sans-serif"
            font-size="16" fill="#000000" opacity="0.18">
        Faint Opacity Label
      </text>
      <!-- Dark text on dark card -->
      <rect x="20" y="112" width="260" height="44" rx="6" fill="#1e293b"/>
      <text x="35" y="140" font-family="Helvetica, sans-serif" font-size="16" fill="#334155">
        Dark On Dark
      </text>
      <!-- Large text at ~3.95:1 contrast (#808080 on white): passes >=3.0:1 large threshold -->
      <text x="30" y="210" font-family="Helvetica, sans-serif"
            font-size="28" font-weight="700" fill="#808080">
        Large Heading Passes
      </text>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "contrast.svg", svg)
    crop_dir = tmp_path / "crops"
    res = lint_svg(svg_path, config=LintConfig(crop_dir=crop_dir))

    contrast_defects = [d for d in res.defects if d.rule == "svg-low-contrast"]
    assert len(contrast_defects) == 3
    flagged_texts = {d.text for d in contrast_defects}
    assert "Large Heading Passes" not in flagged_texts
    for d in contrast_defects:
        assert d.severity == "warning"
        assert d.metrics["contrast_ratio"] < 4.5
        assert d.crop is not None and Path(d.crop).exists()


def test_svg_many_text_elements_bounded_fast(tmp_path: Path) -> None:
    # 140 non-overlapping grid cells (> MAX_ISOLATED_TEXTS) must be capped and fast even on CI.
    cells: list[str] = []
    for row in range(14):
        for col in range(10):
            x = 20 + col * 75
            y = 30 + row * 36
            cells.append(
                f'<text x="{x}" y="{y}" font-family="Helvetica, sans-serif" '
                f'font-size="12" fill="#0f172a">R{row}C{col}</text>'
            )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 540" width="800" height="540">\n'
        '<rect x="0" y="0" width="800" height="540" fill="#ffffff"/>\n'
        + "\n".join(cells)
        + "\n</svg>"
    )
    svg_path = _write_svg(tmp_path, "grid_140.svg", svg)
    res = lint_svg(svg_path)
    assert res.passed is True
    assert res.defects == []
    assert res.page_stats[0].text_blocks == MAX_ISOLATED_TEXTS
    assert res.elapsed_ms < 15000


def test_svg_many_texts_still_catches_overlap_via_batch_fallback(tmp_path: Path) -> None:
    # 12 cleanly spaced texts + 1 overlapping pair exercises the batched pass + isolated fallback.
    items: list[str] = []
    for i in range(12):
        y = 35 + i * 32
        items.append(
            f'<text x="30" y="{y}" font-family="Helvetica, sans-serif" '
            f'font-size="14" fill="#0f172a">Row Label {i}</text>'
        )
    # Deliberate overlap on row 5
    items.append(
        '<text x="55" y="196" font-family="Helvetica, sans-serif" '
        'font-size="14" fill="#b91c1c">Colliding Row 5</text>'
    )
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 420 440" width="420" height="440">\n'
        '<rect x="0" y="0" width="420" height="440" fill="#ffffff"/>\n'
        + "\n".join(items)
        + "\n</svg>"
    )
    svg_path = _write_svg(tmp_path, "batch_overlap.svg", svg)
    res = lint_svg(svg_path)
    assert res.passed is False
    overlaps = [d for d in res.defects if d.rule == "svg-text-overlap"]
    assert len(overlaps) == 1
    assert "Row Label 5" in overlaps[0].message
    assert "Colliding Row 5" in overlaps[0].message


def test_svg_rule_filtering(tmp_path: Path) -> None:
    svg = """
    <svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">
      <rect x="0" y="0" width="320" height="120" fill="#ffffff"/>
      <text x="20" y="60" font-family="Helvetica, sans-serif" font-size="16" fill="#cccccc">
        Low Contrast
      </text>
    </svg>
    """
    svg_path = _write_svg(tmp_path, "filter.svg", svg)
    res = lint_svg(
        svg_path,
        config=LintConfig(ignore_rules={"svg-missing-viewbox", "svg-low-contrast"}),
    )
    assert res.defects == []
    assert res.passed is True
