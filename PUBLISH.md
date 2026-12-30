# Publishing `inklint` — 10-Minute Launch Checklist

Follow these steps in order to publish `inklint` (`https://github.com/emiribrahimm/inklint`) across PyPI, `skills.sh`, Claude Code Plugin Directory, Cursor Marketplace, the Official MCP Registry, Glama, and Context7.

---

## Step 1: Verify Metadata & Versions (30 sec)

All manifests are configured for `emiribrahimm` at version `0.1.0`. Double-check that the version string matches across:
- `pyproject.toml`
- `server.json` (both top-level `version` and `packages[0].version`)
- `.claude-plugin/plugin.json`
- `.claude-plugin/marketplace.json`
- `.cursor-plugin/plugin.json`

Verify `README.md` contains the ownership verification comment on line 1:
```html
<!-- mcp-name: io.github.emiribrahimm/inklint -->
```

---

## Step 2: Run Local Pre-Flight Checks (1 min)

```bash
# Run linter, tests, and build
uv run ruff check src tests
uv run pytest
uv build

# Validate all JSON manifests
python3 -m json.tool .claude-plugin/plugin.json > /dev/null
python3 -m json.tool .claude-plugin/marketplace.json > /dev/null
python3 -m json.tool .cursor-plugin/plugin.json > /dev/null
python3 -m json.tool server.json > /dev/null
```

---

## Step 3: Push to GitHub (1 min)

Create a public repository named `inklint` on GitHub (`https://github.com/emiribrahimm/inklint`), then push:

```bash
git remote add origin "https://github.com/emiribrahimm/inklint.git"
git push -u origin main
```

Confirm `.github/workflows/ci.yml` turns green on GitHub Actions.

---

## Step 4: Publish to PyPI (`uvx inklint`) (2 min)

### Option A — PyPI Trusted Publishing (Recommended, automated via `release.yml`)
1. Go to `https://pypi.org/manage/account/publishing/` → **Add a new pending publisher**:
   - **PyPI Project Name**: `inklint`
   - **Owner**: `emiribrahimm`
   - **Repository name**: `inklint`
   - **Workflow name**: `release.yml`
   - **Environment name**: `pypi`
2. In your GitHub repo → **Settings → Environments**, create an environment named `pypi`.
3. Push the release tag:
   ```bash
   git tag v0.1.0
   git push origin v0.1.0
   ```
   GitHub Actions builds the wheel/sdist, publishes to PyPI via OIDC Trusted Publishing, and creates the GitHub Release automatically.

### Option B — Manual Publish via `uv publish`
```bash
uv build
uv publish --token "$PYPI_API_TOKEN"
```

### Verify `uvx` works end-to-end
```bash
uvx --refresh inklint rules --json
uvx --refresh --from "inklint[mcp]" inklint --help
```

---

## Step 5: `skills.sh` / Agent Skills (30 sec)

No form submission is needed — `skills.sh` indexes public GitHub repositories with `skills/<name>/SKILL.md` automatically on first install:

```bash
npx skills add emiribrahimm/inklint
npx skills find inklint
```

Because `skills/inklint/SKILL.md` contains zero curl/bash install scripts, security scanners pass cleanly.

---

## Step 6: Claude Code Plugin Directory (1 min)

Validate the dedicated Claude Directory subfolder locally using the Claude Code CLI:

```bash
claude plugin validate ./claude-plugin --profile directory --strict
```

1. **Instant self-hosted install** works immediately for users from the repo root via:
   ```text
   /plugin marketplace add emiribrahimm/inklint
   /plugin install inklint@inklint
   ```
2. **Official Claude Directory submission**: Open `https://claude.ai/directory/manage` and submit the dedicated plugin subfolder URL:
   `https://github.com/emiribrahimm/inklint/tree/main/claude-plugin`
   (Contains only the directory-compliant manifest, 512×512 icon, skill docs, README, and MIT LICENSE — no local stdio MCP or Python build files. Future `main` merges auto-sync.)

---

## Step 7: Cursor Marketplace (1 min)

1. Smoke-test locally in Cursor:
   ```bash
   mkdir -p ~/.cursor/plugins/local
   ln -s "$(pwd)" ~/.cursor/plugins/local/inklint
   ```
   Reload Cursor and confirm the `inklint` skill appears in Cursor Agent settings.
2. Submit your public open-source GitHub repo (`https://github.com/emiribrahimm/inklint`) at `https://cursor.com/marketplace/publish`.

---

## Step 8: Official MCP Registry (`server.json`) (1.5 min)

Ensure Step 4 (PyPI publish) is live first so the registry can verify `<!-- mcp-name: io.github.emiribrahimm/inklint -->` in your PyPI README.

```bash
# Install the official publisher CLI
brew install mcp-publisher

# Validate server.json against the official schema
mcp-publisher validate server.json

# Authenticate via GitHub (grants io.github.emiribrahimm/* namespace)
mcp-publisher login github

# Publish to the Official MCP Registry
mcp-publisher publish
```

Verify your live entry (automatically propagates to downstream aggregators like PulseMCP):

```bash
curl -s "https://registry.modelcontextprotocol.io/v0.1/servers?search=inklint" | python3 -m json.tool
```

---

## Step 9: Glama & Context7 (1 min)

1. **Glama (`https://glama.ai/mcp/servers`)**:
   - Click **Submit Server** and enter `https://github.com/emiribrahimm/inklint`.
   - Claim ownership with GitHub to display security & quality badges.
2. **Context7 (`https://context7.com`)**:
   - Submit `https://github.com/emiribrahimm/inklint` so coding agents can pull versioned `README.md` + `llms.txt` docs directly without hallucinating CLI flags or rule IDs.

---

## Post-Release Version Bump Checklist

For future releases (e.g., `0.2.0`), update the version in:
1. `pyproject.toml`
2. `server.json` (`version` and `packages[0].version`)
3. `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`
4. `.cursor-plugin/plugin.json`

Then push tag `v0.2.0` (auto-publishes to PyPI) and run `mcp-publisher publish` to update the Official MCP Registry.
