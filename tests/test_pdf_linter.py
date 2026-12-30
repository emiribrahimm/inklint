"""Comprehensive test suite for inklint's PDF visual-geometry & pagination linter."""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from fixtures_pdf import (
    A4_H,
    A4_W,
    build_broken_edge_clipping,
    build_broken_excessive_void,
    build_broken_low_contrast,
    build_broken_orphan_heading,
    build_broken_sparse_trailing_page,
    build_broken_text_overlap,
    build_broken_tiny_text,
    build_clean_editorial_report,
    build_clean_single_page_invoice,
)
from inklint.models import LintConfig
from inklint.pdf_linter import inspect_pdf, lint_pdf


def _assert_valid_crop(crop_path_str: str | None) -> None:
    assert crop_path_str is not None
    crop_path = Path(crop_path_str)
    assert crop_path.exists()
    assert crop_path.stat().st_size > 100
    with Image.open(crop_path) as img:
        assert img.width > 10
        assert img.height > 10


# ---------------------------------------------------------------------------
# Clean fixtures: ZERO false positives
# ---------------------------------------------------------------------------


def test_clean_editorial_report_has_zero_defects(tmp_path: Path) -> None:
    pdf_path = build_clean_editorial_report(tmp_path / "clean_report.pdf")
    result = lint_pdf(pdf_path, config=LintConfig(fail_on="warning"))

    assert result.passed is True
    assert result.format == "pdf"
    assert result.pages == 3
    assert result.defects == [], f"Unexpected defects on clean report: {result.defects}"
    assert len(result.page_stats) == 3
    assert all(ps.defect_count == 0 for ps in result.page_stats)


def test_clean_single_page_invoice_has_zero_defects(tmp_path: Path) -> None:
    pdf_path = build_clean_single_page_invoice(tmp_path / "clean_invoice.pdf")
    result = lint_pdf(pdf_path, config=LintConfig(fail_on="warning"))

    assert result.passed is True
    assert result.pages == 1
    assert result.defects == [], f"Unexpected defects on clean invoice: {result.defects}"


# ---------------------------------------------------------------------------
# Targeted broken fixtures: one test per canonical PDF rule + crops
# ---------------------------------------------------------------------------


