---
name: equity-report-publishing
description: "Pure-web runbook for A-share, HK, and US equity dailies & flagships (equity/): D2 11 shifts/wk (Mon-Fri 07:30 + Sun/Mon-Fri 18:00 CST; manual/hist 1130; midday via realtime_monitor.py), D3 Dual-Persona Portal (--profile reader w/ 7 household calculators & PWA; --profile lab), D4 fundamentals/event verifier/5 regime axes/6-Gate Promotion Gate, 21 SVGs, DAILY_VISUAL, 480+ K-lines, lint_equity.py (0-5/3B/C1-C3), lint_site.py (S1-S7), holidays & rollovers."
---

# Equity Report Web-Only Publishing Runbook

`<REPO_ROOT>/equity` (frozen) runs as **Step 4** after Gold SSOT (`gold/data_snapshot.json`). Pure-web only (zero offline binaries). See `AGENTS.md`, `equity/DAILY_REPORT_SPEC.md`, [clear-technical-writing](../clear-technical-writing/SKILL.md), [equity-research-editorial-qa](../equity-research-editorial-qa/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md).

## 1. Architecture (D2 / D3 / D4)
- **D2**: 11 shifts/wk (Mon–Fri `07:30`, Sun/Mon–Fri `18:00` CST); midday via `realtime_monitor.py`; `1130` manual/hist.
- **D3 (`build_site.py`)**: `--profile reader` (default deploy: 3-Layer Taxonomy, zero empty shells, **7 household calculators** `household_calculators.py`, **PWA** `manifest.json`+`sw.js`, 480+ K-lines `charts.html`); `--profile lab` (workbench).
- **D4**: `stock_fundamentals.json`+`etf_fundamentals.json` (`--apply`); `verify_event_claims.py` (SHA-256/excerpt/anti-lookahead); **5 regime axes** (`regime_axes.py`); **6-Gate Promotion Gate** (`promotion_gate.py`, default `vol_only`); 8-paradigm valuation (`valuation/engine.py`).

## 2. 3-Step Pipeline
1. **Write**: `lint_equity.py --plan <id>`. `write_file` dailies (`main` ≥2 SVGs, `holiday_watch` ≥1; + 1–2 `DAILY_VISUAL`; intro ≤200; bold 5–12%; no bare `IOPV`; EOF `DAILY_META_JSON`), `market_state.json`, `INDEX.md`, `SCORECARD.md`. Patch DBs/ledgers via `patch_state_dbs.py`: `--apply` (3 DBs+`policy_calendar`+fundamentals via `_edition_patch.json`: `channels_patch`, `etfs_upsert`, `etfs_remove`, `dossiers_patch`, `policy_calendar` {`top_level_updates`, `policy_briefs_replace`, `events_upsert`, `events_remove`, `event_records_append`, `event_materials`}; `affected_markets`: `a_share`/`hk_stock`/`us_stock`/`rates_bonds_core`/`gold`/`non_us_global_satellite`; `edition_id` & `asset_class=="gold" <=> gold_locked=True`), `--prepend-equity-audit` (`_audit_patch.json`: `entry_md`), `--append-equity-rsi`, `--rollover-equity-month`, `--inspect <t>`. Keep flagship `{slug}.md` == `_latest.md`.
2. **Lint**: Due-backfill, 4-point sync, `1800` midday-residue sweep, flagship 5-trigger log, >45m cutoff check → `python3 <REPO_ROOT>/equity/lint_equity.py --strict` (`0 errors, 0 warnings`).
3. **Deploy**: `lint_{readability,equity}.py --strict` → `publish_site.py --refresh-research edition` → `fetch_kline_data.py --scope all` → `publish_site.py --refresh-research close` → `publish_site.py --refresh-research verify` → `patch_state_dbs.py --inspect review-candidate` → Blind RSI → `--append-gold-rsi` & `--append-equity-rsi` → `edition_run.py advance <token> publish` → `publish_site.py --edition-token <token>` (`--profile reader`, S1–S7) → `edition_run.py complete <token>`.

## 3. References & Templates
[chart_meta_schema.md](references/chart_meta_schema.md) · [holiday_and_rollover_sop.md](references/holiday_and_rollover_sop.md) · [daily_main_template.md](resources/daily_main_template.md) · [daily_light_or_holiday_template.md](resources/daily_light_or_holiday_template.md)
