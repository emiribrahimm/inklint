# inklint Claude Plugin

Deterministic visual layout QA skill and anti-slop print templates for AI-generated PDF, SVG, and Matplotlib outputs.

This plugin teaches Claude to verify compiled `.pdf`, `.svg`, and Matplotlib artifacts deterministically using the open-source [`inklint`](https://pypi.org/project/inklint/) CLI and Python library — catching overlapping text, clipped margins, orphan headings, sparse trailing pages, whitespace voids, low-contrast text, tiny text, SVG `viewBox` clipping, and Matplotlib legend/label collisions in milliseconds.

## What's Included

- **`skills/inklint/SKILL.md`**: Automated 3-step visual QA workflow (`uvx inklint check --json --crops`, targeted defect fixes, and re-verification) plus a 15-rule fix cheat sheet.
- **`skills/inklint/references/anti-slop-print-guide.md`**: Copy-paste editorial templates for CSS `@page`, Typst, Matplotlib, and SVG diagrams.

## Installation

Install directly in Claude Code:

```text
/plugin install inklint --marketplace emiribrahimm/inklint
```

## Quick Usage

Once installed, Claude automatically invokes the `inklint` skill after generating or editing PDFs, SVGs, or Matplotlib figures, running:

```bash
uvx inklint check output.pdf --json --crops /tmp/inklint-qa
```

## Source & Documentation

- Repository: https://github.com/emiribrahimm/inklint
- PyPI package: https://pypi.org/project/inklint/
- License: MIT
