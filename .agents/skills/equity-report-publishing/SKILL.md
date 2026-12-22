---
name: equity-report-publishing
description: "A/HK/US web dailies and flagships. Use for edition planning, state patches, SVGs, rollovers, K-lines and publication checks."
---

# Equity Report Web-Only Publishing Runbook

`<REPO_ROOT>/equity` runs as **Step 4** after Gold SSOT (`gold/data_snapshot.json`). Pure-web only. See [AGENTS.md](../../../AGENTS.md), [DAILY_REPORT_SPEC.md](../../../equity/DAILY_REPORT_SPEC.md), [clear-technical-writing](../clear-technical-writing/SKILL.md), [editorial-qa](../equity-research-editorial-qa/SKILL.md), [quant](../quant-models-and-verification/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md).

## 1. Production & Release
1. **Write** after `advance <token> equity` per `lint_equity.py --plan <id>`: dailies, `market_state.json`, INDEX, CHANGELOG, SCORECARD; flagship == `_latest.md`. Use `patch_state_dbs.py` for rollover, audit (`_audit_patch.json`: `edition_id,entry_md`) & `--apply` (`_edition_patch.json`: root `edition_id`, opt `rebuild_fundamentals`/`{stock,etf}_fundamentals`; `multi_asset_channels.channels_patch`, `etf_universe.{etfs_upsert,etfs_remove}`, `deep_dossiers.dossiers_patch` + `top_level_updates`; `policy_calendar.{top_level_updates,policy_briefs_replace,events_upsert,events_remove,event_records_append,event_materials}`, `event_claims.{claims,source_materials}`; `asset_class=="gold"<=>gold_locked=True`).
2. **Lint**: `python3 equity/lint_equity.py --strict` (`0/0`; backfills, siblings, evening midday residue, flagship triggers).
3. **Release** via [Step 5](../../../AGENTS.md) (edition → K-lines → pre-seal reader lint → verify → inspect → blind review → both sign-offs → publish). **Auto-delivery**: when asked to complete/publish a report or note, finish `git add/commit/push` → watch Actions → live verify without pausing to ask permission. Manual cross-market notes never authorize trades.

## 2. References & Templates
[cross_market_note_sop.md](references/cross_market_note_sop.md) · [chart_meta_schema.md](references/chart_meta_schema.md) · [holiday_and_rollover_sop.md](references/holiday_and_rollover_sop.md) · [site_portal_and_troubleshooting.md](references/site_portal_and_troubleshooting.md) · [daily_main_template.md](resources/daily_main_template.md) · [daily_light_or_holiday_template.md](resources/daily_light_or_holiday_template.md)