def test_detects_text_overlap_and_renders_crop(tmp_path: Path) -> None:
    pdf_path = build_broken_text_overlap(tmp_path / "overlap.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir))

    assert result.passed is False
    overlap_defects = [d for d in result.defects if d.rule == "text-overlap"]
    assert len(overlap_defects) == 1

    defect = overlap_defects[0]
    assert defect.severity == "error"
    assert defect.page == 1
    assert defect.bbox is not None
    assert defect.bbox.is_valid
    assert defect.metrics["max_iom"] >= 0.18
    assert defect.metrics["pair_count"] >= 1
    _assert_valid_crop(defect.crop)


def test_detects_edge_clipping_and_renders_crop(tmp_path: Path) -> None:
    pdf_path = build_broken_edge_clipping(tmp_path / "clipping.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir))

    assert result.passed is False
    clip_defects = [d for d in result.defects if d.rule == "edge-clipping"]
    assert len(clip_defects) == 2

    all_edges = {edge for d in clip_defects for edge in d.metrics["clipped_edges"]}
    assert "right" in all_edges
    assert "left" in all_edges

    right_defect = next(d for d in clip_defects if "right" in d.metrics["clipped_edges"])
    assert right_defect.severity == "error"
    assert right_defect.page == 1
    assert right_defect.metrics["overflow_pt"] > 0.0
    assert right_defect.bbox is not None
    _assert_valid_crop(right_defect.crop)


def test_detects_orphan_heading_and_renders_crop(tmp_path: Path) -> None:
    pdf_path = build_broken_orphan_heading(tmp_path / "orphan.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir, fail_on="warning"))

    assert result.passed is False
    orphan_defects = [d for d in result.defects if d.rule == "orphan-heading"]
    assert len(orphan_defects) == 1

    defect = orphan_defects[0]
    assert defect.severity == "warning"
    assert defect.page == 1
    assert defect.bbox is not None
    assert defect.metrics["y_ratio"] >= 0.85
    assert "break-after: avoid" in defect.hint
    assert "sticky: true" in defect.hint
    _assert_valid_crop(defect.crop)


def test_detects_sparse_trailing_page_and_renders_crop(tmp_path: Path) -> None:
    pdf_path = build_broken_sparse_trailing_page(tmp_path / "sparse.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir, fail_on="warning"))

    assert result.passed is False
    sparse_defects = [d for d in result.defects if d.rule == "sparse-trailing-page"]
    assert len(sparse_defects) == 1

    defect = sparse_defects[0]
    assert defect.severity == "warning"
    assert defect.page == 3
    assert defect.bbox is not None
    assert defect.metrics["fill_ratio"] < 0.18
    assert defect.metrics["text_blocks"] <= 4
    _assert_valid_crop(defect.crop)


def test_detects_excessive_whitespace_void_and_renders_crop(tmp_path: Path) -> None:
    pdf_path = build_broken_excessive_void(tmp_path / "void.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir, fail_on="warning"))

    assert result.passed is False
    void_defects = [d for d in result.defects if d.rule == "excessive-whitespace-void"]
    assert len(void_defects) == 1

    defect = void_defects[0]
    assert defect.severity == "warning"
    assert defect.page == 2
    assert defect.bbox is not None
    assert defect.bbox.height > 250.0
    assert defect.metrics["max_void_ratio"] > 0.40
    _assert_valid_crop(defect.crop)


def test_detects_low_contrast_text_and_renders_crop(tmp_path: Path) -> None:
    pdf_path = build_broken_low_contrast(tmp_path / "contrast.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir, fail_on="warning"))

    assert result.passed is False
    contrast_defects = [d for d in result.defects if d.rule == "low-contrast-text"]
    # Expect both the light-gray paragraph (deduplicated to 1) and the muted blue card text.
    assert len(contrast_defects) == 2

    for defect in contrast_defects:
        assert defect.severity == "warning"
        assert defect.page == 1
        assert defect.bbox is not None
        assert defect.metrics["contrast_ratio"] < defect.metrics["required_ratio"]
        _assert_valid_crop(defect.crop)


def test_detects_tiny_text_and_ignores_single_char_superscript(tmp_path: Path) -> None:
    pdf_path = build_broken_tiny_text(tmp_path / "tiny.pdf")
    crop_dir = tmp_path / "crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir, fail_on="warning"))

    assert result.passed is False
    tiny_defects = [d for d in result.defects if d.rule == "tiny-text"]
    assert len(tiny_defects) == 1

    defect = tiny_defects[0]
    assert defect.severity == "warning"
    assert defect.page == 1
    assert defect.bbox is not None
    assert defect.metrics["min_font_pt"] < 6.5
    assert "microscopic" in (defect.text or "").lower()
    _assert_valid_crop(defect.crop)


# ---------------------------------------------------------------------------
# inspect_pdf, filtering (--pages / --ignore / --only), and error handling
# ---------------------------------------------------------------------------


def test_inspect_pdf_full_and_single_page(tmp_path: Path) -> None:
    pdf_path = build_clean_editorial_report(tmp_path / "inspect_report.pdf")

    full = inspect_pdf(pdf_path)
    assert full["format"] == "pdf"
    assert full["page_count"] == 3
    assert full["median_body_font_pt"] == pytest.approx(10.5, abs=0.5)
    assert len(full["top_fonts"]) >= 1
    assert len(full["pages"]) == 3
    assert full["pages"][0]["width_pt"] == pytest.approx(595.0, abs=0.5)
    assert full["pages"][0]["height_pt"] == pytest.approx(842.0, abs=0.5)
    assert full["pages"][0]["margins_pt"] is not None
    assert len(full["pages"][0]["headings"]) >= 1

    single = inspect_pdf(pdf_path, page=2)
    assert single["page_count"] == 3
    assert len(single["pages"]) == 1
    assert single["pages"][0]["page"] == 2

    with pytest.raises(ValueError, match="out of range"):
        inspect_pdf(pdf_path, page=99)


def test_pages_ignore_and_only_rule_filters(tmp_path: Path) -> None:
    # Orphan heading is on page 1 of a 2-page PDF
    orphan_pdf = build_broken_orphan_heading(tmp_path / "orphan_filter.pdf")

    page2_only = lint_pdf(orphan_pdf, config=LintConfig(pages=[2], fail_on="warning"))
    assert page2_only.passed is True
    assert len(page2_only.page_stats) == 1
    assert page2_only.page_stats[0].page == 2
    assert page2_only.defects == []

    page1_only = lint_pdf(orphan_pdf, config=LintConfig(pages=[1], fail_on="warning"))
    assert any(d.rule == "orphan-heading" for d in page1_only.defects)

    ignored = lint_pdf(
        orphan_pdf,
        config=LintConfig(ignore_rules={"orphan-heading"}, fail_on="warning"),
    )
    assert ignored.passed is True
    assert ignored.defects == []

    # --only filtering on edge-clipping fixture
    clip_pdf = build_broken_edge_clipping(tmp_path / "clip_filter.pdf")
    only_tiny = lint_pdf(clip_pdf, config=LintConfig(only_rules={"tiny-text"}))
    assert only_tiny.passed is True
    assert only_tiny.defects == []

    only_clip = lint_pdf(clip_pdf, config=LintConfig(only_rules={"edge-clipping"}))
    assert only_clip.passed is False
    assert all(d.rule == "edge-clipping" for d in only_clip.defects)


def test_missing_and_corrupt_pdf_raise_clean_errors(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.pdf"
    with pytest.raises(FileNotFoundError):
        lint_pdf(missing)
    with pytest.raises(FileNotFoundError):
        inspect_pdf(missing)

    corrupt = tmp_path / "corrupt.pdf"
    corrupt.write_bytes(b"%PDF-1.7\nnot actually valid pdf bytes\x00\xff")
    with pytest.raises(ValueError, match="Failed to open PDF"):
        lint_pdf(corrupt)
    with pytest.raises(ValueError, match="Failed to open PDF"):
        inspect_pdf(corrupt)


def test_text_overlap_cluster_dedup_and_inline_style_precision(tmp_path: Path) -> None:
    pdf_path = tmp_path / "cluster_and_inline.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)

    # Clean mixed-style inline spans on same baseline (normal + italic + bold): MUST NOT overlap.
    page.insert_text((72, 100), "Normal text ", fontsize=11.0, fontname="helv")
    page.insert_text((134, 100), "italic phrase", fontsize=11.0, fontname="heit")
    page.insert_text((200, 100), " bold ending.", fontsize=11.0, fontname="hebo")

    # 3-span colliding cluster: MUST deduplicate to exactly 1 crisp defect.
    page.insert_text((72, 220), "Column A Revenue Breakdown", fontsize=11.0, fontname="helv")
    page.insert_text((110, 221), "Column B Forecast Values", fontsize=11.0, fontname="helv")
    page.insert_text((150, 222), "Column C Variance Notes", fontsize=11.0, fontname="helv")

    doc.save(str(pdf_path))
    doc.close()

    result = lint_pdf(pdf_path)
    overlap_defects = [d for d in result.defects if d.rule == "text-overlap"]
    assert len(overlap_defects) == 1
    assert overlap_defects[0].metrics["span_count"] == 3
    assert overlap_defects[0].metrics["pair_count"] >= 2


def test_large_text_vs_normal_text_wcag_contrast_threshold(tmp_path: Path) -> None:
    pdf_path = tmp_path / "wcag_thresholds.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)

    # #8A8A8A on white has contrast ~3.48:1 -> PASSES >=14pt (3.0:1), FAILS <14pt (4.5:1).
    gray = (0.54, 0.54, 0.54)
    page.insert_text((72, 100), "Large Heading Passing 3.0:1", fontsize=18.0, color=gray)
    page.insert_text(
        (72, 150), "Small body text failing 4.5:1 threshold", fontsize=10.5, color=gray
    )

    doc.save(str(pdf_path))
    doc.close()

    result = lint_pdf(pdf_path, config=LintConfig(fail_on="warning"))
    contrast_defects = [d for d in result.defects if d.rule == "low-contrast-text"]
    assert len(contrast_defects) == 1
    assert "small body text" in (contrast_defects[0].text or "").lower()
    assert contrast_defects[0].metrics["required_ratio"] == 4.5


def test_foreground_drawing_clipping_and_max_defects_crop_cap(tmp_path: Path) -> None:
    pdf_path = tmp_path / "drawing_clip_and_cap.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=A4_W, height=A4_H)

    # Foreground chart rectangle protruding past right edge (NOT full-bleed -> MUST flag).
    page.draw_rect(pymupdf.Rect(340, 120, 640, 260), fill=(0.2, 0.4, 0.7), color=(0.1, 0.2, 0.4))
    # Also add a text clipping defect so there are 2 defects total.
    page.insert_text((500, 320), "OverflowingCaptionPastRightBoundary", fontsize=12.0)

    doc.save(str(pdf_path))
    doc.close()

    crop_dir = tmp_path / "capped_crops"
    result = lint_pdf(pdf_path, config=LintConfig(crop_dir=crop_dir, max_defects=1))
    assert result.passed is False
    assert result.truncated is True
    assert len(result.defects) == 1
    assert len(list(crop_dir.glob("*.png"))) == 1
    _assert_valid_crop(result.defects[0].crop)

    full = lint_pdf(pdf_path)
    assert len([d for d in full.defects if d.rule == "edge-clipping"]) == 2


def test_inspect_pdf_output_is_compact(tmp_path: Path) -> None:
    pdf_path = build_clean_editorial_report(tmp_path / "compact_inspect.pdf")
    summary = inspect_pdf(pdf_path)
    encoded = json.dumps(summary)
    assert len(encoded) < 2000

