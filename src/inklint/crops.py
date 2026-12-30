"""Defect crop rendering, red-box annotation, and base64 PNG encoding."""

from __future__ import annotations

import base64
import io
import re
from pathlib import Path

from PIL import Image, ImageDraw

from inklint.models import BBox

DEFAULT_BOX_COLOR: tuple[int, int, int] = (220, 38, 38)  # Crisp crimson red
DEFAULT_TEXT_COLOR: tuple[int, int, int] = (255, 255, 255)


def make_crop_filename(page: int, index: int, rule: str) -> str:
    """Build a deterministic, filesystem-safe filename for a defect crop PNG."""
    safe_rule = re.sub(r"[^a-zA-Z0-9_-]+", "-", rule).strip("-") or "defect"
    return f"p{page}_{index}_{safe_rule}.png"


def _flatten_to_rgb(image: Image.Image, bg: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    """Return an RGB copy of `image`, compositing alpha over `bg` when transparent."""
    if image.mode == "RGB":
        return image.copy()
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        canvas = Image.new("RGB", rgba.size, bg)
        canvas.paste(rgba, mask=rgba.split()[3])
        return canvas
    return image.convert("RGB")


def draw_defect_box(
    image: Image.Image,
    bbox_px: BBox,
    label: str | None = None,
    color: tuple[int, int, int] = DEFAULT_BOX_COLOR,
    line_width: int = 3,
) -> Image.Image:
    """Return a copy of `image` with a crisp red defect box and optional label tag."""
    out = _flatten_to_rgb(image)
    w, h = out.size
    if w <= 0 or h <= 0:
        return out

    x0 = max(0, min(w - 1, int(round(bbox_px.x0))))
    y0 = max(0, min(h - 1, int(round(bbox_px.y0))))
    x1 = max(x0 + 1, min(w - 1, int(round(bbox_px.x1)))) if w > 1 else 0
    y1 = max(y0 + 1, min(h - 1, int(round(bbox_px.y1)))) if h > 1 else 0

    draw = ImageDraw.Draw(out)
    draw.rectangle([x0, y0, x1, y1], outline=color, width=max(1, line_width))

    if label:
        text_bbox = draw.textbbox((0, 0), label)
        tw = text_bbox[2] - text_bbox[0]
        th = text_bbox[3] - text_bbox[1]
        pad_x = 4
        pad_y = 2
        tag_w = tw + pad_x * 2
        tag_h = th + pad_y * 2

        tag_x0 = max(0, min(x0, max(0, w - tag_w)))
        if y0 >= tag_h + 2:
            tag_y0 = y0 - tag_h - 1
        else:
            tag_y0 = min(y0 + 2, max(0, h - tag_h))
        tag_x1 = min(w - 1, tag_x0 + tag_w)
        tag_y1 = min(h - 1, tag_y0 + tag_h)

        draw.rectangle([tag_x0, tag_y0, tag_x1, tag_y1], fill=color)
        draw.text((tag_x0 + pad_x, tag_y0 + pad_y), label, fill=DEFAULT_TEXT_COLOR)

    return out


def save_cropped_defect(
    image: Image.Image,
    bbox_px: BBox,
    out_path: Path | str,
    padding_px: int = 36,
    label: str | None = None,
    color: tuple[int, int, int] = DEFAULT_BOX_COLOR,
    line_width: int = 3,
) -> Path:
    """Crop a padded region around `bbox_px`, draw a red defect box, and save PNG."""
    rgb = _flatten_to_rgb(image)
    w, h = rgb.size
    pad = max(0, int(padding_px))

    crop_x0 = max(0, int(round(bbox_px.x0)) - pad)
    crop_y0 = max(0, int(round(bbox_px.y0)) - pad)
    crop_x1 = min(w, int(round(bbox_px.x1)) + pad)
    crop_y1 = min(h, int(round(bbox_px.y1)) + pad)

    if crop_x1 <= crop_x0:
        crop_x0, crop_x1 = 0, w
    if crop_y1 <= crop_y0:
        crop_y0, crop_y1 = 0, h

    cropped = rgb.crop((crop_x0, crop_y0, crop_x1, crop_y1))
    local_bbox = BBox(
        bbox_px.x0 - crop_x0,
        bbox_px.y0 - crop_y0,
        bbox_px.x1 - crop_x0,
        bbox_px.y1 - crop_y0,
    )
    annotated = draw_defect_box(
        cropped,
        local_bbox,
        label=label,
        color=color,
        line_width=line_width,
    )

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    annotated.save(dest, format="PNG", optimize=True)
    return dest


def save_annotated_clip(
    clip_image: Image.Image,
    defect_bbox_in_clip_px: BBox,
    out_path: Path | str,
    label: str | None = None,
    color: tuple[int, int, int] = DEFAULT_BOX_COLOR,
    line_width: int = 3,
) -> Path:
    """Annotate an already-clipped image (e.g., from PyMuPDF clip rendering) and save PNG."""
    annotated = draw_defect_box(
        clip_image,
        defect_bbox_in_clip_px,
        label=label,
        color=color,
        line_width=line_width,
    )
    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    annotated.save(dest, format="PNG", optimize=True)
    return dest


def image_to_base64_png(image_or_path: Image.Image | Path | str) -> str:
    """Encode a Pillow Image or saved PNG file path into a base64 PNG string."""
    if isinstance(image_or_path, (Path, str)):
        raw = Path(image_or_path).read_bytes()
        return base64.b64encode(raw).decode("ascii")
    buf = io.BytesIO()
    image_or_path.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")
