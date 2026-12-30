"""Visual-geometry linter for SVG files using pure-wheel resvg-py + Pillow + lxml."""

from __future__ import annotations

import copy
import io
import math
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import resvg_py
from lxml import etree
from PIL import Image

from inklint.crops import make_crop_filename, save_cropped_defect
from inklint.geometry import (
    bbox_intersection,
    bbox_merge,
    bbox_shrink,
    bbox_union,
    contrast_ratio,
    horizontal_overlap,
    horizontal_overlap_ratio,
    intersection_over_min_area,
    vertical_overlap,
    vertical_overlap_ratio,
)
from inklint.models import BBox, Defect, LintConfig, LintResult, PageStats, finalize_result
from inklint.rules import RULES

_SKIP_CONTAINER_TAGS: frozenset[str] = frozenset(
    {
        "defs",
        "clippath",
        "mask",
        "symbol",
        "pattern",
        "marker",
        "metadata",
        "title",
        "desc",
        "filter",
        "lineargradient",
        "radialgradient",
        "style",
        "script",
    }
)

_SHAPE_TAGS: frozenset[str] = frozenset(
    {"rect", "circle", "ellipse", "line", "polyline", "polygon"}
)

_LENGTH_RE = re.compile(
    r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z%]*)\s*$"
)
_FONT_FAMILY_PROP_RE = re.compile(r"font-family\s*:\s*([^;}\n]+)", re.IGNORECASE)
_STYLE_DECL_RE = re.compile(r"([a-zA-Z-]+)\s*:\s*([^;]+)")

_UNIT_TO_PX: dict[str, float] = {
    "": 1.0,
    "px": 1.0,
    "pt": 96.0 / 72.0,
    "pc": 16.0,
    "in": 96.0,
    "cm": 96.0 / 2.54,
    "mm": 96.0 / 25.4,
    "em": 16.0,
    "rem": 16.0,
}

MAX_ISOLATED_TEXTS = 120

_ID_PALETTE_LEVELS: tuple[int, ...] = (18, 54, 90, 126, 162, 198, 234)
_ID_PALETTE: tuple[tuple[int, int, int], ...] = tuple(
    (r, g, b)
    for r in _ID_PALETTE_LEVELS
    for g in _ID_PALETTE_LEVELS
    for b in _ID_PALETTE_LEVELS
)
_BATCH_TEXT_THRESHOLD = 4
_BATCH_SAFE_PAD_PX = 8


@dataclass(slots=True)
class _RenderedText:
    index: int
    element: etree._Element
    text: str
    bbox_svg: BBox
    bbox_px: tuple[int, int, int, int]
    image: Image.Image
    font_size: float
    is_bold: bool
    is_stroke_halo: bool


def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _parse_svg_tree(path: Path) -> etree._Element:
    if not path.exists():
        raise FileNotFoundError(f"SVG file not found: {path}")
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        huge_tree=False,
        remove_comments=True,
    )
    try:
        tree = etree.parse(str(path), parser)
    except etree.XMLSyntaxError as exc:
        raise ValueError(f"Failed to parse SVG XML in {path}: {exc}") from exc
    root = tree.getroot()
    if root is None or _local_name(root.tag) != "svg":
        raise ValueError(f"File does not have an <svg> root element: {path}")
    return root


def _parse_length(raw: str | None, reference: float | None = None) -> float | None:
    if not raw:
        return None
    m = _LENGTH_RE.match(raw)
    if not m:
        return None
    value = float(m.group(1))
    unit = m.group(2).lower()
    if not math.isfinite(value):
        return None
    if unit == "%":
        if reference is None:
            return None
        return (value / 100.0) * reference
    factor = _UNIT_TO_PX.get(unit)
    if factor is None:
        return None
    return value * factor


def _parse_viewbox(raw: str | None) -> tuple[float, float, float, float] | None:
    if not raw:
        return None
    parts = [p for p in re.split(r"[\s,]+", raw.strip()) if p]
    if len(parts) != 4:
        return None
    try:
        vals = tuple(float(p) for p in parts)
    except ValueError:
        return None
    if not all(math.isfinite(v) for v in vals):
        return None
    if vals[2] <= 0.0 or vals[3] <= 0.0:
        return None
    return vals  # type: ignore[return-value]


def _parse_style_map(raw: str | None) -> dict[str, str]:
    if not raw:
        return {}
    out: dict[str, str] = {}
    for match in _STYLE_DECL_RE.finditer(raw):
        out[match.group(1).strip().lower()] = match.group(2).strip()
    return out


def _get_presentation_prop(el: etree._Element, prop: str) -> str | None:
    style_map = _parse_style_map(el.get("style"))
    if prop in style_map:
        return style_map[prop]
    val = el.get(prop)
    if val is not None:
        return val.strip()
    return None


def _get_inherited_prop(el: etree._Element, prop: str) -> str | None:
    cur: etree._Element | None = el
    while cur is not None:
        val = _get_presentation_prop(cur, prop)
        if val is not None and val.lower() != "inherit":
            return val
        cur = cur.getparent()
    return None


def _is_hidden(el: etree._Element) -> bool:
    cur: etree._Element | None = el
    while cur is not None:
        display = _get_presentation_prop(cur, "display")
        if display and display.lower() == "none":
            return True
        visibility = _get_presentation_prop(cur, "visibility")
        if visibility and visibility.lower() in ("hidden", "collapse"):
            return True
        opacity = _get_presentation_prop(cur, "opacity")
        if opacity is not None:
            try:
                if float(opacity) <= 0.0:
                    return True
            except ValueError:
                pass
        cur = cur.getparent()
    return False


def _in_skipped_container(el: etree._Element) -> bool:
    cur = el.getparent()
    while cur is not None:
        if _local_name(cur.tag) in _SKIP_CONTAINER_TAGS:
            return True
        cur = cur.getparent()
    return False


def _extract_fonts(root: etree._Element) -> list[str]:
    found: set[str] = set()

    def _add_font_list(raw: str) -> None:
        for token in raw.split(","):
            cleaned = token.strip().strip("\"'").strip()
            if cleaned and cleaned.lower() not in ("inherit", "initial", "unset"):
                found.add(cleaned)

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        ff = el.get("font-family")
        if ff:
            _add_font_list(ff)
        style = el.get("style")
        if style:
            for m in _FONT_FAMILY_PROP_RE.finditer(style):
                _add_font_list(m.group(1))
        if _local_name(el.tag) == "style" and el.text:
            for m in _FONT_FAMILY_PROP_RE.finditer(el.text):
                _add_font_list(m.group(1))
    return sorted(found)


