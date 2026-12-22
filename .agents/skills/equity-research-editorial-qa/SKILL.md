---
name: equity-research-editorial-qa
description: "Cross-track editorial QA for investment research. Use for source receipts, 10+1 research, taxes, news, forward rules, preflight checks and independent RSI review."
---

# Equity Research Editorial, Pre-Flight QA & RSI

Follow [AGENTS.md](../../../AGENTS.md), [DAILY_REPORT_SPEC.md](../../../equity/DAILY_REPORT_SPEC.md), [plain-writing](../clear-technical-writing/SKILL.md), [publishing](../equity-report-publishing/SKILL.md) & [quant](../quant-models-and-verification/SKILL.md).

## Step 0–5 Routing
- **0–1**: `RSI_PLAYBOOK.md`(≤180L), 5 `rsi_metrics.json`, DBs, calendars, Gold SSOT (Gate C1 PIT `[-5m,+6h]`, `0≤eq−gold≤6h`), `INDEX.md`, `SCORECARD.md`; `lint_equity.py --plan <id>` (76/75/80=231); flagships on 5-trigger only.
- **2**: [master-research-and-sources-playbook.md](references/master-research-and-sources-playbook.md) (10+1, [#4](references/master-research-and-sources-playbook.md#4-每篇新刊的论证与失效条件), [#5](references/master-research-and-sources-playbook.md#5-锁稿前复查定时发布的资料)), [edition-research-steps.md](references/edition-research-steps.md), `edition_news_review.py`, `verify_event_claims.py`.
- **4**: [pre_flight_10_gates.md](references/pre_flight_10_gates.md) + [dual_account_tax_and_rules.md](references/dual_account_tax_and_rules.md); `patch_state_dbs.py`; 4 sweeps → `lint_equity.py --strict` (`0/0`).
- **5**: [RSI review](references/rsi_self_review_protocol.md#候选版本原文核验和十路调研覆盖) after seal verifies; record separate track decisions & confirm deploy. Standalone cross-market note blind review/CAS/firewall: [cross_market_note_sop.md](../equity-report-publishing/references/cross_market_note_sop.md). **Auto-delivery**: when asked to complete/publish a report or note, run `git add/commit/push` → watch Actions → live verify without pausing to ask permission.
