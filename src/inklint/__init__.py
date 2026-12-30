"""inklint: visual-geometry and pagination linter for PDFs, SVGs, and Matplotlib figures."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from inklint.models import BBox, Defect, LintConfig, LintResult, PageStats
from inklint.rules import RULES, RuleInfo, list_rules

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "BBox",
    "Defect",
    "LintConfig",
    "LintResult",
    "PageStats",
    "RULES",
    "RuleInfo",
    "list_rules",
    "lint_pdf",
    "lint_svg",
    "lint_figure",
    "lint_file",
    "inspect_pdf",
    "inspect_svg",
    "inspect_file",
]


def lint_pdf(path: str | Path, config: LintConfig | None = None) -> LintResult:
    """Lint a compiled PDF file for visual-geometry and pagination defects."""
    from inklint.pdf_linter import lint_pdf as _lint_pdf

    return _lint_pdf(path, config=config)


def lint_svg(path: str | Path, config: LintConfig | None = None) -> LintResult:
    """Lint an SVG file for clipping, text overlaps, collisions, and contrast defects."""
    from inklint.svg_linter import lint_svg as _lint_svg

    return _lint_svg(path, config=config)


def lint_figure(fig: Any, config: LintConfig | None = None) -> LintResult:
    """Lint an in-memory Matplotlib Figure for text overlaps, clipping, and legend collisions."""
    from inklint.mpl_linter import lint_figure as _lint_figure

    return _lint_figure(fig, config=config)


def lint_file(path: str | Path, config: LintConfig | None = None) -> LintResult:
    """Dispatch linting based on file extension (.pdf or .svg)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        return lint_pdf(p, config=config)
    if suffix == ".svg":
        return lint_svg(p, config=config)
    raise ValueError(
        f"Unsupported file format {suffix!r} for {p}. Expected '.pdf' or '.svg'."
    )


def inspect_pdf(path: str | Path, page: int | None = None) -> dict[str, Any]:
    """Return compact structural & typography metadata for a PDF document."""
    from inklint.pdf_linter import inspect_pdf as _inspect_pdf

    return _inspect_pdf(path, page=page)


def inspect_svg(path: str | Path) -> dict[str, Any]:
    """Return compact structural metadata for an SVG file."""
    from inklint.svg_linter import inspect_svg as _inspect_svg

    return _inspect_svg(path)


def inspect_file(path: str | Path, page: int | None = None) -> dict[str, Any]:
    """Dispatch structural inspection based on file extension (.pdf or .svg)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        return inspect_pdf(p, page=page)
    if suffix == ".svg":
        return inspect_svg(p)
    raise ValueError(
        f"Unsupported file format {suffix!r} for {p}. Expected '.pdf' or '.svg'."
    )
