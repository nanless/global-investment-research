# Bounded 3-Tier RSI Self-Review Protocol

Runs after both strict linters pass (`0/0`), before publish. RSI files (`RSI_PLAYBOOK.md`, `rsi_metrics.json`) never leak into reader outputs. Never weaken rules.

## 1. Tiers & 6-Dim Rubric
- **Tier A**: `_rsi_patch.json` + `--append-{gold,equity}-rsi`; `RSI_PLAYBOOK.md ≤180L` soft/`200L` hard (`run_id` unique, `total_score==sum(scores)`, `max_score==30`).
- **Tier B**: `≤1` bug patch (`≤40L`) in `edition_plan.py`/`lint_equity.py`/`DAILY_REPORT_SPEC.md`/SVG; pass strict lint + site build/lint + `unittest`, else revert to Tier C.
- **Tier C (Locked)**: `AGENTS.md`, `GEMINI.md`, risk/tax lines, `.agents/skills/`, `automations/`, `install_sidecars.py`, `sidecar.json` — NEVER auto-edit; log `≤2` in `tier_c_proposals` & Sec 4.
- **Blind Review (`research`)**: Score 6 dims (`1–5`, `/30`): `data_freshness_and_zero_hallucination`, `prior_forecast_calibration`, `plain_language_and_strict_readability`, `visual_layout_and_pagination`, `research_efficiency_and_source_quality`, `engine_and_guardrail_reliability`; grade prior `next_run_watch` (`hit/partial/miss/pending_*`), emit Tier A/B/C, 3–4 watches, findings, coverage.

### 候选版本原文核验和十路调研覆盖
1. Run `patch_state_dbs.py --inspect review-candidate`; pass `candidate_sha256`, files, backfills, `required_news_topics`/`required_news_moves` to reviewer (edits require re-lint & new hash).
2. **`checks` (5)**: `cross_track`, `calculations`, `editorial`, `charts_and_fees`, `primary_sources` (`files`+`evidence`). `primary_sources` adds `claims[]` (`file,excerpt,kind,source_file,source_url,verification`), `source_urls[]`, & `schedule_checks[]` (`event_id,date_cst,end_date_cst,time_cst,source_url,verification`). Map `复算`→`calculation`, `核心判断`→`inference`, `支持证据`/`反面证据` links→`fact` (`excerpt`=line after label w/o URL).
3. **Reuse & Closure**: Append Gold RSI first; Equity may set `reuse_gold_source_evidence: true` (omits `primary_sources`/`research_coverage`, keeps its 4 checks/scores/findings/backfills). Audit `published_policy_briefs` links (`file=source_file="equity/state/policy_calendar.json"`, `policy_brief_id`, ≥1 full-summary `excerpt`), `changed_historical_manuscripts`/`historical_removals`, `previous_backfills`. Emit `review_closure` (`reviewer_completed: true`, `findings`, `backfill_rechecks` w/ `resolved`|`still_pending` matching `file/excerpt/source_url`; timed items add `release_schedule:{not_before_cst,source_url}`).
4. **`research_coverage` (10 lanes)**: `lane,status,scope,note,source_urls` (+ `sample_counts:{planned,checked}` on channel/ETF/stock). Statuses: `verified` (unique `evidence` from `claims`; weekends cite `周末新增与下一交易日预期`), `no_change`, `market_closed` (`market_closed_research_lanes` w/ calendar), `pending` (unique `backfill:{track,id}`). New-edition market lanes = `verified`|`pending`.
5. **`findings[].status`** (`open` blocks): `resolved`(str), `deferred_data`(`{source,due_edition,disposition}`), `disclosed_caveat`(`{disposition,source?,due_edition?}` — NEVER downgrade hard errors).
6. **Meta-RSI**: Every `len(runs)%10==0`, audit 10-run trends & emit `≤2` Tier C proposals.
