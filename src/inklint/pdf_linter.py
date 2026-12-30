"""PDF visual-geometry and pagination linting engine using PyMuPDF + Pillow."""

from __future__ import annotations

import re
import statistics
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pymupdf
from PIL import Image

from inklint.crops import make_crop_filename, save_annotated_clip
from inklint.geometry import (
    bbox_intersection_area,
    bbox_merge,
    contrast_ratio,
    horizontal_overlap,
    horizontal_overlap_ratio,
    int_to_rgb,
    intersection_over_min_area,
    vertical_overlap_ratio,
)
from inklint.models import BBox, Defect, LintConfig, LintResult, PageStats, finalize_result
from inklint.rules import RULES

# Extract text without clipping to MediaBox (so off-page overflow is still detected)
# and with accurate glyph bounding boxes (to prevent false overlaps on tight leading).
_TEXT_EXTRACT_FLAGS: int = (
    (pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_MEDIABOX_CLIP & ~pymupdf.TEXT_PRESERVE_IMAGES)
    | pymupdf.TEXT_ACCURATE_BBOXES
)

_CONTRAST_RENDER_DPI: int = 96
_BOLD_FONT_RE = re.compile(r"(bold|semibold|demi|black|heavy|extrabold|medi)", re.IGNORECASE)
_PAGE_NUMBER_RE = re.compile(
    r"^\s*(?:[-–—|•·]*\s*)?(?:(?:page|sayfa|p\.?|pg\.?)\s*)?\d+"
    r"(?:\s*(?:of|/|\\|-|–)\s*\d+)?(?:\s*[-–—|•·]*)?\s*$",
    re.IGNORECASE,
)
_DIGIT_NORM_RE = re.compile(r"\d+")
_WS_NORM_RE = re.compile(r"\s+")


@dataclass(slots=True)
class _TextSpan:
    text: str
    bbox: BBox
    line_bbox: BBox
    block_id: int
    line_id: int
    span_idx: int
    size: float
    font: str
    color: int
    alpha: int
    flags: int
    origin: tuple[float, float]
    direction: tuple[float, float]
    is_bold: bool
    is_superscript: bool


@dataclass(slots=True)
class _TextLine:
    block_id: int
    line_id: int
    bbox: BBox
    text: str
    spans: list[_TextSpan]
    max_size: float
    dominant_size: float
    is_bold: bool
    direction: tuple[float, float]


@dataclass(slots=True)
class _TextBlock:
    block_id: int
    bbox: BBox
    lines: list[_TextLine]
    text: str
    dominant_size: float
    max_size: float
    is_bold: bool
    is_running_hf: bool = False


@dataclass(slots=True)
class _VisualElement:
    kind: Literal["drawing", "image"]
    bbox: BBox
    is_background: bool


@dataclass(slots=True)
class _PageData:
    page_num: int  # 1-based
    width: float
    height: float
    spans: list[_TextSpan]
    lines: list[_TextLine]
    blocks: list[_TextBlock]
    visuals: list[_VisualElement]


class _UnionFind:
    """Simple disjoint-set structure for clustering overlapping spans."""

    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _truncate_text(text: str, limit: int = 80) -> str:
    cleaned = _WS_NORM_RE.sub(" ", text).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _is_span_bold(font_name: str, flags: int) -> bool:
    if flags & pymupdf.TEXT_FONT_BOLD:
        return True
    return bool(_BOLD_FONT_RE.search(font_name))


def _weighted_median_font_size(spans: list[_TextSpan]) -> float:
    """Compute character-count weighted median font size across spans."""
    sizes: list[tuple[float, int]] = []
    for sp in spans:
        weight = len(sp.text.replace(" ", ""))
        if weight > 0 and sp.size > 0.0:
            sizes.append((round(sp.size, 2), weight))
    if not sizes:
        return 10.0
    sizes.sort(key=lambda item: item[0])
    total = sum(w for _, w in sizes)
    half = total / 2.0
    acc = 0.0
    for size, weight in sizes:
        acc += weight
        if acc >= half:
            return size
    return sizes[-1][0]


