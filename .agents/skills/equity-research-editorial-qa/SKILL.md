---
name: equity-research-editorial-qa
description: "Cross-track editorial QA for investment research. Use for source receipts, 10+1 research, taxes, news, forward rules, preflight checks and independent RSI review."
---

# Equity Research Editorial, Pre-Flight QA & RSI

Follow [the root contract](../../../AGENTS.md) and [equity specification](../../../equity/DAILY_REPORT_SPEC.md) for daily production. Use [plain language](../clear-technical-writing/SKILL.md), [publishing](../equity-report-publishing/SKILL.md) and [model verification](../quant-models-and-verification/SKILL.md) as needed.

## Step 0–5 Routing
- **0–1**: `RSI_PLAYBOOK.md`(≤180L), 5 `rsi_metrics.json`, DBs, calendars, Gold SSOT (wall-clock unblocked; Gate C1 PIT cutoff `[-5m,+6h]`, `0≤eq−gold≤6h`), `INDEX.md`, `SCORECARD.md`(weekdays); `lint_equity.py --plan <id>` (pool 76/75/80=231); flagships on 5-trigger only.
- **2**: [master-research-and-sources-playbook.md](references/master-research-and-sources-playbook.md) (10+1, [#4](references/master-research-and-sources-playbook.md#4-每篇新刊的论证与失效条件), [#5](references/master-research-and-sources-playbook.md#5-锁稿前复查定时发布的资料)), [edition-research-steps.md](references/edition-research-steps.md), `edition_news_review.py`, `verify_event_claims.py`.
- **4**: [pre_flight_10_gates.md](references/pre_flight_10_gates.md) + [dual_account_tax_and_rules.md](references/dual_account_tax_and_rules.md); `patch_state_dbs.py`; 4 sweeps → `lint_equity.py --strict` (`0/0`).
- **5**: Follow the [independent review protocol](references/rsi_self_review_protocol.md#候选版本原文核验和十路调研覆盖) after the sealed edition verifies. Record separate decisions for both tracks. Confirm deployment before reporting publication.
