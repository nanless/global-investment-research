# Research & Red-Team Playbook (10+1 / 5+1)

## 1. Hygiene & Gold Sources
- **Write Guard**: No unapproved shell; growing ledgers/`rsi_metrics.json`/rollovers use `patch_state_dbs.py` (bare absolute paths). Step 1–4 never touch `.py`/rules; revisions append `_r2`.
- **Sources & DST**: Shared T1–T4 whitelist/blacklist, SHFE night & L4 sunsets live in [master-research-and-sources-playbook.md](../../equity-research-editorial-qa/references/master-research-and-sources-playbook.md); US/EU DST & holiday rules live in [holiday_and_rollover_sop.md](../../equity-report-publishing/references/holiday_and_rollover_sop.md). Every quote carries source+time (closed/pending → "沿用上一终盘"+plain-ZH `data_caveats`; ban cross-TZ lag as premium). Gold backfill: `site:shfe.com.cn`, `site:lbma.org.uk`, `"基金份额"` for 6 onshore ETFs (`518880`/`518800`/`159934`/`159937`/`518660`/`518850`).

## 2. Stage 2A/2B & Holidays
- **10+1 / 5+1**: Unified Lanes ① (metals/targets/COT/physical), ⑤ (CBs/`DFII10`/`2Y-FF`/FX/VIX/credit/geo/calendar), ⑥ (sentiment). Standalone splits ①→L1+L3, ⑤→L2+L4, +L5.
- **Red Team (after 2A)**: Verify D1 Dual-Track (`evaluate_gold_left_right_gate`, `left_base_only` physical-ETF carve-out vs miners/Track B 0% lock), 4-gate/VIX, timely originals, budgets & caps; unified shifts check macro parity, Gold Lock (`asset_class=="gold"<=>gold_locked=True`), `tax_rules.py`, `policy_calendar.json`. Output **【新增/更新/修正/删除】**.
- **Holidays**: Weekend/GLOBAL → `XAUT`/`PAXG`, 0% BTC (`银发〔2026〕42号`), COT, Sunday ME, offline demand. Weekday A (US close/half), B (CN close: exempts jewelry), C (single-market). Verify names/calendar/policies at cutoff.

## 3. Ledgers & Step 5 RSI
- `CHANGELOG.md` (`GOLD_EDITION_CHANGELOG`) & `AUDIT_LOG.md` (`GOLD_EDITION_REVIEW`) via `--prepend-gold-ledgers` / `--archive-gold-ledgers`; `SCORECARD.md` (`GOLD_EDITION_SCORECARD`, zero leaks).
- **RSI**: Full protocol in [rsi_self_review_protocol.md](../../equity-research-editorial-qa/references/rsi_self_review_protocol.md). Gold: `RSI_PLAYBOOK.md ≤180L`/`200L`, `--append-gold-rsi`, `patch_state_dbs.py --sync-rsi-playbooks`, `scripts/compact_rsi_metrics.py --verify`, Meta-RSI every 10 runs.
