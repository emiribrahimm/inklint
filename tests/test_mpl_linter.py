"""Tests for the Matplotlib visual-geometry linting engine."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import pytest
from matplotlib.figure import Figure
from PIL import Image

from inklint.models import LintConfig
from inklint.mpl_linter import lint_figure


def test_clean_matplotlib_line_figure_passes_zero_defects() -> None:
    fig, ax = plt.subplots(figsize=(6.5, 4.2), dpi=100, layout="constrained")
    try:
        x = [1, 2, 3, 4, 5]
        ax.plot(x, [10, 14, 19, 25, 32], marker="o", label="Revenue")
        ax.set_ylim(0, 45)
        ax.set_title("Quarterly Revenue Growth")
        ax.set_xlabel("Quarter")
        ax.set_ylabel("USD (Millions)")
        ax.legend(loc="upper left")

        result = lint_figure(fig)
        assert result.passed is True
        assert result.format == "matplotlib"
        assert result.pages == 1
        assert result.defects == []
        assert len(result.page_stats) == 1
        assert result.page_stats[0].text_blocks > 0
    finally:
        plt.close(fig)


def test_clean_matplotlib_bar_figure_with_outside_legend_passes() -> None:
    fig, ax = plt.subplots(figsize=(7.0, 4.2), dpi=100, layout="constrained")
    try:
        cats = ["Q1", "Q2", "Q3", "Q4"]
        ax.bar(cats, [22, 35, 28, 41], label="Actuals", color="#2563eb")
        ax.set_title("Quarterly Actuals")
        ax.set_ylabel("Units")
        ax.legend(bbox_to_anchor=(1.02, 1.0), loc="upper left")

        result = lint_figure(fig)
        assert result.passed is True
        assert result.defects == []
    finally:
        plt.close(fig)


def test_mpl_text_overlap_crowded_xticks_and_crop(tmp_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(4.2, 3.2), dpi=100)
    try:
        labels = [f"Category-Long-Label-{i}" for i in range(10)]
        ax.bar(range(len(labels)), [i + 2 for i in range(len(labels))])
        ax.set_xticks(range(len(labels)))
        ax.set_xticklabels(labels)  # Unrotated long labels collide badly

        crop_dir = tmp_path / "crops"
        result = lint_figure(fig, config=LintConfig(crop_dir=crop_dir))
        assert result.passed is False
        overlaps = [d for d in result.defects if d.rule == "mpl-text-overlap"]
        assert len(overlaps) >= 1
        assert overlaps[0].severity == "error"
        assert overlaps[0].metrics["iom"] > 0.1
        assert overlaps[0].crop is not None
        crop_path = Path(overlaps[0].crop)
        assert crop_path.exists()
        with Image.open(crop_path) as im:
            assert im.width > 20 and im.height > 20
    finally:
        plt.close(fig)


def test_mpl_text_overlap_colliding_annotations() -> None:
    fig, ax = plt.subplots(figsize=(6.0, 4.0), dpi=100, layout="constrained")
    try:
        ax.plot([0, 1, 2], [0, 1, 2])
        ax.annotate("Peak Value A", xy=(1.0, 1.0), xytext=(1.0, 1.2), fontsize=12)
        ax.annotate("Peak Value B", xy=(1.0, 1.0), xytext=(1.05, 1.2), fontsize=12)

        result = lint_figure(fig)
        assert result.passed is False
        overlaps = [d for d in result.defects if d.rule == "mpl-text-overlap"]
        assert len(overlaps) >= 1
        assert any("Peak Value A" in d.message and "Peak Value B" in d.message for d in overlaps)
    finally:
        plt.close(fig)


def test_mpl_canvas_clipping_and_crop(tmp_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(4.0, 3.0), dpi=100)
    try:
        fig.subplots_adjust(left=0.04, top=0.96, right=0.96, bottom=0.08)
        ax.plot([1, 2, 3], [1000, 2000, 3000])
        ax.set_ylabel("Very Large Clipped Left Axis Label", fontsize=16)
        ax.set_title("Title Pushed Beyond Top Canvas Edge", fontsize=18, pad=18)

        crop_dir = tmp_path / "crops"
        result = lint_figure(fig, config=LintConfig(crop_dir=crop_dir))
        assert result.passed is False
        clips = [d for d in result.defects if d.rule == "mpl-canvas-clipping"]
        assert len(clips) >= 1
        assert clips[0].severity == "error"
        assert "constrained" in clips[0].hint
        assert "bbox_inches='tight'" in clips[0].hint
        assert clips[0].crop is not None and Path(clips[0].crop).exists()
    finally:
        plt.close(fig)


def test_mpl_legend_data_overlap_line_and_crop(tmp_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(6.0, 4.0), dpi=100, layout="constrained")
    try:
        x = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        y = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]
        ax.plot(x, y, linewidth=2.5, label="Primary Trend Line")
        ax.plot(x, [10 - v for v in y], linewidth=2.5, label="Inverse Trend Line")
        ax.legend(loc="center")  # Sits right on top of the crossing lines

        crop_dir = tmp_path / "crops"
        result = lint_figure(fig, config=LintConfig(crop_dir=crop_dir))
        leg_defects = [d for d in result.defects if d.rule == "mpl-legend-data-overlap"]
        assert len(leg_defects) == 1
        d = leg_defects[0]
        assert d.severity == "warning"
        assert d.metrics["covered_points"] >= 3
        assert "bbox_to_anchor" in d.hint
        assert d.crop is not None and Path(d.crop).exists()
    finally:
        plt.close(fig)


def test_mpl_legend_data_overlap_bars() -> None:
    fig, ax = plt.subplots(figsize=(6.0, 4.0), dpi=100, layout="constrained")
    try:
        xs = ["A", "B", "C", "D", "E"]
        ax.bar(xs, [90, 95, 92, 96, 94], label="Tall Series")
        ax.set_ylim(0, 100)
        ax.legend(loc="upper center")  # Sits right across the tall bar tops

        result = lint_figure(fig)
        leg_defects = [d for d in result.defects if d.rule == "mpl-legend-data-overlap"]
        assert len(leg_defects) == 1
        assert leg_defects[0].metrics["covered_bars"] >= 1
    finally:
        plt.close(fig)


def test_clean_matplotlib_multi_subplot_passes() -> None:
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(8.5, 4.0), dpi=100, layout="constrained")
    try:
        fig.suptitle("Multi-Panel Report")
        ax1.plot([1, 2, 3, 4], [2, 3, 5, 8], label="Train")
        ax1.set_title("Panel A")
        ax1.set_xlabel("Epoch")
        ax1.set_ylabel("Score")
        ax1.legend(loc="upper left")

        ax2.scatter([1, 2, 3, 4], [1, 2, 1.5, 2.5], label="Samples")
        ax2.set_ylim(0, 6)
        ax2.set_title("Panel B")
        ax2.set_xlabel("Trial")
        ax2.legend(loc="upper left")

        result = lint_figure(fig)
        assert result.passed is True
        assert result.defects == []
    finally:
        plt.close(fig)


def test_mpl_text_overlap_suptitle_and_title() -> None:
    fig, ax = plt.subplots(figsize=(5.5, 3.5), dpi=100)
    try:
        fig.subplots_adjust(top=0.90)
        fig.suptitle("Main Report Header", y=0.93, fontsize=16)
        ax.set_title("Colliding Axes Title", pad=6, fontsize=14)
        ax.plot([1, 2, 3], [1, 2, 3])

        result = lint_figure(fig)
        assert result.passed is False
        overlaps = [d for d in result.defects if d.rule == "mpl-text-overlap"]
        assert any("suptitle" in d.message and "title" in d.message for d in overlaps)
    finally:
        plt.close(fig)


def test_mpl_legend_data_overlap_scatter() -> None:
    fig, ax = plt.subplots(figsize=(6.0, 4.0), dpi=100, layout="constrained")
    try:
        xs = [float(i) for i in range(25)]
        ys = [5.0 + (i % 3) * 0.2 for i in range(25)]
        ax.scatter(xs, ys, label="Cluster Points")
        ax.set_ylim(0, 10)
        ax.legend(loc="center")

        result = lint_figure(fig)
        leg_defects = [d for d in result.defects if d.rule == "mpl-legend-data-overlap"]
        assert len(leg_defects) == 1
        assert leg_defects[0].metrics["covered_points"] >= 3
    finally:
        plt.close(fig)


def test_mpl_canvasless_figure_and_invalid_type() -> None:
    fig = Figure(figsize=(5.0, 3.5), dpi=100, layout="constrained")
    ax = fig.add_subplot(111)
    ax.plot([1, 2, 3], [1, 4, 2])
    ax.set_title("Canvasless Figure")

    result = lint_figure(fig)
    assert result.passed is True
    assert result.defects == []

    with pytest.raises(TypeError):
        lint_figure("not a figure")
