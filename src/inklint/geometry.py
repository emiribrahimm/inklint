"""Geometry, bounding-box overlap, and WCAG 2.1 color contrast utilities."""

from __future__ import annotations

from collections.abc import Sequence

from inklint.models import BBox


def bbox_intersection(a: BBox, b: BBox) -> BBox | None:
    """Return the intersection BBox of `a` and `b`, or None if they do not overlap."""
    x0 = max(a.x0, b.x0)
    y0 = max(a.y0, b.y0)
    x1 = min(a.x1, b.x1)
    y1 = min(a.y1, b.y1)
    if x1 <= x0 or y1 <= y0:
        return None
    return BBox(x0, y0, x1, y1)


def bbox_intersection_area(a: BBox, b: BBox) -> float:
    """Return the overlapping area between two boxes (0.0 if disjoint)."""
    inter = bbox_intersection(a, b)
    return inter.area if inter is not None else 0.0


def bbox_union(a: BBox, b: BBox) -> BBox:
    """Return the smallest BBox enclosing both `a` and `b`."""
    return BBox(
        min(a.x0, b.x0),
        min(a.y0, b.y0),
        max(a.x1, b.x1),
        max(a.y1, b.y1),
    )


def bbox_merge(boxes: Sequence[BBox]) -> BBox | None:
    """Return the bounding box enclosing all `boxes`, or None if empty."""
    if not boxes:
        return None
    return BBox(
        min(b.x0 for b in boxes),
        min(b.y0 for b in boxes),
        max(b.x1 for b in boxes),
        max(b.y1 for b in boxes),
    )


def bbox_iou(a: BBox, b: BBox) -> float:
    """Compute Intersection-over-Union (IoU) in [0.0, 1.0]."""
    inter_area = bbox_intersection_area(a, b)
    if inter_area <= 0.0:
        return 0.0
    union_area = a.area + b.area - inter_area
    if union_area <= 0.0:
        return 0.0
    return inter_area / union_area


def intersection_over_min_area(a: BBox, b: BBox) -> float:
    """Compute Intersection-over-Min-Area (IoM) in [0.0, 1.0]."""
    inter_area = bbox_intersection_area(a, b)
    if inter_area <= 0.0:
        return 0.0
    min_area = min(a.area, b.area)
    if min_area <= 0.0:
        return 0.0
    return inter_area / min_area


def horizontal_overlap(a: BBox, b: BBox) -> float:
    """Return the horizontal overlap length between `a` and `b`."""
    return max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0))


def vertical_overlap(a: BBox, b: BBox) -> float:
    """Return the vertical overlap length between `a` and `b`."""
    return max(0.0, min(a.y1, b.y1) - max(a.y0, b.y0))


def horizontal_overlap_ratio(a: BBox, b: BBox) -> float:
    """Return horizontal overlap divided by min(a.width, b.width)."""
    min_w = min(a.width, b.width)
    if min_w <= 0.0:
        return 0.0
    return horizontal_overlap(a, b) / min_w


def vertical_overlap_ratio(a: BBox, b: BBox) -> float:
    """Return vertical overlap divided by min(a.height, b.height)."""
    min_h = min(a.height, b.height)
    if min_h <= 0.0:
        return 0.0
    return vertical_overlap(a, b) / min_h


def bbox_contains(outer: BBox, inner: BBox, tolerance: float = 0.0) -> bool:
    """Return True if `outer` encloses `inner` within `tolerance`."""
    return (
        outer.x0 - tolerance <= inner.x0
        and outer.y0 - tolerance <= inner.y0
        and outer.x1 + tolerance >= inner.x1
        and outer.y1 + tolerance >= inner.y1
    )


def bbox_shrink(box: BBox, dx: float, dy: float | None = None) -> BBox:
    """Shrink a BBox inward by `dx` horizontally and `dy` vertically (defaults to `dx`)."""
    shrink_y = dx if dy is None else dy
    x0 = box.x0 + dx
    y0 = box.y0 + shrink_y
    x1 = box.x1 - dx
    y1 = box.y1 - shrink_y
    if x1 <= x0:
        mid_x = (box.x0 + box.x1) / 2.0
        x0 = x1 = mid_x
    if y1 <= y0:
        mid_y = (box.y0 + box.y1) / 2.0
        y0 = y1 = mid_y
    return BBox(x0, y0, x1, y1)


def int_to_rgb(color: int) -> tuple[int, int, int]:
    """Convert a 24-bit integer color (0xRRGGBB, as returned by PyMuPDF) to (R, G, B)."""
    r = (color >> 16) & 0xFF
    g = (color >> 8) & 0xFF
    b = color & 0xFF
    return (r, g, b)


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    """Parse '#RGB' or '#RRGGBB' (with or without leading '#') into (R, G, B)."""
    s = value.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        raise ValueError(f"Unsupported hex color: {value!r}")
    return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))


def _srgb_channel_to_linear(channel_0_255: int | float) -> float:
    c = max(0.0, min(1.0, float(channel_0_255) / 255.0))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int] | Sequence[int | float]) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0] for an sRGB color."""
    r = _srgb_channel_to_linear(rgb[0])
    g = _srgb_channel_to_linear(rgb[1])
    b = _srgb_channel_to_linear(rgb[2])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(
    fg_rgb: tuple[int, int, int] | Sequence[int | float],
    bg_rgb: tuple[int, int, int] | Sequence[int | float],
) -> float:
    """Compute WCAG 2.1 contrast ratio in [1.0, 21.0]."""
    l1 = relative_luminance(fg_rgb)
    l2 = relative_luminance(bg_rgb)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)
