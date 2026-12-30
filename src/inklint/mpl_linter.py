"""Visual-geometry linter for in-memory Matplotlib figures."""

from __future__ import annotations

import io
import math
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image

from inklint.crops import make_crop_filename, save_cropped_defect
from inklint.geometry import (
    bbox_intersection,
    bbox_intersection_area,
    bbox_shrink,
    bbox_union,
    intersection_over_min_area,
)
from inklint.models import BBox, Defect, LintConfig, LintResult, PageStats, finalize_result
from inklint.rules import RULES


@dataclass(slots=True)
class _TextArtistEntry:
    artist_id: int
    role: str
    text: str
    bbox: BBox  # Top-left origin pixel coordinates
    legend_id: int | None = None


@dataclass(slots=True)
class _LegendEntry:
    legend_id: int
    ax: Any | None
    bbox: BBox  # Top-left origin pixel coordinates
    role: str


def _mpl_bbox_to_top_left(mpl_bbox: Any, fig_h: float) -> BBox | None:
    x0 = float(mpl_bbox.x0)
    y0 = float(mpl_bbox.y0)
    x1 = float(mpl_bbox.x1)
    y1 = float(mpl_bbox.y1)
    if not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        return None
    box = BBox(x0, fig_h - y1, x1, fig_h - y0)
    if not box.is_valid or box.width <= 0.5 or box.height <= 0.5:
        return None
    return box


def _safe_artist_bbox(artist: Any, renderer: Any, fig_h: float) -> BBox | None:
    try:
        mpl_bbox = artist.get_window_extent(renderer=renderer)
    except Exception:
        return None
    if mpl_bbox is None:
        return None
    return _mpl_bbox_to_top_left(mpl_bbox, fig_h)


def _is_artist_visible(artist: Any) -> bool:
    if artist is None:
        return False
    if hasattr(artist, "get_visible") and not artist.get_visible():
        return False
    alpha = artist.get_alpha() if hasattr(artist, "get_alpha") else None
    if alpha is not None and alpha <= 0.0:
        return False
    return True


def _collect_axis_ticks(
    axis: Any,
    role_prefix: str,
    renderer: Any,
    fig_h: float,
    seen_ids: set[int],
    entries: list[_TextArtistEntry],
) -> None:
    if not _is_artist_visible(axis):
        return

    view_low, view_high = axis.get_view_interval()
    if view_low > view_high:
        view_low, view_high = view_high, view_low
    span = abs(view_high - view_low)
    eps = span * 1e-6 + 1e-9

    ticks = [*axis.get_major_ticks(), *axis.get_minor_ticks()]
    for tick in ticks:
        if not _is_artist_visible(tick):
            continue
        loc = float(tick.get_loc())
        if not math.isfinite(loc) or loc < view_low - eps or loc > view_high + eps:
            continue
        for label in (tick.label1, tick.label2):
            _try_add_text_artist(
                label,
                role=role_prefix,
                renderer=renderer,
                fig_h=fig_h,
                seen_ids=seen_ids,
                entries=entries,
            )


def _try_add_text_artist(
    artist: Any,
    role: str,
    renderer: Any,
    fig_h: float,
    seen_ids: set[int],
    entries: list[_TextArtistEntry],
    legend_id: int | None = None,
) -> None:
    if not _is_artist_visible(artist):
        return
    aid = id(artist)
    if aid in seen_ids:
        return
    raw_text = artist.get_text() if hasattr(artist, "get_text") else ""
    text = " ".join(str(raw_text).split())
    if not text:
        return
    bbox = _safe_artist_bbox(artist, renderer, fig_h)
    if bbox is None:
        return
    seen_ids.add(aid)
    entries.append(
        _TextArtistEntry(
            artist_id=aid,
            role=role,
            text=text,
            bbox=bbox,
            legend_id=legend_id,
        )
    )


