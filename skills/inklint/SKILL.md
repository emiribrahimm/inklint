---
name: inklint
description: >-
  Deterministic visual layout QA and anti-slop linter for generated PDF, SVG,
  and Matplotlib outputs. Use IMMEDIATELY after generating, editing, or
  exporting any .pdf, .svg, or Matplotlib figure (savefig, WeasyPrint,
  Playwright/Chrome print-to-PDF, Typst, LaTeX, ReportLab, SVG diagrams/charts)
  and whenever the user asks to check visual layout, fix overlapping text or
  labels, clipped margins, orphan headings, sparse trailing pages, empty
  whitespace voids, low-contrast or tiny text, legend-data collisions, or a
  document that "looks like AI slop".
---

# inklint — Deterministic Visual QA for PDF, SVG & Matplotlib

Never hand a generated PDF, SVG, or Matplotlib figure to the user without running a deterministic layout check first. `inklint` inspects actual glyph bounding boxes, margins, contrast, page fill, and vector geometry in milliseconds — catching layout bugs without burning vision tokens on every page.

## Standard 3-Step QA Loop

### 1. Run `inklint` immediately after generating the artifact

**For PDF or SVG files** (zero-install via `uvx`):

```bash
uvx inklint check output.pdf --json --crops /tmp/inklint-qa
```

**For Matplotlib figures** (in Python, before or alongside `fig.savefig()`):

```python
import json
import inklint

report = inklint.lint_figure(fig)
if not report.passed:
    print(json.dumps(report.to_dict(), indent=2))
```

### 2. Fix every defect using the exact JSON output

Read the JSON `defects` list first. Each defect gives `rule`, `severity`, `page`, `bbox`, `message`, and an actionable `hint`.

- Apply the geometry/CSS/Typst/Matplotlib fix directly from the JSON `hint` and `bbox`.
- **Only open a cropped PNG from `/tmp/inklint-qa/`** when a defect's spatial cause is genuinely ambiguous — avoid loading full-page renders into vision context unless needed.
- Use `uvx inklint inspect output.pdf --json` to inspect page dimensions, margins, font sizes, and ink fill ratios when debugging pagination.

### 3. Re-run until clean

```bash
uvx inklint check output.pdf --json
```

Repeat step 2 until `"pass": true` (zero `error`-severity defects, and zero `warning` defects when `--strict` is appropriate).

## CLI Quick Reference

```bash
# Check one or more PDF/SVG files with JSON output and optional defect crops
uvx inklint check report.pdf diagram.svg --json --crops /tmp/inklint-qa

# Fail on warnings too, filter rules, select pages, or adjust margin threshold
uvx inklint check report.pdf --json --strict --pages 1,3-5 --min-margin 18
uvx inklint check report.pdf --json --ignore tiny-text --max-defects 20
uvx inklint check report.pdf --json --only text-overlap,edge-clipping

# Inspect layout telemetry (page boxes, fonts, fill ratios, element counts)
uvx inklint inspect report.pdf --page 1 --json

# List all built-in rules (filter by pdf, svg, or matplotlib)
uvx inklint rules --format pdf --json
```

## Rule-to-Fix Reference

| Rule ID | Format | Typical Fix |
| :--- | :--- | :--- |
| `text-overlap` | PDF | Increase line-height/padding, shorten labels, or remove fixed heights/negative margins. |
| `edge-clipping` | PDF | Widen `@page` / page margins (`>= 36pt` / `18mm`) or wrap wide tables/code blocks. |
| `orphan-heading` | PDF | Add `break-after: avoid` (CSS) or `#show heading: set block(sticky: true)` (Typst). |
| `sparse-trailing-page` | PDF | Tighten vertical spacing slightly, adjust margins/font by `0.5pt`, or rebalance breaks. |
| `excessive-whitespace-void` | PDF | Remove `break-inside: avoid` from large sections/tables; keep it on small cards only. |
| `low-contrast-text` | PDF | Darken text to `#111827` (body) or `#4b5563` (muted); ensure `>= 4.5:1` contrast ratio. |
| `tiny-text` | PDF | Raise footnotes/labels to at least `7pt`–`8pt` and body copy to `10pt`–`11pt`. |
| `svg-missing-viewbox` | SVG | Add an explicit `viewBox="0 0 <w> <h>"` matching the canvas bounds. |
| `svg-viewbox-clipping` | SVG | Expand `viewBox` padding or shift overflowing shapes/text inside the canvas bounds. |
| `svg-text-overlap` | SVG | Reposition colliding `<text>` labels, wrap long labels, or increase node spacing. |
| `svg-text-shape-collision` | SVG | Offset labels from lines/boxes or widen container rects to fit rendered text width. |
| `svg-low-contrast` | SVG | Increase fill/stroke contrast against background or container fill (`>= 4.5:1`). |
| `mpl-text-overlap` | Matplotlib | Rotate tick labels (`ha="right"`), thin ticks, shorten annotations, or increase `figsize`. |
| `mpl-canvas-clipping` | Matplotlib | Use `constrained_layout=True` and save with `bbox_inches="tight", pad_inches=0.15`. |
| `mpl-legend-data-overlap` | Matplotlib | Move legend outside axes (`bbox_to_anchor=(1.02, 1)`) or place in clear data quadrant. |

## Anti-Slop Print Checklist

Before accepting any generated document or chart, verify:

1. **Generous margins**: At least `18pt` (`0.25in`) minimum safe margin (`18mm`–`22mm` / `51pt+` preferred for editorial reports) on every side.
2. **No orphan headings**: Every heading stays bound to the paragraph or table below it.
3. **No giant voids**: Never put `break-inside: avoid` on tall multi-paragraph containers or long tables.
4. **Repeating table headers**: Multi-page tables repeat `<thead>` cleanly on continuation pages.
5. **High-contrast editorial palette**: Dark neutral ink (`#111827`) on white; avoid washed-out gray text (`#9ca3af`) and gratuitous neon gradients or heavy drop-shadow boxes.
6. **Balanced final page**: Avoid leaving 2–4 stray lines alone on the last page.

For copy-paste-ready CSS `@page`, Typst, Matplotlib, and SVG anti-slop templates, read [`references/anti-slop-print-guide.md`](references/anti-slop-print-guide.md).
