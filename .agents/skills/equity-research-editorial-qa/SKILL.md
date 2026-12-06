---
name: equity-research-editorial-qa
description: Editorial QA, 10+1 L1 research/red-team, dual-account tax rules, and 3-tier RSI for A/HK/US pure-web reports. Integrates 3-layer clarity, 3-Layer Taxonomy (银发〔2026〕42号 0% BTC, 3x2 cockpit, 12 channels/10-RMB QDII, 181+ ETFs, 231 dossiers), l1_registry.py, tax_rules.py, valuation/engine.py, verify_event_claims.py, 5 regime axes, 6-Gate Promotion Gate, 10 gates, and Gold SSOT Lock.
---

# Equity Research Editorial, Pre-Flight QA & RSI

3-layer writing (30s verdict → 100k/10k wallet & 3-step buy → 7-dim evidence), 10+1 L1 research/red-team, tax accuracy, 10 gates, Step 5 RSI. See `AGENTS.md`, `equity/GEMINI.md`, `equity/DAILY_REPORT_SPEC.md`, [clear-technical-writing](../clear-technical-writing/SKILL.md), [equity-report-publishing](../equity-report-publishing/SKILL.md), [unified-edition.prompt.md](../../../automations/unified-edition.prompt.md). Silently translate legacy terms per `GEMINI.md` Sec 1.

## Step 0–5 Routing
- **0–1**: `RSI_PLAYBOOK.md`(≤180L), 5 `rsi_metrics.json`, DBs, calendars, Gold SSOT (`[-5m,+6h]`, `0≤eq−gold≤6h`), `INDEX.md`, `SCORECARD.md`(weekdays); `lint_equity.py --plan <id>` (pool 76/75/80=231); flagships on 5-trigger only.
- **2**: [master-research-and-sources-playbook.md](references/master-research-and-sources-playbook.md) (10+1, [#4](references/master-research-and-sources-playbook.md#4-每篇新刊的论证与失效条件), [#5](references/master-research-and-sources-playbook.md#5-锁稿前复查定时发布的资料)), [edition-research-steps.md](references/edition-research-steps.md), `verify_event_claims.py`.
- **4**: [pre_flight_10_gates.md](references/pre_flight_10_gates.md) + [dual_account_tax_and_rules.md](references/dual_account_tax_and_rules.md); `patch_state_dbs.py`; 4 sweeps → `lint_equity.py --strict` (`0/0`).
- **5**: `lint_{readability,equity}.py --strict` → `publish_site.py --refresh-research edition` → `fetch_kline_data.py --scope all` → `publish_site.py --refresh-research close` → `publish_site.py --refresh-research verify` → `patch_state_dbs.py --inspect review-candidate` → Blind RSI ([rsi_self_review_protocol.md](references/rsi_self_review_protocol.md#候选版本原文核验和十路调研覆盖)) → `--append-gold-rsi` & `--append-equity-rsi` → `edition_run.py advance <token> publish` → `publish_site.py --edition-token <token>` (`--profile reader`, S1–S7) → `edition_run.py complete <token>`.