def _extract_page_data(page: pymupdf.Page, page_num: int) -> _PageData:
    rect = page.rect
    page_w = float(rect.width)
    page_h = float(rect.height)
    page_area = max(1.0, page_w * page_h)

    raw_dict = page.get_text("dict", flags=_TEXT_EXTRACT_FLAGS, clip=pymupdf.INFINITE_RECT())

    all_spans: list[_TextSpan] = []
    all_lines: list[_TextLine] = []
    all_blocks: list[_TextBlock] = []

    for block_idx, blk in enumerate(raw_dict.get("blocks", [])):
        if blk.get("type") != 0:
            continue

        block_lines: list[_TextLine] = []
        block_span_boxes: list[BBox] = []

        for line_idx, line in enumerate(blk.get("lines", [])):
            raw_dir = line.get("dir", (1.0, 0.0))
            direction = (float(raw_dir[0]), float(raw_dir[1]))
            lb = line.get("bbox", (0.0, 0.0, 0.0, 0.0))
            line_bbox = BBox(float(lb[0]), float(lb[1]), float(lb[2]), float(lb[3])).normalized()

            line_spans: list[_TextSpan] = []
            for span_idx, sp in enumerate(line.get("spans", [])):
                # Skip invisible text (e.g., PDF render mode 3 OCR layers or clip-only passes).
                alpha = int(sp.get("alpha", 255))
                if alpha <= 0:
                    continue

                raw_text = sp.get("text", "")
                stripped = raw_text.strip()
                if not stripped:
                    continue

                sb = sp.get("bbox", (0.0, 0.0, 0.0, 0.0))
                sbbox = BBox(float(sb[0]), float(sb[1]), float(sb[2]), float(sb[3])).normalized()
                if not sbbox.is_valid:
                    continue

                font_name = str(sp.get("font", ""))
                flags = int(sp.get("flags", 0))
                size = float(sp.get("size", 0.0))
                origin_raw = sp.get("origin", (sbbox.x0, sbbox.y1))
                origin = (float(origin_raw[0]), float(origin_raw[1]))

                span_obj = _TextSpan(
                    text=stripped,
                    bbox=sbbox,
                    line_bbox=line_bbox,
                    block_id=block_idx,
                    line_id=line_idx,
                    span_idx=span_idx,
                    size=size,
                    font=font_name,
                    color=int(sp.get("color", 0)),
                    alpha=alpha,
                    flags=flags,
                    origin=origin,
                    direction=direction,
                    is_bold=_is_span_bold(font_name, flags),
                    is_superscript=bool(flags & pymupdf.TEXT_FONT_SUPERSCRIPT),
                )
                line_spans.append(span_obj)
                all_spans.append(span_obj)
                block_span_boxes.append(sbbox)

            if not line_spans:
                continue

            merged_line_bbox = bbox_merge([s.bbox for s in line_spans]) or line_bbox
            line_text = " ".join(s.text for s in line_spans)
            max_size = max(s.size for s in line_spans)
            dom_size = _weighted_median_font_size(line_spans)
            bold_chars = sum(len(s.text) for s in line_spans if s.is_bold)
            total_chars = max(1, sum(len(s.text) for s in line_spans))

            line_obj = _TextLine(
                block_id=block_idx,
                line_id=line_idx,
                bbox=merged_line_bbox,
                text=line_text,
                spans=line_spans,
                max_size=max_size,
                dominant_size=dom_size,
                is_bold=(bold_chars / total_chars) >= 0.6,
                direction=direction,
            )
            block_lines.append(line_obj)
            all_lines.append(line_obj)

        if not block_lines:
            continue

        merged_block_bbox = bbox_merge(block_span_boxes)
        if merged_block_bbox is None:
            continue

        block_spans = [s for ln in block_lines for s in ln.spans]
        block_text = " ".join(ln.text for ln in block_lines)
        bold_chars = sum(len(s.text) for s in block_spans if s.is_bold)
        total_chars = max(1, sum(len(s.text) for s in block_spans))

        all_blocks.append(
            _TextBlock(
                block_id=block_idx,
                bbox=merged_block_bbox,
                lines=block_lines,
                text=block_text,
                dominant_size=_weighted_median_font_size(block_spans),
                max_size=max(s.size for s in block_spans),
                is_bold=(bold_chars / total_chars) >= 0.6,
            )
        )

    visuals: list[_VisualElement] = []

    # Extract vector drawings (tables, cards, charts, banners, background rects).
    try:
        drawings = page.get_drawings()
    except Exception:
        drawings = []

    for dr in drawings:
        fill = dr.get("fill")
        stroke = dr.get("color")
        fill_op = dr.get("fill_opacity")
        stroke_op = dr.get("stroke_opacity")
        has_fill = fill is not None and (fill_op is None or float(fill_op) > 0.01)
        has_stroke = stroke is not None and (stroke_op is None or float(stroke_op) > 0.01)
        if not has_fill and not has_stroke:
            continue

        drect = dr.get("rect")
        if drect is None:
            continue
        dbbox = BBox(
            float(drect.x0), float(drect.y0), float(drect.x1), float(drect.y1)
        ).normalized()
        if dbbox.width < 0.25 and dbbox.height < 0.25:
            continue

        # Ignore near-white full-page background canvases.
        is_white_fill = (
            has_fill
            and not has_stroke
            and isinstance(fill, (tuple, list))
            and len(fill) >= 3
            and all(float(c) >= 0.97 for c in fill[:3])
        )
        covers_page = dbbox.area >= 0.70 * page_area
        if is_white_fill and covers_page:
            continue

        is_full_bleed = (
            dbbox.width >= 0.88 * page_w
            or dbbox.height >= 0.88 * page_h
            or dbbox.area >= 0.45 * page_area
        )
        # Also mark filled rectangles sitting behind text (callout/card/header fills) as background
        # for clipping/void disambiguation only when full-bleed or very large.
        visuals.append(
            _VisualElement(
                kind="drawing",
                bbox=dbbox,
                is_background=is_full_bleed,
            )
        )

    # Extract embedded raster images.
    try:
        images = page.get_image_info(xrefs=False)
    except Exception:
        images = []

    for img in images:
        ib = img.get("bbox")
        if not ib or len(ib) != 4:
            continue
        ibbox = BBox(float(ib[0]), float(ib[1]), float(ib[2]), float(ib[3])).normalized()
        if not ibbox.is_valid:
            continue
        is_full_bleed = (
            ibbox.width >= 0.88 * page_w
            or ibbox.height >= 0.88 * page_h
            or ibbox.area >= 0.50 * page_area
        )
        visuals.append(_VisualElement(kind="image", bbox=ibbox, is_background=is_full_bleed))

    return _PageData(
        page_num=page_num,
        width=page_w,
        height=page_h,
        spans=all_spans,
        lines=all_lines,
        blocks=all_blocks,
        visuals=visuals,
    )


def _normalize_hf_signature(text: str) -> str:
    norm = _DIGIT_NORM_RE.sub("#", text)
    return _WS_NORM_RE.sub(" ", norm).strip().lower()


def _tag_running_headers_footers(
    pages_data: list[_PageData],
    doc_median_font: float,
) -> None:
    """Identify running headers, footers, and page numbers across pages."""
    # Cross-page repetition table: (band, quantized_y, normalized_text) -> set[page_num]
    seen: dict[tuple[str, int, str], set[int]] = {}
    candidates: list[tuple[_TextBlock, _PageData, str, tuple[str, int, str]]] = []

    for pdata in pages_data:
        for blk in pdata.blocks:
            if len(blk.lines) > 2 or len(blk.text) > 140:
                continue
            if blk.max_size > doc_median_font * 1.15:
                continue

            band: str | None = None
            if blk.bbox.y1 <= pdata.height * 0.13:
                band = "header"
            elif blk.bbox.y0 >= pdata.height * 0.87:
                band = "footer"
            if band is None:
                continue

            # Explicit page-number lines in header/footer bands are always running H/F.
            if _PAGE_NUMBER_RE.match(blk.text):
                blk.is_running_hf = True
                continue

            sig = _normalize_hf_signature(blk.text)
            if not sig:
                continue
            y_bucket = int(round(blk.bbox.y0 / 6.0))
            key = (band, y_bucket, sig)
            seen.setdefault(key, set()).add(pdata.page_num)
            candidates.append((blk, pdata, band, key))

    for blk, pdata, band, key in candidates:
        if len(seen.get(key, set())) >= 2:
            blk.is_running_hf = True
            continue
        # Single-page fallback: very small non-bold footer/header hugging top/bottom 8%.
        if (
            not blk.is_bold
            and len(blk.lines) == 1
            and blk.max_size <= doc_median_font * 0.95
            and (
                (band == "footer" and blk.bbox.y0 >= pdata.height * 0.92)
                or (band == "header" and blk.bbox.y1 <= pdata.height * 0.07)
            )
        ):
            blk.is_running_hf = True