def inspect_svg(path: str | Path) -> dict[str, Any]:
    """Return compact structural metadata for an SVG file."""
    svg_path = Path(path)
    root = _parse_svg_tree(svg_path)
    viewbox = _parse_viewbox(root.get("viewBox"))
    width = _parse_length(root.get("width"))
    height = _parse_length(root.get("height"))

    canvas_w = viewbox[2] if viewbox else width
    canvas_h = viewbox[3] if viewbox else height

    counts = {
        "text": 0,
        "path": 0,
        "shape": 0,
        "group": 0,
        "image": 0,
        "total": 0,
    }
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        name = _local_name(el.tag)
        if name == "svg":
            continue
        counts["total"] += 1
        if name == "text" and not _in_skipped_container(el):
            counts["text"] += 1
        elif name == "path":
            counts["path"] += 1
        elif name in _SHAPE_TAGS:
            counts["shape"] += 1
        elif name == "g":
            counts["group"] += 1
        elif name == "image":
            counts["image"] += 1

    return {
        "artifact": str(svg_path),
        "format": "svg",
        "width": round(canvas_w, 2) if canvas_w is not None else None,
        "height": round(canvas_h, 2) if canvas_h is not None else None,
        "viewBox": [round(v, 2) for v in viewbox] if viewbox else None,
        "has_viewBox": viewbox is not None,
        "element_counts": counts,
        "fonts": _extract_fonts(root),
    }


def _rasterize_svg(
    svg_el: etree._Element,
    width_px: int | None = None,
    height_px: int | None = None,
    background: str | None = None,
    resources_dir: str | None = None,
) -> Image.Image:
    svg_str = etree.tostring(svg_el, encoding="unicode")
    png_bytes = resvg_py.svg_to_bytes(
        svg_string=svg_str,
        width=width_px,
        height=height_px,
        background=background,
        resources_dir=resources_dir,
    )
    return Image.open(io.BytesIO(png_bytes)).convert("RGBA")


def _compute_analysis_scale(vb_w: float, vb_h: float) -> float:
    longest = max(vb_w, vb_h, 1.0)
    if longest > 1200.0:
        return 1200.0 / longest
    if longest < 240.0:
        return min(3.0, 320.0 / longest)
    return 1.0


def _prepare_canvas_copy(
    root: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
) -> etree._Element:
    cloned = copy.deepcopy(root)
    cloned.set("viewBox", f"{vb_x:g} {vb_y:g} {vb_w:g} {vb_h:g}")
    cloned.set("width", f"{vb_w:g}")
    cloned.set("height", f"{vb_h:g}")
    cloned.set("preserveAspectRatio", "none")
    return cloned


def _is_full_bleed_bg_rect(
    el: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
) -> bool:
    """Return True if `el` is an intentional full-canvas background <rect>."""
    if _local_name(el.tag) != "rect":
        return False
    fill = _get_inherited_prop(el, "fill")
    if fill is not None and fill.lower() == "none":
        return False
    raw_w = (el.get("width") or "").strip()
    raw_h = (el.get("height") or "").strip()
    if raw_w == "100%" and raw_h == "100%":
        return True

    rx = _parse_length(el.get("x"), vb_w)
    ry = _parse_length(el.get("y"), vb_h)
    rw = _parse_length(raw_w, vb_w)
    rh = _parse_length(raw_h, vb_h)
    if rw is None or rh is None:
        return False
    x0 = 0.0 if rx is None else rx
    y0 = 0.0 if ry is None else ry
    covers_x = x0 <= vb_x + 2.0 and (x0 + rw) >= (vb_x + vb_w - 2.0)
    covers_y = y0 <= vb_y + 2.0 and (y0 + rh) >= (vb_y + vb_h - 2.0)
    return covers_x and covers_y


def _pin_percentage_bg_rects(
    root_copy: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
    remove_full_bleed: bool,
) -> None:
    """Either remove or pin root full-bleed background rects before expanding viewBox."""
    # Check direct children of <svg> and first-level non-transformed <g> wrappers.
    candidates: list[etree._Element] = []
    for child in list(root_copy):
        name = _local_name(child.tag)
        if name == "rect":
            candidates.append(child)
        elif name == "g" and not child.get("transform"):
            for sub in list(child)[:2]:
                if _local_name(sub.tag) == "rect":
                    candidates.append(sub)

    for rect in candidates:
        if _is_full_bleed_bg_rect(rect, vb_x, vb_y, vb_w, vb_h):
            if remove_full_bleed:
                parent = rect.getparent()
                if parent is not None:
                    parent.remove(rect)
            else:
                if (rect.get("width") or "").strip() == "100%":
                    rect.set("x", f"{vb_x:g}")
                    rect.set("width", f"{vb_w:g}")
                if (rect.get("height") or "").strip() == "100%":
                    rect.set("y", f"{vb_y:g}")
                    rect.set("height", f"{vb_h:g}")


def _build_expanded_svg(
    root: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
    pad_x: float,
    pad_y: float,
    remove_full_bleed: bool,
) -> etree._Element:
    cloned = copy.deepcopy(root)
    _pin_percentage_bg_rects(cloned, vb_x, vb_y, vb_w, vb_h, remove_full_bleed=remove_full_bleed)
    exp_x = vb_x - pad_x
    exp_y = vb_y - pad_y
    exp_w = vb_w + 2.0 * pad_x
    exp_h = vb_h + 2.0 * pad_y
    cloned.set("viewBox", f"{exp_x:g} {exp_y:g} {exp_w:g} {exp_h:g}")
    cloned.set("width", f"{exp_w:g}")
    cloned.set("height", f"{exp_h:g}")
    cloned.set("preserveAspectRatio", "none")
    if cloned.get("overflow") == "hidden":
        cloned.set("overflow", "visible")
    return cloned


