<!-- mcp-name: io.github.emiribrahimm/inklint -->

# inklint

**Deterministic visual layout QA linter for PDF, SVG, and Matplotlib outputs.**

Stop shipping AI-generated documents with overlapping labels, clipped margins, orphan headings, giant whitespace voids, and washed-out text — without burning vision tokens inspecting every page.

---

## Why `inklint`?

Coding agents are great at generating HTML/CSS (WeasyPrint, Playwright/Chrome), Typst, LaTeX, SVG diagrams, and Matplotlib figures — and terrible at noticing when the rendered output looks broken. Converting every page to a PNG and asking a VLM to squint at it is slow, expensive, and misses subtle geometry defects.

`inklint` inspects actual glyph bounding boxes, page margins, vector geometry, contrast ratios, and ink distribution deterministically in milliseconds:

- **Zero-install CLI (`uvx inklint`)**: Structured JSON output with exact page numbers, bounding boxes, and actionable fix hints.
- **Targeted defect crops (`--crops DIR`)**: Saves tight PNG crops *only* around flagged defects so agents use vision selectively when needed.
- **Python & Matplotlib native**: Lint figures in-memory (`inklint.lint_figure(fig)`) before saving.
- **Multi-surface AI distribution**: Ships as a `uvx` CLI, Python library, AAIF Agent Skill (`SKILL.md`), Claude Code & Cursor Plugin, and optional 3-tool MCP server (`inklint[mcp]`).
- **Supply-chain clean**: Pure Python wheel on PyPI with zero curl/bash install scripts or hidden setup hooks.

---

## Before & After (JSON Output)

Run `inklint` on a freshly generated PDF:

```bash
uvx inklint check quarterly-report.pdf --json --crops /tmp/inklint-qa
```

**Before fixing defects** (exit code `1`):

```json
{
  "pass": false,
  "artifact": "quarterly-report.pdf",
  "format": "pdf",
  "pages": 4,
  "summary": {
    "total": 3,
    "errors": 1,
    "warnings": 2,
    "info": 0
  },
  "defects": [
    {
      "rule": "edge-clipping",
      "severity": "error",
      "page": 2,
      "message": "Text extends past the right margin (margin < 18.0pt).",
      "hint": "Increase page margins (@page margin), wrap long words/URLs (overflow-wrap: anywhere), or constrain wide tables/elements to 100% width.",
      "bbox": [584.2, 214.0, 618.5, 226.4],
      "crop": "/tmp/inklint-qa/p2_1_edge-clipping.png"
    },
    {
      "rule": "orphan-heading",
      "severity": "warning",
      "page": 3,
      "message": "Heading sits stranded near the bottom of page 3 with no following body content.",
      "hint": "Add CSS 'break-after: avoid; page-break-after: avoid;' (HTML/WeasyPrint) or '#show heading: set block(sticky: true)' (Typst).",
      "bbox": [54.0, 728.4, 241.0, 744.2]
    },
    {
      "rule": "sparse-trailing-page",
      "severity": "warning",
      "page": 4,
      "message": "Final page contains very little content (fill_ratio=0.058).",
      "hint": "Tighten margins, line-height, or spacing slightly to avoid a mostly-empty trailing page.",
      "bbox": [54.0, 54.0, 558.0, 96.0]
    }
  ],
  "page_stats": [
    {
      "page": 1,
      "width": 612.0,
      "height": 792.0,
      "text_blocks": 14,
      "fill_ratio": 0.642,
      "max_vertical_void_ratio": 0.11,
      "defect_count": 0
    }
  ],
  "elapsed_ms": 38,
  "truncated": false
}
```

**After applying the JSON hints** (exit code `0`):

```json
{
  "pass": true,
  "artifact": "quarterly-report.pdf",
  "format": "pdf",
  "pages": 3,
  "summary": {
    "total": 0,
    "errors": 0,
    "warnings": 0,
    "info": 0
  },
  "defects": [],
  "page_stats": [
    {
      "page": 1,
      "width": 612.0,
      "height": 792.0,
      "text_blocks": 15,
      "fill_ratio": 0.685,
      "max_vertical_void_ratio": 0.095,
      "defect_count": 0
    }
  ],
  "elapsed_ms": 31,
  "truncated": false
}
```

---

## Quickstart

### Zero-Install CLI (`uvx`)

```bash
# Lint one or more PDF / SVG files
uvx inklint check report.pdf diagram.svg --json

# Generate tight PNG crops around defects for selective visual inspection
uvx inklint check report.pdf --json --crops /tmp/inklint-qa

# Strict mode (fail on warnings too), rule filtering, page selection, custom margin
uvx inklint check report.pdf --json --strict --pages 1,3-5 --min-margin 18
uvx inklint check report.pdf --json --ignore tiny-text --max-defects 25
uvx inklint check report.pdf --json --only text-overlap,edge-clipping

# Inspect document layout metrics (dimensions, fonts, margins, fill ratios)
uvx inklint inspect report.pdf --page 1 --json

# List all built-in rules
uvx inklint rules --json
uvx inklint rules --format pdf --json
```

### Python API & Matplotlib

Install as a library when integrating into notebooks, test suites, or chart pipelines:

```bash
uv add inklint
# or: pip install inklint
# with Matplotlib support: pip install "inklint[matplotlib]"
```