def _merge_vertical_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted(intervals, key=lambda iv: (iv[0], iv[1]))
    merged: list[tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 0.5:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _compute_printable_bounds(
    pdata: _PageData,
    min_margin_pt: float,
    doc_top_margin: float,
    doc_bottom_margin: float,
) -> tuple[float, float]:
    top = max(min_margin_pt, min(doc_top_margin, pdata.height * 0.15))
    bottom = pdata.height - max(min_margin_pt, min(doc_bottom_margin, pdata.height * 0.15))
    if bottom <= top + 10.0:
        return (0.0, pdata.height)
    return (top, bottom)


def _compute_page_density_and_void(
    pdata: _PageData,
    min_margin_pt: float,
    doc_top_margin: float,
    doc_bottom_margin: float,
) -> tuple[float, float, BBox | None, int, float]:
    """Return (fill_ratio, max_void_ratio, max_void_bbox, non_hf_text_blocks, printable_h)."""
    printable_top, printable_bottom = _compute_printable_bounds(
        pdata, min_margin_pt, doc_top_margin, doc_bottom_margin
    )
    printable_h = max(1.0, printable_bottom - printable_top)

    intervals: list[tuple[float, float]] = []
    content_x0: list[float] = []
    content_x1: list[float] = []
    non_hf_text_blocks = 0

    for blk in pdata.blocks:
        if blk.is_running_hf:
            continue
        non_hf_text_blocks += 1
        y0 = max(printable_top, min(printable_bottom, blk.bbox.y0))
        y1 = max(printable_top, min(printable_bottom, blk.bbox.y1))
        if y1 > y0:
            intervals.append((y0, y1))
            content_x0.append(max(0.0, blk.bbox.x0))
            content_x1.append(min(pdata.width, blk.bbox.x1))

    for vis in pdata.visuals:
        if vis.is_background:
            continue
        # Ignore hairline rules right inside header/footer strips.
        if vis.bbox.y1 <= printable_top or vis.bbox.y0 >= printable_bottom:
            continue
        y0 = max(printable_top, min(printable_bottom, vis.bbox.y0))
        y1 = max(printable_top, min(printable_bottom, vis.bbox.y1))
        if y1 > y0:
            intervals.append((y0, y1))
            content_x0.append(max(0.0, vis.bbox.x0))
            content_x1.append(min(pdata.width, vis.bbox.x1))

    if not intervals:
        return (0.0, 1.0, None, non_hf_text_blocks, printable_h)

    merged = _merge_vertical_intervals(intervals)
    min_y = merged[0][0]
    max_y = merged[-1][1]
    fill_ratio = min(1.0, max(0.0, (max_y - min_y) / printable_h))

    # Measure all vertical gaps: leading, interior between consecutive elements, and trailing.
    gaps: list[tuple[float, float]] = []
    if merged[0][0] > printable_top:
        gaps.append((printable_top, merged[0][0]))
    for idx in range(len(merged) - 1):
        g0 = merged[idx][1]
        g1 = merged[idx + 1][0]
        if g1 > g0:
            gaps.append((g0, g1))
    if printable_bottom > merged[-1][1]:
        gaps.append((merged[-1][1], printable_bottom))

    if not gaps:
        return (fill_ratio, 0.0, None, non_hf_text_blocks, printable_h)

    best_gap = max(gaps, key=lambda g: g[1] - g[0])
    gap_h = best_gap[1] - best_gap[0]
    max_void_ratio = min(1.0, max(0.0, gap_h / printable_h))

    vx0 = min(content_x0) if content_x0 else max(min_margin_pt, 36.0)
    vx1 = max(content_x1) if content_x1 else pdata.width - max(min_margin_pt, 36.0)
    if vx1 <= vx0 + 10.0:
        vx0 = max(min_margin_pt, 36.0)
        vx1 = max(vx0 + 20.0, pdata.width - vx0)
    void_bbox = BBox(vx0, best_gap[0], vx1, best_gap[1])

    return (fill_ratio, max_void_ratio, void_bbox, non_hf_text_blocks, printable_h)


# ---------------------------------------------------------------------------
# Rule 1: text-overlap
# ---------------------------------------------------------------------------


def _spans_collide(a: _TextSpan, b: _TextSpan) -> tuple[bool, float]:
    """Return (is_real_collision, iom) with strict false-positive guards."""
    inter_area = bbox_intersection_area(a.bbox, b.bbox)
    if inter_area <= 0.0:
        return (False, 0.0)

    # Guard 1: Intentional fake-bold or drop-shadow (identical text shifted <= 1.5pt).
    if (
        a.text == b.text
        and abs(a.bbox.x0 - b.bbox.x0) <= 1.5
        and abs(a.bbox.y0 - b.bbox.y0) <= 1.5
        and abs(a.size - b.size) <= 0.5
    ):
        return (False, 0.0)

    v_ratio = vertical_overlap_ratio(a.bbox, b.bbox)
    h_ratio = horizontal_overlap_ratio(a.bbox, b.bbox)
    h_len = horizontal_overlap(a.bbox, b.bbox)
    iom = intersection_over_min_area(a.bbox, b.bbox)
    min_size = max(1.0, min(a.size, b.size))

    # Guard 2: Adjacent spans on the same baseline with minor kerning/italic/ligature touch.
    same_dir = (
        abs(a.direction[0] - b.direction[0]) < 0.05
        and abs(a.direction[1] - b.direction[1]) < 0.05
    )
    same_baseline = same_dir and abs(a.origin[1] - b.origin[1]) <= max(2.0, 0.25 * min_size)
    same_line_adjacent = (
        a.block_id == b.block_id
        and a.line_id == b.line_id
        and abs(a.span_idx - b.span_idx) == 1
    )

    if same_baseline:
        # Check if this is just a small edge touch between consecutive spans.
        left, right = (a, b) if a.bbox.x0 <= b.bbox.x0 else (b, a)
        is_edge_touch = right.bbox.x1 > left.bbox.x1 - 0.5
        if same_line_adjacent and is_edge_touch:
            kerning_tol = max(2.4, 0.28 * min_size)
            if h_len <= kerning_tol and h_ratio < 0.35 and iom < 0.25:
                return (False, 0.0)
        elif is_edge_touch:
            # Separate lines/objects on the same baseline: allow tiny <=1.5pt side-bearing touch.
            if h_len <= max(1.5, 0.15 * min_size) and h_ratio < 0.20 and iom < 0.18:
                return (False, 0.0)

    # Guard 3: Superscripts/subscripts grazing adjacent text slightly.
    if a.is_superscript or b.is_superscript:
        if iom < 0.30 or h_len < 2.5:
            return (False, 0.0)

    # Core collision threshold.
    if (v_ratio >= 0.35 and h_ratio >= 0.15 and (inter_area >= 3.0 or iom >= 0.18)) or (
        iom >= 0.18 and v_ratio >= 0.25 and h_ratio >= 0.12 and inter_area >= 2.0
    ):
        return (True, iom)

    return (False, 0.0)


def _check_text_overlap(pdata: _PageData) -> list[Defect]:
    spans = sorted(pdata.spans, key=lambda s: (s.bbox.y0, s.bbox.x0))
    n = len(spans)
    if n < 2:
        return []

    uf = _UnionFind(n)
    colliding_pairs: list[tuple[int, int, float]] = []

    for i in range(n):
        a = spans[i]
        for j in range(i + 1, n):
            b = spans[j]
            if b.bbox.y0 >= a.bbox.y1:
                break
            if b.bbox.x0 >= a.bbox.x1 or a.bbox.x0 >= b.bbox.x1:
                continue
            hit, iom = _spans_collide(a, b)
            if hit:
                uf.union(i, j)
                colliding_pairs.append((i, j, iom))

    if not colliding_pairs:
        return []

    # Group colliding pairs into connected clusters so one collision emits 1 crisp defect.
    clusters: dict[int, list[tuple[int, int, float]]] = {}
    for i, j, iom in colliding_pairs:
        root = uf.find(i)
        clusters.setdefault(root, []).append((i, j, iom))

    rule_info = RULES["text-overlap"]
    defects: list[Defect] = []

    for pairs in clusters.values():
        indices: set[int] = set()
        for i, j, _ in pairs:
            indices.add(i)
            indices.add(j)

        best_i, best_j, max_iom = max(pairs, key=lambda item: item[2])
        cluster_boxes = [spans[idx].bbox for idx in indices]
        merged_bbox = bbox_merge(cluster_boxes)
        if merged_bbox is None:
            continue

        snip_a = _truncate_text(spans[best_i].text, 36)
        snip_b = _truncate_text(spans[best_j].text, 36)
        msg = (
            f"Overlapping text spans on page {pdata.page_num}: "
            f"{snip_a!r} collides with {snip_b!r}."
        )
        if len(pairs) > 1:
            msg += f" ({len(pairs)} overlapping span pairs merged)"

        defects.append(
            Defect(
                rule="text-overlap",
                severity="error",
                page=pdata.page_num,
                message=msg,
                hint=rule_info.hint,
                bbox=merged_bbox,
                text=f"{snip_a} <-> {snip_b}",
                metrics={
                    "max_iom": round(max_iom, 3),
                    "pair_count": len(pairs),
                    "span_count": len(indices),
                },
            )
        )

    return defects


# ---------------------------------------------------------------------------
# Rule 2: edge-clipping
# ---------------------------------------------------------------------------


def _check_edge_clipping(pdata: _PageData, config: LintConfig) -> list[Defect]:
    rule_info = RULES["edge-clipping"]
    min_margin = max(0.0, float(config.min_margin_pt))
    strict_edge_pt = 2.0
    hf_vertical_margin = min(min_margin, 10.0)

    block_is_hf = {blk.block_id: blk.is_running_hf for blk in pdata.blocks}

    # Group offending spans by (block_id, tuple(edges)) to avoid noisy per-span duplicates.
    grouped: dict[tuple[int, tuple[str, ...]], list[tuple[_TextSpan, float, bool]]] = {}

    for sp in pdata.spans:
        is_hf = block_is_hf.get(sp.block_id, False)
        v_limit = hf_vertical_margin if is_hf else min_margin
        h_limit = min_margin

        left_dist = sp.bbox.x0
        right_dist = pdata.width - sp.bbox.x1
        top_dist = sp.bbox.y0
        bottom_dist = pdata.height - sp.bbox.y1

        edges: list[str] = []
        min_dist = min(left_dist, right_dist, top_dist, bottom_dist)
        is_strict_clip = False

        if left_dist < strict_edge_pt:
            edges.append("left")
            is_strict_clip = True
        elif left_dist < h_limit:
            edges.append("left")

        if right_dist < strict_edge_pt:
            edges.append("right")
            is_strict_clip = True
        elif right_dist < h_limit:
            edges.append("right")

        if top_dist < strict_edge_pt:
            edges.append("top")
            is_strict_clip = True
        elif top_dist < v_limit:
            edges.append("top")

        if bottom_dist < strict_edge_pt:
            edges.append("bottom")
            is_strict_clip = True
        elif bottom_dist < v_limit:
            edges.append("bottom")

        if not edges:
            continue

        key = (sp.block_id, tuple(edges))
        grouped.setdefault(key, []).append((sp, min_dist, is_strict_clip))

    defects: list[Defect] = []

    for (_block_id, edges), items in grouped.items():
        merged_bbox = bbox_merge([sp.bbox for sp, _, _ in items])
        if merged_bbox is None:
            continue
        worst_dist = min(d for _, d, _ in items)
        any_strict = any(sc for _, _, sc in items)
        overflow_pt = max(0.0, -worst_dist)
        edge_str = "/".join(edges)
        sample_text = _truncate_text(" ".join(sp.text for sp, _, _ in items), 60)

        if overflow_pt > 0.0:
            msg = (
                f"Text overflows the {edge_str} page edge by {overflow_pt:.1f}pt "
                f"on page {pdata.page_num}."
            )
        elif any_strict:
            msg = (
                f"Text touches the {edge_str} page boundary ({worst_dist:.1f}pt from edge) "
                f"on page {pdata.page_num}."
            )
        else:
            msg = (
                f"Text encroaches inside the {min_margin:.0f}pt {edge_str} margin "
                f"({worst_dist:.1f}pt from edge) on page {pdata.page_num}."
            )

        defects.append(
            Defect(
                rule="edge-clipping",
                severity="error",
                page=pdata.page_num,
                message=msg,
                hint=rule_info.hint,
                bbox=merged_bbox,
                text=sample_text,
                metrics={
                    "clipped_edges": list(edges),
                    "min_edge_distance_pt": round(worst_dist, 2),
                    "overflow_pt": round(overflow_pt, 2),
                    "min_margin_pt": round(min_margin, 2),
                },
            )
        )

    # Check non-background foreground images/drawings extending outside the page box.
    for vis in pdata.visuals:
        if vis.is_background:
            continue
        # Ignore thin decorative lines/borders that intentionally bleed to the edge.
        if vis.bbox.width <= 4.0 or vis.bbox.height <= 4.0:
            continue

        edges = []
        overflows: list[float] = []
        if vis.bbox.x0 < -1.5:
            edges.append("left")
            overflows.append(-vis.bbox.x0)
        if vis.bbox.x1 > pdata.width + 1.5:
            edges.append("right")
            overflows.append(vis.bbox.x1 - pdata.width)
        if vis.bbox.y0 < -1.5:
            edges.append("top")
            overflows.append(-vis.bbox.y0)
        if vis.bbox.y1 > pdata.height + 1.5:
            edges.append("bottom")
            overflows.append(vis.bbox.y1 - pdata.height)

        if not edges:
            continue

        max_overflow = max(overflows)
        edge_str = "/".join(edges)
        defects.append(
            Defect(
                rule="edge-clipping",
                severity="error",
                page=pdata.page_num,
                message=(
                    f"Foreground {vis.kind} extends past the {edge_str} page edge "
                    f"by {max_overflow:.1f}pt on page {pdata.page_num}."
                ),
                hint=rule_info.hint,
                bbox=vis.bbox,
                metrics={
                    "element_kind": vis.kind,
                    "clipped_edges": edges,
                    "overflow_pt": round(max_overflow, 2),
                },
            )
        )

    return defects


# ---------------------------------------------------------------------------
# Rule 3: orphan-heading
# ---------------------------------------------------------------------------


def _is_heading_block(
    blk: _TextBlock,
    all_blocks: list[_TextBlock],
    doc_median_font: float,
) -> bool:
    if blk.is_running_hf:
        return False
    text = blk.text.strip()
    if not text or len(text) > 120 or len(blk.lines) > 2:
        return False
    if text.endswith("."):
        return False
    # Require at least 2 alphabetic characters (avoids pure numeric/symbol blocks).
    if sum(ch.isalpha() for ch in text) < 2:
        return False

    larger_than_body = blk.max_size >= doc_median_font * 1.15
    if larger_than_body:
        return True

    if blk.is_bold and blk.max_size >= doc_median_font * 0.98:
        # Exclude bold cells inside multi-column table rows.
        has_horizontal_sibling = any(
            other.block_id != blk.block_id
            and not other.is_running_hf
            and vertical_overlap_ratio(blk.bbox, other.bbox) >= 0.5
            for other in all_blocks
        )
        if not has_horizontal_sibling:
            return True

    return False


def _check_orphan_heading(
    pdata: _PageData,
    total_pages: int,
    doc_median_font: float,
    config: LintConfig,
) -> list[Defect]:
    if total_pages < 2 or pdata.page_num >= total_pages:
        return []

    rule_info = RULES["orphan-heading"]
    defects: list[Defect] = []

    for blk in pdata.blocks:
        if not _is_heading_block(blk, pdata.blocks, doc_median_font):
            continue

        y_ratio = blk.bbox.y0 / max(1.0, pdata.height)
        if y_ratio < config.orphan_y_ratio:
            continue

        # Check if any non-footer body text block follows below this heading on the same page.
        has_body_below = any(
            other.block_id != blk.block_id
            and not other.is_running_hf
            and other.bbox.y0 >= blk.bbox.y1 - 2.0
            and not _is_heading_block(other, pdata.blocks, doc_median_font)
            for other in pdata.blocks
        )
        if has_body_below:
            continue

        # Also check if a substantial non-background visual (e.g. chart/table) sits below it.
        has_visual_below = any(
            not vis.is_background
            and vis.bbox.y0 >= blk.bbox.y1 - 2.0
            and vis.bbox.height >= 20.0
            for vis in pdata.visuals
        )
        if has_visual_below:
            continue

        snippet = _truncate_text(blk.text, 80)
        defects.append(
            Defect(
                rule="orphan-heading",
                severity="warning",
                page=pdata.page_num,
                message=(
                    f"Heading {snippet!r} is stranded near the bottom of page {pdata.page_num} "
                    f"({y_ratio:.0%} down) with no following body text."
                ),
                hint=rule_info.hint,
                bbox=blk.bbox,
                text=snippet,
                metrics={
                    "y_ratio": round(y_ratio, 3),
                    "threshold": round(config.orphan_y_ratio, 3),
                    "font_size_pt": round(blk.max_size, 2),
                    "median_body_font_pt": round(doc_median_font, 2),
                },
            )
        )

    return defects


# ---------------------------------------------------------------------------
# Rule 4: sparse-trailing-page
# ---------------------------------------------------------------------------


def _check_sparse_trailing_page(
    pdata: _PageData,
    total_pages: int,
    fill_ratio: float,
    non_hf_text_blocks: int,
    config: LintConfig,
) -> list[Defect]:
    if total_pages < 2 or pdata.page_num != total_pages:
        return []

    if fill_ratio >= config.sparse_trailing_ratio or non_hf_text_blocks > 4:
        return []

    rule_info = RULES["sparse-trailing-page"]
    content_boxes = [blk.bbox for blk in pdata.blocks if not blk.is_running_hf] + [
        vis.bbox for vis in pdata.visuals if not vis.is_background
    ]
    bbox = bbox_merge(content_boxes)
    if bbox is None:
        margin = max(config.min_margin_pt, 36.0)
        bbox = BBox(margin, margin, max(margin + 20.0, pdata.width - margin), pdata.height * 0.25)

    sample_text = _truncate_text(
        " ".join(blk.text for blk in pdata.blocks if not blk.is_running_hf), 80
    )

    return [
        Defect(
            rule="sparse-trailing-page",
            severity="warning",
            page=pdata.page_num,
            message=(
                f"Final page {pdata.page_num} is mostly empty "
                f"(vertical fill ratio {fill_ratio:.1%} < {config.sparse_trailing_ratio:.0%}, "
                f"{non_hf_text_blocks} text block(s))."
            ),
            hint=rule_info.hint,
            bbox=bbox,
            text=sample_text or None,
            metrics={
                "fill_ratio": round(fill_ratio, 3),
                "threshold": round(config.sparse_trailing_ratio, 3),
                "text_blocks": non_hf_text_blocks,
            },
        )
    ]


# ---------------------------------------------------------------------------
# Rule 5: excessive-whitespace-void
# ---------------------------------------------------------------------------


def _check_excessive_void(
    pdata: _PageData,
    total_pages: int,
    max_void_ratio: float,
    void_bbox: BBox | None,
    printable_h: float,
    config: LintConfig,
) -> list[Defect]:
    if total_pages < 2 or pdata.page_num <= 1 or pdata.page_num >= total_pages:
        return []
    if void_bbox is None:
        return []
    # Require that the page actually has visible content.
    has_content = any(not b.is_running_hf for b in pdata.blocks) or any(
        not v.is_background for v in pdata.visuals
    )
    if not has_content:
        return []

    if max_void_ratio <= config.max_void_ratio:
        return []

    rule_info = RULES["excessive-whitespace-void"]
    return [
        Defect(
            rule="excessive-whitespace-void",
            severity="warning",
            page=pdata.page_num,
            message=(
                f"Interior page {pdata.page_num} has an excessive vertical blank void "
                f"({max_void_ratio:.1%} of printable height > {config.max_void_ratio:.0%})."
            ),
            hint=rule_info.hint,
            bbox=void_bbox,
            metrics={
                "max_void_ratio": round(max_void_ratio, 3),
                "threshold": round(config.max_void_ratio, 3),
                "void_height_pt": round(void_bbox.height, 2),
                "printable_height_pt": round(printable_h, 2),
            },
        )
    ]


# ---------------------------------------------------------------------------
# Rule 6: low-contrast-text
# ---------------------------------------------------------------------------


def _estimate_background_rgb(
    img: Image.Image,
    px0: int,
    py0: int,
    px1: int,
    py1: int,
    fg_rgb: tuple[int, int, int],
) -> tuple[int, int, int]:
    """Estimate dominant background RGB behind a text span while ignoring glyph ink."""
    w, h = img.size
    rx0 = max(0, px0 - 1)
    ry0 = max(0, py0 - 1)
    rx1 = min(w, px1 + 1)
    ry1 = min(h, py1 + 1)
    if rx1 <= rx0 or ry1 <= ry0:
        return (255, 255, 255)

    region = img.crop((rx0, ry0, rx1, ry1))
    buf = region.tobytes()
    total_px = len(buf) // 3
    if total_px <= 0:
        return (255, 255, 255)

    # Subsample deterministically if the span region has many pixels.
    step = max(1, total_px // 240)
    sampled = [(buf[i], buf[i + 1], buf[i + 2]) for i in range(0, total_px * 3, step * 3)]

    fr, fg_c, fb = fg_rgb
    non_fg: list[tuple[int, int, int]] = [
        p
        for p in sampled
        if (abs(p[0] - fr) + abs(p[1] - fg_c) + abs(p[2] - fb)) >= 45
    ]

    # If nearly all pixels match fg_rgb, the text is literally blended into its background.
    pool = non_fg if len(non_fg) >= max(3, int(len(sampled) * 0.15)) else sampled

    # Quantize to 8-level RGB buckets to pick the dominant background color robustly
    # even when anti-aliased fringe pixels are present.
    buckets: dict[tuple[int, int, int], list[tuple[int, int, int]]] = {}
    for p in pool:
        key = (p[0] >> 3, p[1] >> 3, p[2] >> 3)
        buckets.setdefault(key, []).append(p)

    dominant = max(buckets.values(), key=len)
    n = len(dominant)
    return (
        int(round(sum(p[0] for p in dominant) / n)),
        int(round(sum(p[1] for p in dominant) / n)),
        int(round(sum(p[2] for p in dominant) / n)),
    )


def _check_low_contrast(
    page: pymupdf.Page,
    pdata: _PageData,
    config: LintConfig,
) -> list[Defect]:
    if not pdata.spans:
        return []

    pix = page.get_pixmap(dpi=_CONTRAST_RENDER_DPI, alpha=False)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    scale_x = pix.width / max(1.0, pdata.width)
    scale_y = pix.height / max(1.0, pdata.height)

    # Track worst failing span per block so one low-contrast paragraph emits 1 defect.
    failing_by_block: dict[
        int, list[tuple[_TextSpan, float, float, tuple[int, int, int], tuple[int, int, int]]]
    ] = {}

    for sp in pdata.spans:
        if len(sp.text.replace(" ", "")) < 2:
            continue

        px0 = int(round(sp.bbox.x0 * scale_x))
        py0 = int(round(sp.bbox.y0 * scale_y))
        px1 = int(round(sp.bbox.x1 * scale_x))
        py1 = int(round(sp.bbox.y1 * scale_y))

        # Skip spans outside rendered page canvas or sub-3px micro-glyphs.
        if px1 <= 0 or py1 <= 0 or px0 >= pix.width or py0 >= pix.height:
            continue
        if (px1 - px0) < 3 or (py1 - py0) < 3:
            continue

        fg_rgb = int_to_rgb(sp.color)
        bg_rgb = _estimate_background_rgb(img, px0, py0, px1, py1, fg_rgb)

        # Blend semi-transparent foreground over background when alpha < 255.
        if sp.alpha < 255:
            a = max(0.0, min(1.0, sp.alpha / 255.0))
            eff_fg = (
                int(round(a * fg_rgb[0] + (1.0 - a) * bg_rgb[0])),
                int(round(a * fg_rgb[1] + (1.0 - a) * bg_rgb[1])),
                int(round(a * fg_rgb[2] + (1.0 - a) * bg_rgb[2])),
            )
        else:
            eff_fg = fg_rgb

        ratio = contrast_ratio(eff_fg, bg_rgb)
        required = (
            config.min_contrast_large if sp.size >= 14.0 else config.min_contrast_normal
        )

        if ratio < required:
            failing_by_block.setdefault(sp.block_id, []).append(
                (sp, ratio, required, eff_fg, bg_rgb)
            )

    rule_info = RULES["low-contrast-text"]
    defects: list[Defect] = []

    for items in failing_by_block.values():
        worst_sp, worst_ratio, required, fg_rgb, bg_rgb = min(items, key=lambda it: it[1])
        merged_bbox = bbox_merge([it[0].bbox for it in items])
        if merged_bbox is None:
            continue
        snippet = _truncate_text(" ".join(it[0].text for it in items), 60)

        defects.append(
            Defect(
                rule="low-contrast-text",
                severity="warning",
                page=pdata.page_num,
                message=(
                    f"Low-contrast text on page {pdata.page_num}: ratio {worst_ratio:.2f}:1 "
                    f"is below WCAG minimum {required:.1f}:1."
                ),
                hint=rule_info.hint,
                bbox=merged_bbox,
                text=snippet,
                metrics={
                    "contrast_ratio": round(worst_ratio, 2),
                    "required_ratio": round(required, 2),
                    "font_size_pt": round(worst_sp.size, 2),
                    "fg_rgb": list(fg_rgb),
                    "bg_rgb": list(bg_rgb),
                },
            )
        )

    return defects


# ---------------------------------------------------------------------------
# Rule 7: tiny-text
# ---------------------------------------------------------------------------


def _check_tiny_text(pdata: _PageData, config: LintConfig) -> list[Defect]:
    min_pt = float(config.min_font_pt)
    if min_pt <= 0.0:
        return []

    tiny_by_block: dict[int, list[_TextSpan]] = {}

    for line in pdata.lines:
        tiny_spans = [
            sp
            for sp in line.spans
            if 0.0 < sp.size < min_pt and not (sp.is_superscript and len(sp.text) <= 3)
        ]
        if not tiny_spans:
            continue

        # Ignore single-char superscripts or short <4-char diagram ticks/footnotes.
        combined_chars = sum(len(sp.text.replace(" ", "")) for sp in tiny_spans)
        if combined_chars < 4:
            continue

        tiny_by_block.setdefault(line.block_id, []).extend(tiny_spans)

    rule_info = RULES["tiny-text"]
    defects: list[Defect] = []

    for spans in tiny_by_block.values():
        merged_bbox = bbox_merge([s.bbox for s in spans])
        if merged_bbox is None:
            continue
        smallest = min(s.size for s in spans)
        snippet = _truncate_text(" ".join(s.text for s in spans), 60)

        defects.append(
            Defect(
                rule="tiny-text",
                severity="warning",
                page=pdata.page_num,
                message=(
                    f"Tiny text ({smallest:.1f}pt < {min_pt:.1f}pt minimum) "
                    f"on page {pdata.page_num}."
                ),
                hint=rule_info.hint,
                bbox=merged_bbox,
                text=snippet,
                metrics={
                    "min_font_pt": round(smallest, 2),
                    "threshold_pt": round(min_pt, 2),
                },
            )
        )

    return defects


# ---------------------------------------------------------------------------
# Crop Rendering
# ---------------------------------------------------------------------------


def _render_defect_crops(
    doc: pymupdf.Document,
    defects: list[Defect],
    config: LintConfig,
) -> None:
    if config.crop_dir is None:
        return

    crop_dir = Path(config.crop_dir)
    crop_dir.mkdir(parents=True, exist_ok=True)
    pad = max(4.0, float(config.crop_padding_pt))
    dpi = max(72, int(config.crop_dpi))

    per_page_counter: Counter[int] = Counter()

    for defect in defects:
        if defect.bbox is None:
            continue
        if defect.page < 1 or defect.page > doc.page_count:
            continue

        page = doc[defect.page - 1]
        pw = float(page.rect.width)
        ph = float(page.rect.height)
        if pw <= 0.0 or ph <= 0.0:
            continue

        # Clamp defect bbox onto page canvas while preserving a visible edge strip
        # when an element overflows completely outside the page boundary.
        vis = defect.bbox.clamped(pw, ph)
        if vis.width < 6.0:
            cx = min(max(vis.x0, 3.0), max(3.0, pw - 3.0))
            vis = BBox(max(0.0, cx - 3.0), vis.y0, min(pw, cx + 3.0), vis.y1)
        if vis.height < 6.0:
            cy = min(max(vis.y0, 3.0), max(3.0, ph - 3.0))
            vis = BBox(vis.x0, max(0.0, cy - 3.0), vis.x1, min(ph, cy + 3.0))

        clip_bbox = vis.expanded(pad).clamped(pw, ph)
        if not clip_bbox.is_valid:
            continue

        clip_rect = pymupdf.Rect(clip_bbox.x0, clip_bbox.y0, clip_bbox.x1, clip_bbox.y1)
        pix = page.get_pixmap(clip=clip_rect, dpi=dpi, alpha=False)
        if pix.width <= 0 or pix.height <= 0:
            continue

        clip_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        scale_x = pix.width / max(clip_bbox.width, 1e-6)
        scale_y = pix.height / max(clip_bbox.height, 1e-6)
        local_bbox_px = BBox(
            (vis.x0 - clip_bbox.x0) * scale_x,
            (vis.y0 - clip_bbox.y0) * scale_y,
            (vis.x1 - clip_bbox.x0) * scale_x,
            (vis.y1 - clip_bbox.y0) * scale_y,
        )

        per_page_counter[defect.page] += 1
        filename = make_crop_filename(defect.page, per_page_counter[defect.page], defect.rule)
        out_path = save_annotated_clip(
            clip_img,
            local_bbox_px,
            crop_dir / filename,
            label=defect.rule,
        )
        defect.crop = str(out_path)


# ---------------------------------------------------------------------------
# Document Loading & Margin Inference Helpers
# ---------------------------------------------------------------------------


def _open_pdf(path: str | Path) -> tuple[Path, pymupdf.Document]:
    pdf_path = Path(path)
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    if not pdf_path.is_file():
        raise ValueError(f"Expected a PDF file path, got directory or non-file: {pdf_path}")
    try:
        doc = pymupdf.open(str(pdf_path))
    except Exception as exc:
        raise ValueError(f"Failed to open PDF {pdf_path}: {exc}") from exc
    if not doc.is_pdf:
        doc.close()
        raise ValueError(f"File is not a valid PDF document: {pdf_path}")
    return pdf_path, doc


def _infer_doc_vertical_margins(
    pages_data: list[_PageData],
    default_margin: float = 54.0,
) -> tuple[float, float]:
    top_samples: list[float] = []
    bottom_samples: list[float] = []
    for pdata in pages_data:
        body_boxes = [b.bbox for b in pdata.blocks if not b.is_running_hf]
        if not body_boxes:
            continue
        min_y = min(b.y0 for b in body_boxes)
        max_y = max(b.y1 for b in body_boxes)
        if 12.0 <= min_y <= pdata.height * 0.20:
            top_samples.append(min_y)
        bottom_gap = pdata.height - max_y
        if 12.0 <= bottom_gap <= pdata.height * 0.20:
            bottom_samples.append(bottom_gap)

    top_m = statistics.median(top_samples) if top_samples else default_margin
    bot_m = statistics.median(bottom_samples) if bottom_samples else top_m
    return (float(top_m), float(bot_m))


def _resolve_target_pages(total_pages: int, requested: list[int] | None) -> list[int]:
    if requested is None:
        return list(range(1, total_pages + 1))
    valid = sorted({p for p in requested if 1 <= p <= total_pages})
    return valid


# ---------------------------------------------------------------------------
# Public Entrypoints
# ---------------------------------------------------------------------------


def lint_pdf(path: str | Path, config: LintConfig | None = None) -> LintResult:
    """Lint a compiled PDF file for visual-geometry and pagination defects."""
    t0 = time.perf_counter()
    cfg = config or LintConfig()
    pdf_path, doc = _open_pdf(path)

    try:
        total_pages = doc.page_count
        if total_pages == 0:
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            return finalize_result(
                artifact=str(pdf_path),
                fmt="pdf",
                pages=0,
                defects=[],
                page_stats=[],
                config=cfg,
                elapsed_ms=elapsed_ms,
            )

        target_pages = _resolve_target_pages(total_pages, cfg.pages)
        if not target_pages:
            elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
            return finalize_result(
                artifact=str(pdf_path),
                fmt="pdf",
                pages=total_pages,
                defects=[],
                page_stats=[],
                config=cfg,
                elapsed_ms=elapsed_ms,
            )

        # Extract context pages (all pages up to 30 when filtered, or all target pages)
        # so running header/footer detection and median font size stay consistent with --pages.
        context_page_nums = (
            target_pages
            if cfg.pages is None or total_pages > 30
            else list(range(1, total_pages + 1))
        )
        page_data_map: dict[int, _PageData] = {
            pno: _extract_page_data(doc[pno - 1], pno) for pno in context_page_nums
        }
        all_context_pages = [page_data_map[pno] for pno in context_page_nums]

        all_spans = [sp for pdata in all_context_pages for sp in pdata.spans]
        doc_median_font = _weighted_median_font_size(all_spans)
        _tag_running_headers_footers(all_context_pages, doc_median_font)

        # Recompute body median excluding tagged running headers/footers.
        body_spans = [
            sp
            for pdata in all_context_pages
            for blk in pdata.blocks
            if not blk.is_running_hf
            for line in blk.lines
            for sp in line.spans
        ]
        if body_spans:
            doc_median_font = _weighted_median_font_size(body_spans)

        doc_top_margin, doc_bottom_margin = _infer_doc_vertical_margins(all_context_pages)

        defects: list[Defect] = []
        page_stats: list[PageStats] = []

        run_overlap = cfg.rule_enabled("text-overlap")
        run_clip = cfg.rule_enabled("edge-clipping")
        run_orphan = cfg.rule_enabled("orphan-heading")
        run_sparse = cfg.rule_enabled("sparse-trailing-page")
        run_void = cfg.rule_enabled("excessive-whitespace-void")
        run_contrast = cfg.rule_enabled("low-contrast-text")
        run_tiny = cfg.rule_enabled("tiny-text")

        for pno in target_pages:
            pdata = page_data_map[pno]
            fill_ratio, max_void_ratio, void_bbox, non_hf_blocks, printable_h = (
                _compute_page_density_and_void(
                    pdata,
                    cfg.min_margin_pt,
                    doc_top_margin,
                    doc_bottom_margin,
                )
            )

            page_stats.append(
                PageStats(
                    page=pno,
                    width=pdata.width,
                    height=pdata.height,
                    text_blocks=non_hf_blocks,
                    fill_ratio=fill_ratio,
                    max_vertical_void_ratio=max_void_ratio,
                )
            )

            if run_overlap:
                defects.extend(_check_text_overlap(pdata))
            if run_clip:
                defects.extend(_check_edge_clipping(pdata, cfg))
            if run_orphan:
                defects.extend(_check_orphan_heading(pdata, total_pages, doc_median_font, cfg))
            if run_sparse:
                defects.extend(
                    _check_sparse_trailing_page(
                        pdata, total_pages, fill_ratio, non_hf_blocks, cfg
                    )
                )
            if run_void:
                defects.extend(
                    _check_excessive_void(
                        pdata, total_pages, max_void_ratio, void_bbox, printable_h, cfg
                    )
                )
            if run_contrast:
                defects.extend(_check_low_contrast(doc[pno - 1], pdata, cfg))
            if run_tiny:
                defects.extend(_check_tiny_text(pdata, cfg))

        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        result = finalize_result(
            artifact=str(pdf_path),
            fmt="pdf",
            pages=total_pages,
            defects=defects,
            page_stats=page_stats,
            config=cfg,
            elapsed_ms=elapsed_ms,
        )

        # Render cropped red-box PNGs only for the finalized (filtered & capped) defects.
        if cfg.crop_dir is not None and result.defects:
            _render_defect_crops(doc, result.defects, cfg)
            result.elapsed_ms = int(round((time.perf_counter() - t0) * 1000))

        return result
    finally:
        doc.close()


def inspect_pdf(path: str | Path, page: int | None = None) -> dict[str, Any]:
    """Return compact structural & typography metadata for a PDF document."""
    pdf_path, doc = _open_pdf(path)
    try:
        total_pages = doc.page_count
        if page is not None and (page < 1 or page > total_pages):
            raise ValueError(
                f"Page {page} is out of range for {pdf_path} (document has {total_pages} page(s))."
            )

        if total_pages == 0:
            return {
                "artifact": str(pdf_path),
                "format": "pdf",
                "page_count": 0,
                "median_body_font_pt": 0.0,
                "top_fonts": [],
                "pages": [],
            }

        target_pages = [page] if page is not None else list(range(1, total_pages + 1))
        context_pages = (
            list(range(1, total_pages + 1)) if total_pages <= 30 else target_pages
        )

        page_data_map: dict[int, _PageData] = {
            pno: _extract_page_data(doc[pno - 1], pno) for pno in context_pages
        }
        all_context = [page_data_map[pno] for pno in context_pages]
        all_spans = [sp for pdata in all_context for sp in pdata.spans]
        doc_median_font = _weighted_median_font_size(all_spans)
        _tag_running_headers_footers(all_context, doc_median_font)

        body_spans = [
            sp
            for pdata in all_context
            for blk in pdata.blocks
            if not blk.is_running_hf
            for line in blk.lines
            for sp in line.spans
        ]
        if body_spans:
            doc_median_font = _weighted_median_font_size(body_spans)

        doc_top_margin, doc_bottom_margin = _infer_doc_vertical_margins(all_context)

        font_counter: Counter[tuple[str, float]] = Counter()
        for pno in target_pages:
            for sp in page_data_map[pno].spans:
                font_counter[(sp.font, round(sp.size, 1))] += 1

        top_fonts = [
            {"font": font, "size_pt": size, "spans": count}
            for (font, size), count in font_counter.most_common(6)
        ]

        pages_summary: list[dict[str, Any]] = []
        for pno in target_pages:
            pdata = page_data_map[pno]
            fill_ratio, max_void_ratio, _, non_hf_blocks, _ = _compute_page_density_and_void(
                pdata, 18.0, doc_top_margin, doc_bottom_margin
            )

            non_hf_boxes = [blk.bbox for blk in pdata.blocks if not blk.is_running_hf]
            if non_hf_boxes:
                margins: dict[str, float] | None = {
                    "left": round(min(b.x0 for b in non_hf_boxes), 1),
                    "top": round(min(b.y0 for b in non_hf_boxes), 1),
                    "right": round(pdata.width - max(b.x1 for b in non_hf_boxes), 1),
                    "bottom": round(pdata.height - max(b.y1 for b in non_hf_boxes), 1),
                }
            else:
                margins = None

            headings = [
                _truncate_text(blk.text, 72)
                for blk in pdata.blocks
                if _is_heading_block(blk, pdata.blocks, doc_median_font)
            ][:6]

            pages_summary.append(
                {
                    "page": pno,
                    "width_pt": round(pdata.width, 1),
                    "height_pt": round(pdata.height, 1),
                    "margins_pt": margins,
                    "text_blocks": non_hf_blocks,
                    "fill_ratio": round(fill_ratio, 3),
                    "max_vertical_void_ratio": round(max_void_ratio, 3),
                    "headings": headings,
                }
            )

        return {
            "artifact": str(pdf_path),
            "format": "pdf",
            "page_count": total_pages,
            "median_body_font_pt": round(doc_median_font, 2),
            "top_fonts": top_fonts,
            "pages": pages_summary,
        }
    finally:
        doc.close()