def _detect_viewbox_clipping(
    root: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
    resources_dir: str,
) -> tuple[Defect | None, tuple[float, float, float, float] | None]:
    """Check whether rendered SVG ink overflows outside the declared viewBox."""
    pad_x = max(80.0, vb_w * 0.20)
    pad_y = max(80.0, vb_h * 0.20)
    exp_w = vb_w + 2.0 * pad_x
    exp_h = vb_h + 2.0 * pad_y
    exp_scale = _compute_analysis_scale(exp_w, exp_h)
    render_w = max(1, int(round(exp_w * exp_scale)))
    render_h = max(1, int(round(exp_h * exp_scale)))

    probe_svg = _build_expanded_svg(
        root, vb_x, vb_y, vb_w, vb_h, pad_x, pad_y, remove_full_bleed=True
    )
    img = _rasterize_svg(
        probe_svg, width_px=render_w, height_px=render_h, resources_dir=resources_dir
    )
    alpha = img.getchannel("A")

    sx = render_w / exp_w
    sy = render_h / exp_h
    ox0 = int(round(pad_x * sx))
    oy0 = int(round(pad_y * sy))
    ox1 = int(round((pad_x + vb_w) * sx))
    oy1 = int(round((pad_y + vb_h) * sy))

    tol_x = max(2, int(round(2.0 * sx)))
    tol_y = max(2, int(round(2.0 * sy)))

    strips: dict[str, tuple[int, int, int, int]] = {
        "left": (0, 0, max(0, ox0 - tol_x), render_h),
        "right": (min(render_w, ox1 + tol_x), 0, render_w, render_h),
        "top": (0, 0, render_w, max(0, oy0 - tol_y)),
        "bottom": (0, min(render_h, oy1 + tol_y), render_w, render_h),
    }

    clipped_edges: list[str] = []
    overflow_svg: dict[str, float] = {}
    clipped_boxes_svg: list[BBox] = []
    total_clipped_px = 0

    for edge, (x0, y0, x1, y1) in strips.items():
        if x1 <= x0 or y1 <= y0:
            continue
        strip = alpha.crop((x0, y0, x1, y1))
        # Threshold alpha > 20 to ignore faint anti-aliasing halos.
        mask = strip.point(lambda p: 255 if p > 20 else 0)
        sb = mask.getbbox()
        if sb is None:
            continue
        hist = mask.histogram()
        px_count = hist[255] if len(hist) > 255 else 0
        gx0, gy0, gx1, gy1 = x0 + sb[0], y0 + sb[1], x0 + sb[2], y0 + sb[3]

        if edge == "left":
            depth_svg = (ox0 - gx0) / sx
        elif edge == "right":
            depth_svg = (gx1 - ox1) / sx
        elif edge == "top":
            depth_svg = (oy0 - gy0) / sy
        else:
            depth_svg = (gy1 - oy1) / sy

        if px_count < 8 and depth_svg < 3.0:
            continue

        clipped_edges.append(edge)
        overflow_svg[edge] = round(max(0.0, depth_svg), 2)
        total_clipped_px += px_count
        clipped_boxes_svg.append(
            BBox(
                vb_x - pad_x + gx0 / sx,
                vb_y - pad_y + gy0 / sy,
                vb_x - pad_x + gx1 / sx,
                vb_y - pad_y + gy1 / sy,
            )
        )

    if not clipped_edges:
        return None, None

    merged = bbox_merge(clipped_boxes_svg)
    max_overflow = max(overflow_svg.values()) if overflow_svg else 0.0
    edges_str = ", ".join(clipped_edges)
    defect = Defect(
        rule="svg-viewbox-clipping",
        severity=RULES["svg-viewbox-clipping"].default_severity,
        page=1,
        message=(
            f"Rendered SVG content extends outside the viewBox on {edges_str} edge(s) "
            f"(max overflow {max_overflow:.1f}px)."
        ),
        hint=RULES["svg-viewbox-clipping"].hint,
        bbox=merged,
        metrics={
            "clipped_edges": clipped_edges,
            "overflow_px": overflow_svg,
            "clipped_pixel_count": total_clipped_px,
        },
    )
    return defect, (pad_x, pad_y, exp_w, exp_h)


def _collect_visible_text_elements(root: etree._Element) -> list[etree._Element]:
    texts: list[etree._Element] = []
    for el in root.iter():
        if not isinstance(el.tag, str) or _local_name(el.tag) != "text":
            continue
        if _in_skipped_container(el) or _is_hidden(el):
            continue
        content = " ".join("".join(el.itertext()).split())
        if not content:
            continue
        texts.append(el)
    return texts


def _extract_shared_resources(root: etree._Element) -> list[etree._Element]:
    """Collect <defs> and <style> elements so isolated renders keep CSS & defs."""
    shared: list[etree._Element] = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        name = _local_name(el.tag)
        if name in ("defs", "style"):
            shared.append(copy.deepcopy(el))
    return shared


def _build_isolated_text_svg(
    root_shell: etree._Element,
    shared_resources: list[etree._Element],
    text_el: etree._Element,
) -> etree._Element:
    """Create a minimal SVG containing only `text_el` inside its ancestor chain."""
    iso_root = etree.Element(root_shell.tag, attrib=dict(root_shell.attrib), nsmap=root_shell.nsmap)
    for res in shared_resources:
        iso_root.append(copy.deepcopy(res))

    # Build ancestor chain from root down to text_el's parent.
    ancestors: list[etree._Element] = []
    cur = text_el.getparent()
    while cur is not None and cur.getparent() is not None:
        ancestors.append(cur)
        cur = cur.getparent()
    ancestors.reverse()

    attach_to = iso_root
    for anc in ancestors:
        wrapper = etree.SubElement(attach_to, anc.tag, attrib=dict(anc.attrib))
        attach_to = wrapper

    attach_to.append(copy.deepcopy(text_el))
    return iso_root


def _parse_font_size(text_el: etree._Element) -> float:
    raw = _get_inherited_prop(text_el, "font-size")
    if raw:
        val = _parse_length(raw)
        if val is not None and val > 0:
            return val
    return 16.0


def _is_bold_text(text_el: etree._Element) -> bool:
    raw = _get_inherited_prop(text_el, "font-weight")
    if not raw:
        return False
    low = raw.lower()
    if low in ("bold", "bolder"):
        return True
    try:
        return int(float(low)) >= 700
    except ValueError:
        return False


def _is_stroke_halo_text(text_el: etree._Element) -> bool:
    fill = _get_inherited_prop(text_el, "fill")
    stroke = _get_inherited_prop(text_el, "stroke")
    if fill and fill.lower() == "none" and stroke and stroke.lower() != "none":
        return True
    return False