def _collect_figure_artists(
    fig: Any,
    renderer: Any,
    fig_h: float,
) -> tuple[list[_TextArtistEntry], list[_LegendEntry]]:
    entries: list[_TextArtistEntry] = []
    legends: list[_LegendEntry] = []
    seen_ids: set[int] = set()
    seen_legends: set[int] = set()

    # Figure-level suptitle / suplabels.
    for attr, role in (
        ("_suptitle", "suptitle"),
        ("_supxlabel", "supxlabel"),
        ("_supylabel", "supylabel"),
    ):
        _try_add_text_artist(getattr(fig, attr, None), role, renderer, fig_h, seen_ids, entries)

    for txt in getattr(fig, "texts", []):
        _try_add_text_artist(txt, "fig.text", renderer, fig_h, seen_ids, entries)

    for leg in getattr(fig, "legends", []):
        if _is_artist_visible(leg) and id(leg) not in seen_legends:
            lbox = _safe_artist_bbox(leg, renderer, fig_h)
            if lbox is not None:
                lid = id(leg)
                seen_legends.add(lid)
                legends.append(_LegendEntry(legend_id=lid, ax=None, bbox=lbox, role="fig.legend"))
                _try_add_text_artist(
                    leg.get_title(), "fig.legend.title", renderer, fig_h, seen_ids, entries, lid
                )
                for ltxt in leg.get_texts():
                    _try_add_text_artist(
                        ltxt, "fig.legend.text", renderer, fig_h, seen_ids, entries, lid
                    )

    # Axes-level titles, axis labels, offset texts, ticks, annotations, free texts, legends.
    for ax_idx, ax in enumerate(fig.axes):
        if not _is_artist_visible(ax):
            continue
        prefix = f"ax{ax_idx}" if len(fig.axes) > 1 else "ax"

        _try_add_text_artist(ax.title, f"{prefix}.title", renderer, fig_h, seen_ids, entries)
        for sub_attr, sub_role in (
            ("_left_title", f"{prefix}.left_title"),
            ("_right_title", f"{prefix}.right_title"),
        ):
            _try_add_text_artist(
                getattr(ax, sub_attr, None), sub_role, renderer, fig_h, seen_ids, entries
            )

        if _is_artist_visible(ax.xaxis):
            _try_add_text_artist(
                ax.xaxis.label, f"{prefix}.xlabel", renderer, fig_h, seen_ids, entries
            )
            _try_add_text_artist(
                ax.xaxis.get_offset_text(),
                f"{prefix}.xoffset",
                renderer,
                fig_h,
                seen_ids,
                entries,
            )
            _collect_axis_ticks(ax.xaxis, f"{prefix}.xtick", renderer, fig_h, seen_ids, entries)

        if _is_artist_visible(ax.yaxis):
            _try_add_text_artist(
                ax.yaxis.label, f"{prefix}.ylabel", renderer, fig_h, seen_ids, entries
            )
            _try_add_text_artist(
                ax.yaxis.get_offset_text(),
                f"{prefix}.yoffset",
                renderer,
                fig_h,
                seen_ids,
                entries,
            )
            _collect_axis_ticks(ax.yaxis, f"{prefix}.ytick", renderer, fig_h, seen_ids, entries)

        for txt in ax.texts:
            role = (
                f"{prefix}.annotation"
                if txt.__class__.__name__ == "Annotation"
                else f"{prefix}.text"
            )
            _try_add_text_artist(txt, role, renderer, fig_h, seen_ids, entries)

        leg = ax.get_legend()
        if _is_artist_visible(leg) and id(leg) not in seen_legends:
            lbox = _safe_artist_bbox(leg, renderer, fig_h)
            if lbox is not None:
                lid = id(leg)
                seen_legends.add(lid)
                legends.append(
                    _LegendEntry(legend_id=lid, ax=ax, bbox=lbox, role=f"{prefix}.legend")
                )
                _try_add_text_artist(
                    leg.get_title(),
                    f"{prefix}.legend.title",
                    renderer,
                    fig_h,
                    seen_ids,
                    entries,
                    lid,
                )
                for ltxt in leg.get_texts():
                    _try_add_text_artist(
                        ltxt, f"{prefix}.legend.text", renderer, fig_h, seen_ids, entries, lid
                    )

    return entries, legends