```python
import json
from pathlib import Path
import matplotlib.pyplot as plt
import inklint

fig, ax = plt.subplots(figsize=(7.5, 4.4), constrained_layout=True)
ax.plot([1, 2, 3, 4], [10, 22, 18, 31], label="Throughput")
ax.set_title("Quarterly Throughput")
ax.legend(loc="upper left")

# Lint the live Matplotlib figure before saving
report = inklint.lint_figure(fig)
assert report.passed, json.dumps(report.to_dict(), indent=2)

fig.savefig("chart.pdf", bbox_inches="tight", pad_inches=0.15)

# Lint or inspect files directly from Python using LintConfig
config = inklint.LintConfig(crop_dir=Path("/tmp/inklint-qa"), min_margin_pt=18.0)
pdf_report = inklint.lint_pdf("report.pdf", config=config)
svg_report = inklint.lint_svg("diagram.svg")
any_report = inklint.lint_file("report.pdf", config=config)

pdf_info = inklint.inspect_pdf("report.pdf")
svg_info = inklint.inspect_svg("diagram.svg")
```

---

## Make AI Agents Invoke `inklint` ~100% of the Time

Benchmarks show that installed skills alone can go uninvoked over half the time unless paired with a short passive reminder. Copy-paste these 3 lines into your repository's **`CLAUDE.md`** or **`AGENTS.md`**:

```markdown
## Visual QA (PDF / SVG / Matplotlib)
- After generating or modifying any `.pdf` or `.svg`, run `uvx inklint check <file> --json --crops /tmp/inklint-qa` and fix all reported defects until `"pass": true`.
- For Matplotlib figures, run `inklint.lint_figure(fig)` before saving and resolve any overlap, clipping, or legend collision defects.
```

---

## Installation Across AI Ecosystems

### 1. PyPI / `uvx` (CLI & Python Library)

```bash
# Run ephemerally with zero global install
uvx inklint check output.pdf --json

# Install permanently into a project
uv add inklint
# Optional extras: inklint[matplotlib], inklint[mcp]
```

### 2. `skills.sh` / Agent Skills (Claude Code, Codex, Antigravity, OpenCode, Copilot)

```bash
npx skills add emiribrahimm/inklint
```

### 3. Claude Code Plugin

```text
/plugin marketplace add emiribrahimm/inklint
/plugin install inklint@inklint
```

### 4. Cursor Marketplace / Plugin

Install **inklint** from the Cursor Marketplace, or test locally by cloning this repository into `~/.cursor/plugins/local/inklint` (manifest at `.cursor-plugin/plugin.json`).

### 5. MCP Server (`inklint[mcp]`)

For Claude Desktop, Cursor, or any MCP client, run the optional 3-tool stdio server (`lint_pdf`, `lint_svg`, `inspect_document_layout` — returning structured JSON plus up to `max_crops` inline red-box cropped PNGs):

```bash
uvx --from "inklint[mcp]" inklint mcp
# or using the dedicated script entry point:
uvx --from "inklint[mcp]" inklint-mcp
```

Add to your MCP client config (e.g., `claude_desktop_config.json` or `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "inklint": {
      "command": "uvx",
      "args": ["--from", "inklint[mcp]", "inklint", "mcp"]
    }
  }
}
```

---

## Built-in Rules (15 Canonical Rules)

### PDF Rules (7)

| Rule ID | Default Severity | What It Catches |
| :--- | :--- | :--- |
| `text-overlap` | `error` | Colliding text bounding boxes / overlapping glyphs or labels. |
| `edge-clipping` | `error` | Text or ink encroaching on page edges (`< --min-margin`, default `18pt`) or extending outside the page box. |
| `orphan-heading` | `warning` | Heading stranded near the bottom of a page with no following body content. |
| `sparse-trailing-page` | `warning` | Final page with very sparse ink coverage (e.g., a few stray trailing lines). |
| `excessive-whitespace-void` | `warning` | Large unexpected mid-page blank gap (often caused by `break-inside: avoid` on tall blocks). |
| `low-contrast-text` | `warning` | Text whose foreground/background contrast ratio falls below WCAG AA (`4.5:1` normal / `3.0:1` large). |
| `tiny-text` | `warning` | Illegibly small rendered font sizes (below print legibility threshold). |

### SVG Rules (5)

| Rule ID | Default Severity | What It Catches |
| :--- | :--- | :--- |
| `svg-missing-viewbox` | `warning` | Root `<svg>` lacks a valid `viewBox`, breaking responsive scaling and clipping checks. |
| `svg-viewbox-clipping` | `error` | Shapes or `<text>` elements extending outside the declared `viewBox` bounds. |
| `svg-text-overlap` | `error` | Two or more `<text>` elements overlapping each other. |
| `svg-text-shape-collision` | `warning` | `<text>` labels colliding with lines, paths, or shape borders. |
| `svg-low-contrast` | `warning` | `<text>` fill with insufficient contrast against the SVG background or container fill. |

### Matplotlib Rules (3)

| Rule ID | Default Severity | What It Catches |
| :--- | :--- | :--- |
| `mpl-text-overlap` | `error` | Overlapping tick labels, axis titles, annotations, or figure titles. |
| `mpl-canvas-clipping` | `error` | Text or artists clipped by the figure canvas boundary. |
| `mpl-legend-data-overlap` | `warning` | Legend box covering plotted lines, bars, or scatter points. |

---

## Security & Supply-Chain Hygiene

- Pure Python package distributed via PyPI Trusted Publishing.
- `SKILL.md` contains **zero** auto-run shell/curl install scripts — only standard `uvx inklint ...` invocations.
- Runs 100% locally and offline; no document contents are uploaded anywhere.

---

## License

MIT — see [LICENSE](LICENSE).