def _apply_id_color_override(el: etree._Element, rgb: tuple[int, int, int]) -> None:
    """Force solid opaque ID fill color on a <text> element and its descendants."""
    color_css = f"rgb({rgb[0]},{rgb[1]},{rgb[2]})"
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue
        style_map = _parse_style_map(node.get("style"))
        style_map["fill"] = color_css
        style_map["fill-opacity"] = "1"
        style_map["opacity"] = "1"
        style_map["stroke"] = "none"
        node.set("style", "; ".join(f"{k}: {v}" for k, v in style_map.items()))
        node.set("fill", color_css)
        node.set("fill-opacity", "1")
        node.set("opacity", "1")
        node.set("stroke", "none")


def _clone_pruned_for_texts(
    el: etree._Element,
    keep_text_ids: dict[int, int],
    color_map: dict[int, tuple[int, int, int]] | None,
) -> tuple[etree._Element | None, bool]:
    """Return `(cloned_element, contains_target_text)` keeping only selected texts + ancestors."""
    if not isinstance(el.tag, str):
        return None, False
    name = _local_name(el.tag)

    if name in ("defs", "style"):
        return copy.deepcopy(el), False

    el_id = id(el)
    if el_id in keep_text_ids:
        cloned_text = copy.deepcopy(el)
        if color_map is not None:
            idx = keep_text_ids[el_id]
            _apply_id_color_override(cloned_text, color_map[idx])
        return cloned_text, True

    if name not in ("svg", "g", "a", "switch"):
        return None, False

    kept_children: list[etree._Element] = []
    has_text = False
    for child in el:
        cloned_child, child_has_text = _clone_pruned_for_texts(child, keep_text_ids, color_map)
        if cloned_child is not None:
            kept_children.append(cloned_child)
            if child_has_text:
                has_text = True

    if name != "svg" and not has_text:
        return None, False

    attrib = dict(el.attrib)
    if color_map is not None and name != "svg":
        # Ensure ancestor group opacity doesn't dim ID pixels below the alpha cutoff.
        attrib.pop("opacity", None)
        if "style" in attrib:
            smap = _parse_style_map(attrib["style"])
            smap.pop("opacity", None)
            if smap:
                attrib["style"] = "; ".join(f"{k}: {v}" for k, v in smap.items())
            else:
                attrib.pop("style", None)

    cloned_container = etree.Element(
        el.tag, attrib=attrib, nsmap=el.nsmap if name == "svg" else None
    )
    for child in kept_children:
        cloned_container.append(child)
    return cloned_container, has_text


def _has_filter_ancestor(el: etree._Element) -> bool:
    cur: etree._Element | None = el
    while cur is not None:
        if _get_presentation_prop(cur, "filter") is not None:
            return True
        cur = cur.getparent()
    return False