def _detect_mpl_text_overlaps(
    entries: list[_TextArtistEntry],
    legends: list[_LegendEntry],
) -> list[Defect]:
    defects: list[Defect] = []
    flagged_legend_vs_artist: set[tuple[int, int]] = set()
    n = len(entries)

    for i in range(n):
        a = entries[i]
        for j in range(i + 1, n):
            b = entries[j]
            if a.legend_id is not None and a.legend_id == b.legend_id:
                continue

            inter = bbox_intersection(a.bbox, b.bbox)
            if inter is None:
                continue

            dx_a = min(2.0, a.bbox.width * 0.08)
            dy_a = min(2.0, a.bbox.height * 0.12)
            dx_b = min(2.0, b.bbox.width * 0.08)
            dy_b = min(2.0, b.bbox.height * 0.12)

            shrunk_inter = bbox_intersection(
                bbox_shrink(a.bbox, dx_a, dy_a),
                bbox_shrink(b.bbox, dx_b, dy_b),
            )
            if shrunk_inter is None:
                continue
            if shrunk_inter.width < 1.5 or shrunk_inter.height < 1.5:
                continue

            iom = intersection_over_min_area(a.bbox, b.bbox)
            if iom < 0.08 and shrunk_inter.area < 9.0:
                continue

            if a.legend_id is not None:
                flagged_legend_vs_artist.add((a.legend_id, b.artist_id))
            if b.legend_id is not None:
                flagged_legend_vs_artist.add((b.legend_id, a.artist_id))

            ta = a.text[:36]
            tb = b.text[:36]
            defects.append(
                Defect(
                    rule="mpl-text-overlap",
                    severity=RULES["mpl-text-overlap"].default_severity,
                    page=1,
                    message=(
                        f"{a.role} ('{ta}') overlaps {b.role} ('{tb}') (IoM={iom:.2f})."
                    ),
                    hint=RULES["mpl-text-overlap"].hint,
                    bbox=bbox_union(a.bbox, b.bbox),
                    text=f"{ta} <-> {tb}",
                    metrics={
                        "iom": round(iom, 3),
                        "overlap_px": [round(inter.width, 1), round(inter.height, 1)],
                        "artists": [a.role, b.role],
                    },
                )
            )

    # Also catch legend frame colliding with non-legend text (e.g. legend box covering title).
    for leg in legends:
        for entry in entries:
            if entry.legend_id == leg.legend_id:
                continue
            if (leg.legend_id, entry.artist_id) in flagged_legend_vs_artist:
                continue
            inter = bbox_intersection(leg.bbox, entry.bbox)
            if inter is None:
                continue
            shrunk = bbox_intersection(
                bbox_shrink(leg.bbox, 1.5, 1.5),
                bbox_shrink(
                    entry.bbox,
                    min(2.0, entry.bbox.width * 0.08),
                    min(2.0, entry.bbox.height * 0.12),
                ),
            )
            if shrunk is None or shrunk.width < 2.0 or shrunk.height < 2.0:
                continue
            iom = intersection_over_min_area(leg.bbox, entry.bbox)
            if iom < 0.10:
                continue
            label = entry.text[:36]
            defects.append(
                Defect(
                    rule="mpl-text-overlap",
                    severity=RULES["mpl-text-overlap"].default_severity,
                    page=1,
                    message=f"{leg.role} box overlaps {entry.role} ('{label}') (IoM={iom:.2f}).",
                    hint=RULES["mpl-text-overlap"].hint,
                    bbox=bbox_union(leg.bbox, entry.bbox),
                    text=label,
                    metrics={
                        "iom": round(iom, 3),
                        "overlap_px": [round(inter.width, 1), round(inter.height, 1)],
                        "artists": [leg.role, entry.role],
                    },
                )
            )

    return defects


def _canvas_overflow(box: BBox, fig_w: float, fig_h: float, tol: float = 1.5) -> dict[str, float]:
    overflow: dict[str, float] = {}
    if box.x0 < -tol:
        overflow["left"] = round(-box.x0, 2)
    if box.y0 < -tol:
        overflow["top"] = round(-box.y0, 2)
    if box.x1 > fig_w + tol:
        overflow["right"] = round(box.x1 - fig_w, 2)
    if box.y1 > fig_h + tol:
        overflow["bottom"] = round(box.y1 - fig_h, 2)
    return overflow


