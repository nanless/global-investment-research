# 权益与多元渠道（`equity/AGENTS.md`）

> 永久宪法为同级 `GEMINI.md`（文件名冻结）。

## 1. 必读契约
1. `../AGENTS.md` · `../docs/CODEX_RUNBOOK.md` · `GEMINI.md` · `DAILY_REPORT_SPEC.md`
2. `state/RSI_PLAYBOOK.md` & `state/rsi_metrics.json`(近5条；Wave 4 紧凑单行+`gold_source_receipt_sha256`去重+`equity/state/review_receipts/`分片CAS，`scripts/review_evidence.py`水合，`scripts/compact_rsi_metrics.py --verify`核验)
3. `../.agents/skills/`：`equity-research-editorial-qa`、`equity-report-publishing`、`quant-models-and-verification`、`clear-technical-writing`

## 2. 核心不变式与引擎锚点
- **SSOT/双轨锁**：实时值见 `../gold/data_snapshot.json` 与 `state/*.json`。黄金锁见 `../AGENTS.md` §4.1 & `scripts/gir_core/compliance_firewall.py`(`LOW_FEE_GOLD_CODES=("518660","518850")`，银/金矿0%)；BTC 0%(`银发〔2026〕42号`)；税费红线见 `DAILY_REPORT_SPEC.md` & `dual_account_tax_and_rules.md`；状态写盘走 `scripts/patch_state_dbs.py`。
- **D4–D5 引擎与数据**：
  - `scripts/gir_core/{tax_rules,deposit_insurance,compliance_firewall,leak_patterns,correction_registry,trial_clock}.py`
  - `scripts/valuation/engine.py` · `scripts/events/{fetch_event_source,verify_event_claims}.py`(`--referer`+RFC 2544 Fake-IP `198.18.0.0/15`)
  - `scripts/models_v2/{dual_track_signals,regime_axes,promotion_gate,promotion_evidence,risk_cones,fixed_income_valuation,macro_alloc_v2}.py`
  - `scripts/providers/{l1_registry,l1_official_pack}.py`(20 L1官源) · `scripts/site_builder/{do_not_act_card,regime_axes_panel}.py`
  - `equity/state/sector_drivers_v2.json`(`2026-12-17_0000`切65板块=54申万/恒生/GICS+11中证) · `equity/state/corrections/*.json`(5份SHA-256勘误) · 四臂v5(`issuer-news-four-arm-v5`于`stock_news_trial.py`/`news_increment_trial.py`；v1 `equity_forward_trial.py`冻结`ARCHIVE_FROZEN_V1=True`)。
- **研究/专题/自动交付**：按 `DAILY_REPORT_SPEC.md` 核 `PUBLIC_FORECAST`/实收/财报/预算。专题走 `publish_research_note.py`(`NOTE_CAS_REQUIRED_FROM="2026-12-17-0000-cross-market"`、`--archive-sources`/`--verify-sources`、内置`compliance_firewall`，不改日刊/权限)。**常驻自动交付**：交互完稿或改码过本地严检与测试后，直接自动 `git add → commit → push → 盯CI至绿 → --verify-live / edition_run.py complete <token>`，禁中途停问。

## 3. 高频命令
```bash
python3 equity/lint_equity.py --plan YYYY-MM-DD_1800
python3 scripts/patch_state_dbs.py --inspect channels # etf|stock|policy-calendar|review-candidate(无--edition-id)
python3 scripts/patch_state_dbs.py --apply # 合并三库与日历
python3 scripts/patch_state_dbs.py --prepend-equity-audit # 审计; RSI:--append-equity-rsi
python3 scripts/gir_core/correction_registry.py --verify
python3 scripts/compact_rsi_metrics.py --verify
python3 equity/lint_equity.py --strict # 必0/0
```
