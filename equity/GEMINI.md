# 投研永久写作与交付宪法（`equity/GEMINI.md`）

本文件名**永久冻结**(受锁与测试引用)，为 `../AGENTS.md` Step 4 纯网页交付(零附件)；详规见 `DAILY_REPORT_SPEC.md` 与 `.agents/skills/equity-research-editorial-qa/references/`；实时 SSOT 为 `../gold/data_snapshot.json` 与 `state/*.json`。

## 1. 静默裁决与冷启动
- **静默转译**：版本/路数/审计/RSI/`Tier 0–3`/口号隔离至 `state/audit_ledger.md` 与 `state/RSI_*`；前台统一四灯(🛡️/🟡/🟢/🚀)、四色锁仓(`🟢`/`🔵🔒`/`🟡`/`🔴`)与10点条(和=10)。
- **冷启动与 PIT**：读 `state/RSI_PLAYBOOK.md`(≤180行)与近5条 `rsi_metrics.json` → `lint_equity.py --plan <id>` → 只读核 `../gold/data_snapshot.json`(PIT与双轨锁见 `../AGENTS.md` §3/§4.1、`equity/AGENTS.md` §2)→ `INDEX.md`/`SCORECARD.md` → `patch_state_dbs.py --inspect`。

## 2. 引擎、合规与自动交付
- **D4–D5 引擎与专题**：见 `equity/AGENTS.md` §2 与 `../AGENTS.md` §3。
- **预测与实证**：新刊锁原句与时窗，按 `DAILY_REPORT_SPEC.md` 分核兑现/首发/登记；模型逐轨核原证、公开缺项，执行另核规则/风控/预算。
- **合规与原子写盘**：BTC 守 `银发〔2026〕42号`(0%只读)；税费/代码/`CHART_A2` 正号见 `DAILY_REPORT_SPEC.md` & `dual_account_tax_and_rules.md`。单轮 ≤2 大 `write_file`(`edit_file` 限未发稿/`_edition_patch.json`)；状态库走 `patch_state_dbs.py`，过 `lint_equity.py --strict` 与 `CODEX_RUNBOOK.md` Step 5。
- **常驻自动交付**：交互完稿或代码过严检后，自动提交、推送、盯CI至绿及线上验真(`--verify-live`/`complete <token>`)，不中途停问。