def _detect_mpl_canvas_clipping(
    entries: list[_TextArtistEntry],
    legends: list[_LegendEntry],
    fig_w: float,
    fig_h: float,
) -> list[Defect]:
    defects: list[Defect] = []
    clipped_legend_ids: set[int] = set()

    for leg in legends:
        overflow = _canvas_overflow(leg.bbox, fig_w, fig_h)
        if not overflow:
            continue
        clipped_legend_ids.add(leg.legend_id)
        edges = ", ".join(overflow.keys())
        max_ov = max(overflow.values())
        defects.append(
            Defect(
                rule="mpl-canvas-clipping",
                severity=RULES["mpl-canvas-clipping"].default_severity,
                page=1,
                message=(
                    f"{leg.role} extends outside figure canvas on {edges} edge(s) "
                    f"(overflow {max_ov:.1f}px)."
                ),
                hint=RULES["mpl-canvas-clipping"].hint,
                bbox=leg.bbox,
                text=leg.role,
                metrics={"clipped_edges": list(overflow.keys()), "overflow_px": overflow},
            )
        )

    for entry in entries:
        if entry.legend_id is not None and entry.legend_id in clipped_legend_ids:
            continue
        overflow = _canvas_overflow(entry.bbox, fig_w, fig_h)
        if not overflow:
            continue
        edges = ", ".join(overflow.keys())
        max_ov = max(overflow.values())
        label = entry.text[:48]
        defects.append(
            Defect(
                rule="mpl-canvas-clipping",
                severity=RULES["mpl-canvas-clipping"].default_severity,
                page=1,
                message=(
                    f"{entry.role} ('{label}') extends outside figure canvas on {edges} edge(s) "
                    f"(overflow {max_ov:.1f}px)."
                ),
                hint=RULES["mpl-canvas-clipping"].hint,
                bbox=entry.bbox,
                text=label,
                metrics={"clipped_edges": list(overflow.keys()), "overflow_px": overflow},
            )
        )

    return defects


def _point_in_box(x: float, y: float, box: BBox) -> bool:
    return box.x0 <= x <= box.x1 and box.y0 <= y <= box.y1


