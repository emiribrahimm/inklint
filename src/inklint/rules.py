"""Canonical rule registry and metadata for inklint."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from inklint.models import ArtifactFormat, Severity


@dataclass(frozen=True, slots=True)
class RuleInfo:
    """Static metadata describing a single inklint rule."""

    id: str
    format: ArtifactFormat
    default_severity: Severity
    description: str
    hint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "format": self.format,
            "severity": self.default_severity,
            "description": self.description,
            "hint": self.hint,
        }


_RULE_LIST: tuple[RuleInfo, ...] = (
    # --- PDF rules ---
    RuleInfo(
        id="text-overlap",
        format="pdf",
        default_severity="error",
        description="Two distinct text spans overlap visually on the same PDF page.",
        hint=(
            "Increase line-height, widen columns/containers, or avoid absolute positioning "
            "that places text spans on top of each other."
        ),
    ),
    RuleInfo(
        id="edge-clipping",
        format="pdf",
        default_severity="error",
        description=(
            "Text or foreground content extends outside the page box or encroaches "
            "inside the minimum safe page margin."
        ),
        hint=(
            "Increase page margins (@page margin), wrap long words/URLs "
            "(overflow-wrap: anywhere), or constrain wide tables/elements to 100% width."
        ),
    ),
    RuleInfo(
        id="orphan-heading",
        format="pdf",
        default_severity="warning",
        description=(
            "A heading sits stranded near the bottom of a page with no body content "
            "following it on that page."
        ),
        hint=(
            "Add CSS 'break-after: avoid; page-break-after: avoid;' (HTML/WeasyPrint) "
            "or '#show heading: set block(sticky: true)' (Typst)."
        ),
    ),
    RuleInfo(
        id="sparse-trailing-page",
        format="pdf",
        default_severity="warning",
        description=(
            "The final page of a multi-page document contains very little content, "
            "leaving a mostly blank trailing page."
        ),
        hint=(
            "Tighten margins, line-height, or spacing slightly to avoid a mostly-empty "
            "trailing page."
        ),
    ),
    RuleInfo(
        id="excessive-whitespace-void",
        format="pdf",
        default_severity="warning",
        description=(
            "An interior page contains an unusually large contiguous vertical blank void, "
            "often caused by an unbreakable block or table jumping to the next page."
        ),
        hint=(
            "A large unbreakable block/table was likely pushed to the next page; "
            "allow row splitting or reduce block height."
        ),
    ),
    RuleInfo(
        id="low-contrast-text",
        format="pdf",
        default_severity="warning",
        description=(
            "Rendered text foreground color does not meet WCAG 2.1 contrast thresholds "
            "against its actual rendered background."
        ),
        hint=(
            "Darken text ink or lighten the background fill to achieve at least 4.5:1 "
            "contrast (3.0:1 for >=14pt large text)."
        ),
    ),
    RuleInfo(
        id="tiny-text",
        format="pdf",
        default_severity="warning",
        description="Readable body text is rendered smaller than the minimum legible font size.",
        hint="Increase font size to at least 8pt (or 6.5pt minimum for dense footnotes/tables).",
    ),
    # --- SVG rules ---
    RuleInfo(
        id="svg-missing-viewbox",
        format="svg",
        default_severity="warning",
        description="Root <svg> element is missing a valid viewBox attribute.",
        hint="Add an explicit viewBox='0 0 <width> <height>' attribute on the root <svg>.",
    ),
    RuleInfo(
        id="svg-viewbox-clipping",
        format="svg",
        default_severity="error",
        description="Rendered SVG strokes, shapes, or text extend outside the declared viewBox.",
        hint=(
            "Expand viewBox or add padding/margin so clipped labels and paths "
            "fit inside the canvas."
        ),
    ),
    RuleInfo(
        id="svg-text-overlap",
        format="svg",
        default_severity="error",
        description="Two rendered <text> elements overlap in pixel space.",
        hint="Reposition colliding labels, shorten text, or increase spacing between nodes.",
    ),
    RuleInfo(
        id="svg-text-shape-collision",
        format="svg",
        default_severity="warning",
        description="An unrelated stroke, line, or data path cuts directly across rendered text.",
        hint=(
            "Offset the label away from strokes/lines or add a solid background halo "
            "behind the text."
        ),
    ),
    RuleInfo(
        id="svg-low-contrast",
        format="svg",
        default_severity="warning",
        description=(
            "Rendered SVG <text> fails WCAG 2.1 contrast ratio against its rendered background."
        ),
        hint=(
            "Adjust text fill or background color so contrast reaches >=4.5:1 "
            "(>=3.0:1 for large text)."
        ),
    ),
    # --- Matplotlib rules ---
    RuleInfo(
        id="mpl-text-overlap",
        format="matplotlib",
        default_severity="error",
        description="Two visible Matplotlib text artists have overlapping rendered bounding boxes.",
        hint=(
            "Enable constrained layout, rotate/thin tick labels, adjust annotation offsets, "
            "or increase figure size."
        ),
    ),
    RuleInfo(
        id="mpl-canvas-clipping",
        format="matplotlib",
        default_severity="error",
        description="A visible text artist or legend extends outside the Matplotlib figure canvas.",
        hint=(
            "Enable fig.set_layout_engine('constrained') or save with "
            "fig.savefig(..., bbox_inches='tight')."
        ),
    ),
    RuleInfo(
        id="mpl-legend-data-overlap",
        format="matplotlib",
        default_severity="warning",
        description="An axes legend covers plotted data points, lines, or bars.",
        hint=(
            "Move legend outside the axes (e.g., bbox_to_anchor=(1.02, 1), loc='upper left') "
            "or use loc='best' with expanded y-limits."
        ),
    ),
)

RULES: dict[str, RuleInfo] = {rule.id: rule for rule in _RULE_LIST}


def list_rules(fmt: str | None = None) -> list[RuleInfo]:
    """Return canonical rules, optionally filtered by format ('pdf', 'svg', 'matplotlib')."""
    if fmt is None:
        return list(_RULE_LIST)
    return [r for r in _RULE_LIST if r.format == fmt]