def _extract_color_id_bboxes(
    id_img: Image.Image,
    count: int,
) -> list[tuple[int, int, int, int] | None]:
    """Scan a color-ID RGBA image in one pass and return core pixel bboxes per index."""
    w, h = id_img.size
    a_bytes = id_img.getchannel("A").tobytes()
    r_bytes = id_img.getchannel("R").tobytes()
    g_bytes = id_img.getchannel("G").tobytes()
    b_bytes = id_img.getchannel("B").tobytes()

    min_x = [w] * count
    min_y = [h] * count
    max_x = [-1] * count
    max_y = [-1] * count
    empty_row = b"\x00" * w

    for y in range(h):
        row_start = y * w
        row_a = a_bytes[row_start : row_start + w]
        if row_a == empty_row:
            continue
        row_r = r_bytes[row_start : row_start + w]
        row_g = g_bytes[row_start : row_start + w]
        row_b = b_bytes[row_start : row_start + w]
        for x, a in enumerate(row_a):
            if a >= 100:
                cid = (row_r[x] // 36) * 49 + (row_g[x] // 36) * 7 + (row_b[x] // 36)
                if cid < count:
                    if x < min_x[cid]:
                        min_x[cid] = x
                    if x > max_x[cid]:
                        max_x[cid] = x
                    if y < min_y[cid]:
                        min_y[cid] = y
                    if y > max_y[cid]:
                        max_y[cid] = y

    out: list[tuple[int, int, int, int] | None] = []
    for i in range(count):
        if max_x[i] >= 0:
            out.append((min_x[i], min_y[i], max_x[i] + 1, max_y[i] + 1))
        else:
            out.append(None)
    return out


def _make_rendered_text(
    idx: int,
    el: etree._Element,
    px_bbox: tuple[int, int, int, int],
    cropped_rgba: Image.Image,
    vb_x: float,
    vb_y: float,
    sx: float,
    sy: float,
) -> _RenderedText:
    x0, y0, x1, y1 = px_bbox
    svg_box = BBox(
        vb_x + x0 / sx,
        vb_y + y0 / sy,
        vb_x + x1 / sx,
        vb_y + y1 / sy,
    )
    content = " ".join("".join(el.itertext()).split())
    return _RenderedText(
        index=idx,
        element=el,
        text=content,
        bbox_svg=svg_box,
        bbox_px=px_bbox,
        image=cropped_rgba,
        font_size=_parse_font_size(el),
        is_bold=_is_bold_text(el),
        is_stroke_halo=_is_stroke_halo_text(el),
    )


def _render_isolated_texts(
    root: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
    render_w: int,
    render_h: int,
    resources_dir: str,
) -> list[_RenderedText]:
    text_els = _collect_visible_text_elements(root)
    if not text_els:
        return []

    if len(text_els) > MAX_ISOLATED_TEXTS:
        # Uniformly sample up to MAX_ISOLATED_TEXTS so huge SVGs stay bounded.
        step = len(text_els) / MAX_ISOLATED_TEXTS
        text_els = [text_els[int(i * step)] for i in range(MAX_ISOLATED_TEXTS)]

    sx = render_w / vb_w
    sy = render_h / vb_h
    n = len(text_els)

    # Fast 2-pass batched path for SVGs with many text elements:
    # 1) Render all target texts once with unique solid RGB IDs to find disjoint bboxes.
    # 2) Render all target texts once with real styles to crop cleanly separated texts.
    # 3) Fall back to exact per-element isolated renders for any overlapping/adjacent/missing text.
    need_isolated: set[int]
    batch_results: dict[int, _RenderedText] = {}

    if n > _BATCH_TEXT_THRESHOLD and n <= len(_ID_PALETTE):
        keep_ids = {id(el): idx for idx, el in enumerate(text_els)}
        color_map = {idx: _ID_PALETTE[idx] for idx in range(n)}

        id_svg, _ = _clone_pruned_for_texts(root, keep_ids, color_map=color_map)
        real_svg, _ = _clone_pruned_for_texts(root, keep_ids, color_map=None)

        if id_svg is not None and real_svg is not None:
            for svg_doc in (id_svg, real_svg):
                svg_doc.set("viewBox", f"{vb_x:g} {vb_y:g} {vb_w:g} {vb_h:g}")
                svg_doc.set("width", f"{vb_w:g}")
                svg_doc.set("height", f"{vb_h:g}")
                svg_doc.set("preserveAspectRatio", "none")

            id_img = _rasterize_svg(
                id_svg, width_px=render_w, height_px=render_h, resources_dir=resources_dir
            )
            real_img = _rasterize_svg(
                real_svg, width_px=render_w, height_px=render_h, resources_dir=resources_dir
            )
            core_boxes = _extract_color_id_bboxes(id_img, n)

            need_isolated = set()
            safe_boxes: list[tuple[int, int, int, int] | None] = [None] * n
            for i, cbox in enumerate(core_boxes):
                if (
                    cbox is None
                    or _is_stroke_halo_text(text_els[i])
                    or _has_filter_ancestor(text_els[i])
                ):
                    need_isolated.add(i)
                    continue
                safe_boxes[i] = (
                    max(0, cbox[0] - _BATCH_SAFE_PAD_PX),
                    max(0, cbox[1] - _BATCH_SAFE_PAD_PX),
                    min(render_w, cbox[2] + _BATCH_SAFE_PAD_PX),
                    min(render_h, cbox[3] + _BATCH_SAFE_PAD_PX),
                )

            # Any pair whose padded boxes touch or overlap gets exact isolated renders.
            for i in range(n):
                bi = safe_boxes[i]
                if bi is None:
                    continue
                ix0, iy0, ix1, iy1 = bi
                for j in range(i + 1, n):
                    bj = safe_boxes[j]
                    if bj is None:
                        continue
                    if ix0 < bj[2] and bj[0] < ix1 and iy0 < bj[3] and bj[1] < iy1:
                        need_isolated.add(i)
                        need_isolated.add(j)

            for i in range(n):
                if i in need_isolated:
                    continue
                sbox = safe_boxes[i]
                if sbox is None:
                    need_isolated.add(i)
                    continue
                sx0, sy0, sx1, sy1 = sbox
                region = real_img.crop(sbox)
                local_bbox = region.getbbox()
                if local_bbox is None:
                    continue
                lx0, ly0, lx1, ly1 = local_bbox
                px_bbox = (sx0 + lx0, sy0 + ly0, sx0 + lx1, sy0 + ly1)
                if px_bbox[2] <= px_bbox[0] or px_bbox[3] <= px_bbox[1]:
                    continue
                batch_results[i] = _make_rendered_text(
                    i, text_els[i], px_bbox, region.crop(local_bbox), vb_x, vb_y, sx, sy
                )
        else:
            need_isolated = set(range(n))
    else:
        need_isolated = set(range(n))

    if need_isolated:
        root_shell = _prepare_canvas_copy(root, vb_x, vb_y, vb_w, vb_h)
        shared = _extract_shared_resources(root)
        for idx in sorted(need_isolated):
            el = text_els[idx]
            iso_svg = _build_isolated_text_svg(root_shell, shared, el)
            img = _rasterize_svg(
                iso_svg, width_px=render_w, height_px=render_h, resources_dir=resources_dir
            )
            px_bbox = img.getbbox()
            if px_bbox is None:
                continue
            x0, y0, x1, y1 = px_bbox
            if x1 <= x0 or y1 <= y0:
                continue
            batch_results[idx] = _make_rendered_text(
                idx, el, px_bbox, img.crop(px_bbox), vb_x, vb_y, sx, sy
            )

    return [batch_results[i] for i in range(n) if i in batch_results]


def _detect_text_overlaps(rendered_texts: list[_RenderedText]) -> list[Defect]:
    defects: list[Defect] = []
    n = len(rendered_texts)
    for i in range(n):
        a = rendered_texts[i]
        for j in range(i + 1, n):
            b = rendered_texts[j]
            # Ignore intentional stroke-only halo placed directly behind identical text.
            if a.text == b.text and (a.is_stroke_halo or b.is_stroke_halo):
                continue

            inter = bbox_intersection(a.bbox_svg, b.bbox_svg)
            if inter is None:
                continue

            tol_x = min(2.0, max(0.8, min(a.bbox_svg.width, b.bbox_svg.width) * 0.03))
            tol_y = min(2.5, max(0.8, min(a.bbox_svg.height, b.bbox_svg.height) * 0.06))
            shrunk_inter = bbox_intersection(
                bbox_shrink(a.bbox_svg, tol_x, tol_y),
                bbox_shrink(b.bbox_svg, tol_x, tol_y),
            )
            if shrunk_inter is None:
                continue

            iom = intersection_over_min_area(a.bbox_svg, b.bbox_svg)
            h_ov = horizontal_overlap(a.bbox_svg, b.bbox_svg)
            v_ov = vertical_overlap(a.bbox_svg, b.bbox_svg)
            h_ratio = horizontal_overlap_ratio(a.bbox_svg, b.bbox_svg)
            v_ratio = vertical_overlap_ratio(a.bbox_svg, b.bbox_svg)

            if iom < 0.12 and not (
                h_ratio >= 0.18 and v_ratio >= 0.25 and h_ov > 2.5 and v_ov > 2.5
            ):
                continue

            ta = a.text[:40]
            tb = b.text[:40]
            defects.append(
                Defect(
                    rule="svg-text-overlap",
                    severity=RULES["svg-text-overlap"].default_severity,
                    page=1,
                    message=f"SVG text '{ta}' overlaps '{tb}' (IoM={iom:.2f}).",
                    hint=RULES["svg-text-overlap"].hint,
                    bbox=bbox_union(a.bbox_svg, b.bbox_svg),
                    text=f"{ta} <-> {tb}",
                    metrics={
                        "iom": round(iom, 3),
                        "horizontal_overlap_px": round(h_ov, 2),
                        "vertical_overlap_px": round(v_ov, 2),
                        "texts": [ta, tb],
                    },
                )
            )
    return defects


def _remove_all_text_elements(svg_copy: etree._Element) -> None:
    to_remove = [
        el
        for el in svg_copy.iter()
        if isinstance(el.tag, str) and _local_name(el.tag) == "text"
    ]
    for el in to_remove:
        parent = el.getparent()
        if parent is not None:
            parent.remove(el)


def _strip_container_fills_for_strokes(svg_copy: etree._Element) -> None:
    """Keep strokes/lines/paths visible while clearing solid fills on container shapes."""
    for el in svg_copy.iter():
        if not isinstance(el.tag, str):
            continue
        if _in_skipped_container(el):
            continue
        name = _local_name(el.tag)
        if name in ("line", "polyline"):
            continue
        if name not in ("rect", "circle", "ellipse", "polygon", "path"):
            continue

        # Keep very thin filled hairline rects (<= 6px thick) acting as rules/lines.
        if name == "rect":
            rw = _parse_length(el.get("width"))
            rh = _parse_length(el.get("height"))
            if (rw is not None and rw <= 6.0) or (rh is not None and rh <= 6.0):
                continue

        style_map = _parse_style_map(el.get("style"))
        style_map["fill"] = "none"
        el.set("style", "; ".join(f"{k}: {v}" for k, v in style_map.items()))
        el.set("fill", "none")


def _rgb_distance(c1: tuple[int, int, int], c2: tuple[int, int, int]) -> float:
    return math.sqrt(
        (c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2
    )


def _iter_pixels(img: Image.Image) -> list[Any]:
    """Return flattened pixel list compatible with Pillow 10 through 14+."""
    getter = getattr(img, "get_flattened_data", None)
    if callable(getter):
        return list(getter())
    return list(img.getdata())


def _channel_median(pixels: list[tuple[int, int, int]]) -> tuple[int, int, int]:
    if not pixels:
        return (255, 255, 255)
    n = len(pixels)
    mid = n // 2
    rs = sorted(p[0] for p in pixels)
    gs = sorted(p[1] for p in pixels)
    bs = sorted(p[2] for p in pixels)
    return (rs[mid], gs[mid], bs[mid])


def _detect_text_shape_collisions(
    rendered_texts: list[_RenderedText],
    bg_rgb_img: Image.Image,
    strokes_rgba_img: Image.Image,
) -> list[Defect]:
    """Detect unrelated strokes/lines cutting through rendered text glyphs."""
    defects: list[Defect] = []
    strokes_alpha = strokes_rgba_img.getchannel("A")

    for rt in rendered_texts:
        x0, y0, x1, y1 = rt.bbox_px
        tw = x1 - x0
        th = y1 - y0
        if tw < 3 or th < 3:
            continue

        stroke_crop = strokes_alpha.crop((x0, y0, x1, y1))
        if stroke_crop.getbbox() is None:
            # Zero stroke pixels anywhere inside this text's tight glyph bbox!
            continue

        bg_crop = bg_rgb_img.crop((x0, y0, x1, y1))
        text_alpha_data = _iter_pixels(rt.image.getchannel("A"))
        stroke_alpha_data = _iter_pixels(stroke_crop)
        bg_data = _iter_pixels(bg_crop)

        # Dominant background color from non-stroke pixels in this text box.
        non_stroke_bg = [
            bg_data[k] for k, sa in enumerate(stroke_alpha_data) if sa <= 20
        ]
        if not non_stroke_bg:
            non_stroke_bg = bg_data
        dom_bg = _channel_median(non_stroke_bg)

        # Core vertical band (middle 70% height, middle 90% width) avoids edge underlines/borders.
        core_y0 = int(round(th * 0.15))
        core_y1 = max(core_y0 + 1, int(round(th * 0.85)))
        core_x0 = int(round(tw * 0.05))
        core_x1 = max(core_x0 + 1, int(round(tw * 0.95)))
        core_area = max(1, (core_x1 - core_x0) * (core_y1 - core_y0))

        total_glyph_px = 0
        glyph_hit_px = 0
        core_hit_px = 0

        for idx, (ta, sa) in enumerate(zip(text_alpha_data, stroke_alpha_data, strict=True)):
            is_glyph = ta > 40
            if is_glyph:
                total_glyph_px += 1
            if sa <= 40:
                continue
            # Verify stroke is actually visible in bg_rgb_img (not hidden beneath a text halo!).
            if _rgb_distance(bg_data[idx], dom_bg) <= 25.0:
                continue

            if is_glyph:
                glyph_hit_px += 1
            py, px = divmod(idx, tw)
            if core_x0 <= px < core_x1 and core_y0 <= py < core_y1:
                core_hit_px += 1

        if total_glyph_px == 0:
            continue
        glyph_hit_ratio = glyph_hit_px / total_glyph_px
        core_hit_ratio = core_hit_px / core_area

        if glyph_hit_px >= 8 and (glyph_hit_ratio >= 0.10 or core_hit_ratio >= 0.10):
            label = rt.text[:48]
            defects.append(
                Defect(
                    rule="svg-text-shape-collision",
                    severity=RULES["svg-text-shape-collision"].default_severity,
                    page=1,
                    message=(
                        f"Stroke or data path intersects SVG text '{label}' "
                        f"({glyph_hit_ratio * 100:.1f}% of glyph pixels hit)."
                    ),
                    hint=RULES["svg-text-shape-collision"].hint,
                    bbox=rt.bbox_svg,
                    text=label,
                    metrics={
                        "glyph_hit_ratio": round(glyph_hit_ratio, 3),
                        "core_hit_ratio": round(core_hit_ratio, 3),
                        "glyph_hit_pixels": glyph_hit_px,
                    },
                )
            )
    return defects


def _detect_low_contrast(
    rendered_texts: list[_RenderedText],
    bg_rgb_img: Image.Image,
    config: LintConfig,
) -> list[Defect]:
    """Check WCAG 2.1 contrast ratio of each rendered <text> against its actual background."""
    defects: list[Defect] = []

    for rt in rendered_texts:
        if rt.is_stroke_halo:
            continue
        x0, y0, x1, y1 = rt.bbox_px
        if x1 <= x0 or y1 <= y0:
            continue

        bg_crop = bg_rgb_img.crop((x0, y0, x1, y1))
        bg_rgb = _channel_median(_iter_pixels(bg_crop))

        rgba_pixels = _iter_pixels(rt.image)
        alphas = [p[3] for p in rgba_pixels if p[3] > 0]
        if not alphas:
            continue
        max_alpha = max(alphas)
        alpha_cutoff = max(10, int(max_alpha * 0.85))

        core_rgba = [p for p in rgba_pixels if p[3] >= alpha_cutoff]
        if not core_rgba:
            continue

        # Median RGBA of glyph stem interiors (immune to anti-aliased edge pixels).
        mid = len(core_rgba) // 2
        fr = sorted(p[0] for p in core_rgba)[mid]
        fg = sorted(p[1] for p in core_rgba)[mid]
        fb = sorted(p[2] for p in core_rgba)[mid]
        fa = sorted(p[3] for p in core_rgba)[mid]

        # Alpha-composite semi-transparent text over actual rendered background.
        if max_alpha >= 245:
            eff_fg = (fr, fg, fb)
        else:
            a_norm = fa / 255.0
            eff_fg = (
                int(round(fr * a_norm + bg_rgb[0] * (1.0 - a_norm))),
                int(round(fg * a_norm + bg_rgb[1] * (1.0 - a_norm))),
                int(round(fb * a_norm + bg_rgb[2] * (1.0 - a_norm))),
            )

        is_large = (
            rt.font_size >= 24.0
            or rt.bbox_svg.height >= 24.0
            or (rt.is_bold and (rt.font_size >= 18.67 or rt.bbox_svg.height >= 18.67))
        )
        threshold = config.min_contrast_large if is_large else config.min_contrast_normal
        ratio = contrast_ratio(eff_fg, bg_rgb)

        if ratio < threshold:
            label = rt.text[:48]
            defects.append(
                Defect(
                    rule="svg-low-contrast",
                    severity=RULES["svg-low-contrast"].default_severity,
                    page=1,
                    message=(
                        f"Low contrast ({ratio:.2f}:1 < {threshold:.1f}:1) on SVG text '{label}'."
                    ),
                    hint=RULES["svg-low-contrast"].hint,
                    bbox=rt.bbox_svg,
                    text=label,
                    metrics={
                        "contrast_ratio": round(ratio, 2),
                        "threshold": threshold,
                        "fg_rgb": list(eff_fg),
                        "bg_rgb": list(bg_rgb),
                        "large_text": is_large,
                    },
                )
            )
    return defects


def _compute_canvas_stats(
    full_rgba: Image.Image,
    vb_w: float,
    vb_h: float,
    text_count: int,
) -> PageStats:
    w, h = full_rgba.size
    if w <= 0 or h <= 0:
        return PageStats(
            page=1,
            width=vb_w,
            height=vb_h,
            text_blocks=text_count,
            fill_ratio=0.0,
            max_vertical_void_ratio=1.0,
        )

    # Flatten onto white and measure non-near-white ink coverage.
    canvas = Image.new("RGB", (w, h), (255, 255, 255))
    canvas.paste(full_rgba, mask=full_rgba.split()[3])
    gray = canvas.convert("L")
    hist = gray.histogram()
    non_white = sum(hist[:250])
    fill_ratio = non_white / float(w * h)

    # Measure largest contiguous blank horizontal band ratio.
    band_h = max(1, h // 100)
    max_blank_rows = 0
    cur_blank = 0
    for y in range(0, h, band_h):
        y_end = min(h, y + band_h)
        row_strip = gray.crop((0, y, w, y_end))
        min_luma, _ = row_strip.getextrema()
        if min_luma >= 250:
            cur_blank += y_end - y
            if cur_blank > max_blank_rows:
                max_blank_rows = cur_blank
        else:
            cur_blank = 0

    return PageStats(
        page=1,
        width=vb_w,
        height=vb_h,
        text_blocks=text_count,
        fill_ratio=fill_ratio,
        max_vertical_void_ratio=max_blank_rows / float(h),
    )


def _generate_svg_crops(
    result: LintResult,
    root: etree._Element,
    vb_x: float,
    vb_y: float,
    vb_w: float,
    vb_h: float,
    clip_pad_info: tuple[float, float, float, float] | None,
    config: LintConfig,
    resources_dir: str,
) -> None:
    if config.crop_dir is None:
        return
    crop_defects = [d for d in result.defects if d.bbox is not None]
    if not crop_defects:
        return

    crop_scale = max(1.0, min(2.5, config.crop_dpi / 96.0))
    # Cap crop raster size for very huge SVGs.
    longest = max(vb_w, vb_h, 1.0)
    if longest * crop_scale > 2000.0:
        crop_scale = 2000.0 / longest

    normal_img: Image.Image | None = None
    expanded_img: Image.Image | None = None
    exp_params: tuple[float, float, float, float, float, float] | None = None

    for idx, defect in enumerate(result.defects, start=1):
        if defect.bbox is None:
            continue
        out_path = config.crop_dir / make_crop_filename(defect.page, idx, defect.rule)

        if defect.rule == "svg-viewbox-clipping" and clip_pad_info is not None:
            pad_x, pad_y, exp_w, exp_h = clip_pad_info
            if expanded_img is None:
                exp_scale = min(crop_scale, 2000.0 / max(exp_w, exp_h, 1.0))
                ew_px = max(1, int(round(exp_w * exp_scale)))
                eh_px = max(1, int(round(exp_h * exp_scale)))
                exp_svg = _build_expanded_svg(
                    root, vb_x, vb_y, vb_w, vb_h, pad_x, pad_y, remove_full_bleed=False
                )
                expanded_img = _rasterize_svg(
                    exp_svg,
                    width_px=ew_px,
                    height_px=eh_px,
                    background="#ffffff",
                    resources_dir=resources_dir,
                )
                exp_params = (pad_x, pad_y, ew_px / exp_w, eh_px / exp_h, ew_px, eh_px)

            assert exp_params is not None
            px_pad_x, px_pad_y, esx, esy, _, _ = exp_params
            bbox_px = BBox(
                (defect.bbox.x0 - (vb_x - px_pad_x)) * esx,
                (defect.bbox.y0 - (vb_y - px_pad_y)) * esy,
                (defect.bbox.x1 - (vb_x - px_pad_x)) * esx,
                (defect.bbox.y1 - (vb_y - px_pad_y)) * esy,
            )
            pad_px = max(28, int(round(config.crop_padding_pt * esx)))
            saved = save_cropped_defect(
                expanded_img, bbox_px, out_path, padding_px=pad_px, label=defect.rule
            )
            defect.crop = str(saved)
        else:
            if normal_img is None:
                nw_px = max(1, int(round(vb_w * crop_scale)))
                nh_px = max(1, int(round(vb_h * crop_scale)))
                canvas_svg = _prepare_canvas_copy(root, vb_x, vb_y, vb_w, vb_h)
                normal_img = _rasterize_svg(
                    canvas_svg,
                    width_px=nw_px,
                    height_px=nh_px,
                    background="#ffffff",
                    resources_dir=resources_dir,
                )
            nsx = normal_img.width / vb_w
            nsy = normal_img.height / vb_h
            bbox_px = BBox(
                (defect.bbox.x0 - vb_x) * nsx,
                (defect.bbox.y0 - vb_y) * nsy,
                (defect.bbox.x1 - vb_x) * nsx,
                (defect.bbox.y1 - vb_y) * nsy,
            )
            pad_px = max(24, int(round(config.crop_padding_pt * nsx)))
            saved = save_cropped_defect(
                normal_img, bbox_px, out_path, padding_px=pad_px, label=defect.rule
            )
            defect.crop = str(saved)


def lint_svg(path: str | Path, config: LintConfig | None = None) -> LintResult:
    """Lint an SVG file for clipping, text overlaps, stroke collisions, and contrast defects."""
    t0 = time.perf_counter()
    cfg = config if config is not None else LintConfig()
    svg_path = Path(path)
    root = _parse_svg_tree(svg_path)
    resources_dir = str(svg_path.parent)

    defects: list[Defect] = []

    viewbox = _parse_viewbox(root.get("viewBox"))
    if viewbox is None:
        defects.append(
            Defect(
                rule="svg-missing-viewbox",
                severity=RULES["svg-missing-viewbox"].default_severity,
                page=1,
                message="Root <svg> element is missing a valid viewBox attribute.",
                hint=RULES["svg-missing-viewbox"].hint,
            )
        )

    width_attr = _parse_length(root.get("width"))
    height_attr = _parse_length(root.get("height"))

    if viewbox is not None:
        vb_x, vb_y, vb_w, vb_h = viewbox
    elif width_attr is not None and height_attr is not None and width_attr > 0 and height_attr > 0:
        vb_x, vb_y, vb_w, vb_h = 0.0, 0.0, width_attr, height_attr
    else:
        probe_img = _rasterize_svg(root, resources_dir=resources_dir)
        vb_x, vb_y = 0.0, 0.0
        vb_w = float(max(1, probe_img.width))
        vb_h = float(max(1, probe_img.height))

    scale = _compute_analysis_scale(vb_w, vb_h)
    render_w = max(1, int(round(vb_w * scale)))
    render_h = max(1, int(round(vb_h * scale)))

    # Full rasterization for stats.
    canvas_svg = _prepare_canvas_copy(root, vb_x, vb_y, vb_w, vb_h)
    full_rgba = _rasterize_svg(
        canvas_svg, width_px=render_w, height_px=render_h, resources_dir=resources_dir
    )

    # 1. Real pixel-verified viewBox clipping check.
    clip_pad_info: tuple[float, float, float, float] | None = None
    if cfg.rule_enabled("svg-viewbox-clipping"):
        clip_defect, clip_pad_info = _detect_viewbox_clipping(
            root, vb_x, vb_y, vb_w, vb_h, resources_dir
        )
        if clip_defect is not None:
            defects.append(clip_defect)

    # 2. Isolated <text> pixel-exact glyph rendering (needed by overlap, collision, contrast).
    need_texts = (
        cfg.rule_enabled("svg-text-overlap")
        or cfg.rule_enabled("svg-text-shape-collision")
        or cfg.rule_enabled("svg-low-contrast")
    )
    rendered_texts: list[_RenderedText] = []
    if need_texts:
        rendered_texts = _render_isolated_texts(
            root, vb_x, vb_y, vb_w, vb_h, render_w, render_h, resources_dir
        )

    # 3. Text-to-text overlap detection.
    if cfg.rule_enabled("svg-text-overlap") and len(rendered_texts) >= 2:
        defects.extend(_detect_text_overlaps(rendered_texts))

    # 4 & 5. Background-without-text render shared by stroke-collision and contrast checks.
    need_bg = bool(rendered_texts) and (
        cfg.rule_enabled("svg-text-shape-collision") or cfg.rule_enabled("svg-low-contrast")
    )
    if need_bg:
        no_text_svg = _prepare_canvas_copy(root, vb_x, vb_y, vb_w, vb_h)
        _remove_all_text_elements(no_text_svg)
        bg_rgba = _rasterize_svg(
            no_text_svg,
            width_px=render_w,
            height_px=render_h,
            background="#ffffff",
            resources_dir=resources_dir,
        )
        bg_rgb = bg_rgba.convert("RGB")

        if cfg.rule_enabled("svg-text-shape-collision"):
            strokes_svg = copy.deepcopy(no_text_svg)
            _strip_container_fills_for_strokes(strokes_svg)
            strokes_rgba = _rasterize_svg(
                strokes_svg,
                width_px=render_w,
                height_px=render_h,
                resources_dir=resources_dir,
            )
            defects.extend(_detect_text_shape_collisions(rendered_texts, bg_rgb, strokes_rgba))

        if cfg.rule_enabled("svg-low-contrast"):
            defects.extend(_detect_low_contrast(rendered_texts, bg_rgb, cfg))

    page_stats = [_compute_canvas_stats(full_rgba, vb_w, vb_h, len(rendered_texts))]
    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    result = finalize_result(
        artifact=str(svg_path),
        fmt="svg",
        pages=1,
        defects=defects,
        page_stats=page_stats,
        config=cfg,
        elapsed_ms=elapsed_ms,
    )

    if cfg.crop_dir is not None and result.defects:
        _generate_svg_crops(
            result, root, vb_x, vb_y, vb_w, vb_h, clip_pad_info, cfg, resources_dir
        )
        result.elapsed_ms = int(round((time.perf_counter() - t0) * 1000))

    return result