def _sample_polyline_display_points(
    coords_tl: list[tuple[float, float]],
    step_px: float = 8.0,
    max_samples: int = 400,
) -> list[tuple[float, float]]:
    if len(coords_tl) <= 1:
        return coords_tl
    samples: list[tuple[float, float]] = [coords_tl[0]]
    total_len = 0.0
    seg_lens: list[float] = []
    for (x0, y0), (x1, y1) in zip(coords_tl, coords_tl[1:], strict=False):
        dist = math.hypot(x1 - x0, y1 - y0)
        seg_lens.append(dist)
        total_len += dist

    effective_step = max(step_px, total_len / max(1, max_samples))
    for (x0, y0), (x1, y1), dist in zip(coords_tl, coords_tl[1:], seg_lens, strict=False):
        if dist > effective_step:
            steps = int(dist // effective_step)
            for s in range(1, steps + 1):
                t = s / float(steps + 1)
                samples.append((x0 + t * (x1 - x0), y0 + t * (y1 - y0)))
        samples.append((x1, y1))
    return samples


def _detect_legend_data_overlap(
    legends: list[_LegendEntry],
    renderer: Any,
    fig_h: float,
) -> list[Defect]:
    from matplotlib.collections import PathCollection
    from matplotlib.patches import Rectangle

    defects: list[Defect] = []

    for leg in legends:
        ax = leg.ax
        if ax is None:
            continue
        ax_box = _safe_artist_bbox(ax, renderer, fig_h)
        if ax_box is None:
            continue

        # Only check legends placed inside the axes plot area.
        if bbox_intersection_area(leg.bbox, ax_box) <= 0.1 * leg.bbox.area:
            continue

        leg_inner = bbox_shrink(leg.bbox, 1.0, 1.0)
        data_points: list[tuple[float, float]] = []

        # 1. Line2D series (densified along segments so straight lines crossing legends are caught).
        for line in ax.get_lines():
            if not _is_artist_visible(line):
                continue
            xy = line.get_xydata()
            if len(xy) == 0:
                continue
            transformed = line.get_transform().transform(xy)
            pts_tl: list[tuple[float, float]] = []
            for pt in transformed:
                px, py_mpl = float(pt[0]), float(pt[1])
                if not (math.isfinite(px) and math.isfinite(py_mpl)):
                    continue
                py = fig_h - py_mpl
                pts_tl.append((px, py))
            sampled = _sample_polyline_display_points(pts_tl)
            for px, py in sampled:
                if _point_in_box(px, py, ax_box):
                    data_points.append((px, py))

        # 2. PathCollection (scatter plots).
        for coll in ax.collections:
            if not _is_artist_visible(coll) or not isinstance(coll, PathCollection):
                continue
            offsets = coll.get_offsets()
            if len(offsets) == 0:
                continue
            transformed = coll.get_offset_transform().transform(offsets)
            for pt in transformed:
                px, py_mpl = float(pt[0]), float(pt[1])
                if not (math.isfinite(px) and math.isfinite(py_mpl)):
                    continue
                py = fig_h - py_mpl
                if _point_in_box(px, py, ax_box):
                    data_points.append((px, py))

        # 3. Rectangle patches (bar / barh / hist charts).
        total_bars = 0
        covered_bars = 0
        max_bar_cover = 0.0
        for patch in ax.patches:
            if patch is ax.patch or not _is_artist_visible(patch):
                continue
            if not isinstance(patch, Rectangle):
                continue
            pbox = _safe_artist_bbox(patch, renderer, fig_h)
            if pbox is None or pbox.area <= 4.0:
                continue
            if bbox_intersection_area(pbox, ax_box) <= 0.0:
                continue
            total_bars += 1
            inter = bbox_intersection(pbox, leg_inner)
            if inter is None:
                continue
            bar_cover = inter.area / pbox.area
            top_hit = inter.y0 <= pbox.y0 + 3.0 and inter.width >= 4.0 and inter.height >= 1.5
            right_tip_hit = inter.x1 >= pbox.x1 - 3.0 and inter.height >= 4.0 and inter.width >= 1.5
            if (
                top_hit
                or right_tip_hit
                or (inter.width >= 4.0 and inter.height >= 4.0 and bar_cover >= 0.05)
            ):
                covered_bars += 1
                max_bar_cover = max(max_bar_cover, bar_cover)

        total_points = len(data_points)
        covered_points = sum(1 for px, py in data_points if _point_in_box(px, py, leg_inner))
        point_ratio = (covered_points / total_points) if total_points > 0 else 0.0
        bar_ratio = (covered_bars / total_bars) if total_bars > 0 else 0.0

        points_hit = (total_points > 0 and covered_points >= 3 and point_ratio >= 0.05) or (
            total_points > 0
            and total_points <= 20
            and covered_points >= 2
            and point_ratio >= 0.10
        )
        bars_hit = (
            total_bars > 0
            and covered_bars >= 1
            and (bar_ratio >= 0.12 or max_bar_cover >= 0.20)
        )

        if points_hit or bars_hit:
            reasons: list[str] = []
            if points_hit:
                pct = point_ratio * 100.0
                reasons.append(f"{covered_points}/{total_points} plotted data points ({pct:.1f}%)")
            if bars_hit:
                reasons.append(f"{covered_bars}/{total_bars} bars")
            defects.append(
                Defect(
                    rule="mpl-legend-data-overlap",
                    severity=RULES["mpl-legend-data-overlap"].default_severity,
                    page=1,
                    message=f"{leg.role} covers {' and '.join(reasons)}.",
                    hint=RULES["mpl-legend-data-overlap"].hint,
                    bbox=leg.bbox,
                    text=leg.role,
                    metrics={
                        "covered_points": covered_points,
                        "total_points": total_points,
                        "point_overlap_ratio": round(point_ratio, 3),
                        "covered_bars": covered_bars,
                        "total_bars": total_bars,
                        "bar_overlap_ratio": round(bar_ratio, 3),
                    },
                )
            )

    return defects


def _generate_mpl_crops(
    fig: Any,
    result: LintResult,
    fig_w: float,
    fig_h: float,
    config: LintConfig,
) -> None:
    if config.crop_dir is None:
        return
    if not any(d.bbox is not None for d in result.defects):
        return

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=config.crop_dpi)
    buf.seek(0)
    full_img = Image.open(buf).convert("RGB")
    img_w, img_h = full_img.size
    sx = img_w / max(fig_w, 1.0)
    sy = img_h / max(fig_h, 1.0)
    pad_px = max(24, int(round(config.crop_padding_pt * (config.crop_dpi / 72.0))))

    for idx, defect in enumerate(result.defects, start=1):
        if defect.bbox is None:
            continue
        scaled = BBox(
            defect.bbox.x0 * sx,
            defect.bbox.y0 * sy,
            defect.bbox.x1 * sx,
            defect.bbox.y1 * sy,
        ).clamped(float(img_w - 1), float(img_h - 1))
        # Ensure clipped edge boxes stay visibly wide/tall in the crop.
        if scaled.width < 4.0:
            scaled = BBox(
                max(0.0, scaled.x0 - 4.0),
                scaled.y0,
                min(float(img_w - 1), scaled.x1 + 4.0),
                scaled.y1,
            )
        if scaled.height < 4.0:
            scaled = BBox(
                scaled.x0,
                max(0.0, scaled.y0 - 4.0),
                scaled.x1,
                min(float(img_h - 1), scaled.y1 + 4.0),
            )
        out_path = config.crop_dir / make_crop_filename(defect.page, idx, defect.rule)
        saved = save_cropped_defect(
            full_img, scaled, out_path, padding_px=pad_px, label=defect.rule
        )
        defect.crop = str(saved)


