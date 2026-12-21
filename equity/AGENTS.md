# 权益与多元渠道工作区入口（`equity/AGENTS.md`）

> 永久宪法保存在同级 [`GEMINI.md`](GEMINI.md)（文件名冻结以兼容测试与权限）。

## 1. 必读契约
1. 顶层 [`../AGENTS.md`](../AGENTS.md) · 实操 [`../docs/CODEX_RUNBOOK.md`](../docs/CODEX_RUNBOOK.md)
2. 永久宪法 [`GEMINI.md`](GEMINI.md) · 详规 [`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md)
3. 避坑 [`state/RSI_PLAYBOOK.md`](state/RSI_PLAYBOOK.md) & `state/rsi_metrics.json`（近 5 条）
4. 技能：[`equity-research-editorial-qa`](../.agents/skills/equity-research-editorial-qa/SKILL.md) · [`equity-report-publishing`](../.agents/skills/equity-report-publishing/SKILL.md) · [`quant-models-and-verification`](../.agents/skills/quant-models-and-verification/SKILL.md) · [`clear-technical-writing`](../.agents/skills/clear-technical-writing/SKILL.md)

## 2. 核心不变式
- **SSOT**：实时值以 `../gold/data_snapshot.json` 与 `state/*.json` 为准，禁硬编码。
- **左右双轨与黄金锁**：按 [`dual_track_signals.py`](../scripts/models_v2/dual_track_signals.py) 贯彻 Layer-0 排雷 / Layer-1 左侧分批 / Layer-2 右侧趋势；黄金右侧红灯时 `asset_class=="gold" <=> gold_locked=True` 且金矿股/矿基锁 0%，仅 `gold_dual_track_authorization` 核验 `left_base_only` 允许受控陈述当刊有效上限内的 `518660` 或 `518850`。核同档时间与 `input_receipts`，四关不能替代右侧正预算及最终授权。
- **合规与原子写盘**：BTC 0%（`银发〔2026〕42号`），税费/受限代码/物理红线见 [`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md) 与 `dual_account_tax_and_rules.md`；三库/日历/审计/滚存/RSI 必走 `scripts/patch_state_dbs.py`。
- **D4–D5 标准库引擎锚点**：税制 [`tax_rules.py`](../scripts/gir_core/tax_rules.py) · 估值 [`valuation/engine.py`](../scripts/valuation/engine.py) · 事件原件抓取与核验 [`fetch_event_source.py`](../scripts/events/fetch_event_source.py) / [`verify_event_claims.py`](../scripts/events/verify_event_claims.py) · 宏观轴与晋升 [`regime_axes.py`](../scripts/models_v2/regime_axes.py) / [`promotion_gate.py`](../scripts/models_v2/promotion_gate.py) · L1 官方源 [`l1_registry.py`](../scripts/providers/l1_registry.py)。

- **研究与执行**：依 [每日规范](DAILY_REPORT_SPEC.md) 核 `PUBLIC_FORECAST`、新闻实收、当期财务原件、合同费用和可用预算。专题另按根契约手动处理，不改变日刊或交易权限。

## 3. 高频命令
```bash
python3 equity/lint_equity.py --plan YYYY-MM-DD_1800
python3 scripts/patch_state_dbs.py --inspect channels       # 或 etf:<code> / stock:<key> / policy-calendar / review-candidate（无 --edition-id）
python3 scripts/patch_state_dbs.py --apply                  # 原子合并三库与 policy_calendar.json
python3 scripts/patch_state_dbs.py --prepend-equity-audit   # 审计；RSI 用 --append-equity-rsi
python3 equity/lint_equity.py --strict                      # 必须 0/0
```
