---
name: equity-report-publishing
description: "A/HK/US web dailies and flagships. Use for edition planning, state patches, SVGs, rollovers, K-lines and publication checks."
---

# Equity Report Web-Only Publishing Runbook

`<REPO_ROOT>/equity` (frozen) runs as **Step 4** after Gold SSOT (`gold/data_snapshot.json`). Pure-web only (zero offline binaries). See `AGENTS.md`, `equity/DAILY_REPORT_SPEC.md`, [clear-technical-writing](../clear-technical-writing/SKILL.md), [equity-research-editorial-qa](../equity-research-editorial-qa/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md).

## 1. Edition scope

Follow [root order](../../../AGENTS.md). Use [the report specification](../../../equity/DAILY_REPORT_SPEC.md) for cutoffs, fees, scorecards and `PUBLIC_FORECAST`. The separate manual research note cannot authorize trades. See [model evidence](../quant-models-and-verification/SKILL.md).

## 2. Production

1. **Write** after `advance <token> equity`. Follow `lint_equity.py --plan <id>`. Update dailies, `market_state.json`, INDEX, CHANGELOG and SCORECARD. Keep current flagship and `_latest.md` identical. Use `patch_state_dbs.py` for monthly rollover, audit (`_audit_patch.json` with `edition_id,entry_md`) and `--apply`. Nest `_edition_patch.json` correctly:
   - Root `edition_id`, optional `rebuild_fundamentals`, `stock_fundamentals` and `etf_fundamentals`.
   - `multi_asset_channels.channels_patch`, `etf_universe.{etfs_upsert,etfs_remove}`, `deep_dossiers.dossiers_patch`. Each section accepts `top_level_updates`.
   - `policy_calendar.{top_level_updates,policy_briefs_replace,events_upsert,events_remove,event_records_append,event_materials}` and `event_claims.{claims,source_materials}`. Keep `asset_class=="gold" <=> gold_locked=True`.
2. **Lint** due backfills, sibling fields, evening midday residue and flagship triggers. Require `python3 equity/lint_equity.py --strict` at 0/0.
3. **Release** through [Step 5](../../../AGENTS.md) only. Refresh edition, then K-lines. Check the reader build before sealing, verify, inspect, review and sign both tracks before publishing.

## 3. References & Templates
[chart_meta_schema.md](references/chart_meta_schema.md) · [holiday_and_rollover_sop.md](references/holiday_and_rollover_sop.md) · [site_portal_and_troubleshooting.md](references/site_portal_and_troubleshooting.md) · [daily_main_template.md](resources/daily_main_template.md) · [daily_light_or_holiday_template.md](resources/daily_light_or_holiday_template.md)