def lint_figure(fig: Any, config: LintConfig | None = None) -> LintResult:
    """Lint an in-memory Matplotlib Figure for text overlaps, clipping, and legend collisions."""
    t0 = time.perf_counter()
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError as exc:
        raise ImportError(
            "matplotlib is required for lint_figure(). "
            "Install with: pip install inklint[matplotlib]"
        ) from exc

    if not isinstance(fig, Figure):
        raise TypeError(f"Expected a matplotlib.figure.Figure, got {type(fig).__name__}.")

    cfg = config if config is not None else LintConfig()

    if fig.canvas is None or not hasattr(fig.canvas, "get_renderer"):
        FigureCanvasAgg(fig)
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()

    fig_w = float(fig.bbox.width)
    fig_h = float(fig.bbox.height)
    if fig_w <= 0.0 or fig_h <= 0.0:
        cw, ch = fig.canvas.get_width_height()
        fig_w, fig_h = float(cw), float(ch)

    entries, legends = _collect_figure_artists(fig, renderer, fig_h)

    defects: list[Defect] = []
    if cfg.rule_enabled("mpl-text-overlap"):
        defects.extend(_detect_mpl_text_overlaps(entries, legends))
    if cfg.rule_enabled("mpl-canvas-clipping"):
        defects.extend(_detect_mpl_canvas_clipping(entries, legends, fig_w, fig_h))
    if cfg.rule_enabled("mpl-legend-data-overlap"):
        defects.extend(_detect_legend_data_overlap(legends, renderer, fig_h))

    # Compact canvas stats (text artist coverage fraction).
    canvas_area = max(1.0, fig_w * fig_h)
    text_area = sum(
        bbox_intersection_area(e.bbox, BBox(0.0, 0.0, fig_w, fig_h)) for e in entries
    )
    page_stats = [
        PageStats(
            page=1,
            width=fig_w,
            height=fig_h,
            text_blocks=len(entries),
            fill_ratio=min(1.0, text_area / canvas_area),
            max_vertical_void_ratio=0.0,
        )
    ]

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    result = finalize_result(
        artifact="matplotlib.Figure",
        fmt="matplotlib",
        pages=1,
        defects=defects,
        page_stats=page_stats,
        config=cfg,
        elapsed_ms=elapsed_ms,
    )

    if cfg.crop_dir is not None and result.defects:
        _generate_mpl_crops(fig, result, fig_w, fig_h, cfg)
        result.elapsed_ms = int(round((time.perf_counter() - t0) * 1000))

    return result
