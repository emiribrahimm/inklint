"""Core data models and result finalization for inklint."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

Severity = Literal["error", "warning", "info"]
ArtifactFormat = Literal["pdf", "svg", "matplotlib"]

SEVERITY_RANK: dict[Severity, int] = {
    "error": 0,
    "warning": 1,
    "info": 2,
}


@dataclass(frozen=True, slots=True)
class BBox:
    """Axis-aligned bounding box in top-left origin coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def area(self) -> float:
        return self.width * self.height

    @property
    def is_valid(self) -> bool:
        return self.x1 > self.x0 and self.y1 > self.y0

    def normalized(self) -> BBox:
        """Return a copy ensuring x0 <= x1 and y0 <= y1."""
        return BBox(
            min(self.x0, self.x1),
            min(self.y0, self.y1),
            max(self.x0, self.x1),
            max(self.y0, self.y1),
        )

    def expanded(self, pad: float) -> BBox:
        """Return a new BBox expanded outward on all four sides by `pad`."""
        return BBox(self.x0 - pad, self.y0 - pad, self.x1 + pad, self.y1 + pad)

    def clamped(self, max_w: float, max_h: float, min_x: float = 0.0, min_y: float = 0.0) -> BBox:
        """Clamp coordinates to [min_x, max_w] x [min_y, max_h]."""
        return BBox(
            max(min_x, min(self.x0, max_w)),
            max(min_y, min(self.y0, max_h)),
            max(min_x, min(self.x1, max_w)),
            max(min_y, min(self.y1, max_h)),
        )

    def to_list(self) -> list[float]:
        return [round(self.x0, 2), round(self.y0, 2), round(self.x1, 2), round(self.y1, 2)]


@dataclass(slots=True)
class Defect:
    """A single visual-geometry or pagination defect."""

    rule: str
    severity: Severity
    page: int
    message: str
    hint: str
    bbox: BBox | None = None
    text: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    crop: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rule": self.rule,
            "severity": self.severity,
            "page": self.page,
            "message": self.message,
            "hint": self.hint,
        }
        if self.bbox is not None:
            out["bbox"] = self.bbox.to_list()
        if self.text is not None:
            out["text"] = self.text
        if self.metrics:
            out["metrics"] = self.metrics
        if self.crop is not None:
            out["crop"] = self.crop
        return out


@dataclass(slots=True)
class PageStats:
    """Compact structural & density telemetry for a single page or canvas."""

    page: int
    width: float
    height: float
    text_blocks: int
    fill_ratio: float
    max_vertical_void_ratio: float
    defect_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "page": self.page,
            "width": round(self.width, 2),
            "height": round(self.height, 2),
            "text_blocks": self.text_blocks,
            "fill_ratio": round(self.fill_ratio, 3),
            "max_vertical_void_ratio": round(self.max_vertical_void_ratio, 3),
            "defect_count": self.defect_count,
        }


@dataclass(slots=True)
class LintConfig:
    """Configuration controlling rule selection, thresholds, and crop output."""

    fail_on: Literal["error", "warning"] = "error"
    ignore_rules: set[str] = field(default_factory=set)
    only_rules: set[str] | None = None
    min_margin_pt: float = 18.0
    orphan_y_ratio: float = 0.85
    sparse_trailing_ratio: float = 0.18
    max_void_ratio: float = 0.40
    min_contrast_normal: float = 4.5
    min_contrast_large: float = 3.0
    min_font_pt: float = 6.5
    crop_dir: Path | None = None
    crop_dpi: int = 150
    crop_padding_pt: float = 24.0
    max_defects: int = 50
    pages: list[int] | None = None

    def __post_init__(self) -> None:
        if isinstance(self.crop_dir, str):
            self.crop_dir = Path(self.crop_dir)
        if not isinstance(self.ignore_rules, set):
            self.ignore_rules = set(self.ignore_rules)
        if self.only_rules is not None and not isinstance(self.only_rules, set):
            self.only_rules = set(self.only_rules)

    def rule_enabled(self, rule: str) -> bool:
        """Return True if `rule` should run under the current include/exclude sets."""
        if self.only_rules is not None and rule not in self.only_rules:
            return False
        return rule not in self.ignore_rules


@dataclass(slots=True)
class LintResult:
    """Top-level structured result returned by all inklint engines."""

    passed: bool
    artifact: str
    format: ArtifactFormat
    pages: int
    defects: list[Defect]
    page_stats: list[PageStats] = field(default_factory=list)
    elapsed_ms: int = 0
    truncated: bool = False

    @property
    def summary(self) -> dict[str, int]:
        errors = sum(1 for d in self.defects if d.severity == "error")
        warnings = sum(1 for d in self.defects if d.severity == "warning")
        info = sum(1 for d in self.defects if d.severity == "info")
        return {
            "total": len(self.defects),
            "errors": errors,
            "warnings": warnings,
            "info": info,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "pass": self.passed,
            "artifact": self.artifact,
            "format": self.format,
            "pages": self.pages,
            "summary": self.summary,
            "defects": [d.to_dict() for d in self.defects],
            "page_stats": [ps.to_dict() for ps in self.page_stats],
            "elapsed_ms": self.elapsed_ms,
            "truncated": self.truncated,
        }


def _defect_sort_key(defect: Defect) -> tuple[int, int, str, float, float, str]:
    y0 = defect.bbox.y0 if defect.bbox is not None else 0.0
    x0 = defect.bbox.x0 if defect.bbox is not None else 0.0
    return (
        defect.page,
        SEVERITY_RANK.get(defect.severity, 99),
        defect.rule,
        round(y0, 2),
        round(x0, 2),
        defect.message,
    )


def finalize_result(
    artifact: str,
    fmt: ArtifactFormat,
    pages: int,
    defects: Iterable[Defect],
    page_stats: list[PageStats],
    config: LintConfig,
    elapsed_ms: int,
) -> LintResult:
    """Filter, sort, cap, count per-page defects, and compute pass/fail status."""
    filtered = [d for d in defects if config.rule_enabled(d.rule)]
    filtered.sort(key=_defect_sort_key)

    max_defects = max(0, config.max_defects)
    truncated = len(filtered) > max_defects
    kept = filtered[:max_defects]

    counts_by_page: dict[int, int] = {}
    for defect in kept:
        counts_by_page[defect.page] = counts_by_page.get(defect.page, 0) + 1
    for ps in page_stats:
        ps.defect_count = counts_by_page.get(ps.page, 0)

    if config.fail_on == "warning":
        passed = not any(d.severity in ("error", "warning") for d in kept)
    else:
        passed = not any(d.severity == "error" for d in kept)

    return LintResult(
        passed=passed,
        artifact=artifact,
        format=fmt,
        pages=pages,
        defects=kept,
        page_stats=page_stats,
        elapsed_ms=max(0, int(elapsed_ms)),
        truncated=truncated,
    )
