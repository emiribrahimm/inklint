# Anti-Slop Print, SVG & Chart Templates

Copy-paste-ready defaults engineered to produce crisp, editorial-grade documents and pass `inklint check --strict` on the first try.

---

## 1. HTML / CSS `@page` (WeasyPrint, Playwright, Headless Chrome)

AI-generated PDFs frequently fail with clipped edges, orphan headings, giant mid-page voids (caused by putting `break-inside: avoid` on whole sections), washed-out gray body text, and gaudy boxed cards. Use this monochrome editorial baseline instead:

```css
@page {
  size: letter; /* or A4 */
  margin: 20mm 18mm 22mm 18mm; /* >= 51pt; safely clears edge-clipping */

  @top-left {
    content: string(doc-title);
    font-family: "Inter", "Helvetica Neue", Arial, sans-serif;
    font-size: 8pt;
    color: #4b5563; /* >= 7:1 contrast on white */
  }

  @bottom-right {
    content: "Page " counter(page) " of " counter(pages);
    font-family: "Inter", "Helvetica Neue", Arial, sans-serif;
    font-size: 8pt;
    color: #4b5563;
  }
}

@page :first {
  @top-left { content: none; }
}

* {
  box-sizing: border-box;
}

body {
  font-family: "Inter", "Helvetica Neue", Arial, sans-serif;
  font-size: 10.5pt;
  line-height: 1.48;
  color: #111827; /* Crisp charcoal, never #6b7280/#9ca3af for body */
  background: #ffffff;
  margin: 0;
}

/* Prevent orphan headings */
h1, h2, h3, h4 {
  color: #030712;
  line-height: 1.22;
  break-after: avoid;
  page-break-after: avoid;
  margin-top: 1.4em;
  margin-bottom: 0.45em;
}

h1 { font-size: 20pt; margin-top: 0; string-set: doc-title content(); }
h2 { font-size: 13.5pt; border-bottom: 0.75pt solid #d1d5db; padding-bottom: 3pt; }
h3 { font-size: 11pt; }

p {
  margin: 0 0 0.75em 0;
  orphans: 3;
  widows: 3;
}

/* Keep ONLY small atomic callouts together — NEVER whole sections! */
.callout,
.kpi-card,
figure {
  break-inside: avoid;
  page-break-inside: avoid;
}

.callout {
  border-left: 2.5pt solid #111827;
  background: #f9fafb;
  padding: 9pt 12pt;
  margin: 12pt 0;
}

/* Multi-page tables that break cleanly without giant whitespace voids */
table {
  width: 100%;
  border-collapse: collapse;
  margin: 12pt 0;
  font-size: 9.2pt;
  table-layout: fixed;
  word-wrap: break-word;
}

thead {
  display: table-header-group; /* Repeats header on every continuation page */
}

tr {
  break-inside: avoid;
  page-break-inside: avoid;
}

th, td {
  text-align: left;
  padding: 5.5pt 7pt;
  border-bottom: 0.5pt solid #e5e7eb;
  vertical-align: top;
}

th {
  font-weight: 600;
  color: #111827;
  border-bottom: 1.2pt solid #111827;
}

pre, code {
  font-family: "JetBrains Mono", "SFMono-Regular", Menlo, monospace;
  font-size: 8.5pt;
  white-space: pre-wrap;
  overflow-wrap: anywhere; /* Prevents horizontal edge-clipping */
}
```

### Fixing `sparse-trailing-page` in HTML/CSS
If the last page has only a few trailing lines:
1. Reduce body `line-height` from `1.48` to `1.42` or paragraph bottom margin from `0.75em` to `0.6em`.
2. Trim top/bottom `@page` margin by `2mm` (still keeping `>= 16mm` / `45pt`).
3. Remove unnecessary manual `break-before: page` rules.

---

## 2. Typst Editorial Print Template

Typst gives deterministic pagination and clean micro-typography. Use `sticky: true` on headings so `orphan-heading` never triggers:

