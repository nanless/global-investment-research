# 投研报告永久写作与交付宪法（`equity/GEMINI.md`）

本目录与本文件名**永久冻结**（受运行锁与测试引用，严禁删除），作为 [`../AGENTS.md`](../AGENTS.md) **Step 4** 纯网页交付（零离线附件）。排版详规见 [`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md)；税费与 10 门禁见 `.agents/skills/equity-research-editorial-qa/references/`；实时值以 `../gold/data_snapshot.json` 与 `state/*.json` 为 SSOT。

## 1. 静默裁决与冷启动
- **静默转译**：版本号、路数、审计/RSI、`Tier 0–3` 与口号隔离至 `state/audit_ledger.md` 与 `state/RSI_*`；前台统一四灯（🛡️/🟡/🟢/🚀）、四色锁仓（`🟢`/`🔵🔒`/`🟡`/`🔴`）与 10 点条（和 = 10）。
- **冷启动与 PIT**：读 `state/RSI_PLAYBOOK.md`（≤180 行）与近 5 条 `rsi_metrics.json` → `lint_equity.py --plan <id>` → 只读核 `../gold/data_snapshot.json`（运行期无挂钟阻断，快照截点 `as_of_short`/`as_of_cst`/`as_of_full` 守档期 `[-5m,+6h]` 且两轨同档，0 ≤ 权益截点 − 黄金截点 ≤ 6h；右侧红灯锁 `asset_class=="gold"<=>gold_locked=True` 与金矿 0%，仅 `left_base_only` 可在右侧锁定时按已验凭证和当期有效上限放行 `518660` 或 `518850` 低费实物金 ETF 受控句）→ `INDEX.md`/`SCORECARD.md` → `patch_state_dbs.py --inspect`。

## 2. D4–D5 标准库引擎锚点
- `scripts/gir_core/tax_rules.py`（中/港/美/UCITS/债/金税制 SSOT）· `scripts/valuation/engine.py`（8 范式 + 40/40/20 Z 分，读 `{stock,etf}_fundamentals.json`）· `scripts/events/verify_event_claims.py`（PIT + L1 SHA-256 跨语种原句核验，L2→`vol_only`）· `scripts/models_v2/{regime_axes,promotion_gate}.py`（5 轴默认 `vol_only` + 6 门反 Goodhart 晋升）。

新刊先锁定公开原句与时间窗。按 [每日规范](DAILY_REPORT_SPEC.md) 分开核兑现、首发与登记。研究模型逐轨核原始证据，权重不全公开缺项，执行须另核独立规则、风险拦截与预算。

## 3. 合规与原子写盘
- BTC 严守央行 **`银发〔2026〕42号`**（0% 只读温度计，禁配仓与导流）；合规代码、QDII 核验、3 项误导拦截、A/H 比价与 `CHART_A2` 正号统一以 [`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md) 与 `dual_account_tax_and_rules.md` 为唯一详规。
- 跨日即时专题经 `scripts/publish_research_note.py` 独立签发，**不修改正式日刊、签收记录、交易权限或新闻回溯起点**。
- 中小文件 `write_file`（单轮 ≤2 大写，`edit_file` 仅限当班未发稿或 `_edition_patch.json` 纠错）；三库/日历/审计/滚存/RSI 走 `patch_state_dbs.py`（同步兄弟字段、A/H 孪生股与诚实 `updated_at`）。必过 `lint_equity.py --strict` 与 `docs/CODEX_RUNBOOK.md` Step 5 闭环。
