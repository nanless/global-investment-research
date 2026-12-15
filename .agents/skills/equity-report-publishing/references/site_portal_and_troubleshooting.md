# Site Portal Profiles, S1–S7 Triage & Recovery

## 1. Dual Profiles (`scripts/build_site.py` & `scripts/pages_release.py`)
- **`--profile reader` (Default GitHub Pages Deploy)**: Zero empty shells, 3-Layer Taxonomy, 7+1 calculators (`scripts/site_builder/household_calculators.py` + `build_site.py`), 54 glossary terms, PWA (`manifest.json` + `sw.js`), 480+ K-lines (`charts.html`). Excludes `LAB_ONLY_PAGES`.
- **`--profile lab` (Local/CI Workbench)**: Adds `LAB_ONLY_PAGES` (`asset-news.html`, `equity-accuracy.html`, `equity-research.html`, `non-equity-research.html`). CI builds & strict-lints BOTH profiles (`GIR_TEST_SITE_DIR` shares the lab build across sharded unittests).

## 2. S1–S7 Failure Triage (`scripts/lint_site.py _site --strict`)
Run `build_site.py --out _site --profile reader && lint_site.py _site --strict` **BEFORE** `--refresh-research close` seals immutable `evidence.json`:
- **S1/S2**: Broken HTML/internal links or legacy `.pdf`/`.docx`/`/releases/download/` dead links.
- **S3**: Public leaks of internal filenames (`AGENTS.md`/`*.py`/`*.json`/`RSI_PLAYBOOK`), `V2–V10`, `Subagent`/`红队`/`法证`, bare `P0–P2`, or absolute paths.
- **S4**: Missing assets, broken PWA/calculator mounts, or `high_risk` ETF guard failures.
- **S5**: `svg_geometry.py` text/label collisions across 21 equity SVGs, 3 gold SVGs, and `DAILY_VISUAL`.
- **S6**: Cross-track SSOT parity (edition/as_of, `index_matrix` full-precision `previous_value`, 27 A/H pairs, PBOC Doc 42 BTC 0%, Gold Dual-Track `gold_left_track_a_clause_allowed` & miner 0% lock).
- **S7**: `klines/manifest.json` freshness (`generated_at >= equity cutoff`), 480+ shards, and `klines/core.json` alignment.

## 3. Run Lock, Evidence Replay & Audit Recovery
- **Run Lock (`scripts/edition_run.py`)**: Wall-clock run windows are unblocked (`018a0ef`). Check state via `status`; for a pending deployment retry `complete` with the same token. Only maintainers with matching follow-up deployment proof may use `complete-superseded` (never in `permissions.json`).
- **Sealed Evidence (`scripts/edition_research.py`)**: Once `close` writes `evidence.json`, edits require a `_r2` revision (`correction: {parent_edition, parent_sha256, reason}`). Offline CAS verification: `python3 scripts/edition_research.py --check-archived <EDITION>`.
- **CSIndex CDN Buffer (`scripts/market_accuracy_audit.py`)**: `verify_saved_quotes` accepts `shift_days=(0,1,2,3)` CDN-bypass URLs for non-Shenwan A-share indices; do not manually strip them.
- **Reader checks**: Test 320px, keyboard tables, offline misses, watchlist export/import and deletion after reload. Distinguish actual browser verification from static lint. See [integrity checks](../../../../docs/EDITION_INTEGRITY.md).
