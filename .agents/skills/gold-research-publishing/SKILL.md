---
name: gold-research-publishing
description: "Pure-web gold publishing pipeline (gold/): D1 Dual-Track gate (gold/entry_rules.py: Track A 0-7% + Track B 0-8%, Gold Red-Light Lock SSOT in data_snapshot.json), D2 11 shifts/wk (Mon-Fri 07:30 + Sun/Mon-Fri 18:00 CST; midday via realtime_monitor.py), 6-gate lint + 4B SVG, 640px SVG/DAILY_VISUAL, 10+1 research/red-team, 480+ K-lines, RSI review. Zero DOCX/PDF/OOXML."
---

# Gold Research Publishing (`gold-research-publishing`)

Pure-web pipeline (`<REPO_ROOT>/gold`; DOCX/PDF/OOXML retired). Governance: `AGENTS.md`, `gold/AGENTS.md`, `gold/daily/DAILY_FORMAT_SPEC.md`, [clear-technical-writing](../clear-technical-writing/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md).

## Core Invariants
- **SSOT**: Zero hardcoded live quotes; live numbers live in `gold/data_snapshot.json` (`tier_code` + `new_buy_allowed` = Gold Red-Light Lock).
- **D1 (`gold/entry_rules.py`)**: Retires `2.72%`/`1.30x` cliffs; Track A `0–7%` + Track B `0–8%` vol-scaled gate (`NaN/Inf` → `0%`); legacy 4-gate kept for audit.
- **D2**: 11 shifts/wk (Mon–Fri `07:30`, Sun & Mon–Fri `18:00` CST); midday via `realtime_monitor.py` (`.git/realtime-monitor.sqlite3`); `1130` manual/historical.
- **Channels**: Bank retail account gold & SGE proxy closed `2026-07-24`; use onshore Gold ETFs (`518880`/`159934`/`518660`, feeder A `008142`) & Big-4 physical bars. BTC=`0%` read-only (`银发〔2026〕42号`).

## Step 1–5 Pipeline
1. **Cold Start**: Check `market_calendar.json`; read `RSI_PLAYBOOK.md`, `rsi_metrics.json`(5), `SCORECARD.md`, `CHANGELOG.md`(150L), dual snapshots, prior report; Due-Backfill Sweep. No `edit_file` (except uncommitted draft/`_edition_patch.json`); max 2 large `write_file`/turn.
2. **Research**: 10+1 (or 5+1) per [master-research-and-sources-playbook.md](../equity-research-editorial-qa/references/master-research-and-sources-playbook.md); sync news/14–30d events to `equity/state/policy_calendar.json`.
3. **Write**: `write_file` `data_snapshot.json`, `daily/YYYY-MM-DD_{0730_早报|1800_晚报}_黄金深度研报.md` (`_r2` rev; ≥4,500字, 3 SVG + 1–2 `DAILY_VISUAL`, 6 falsification rules, 100% 4-scenario, 7–14d CST calendar, unlimited `#sec-market-news`), `SCORECARD.md`; ledgers via `_ledger_patch.json` (`changelog_entry_md`, `audit_review_block_md`) → `patch_state_dbs.py --prepend-gold-ledgers` (monthly `_archive_patch.json` (`archive_period`) → `--archive-gold-ledgers`).
4. **Lint**: `python3 <REPO_ROOT>/gold/lint_readability.py --strict <file>.md` (`0 errors, 0 warnings`).
5. **Publish**: `lint_{readability,equity}.py --strict` → `publish_site.py --refresh-research edition` → `fetch_kline_data.py --scope all` → `publish_site.py --refresh-research close` → `publish_site.py --refresh-research verify` → `patch_state_dbs.py --inspect review-candidate` → Blind RSI → `--append-gold-rsi` & `--append-equity-rsi` → `edition_run.py advance <token> publish` → `publish_site.py --edition-token <token>` (`--profile reader`, S1–S7) → `edition_run.py complete <token>`.

## References
[editorial-charter-and-personas.md](./references/editorial-charter-and-personas.md) · [directives-and-snapshot-schema.md](./references/directives-and-snapshot-schema.md) · [7-gates-and-ooxml-engine.md](./references/7-gates-and-ooxml-engine.md) · [5-plus-1-research-playbook.md](./references/5-plus-1-research-playbook.md)