```typst
#set page(
  paper: "us-letter", // or "a4"
  margin: (top: 20mm, bottom: 22mm, x: 18mm),
  footer: context align(right)[
    #set text(size: 8pt, fill: rgb("#4b5563"))
    Page #counter(page).display("1 of 1", both: true)
  ],
)

#set text(
  font: ("Inter", "Helvetica Neue", "Liberation Sans"),
  size: 10.5pt,
  fill: rgb("#111827"),
)

#set par(
  leading: 0.65em,
  spacing: 0.9em,
  justify: false,
)

// Prevent orphan headings deterministically
#show heading: set block(sticky: true, above: 1.4em, below: 0.6em)
#show heading.where(level: 1): set text(size: 20pt, weight: "bold", fill: rgb("#030712"))
#show heading.where(level: 2): it => {
  block(sticky: true, above: 1.5em, below: 0.6em)[
    #text(size: 13.5pt, weight: "semibold", fill: rgb("#030712"), it.body)
    #v(-4pt)
    #line(length: 100%, stroke: 0.6pt + rgb("#d1d5db"))
  ]
}

// Atomic callout (small blocks only; never wrap multi-page sections in breakable: false)
#let callout(body) = block(
  breakable: false,
  width: 100%,
  inset: (left: 11pt, rest: 9pt),
  fill: rgb("#f9fafb"),
  stroke: (left: 2.5pt + rgb("#111827")),
  body,
)

// Repeating table headers across page breaks
#table(
  columns: (1fr, 2fr, auto),
  stroke: (x: none, y: 0.5pt + rgb("#e5e7eb")),
  inset: 6pt,
  table.header(
    [*Metric*], [*Description*], [*Value*],
  ),
  [Latency p95], [End-to-end deterministic lint pass], [42 ms],
)
```

---

## 3. Matplotlib Publication-Ready Template

Matplotlib's defaults frequently trigger `mpl-canvas-clipping` (titles/ticks cut off), `mpl-text-overlap` (crowded x-tick labels), and `mpl-legend-data-overlap` (legend dropped onto plotted lines). Use `constrained_layout=True`, legible typography, and `inklint.lint_figure(fig)`:

```python
import json
import matplotlib.pyplot as plt
import inklint

plt.rcParams.update({
    "font.family": "sans-serif",
    "font.size": 10,
    "axes.titlesize": 13,
    "axes.titleweight": "bold",
    "axes.labelsize": 10.5,
    "xtick.labelsize": 9,
    "ytick.labelsize": 9,
    "legend.fontsize": 9,
    "axes.edgecolor": "#374151",
    "axes.linewidth": 0.8,
    "text.color": "#111827",
    "axes.labelcolor": "#111827",
    "xtick.color": "#374151",
    "ytick.color": "#374151",
})

fig, ax = plt.subplots(figsize=(7.5, 4.4), dpi=300, constrained_layout=True)

# Plot data ...
ax.plot(x, y_a, label="Baseline", color="#111827", linewidth=2.0)
ax.plot(x, y_b, label="Optimized", color="#2563eb", linewidth=2.0)

# Clean framing: remove top/right spines, subtle horizontal grid
ax.spines["top"].set_visible(False)
ax.spines["right"].set_visible(False)
ax.grid(axis="y", color="#e5e7eb", linewidth=0.7)
ax.set_axisbelow(True)

ax.set_title("Deterministic Layout QA Latency", loc="left", pad=10)
ax.set_xlabel("Document Pages")
ax.set_ylabel("Check Duration (ms)")

# Place legend outside the plot area so it never overlaps data series
ax.legend(
    frameon=False,
    loc="upper left",
    bbox_to_anchor=(0.0, 1.02),
    ncol=2,
)

# Rotate dense categorical x-labels cleanly if needed:
# ax.tick_params(axis="x", labelrotation=30)
# for label in ax.get_xticklabels():
#     label.set_horizontalalignment("right")

# Lint the figure deterministically before saving
report = inklint.lint_figure(fig)
if not report.passed:
    print(json.dumps(report.to_dict(), indent=2))

fig.savefig("chart.pdf", bbox_inches="tight", pad_inches=0.15)
fig.savefig("chart.svg", bbox_inches="tight", pad_inches=0.15)
plt.close(fig)
```

---

## 4. SVG Diagram Hygiene Checklist

When generating standalone SVGs (architecture diagrams, flowcharts, badges, plots):

1. **Always include an explicit `viewBox`**: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 420" width="800" height="420">`.
2. **Reserve outer padding**: Keep all shapes and `<text>` at least `16px` inside the `viewBox` edges (`svg-viewbox-clipping`).
3. **Size boxes for real text width**: Estimate at least `0.62 × font_size × len(text) + 24px` horizontal padding inside rounded rectangles (`svg-text-shape-collision`).
4. **Prevent text collisions**: Separate stacked `<text>` rows by at least `1.35 × font_size` (`svg-text-overlap`).
5. **Maintain accessible contrast**: Use dark fills (`#111827`) on light backgrounds (`#ffffff` / `#f9fafb`) or `#ffffff` on dark fills (`#111827` / `#1d4ed8`) for `>= 4.5:1` contrast (`svg-low-contrast`).
