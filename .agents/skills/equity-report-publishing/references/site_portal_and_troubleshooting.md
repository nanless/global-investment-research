# Site Portal Profiles, S1–S7 Triage & Recovery

## 1. Dual Profiles (`build_site.py`, `scripts/site_builder/`, `pages_release.py`)
- **`--profile reader` (Default in `build_site.py`/`publish_site.py`)**: Zero shells, 3-Layer Taxonomy, 7+1 calculators (`household_calculators.py`), 54 glossary terms, modular `scripts/site_builder/` (`do_not_act_card.py`, `regime_axes_panel.py`), K-line overlays (`kline.js`), Watchlist X-Ray (`app.js`), PWA (`manifest.json`+`sw.js`), 480 K-lines. Excludes `LAB_ONLY_PAGES`.
- **`--profile lab`**: Adds `asset-news`/`equity-accuracy`/`equity-research`/`non-equity-research`. Verify both: `build_site.py --out _site --profile reader && lint_site.py _site --profile reader --strict` and `--profile lab` + `--profile lab --strict` (`GIR_TEST_SITE_DIR` in CI).

## 2. S1–S7 Triage (`scripts/lint_site.py`)
Run reader build + strict lint **before** `close` seals `evidence.json`:
- **S1**: Completeness, UTF-8, `≥3 KB` floor, PWA `manifest.json`.
- **S2**: Internal links, assets, `#anchors`, no `.pdf`/`.docx`/`/releases/download/`.
- **S3**: PII/paths/secrets/leaks via `leak_patterns.py` (`AGENTS.md`/`*.py`/`*.json`/`*.gz` ban, `V2–V10`, `Subagent`/`红队`/`法证`, bare `P0–P2` w/ `A2/P2级` exempt).
- **S4**: SVG integrity & `svg_geometry.py` collisions (21 equity + 3 gold + `DAILY_VISUAL`; `high_risk` ETF guard is `equity/lint_equity.py` **Gate S4**).
- **S5**: Desktop+mobile responsive, `<title>`/`<nav>`/tables, `@layer` CSS, `do_not_act_card`, WCAG 2.2 AA.
- **S6**: SSOT/screener parity, `index_matrix` `previous_value`, 27 A/H, Gold Dual-Track mutex, Doc 42 BTC 0%, `correction_registry.py --verify`.
- **S7**: `klines/manifest.json` (`generated_at_cst >= equity cutoff`, 480 instruments / 7 shards) & `klines/core.json`.

## 3. Locks, Seals, Compaction & Tests
- **Locks (`edition_run.py`)**: Wall-clock unblocked (`018a0ef`); check `status`, retry `complete` w/ same token; `complete-superseded` maintainer-only.
- **Seals (`edition_research.py`)**: Post-`close` edits need `_r2` (`correction:{parent_edition,parent_sha256,reason}`); offline CAS: `--check-archived <EDITION>`. Keep CSIndex CDN `shift_days=(0,1,2,3)` in `market_accuracy_audit.py`.
- **Checks**: `correction_registry.py --verify`; `compact_rsi_metrics.py --verify`; `shard_tests.py --verify-partition --total 4 --manifest tests/test_timings.json` (191 modules); nightly Playwright E2E (`.github/workflows/playwright-reader-nightly.yml`); verify 320px, keyboard tables, offline & watchlist reload. See [integrity](../../../../docs/EDITION_INTEGRITY.md).
