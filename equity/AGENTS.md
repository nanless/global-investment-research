# 权益与多元渠道工作区入口（`equity/AGENTS.md`）

> 本目录永久宪法保存在同级 [`GEMINI.md`](GEMINI.md)（保留文件名以兼容测试与自动化权限）。本文件为跨 Agent 标准入口，单源指向权威契约。

## 1. 必读契约顺序

1. 顶层宪章 [`../AGENTS.md`](../AGENTS.md) 与实操手册 [`../docs/CODEX_RUNBOOK.md`](../docs/CODEX_RUNBOOK.md)
2. 权益永久宪法 [`GEMINI.md`](GEMINI.md)（黄金红灯只读锁、D4/D5 内核锚点、税费与原子补丁）
3. 排版与 7 维详规 [`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md)（小白三层、Gate 3B、12 渠道与休市滚存）
4. 避坑手册 [`state/RSI_PLAYBOOK.md`](state/RSI_PLAYBOOK.md) 与 `state/rsi_metrics.json` 最近 5 条
5. 工作区技能：[`equity-research-editorial-qa`](../.agents/skills/equity-research-editorial-qa/SKILL.md) · [`equity-report-publishing`](../.agents/skills/equity-report-publishing/SKILL.md) · [`clear-technical-writing`](../.agents/skills/clear-technical-writing/SKILL.md)

## 2. 高频硬不变式

- **SSOT**：实时行情、利率、限额与溢价以 `../gold/data_snapshot.json` 与 `state/*.json` 为准，禁硬编码实盘数值。
- **黄金红灯互斥锁**：黄金红灯时，全站、全部黄金 ETF（`asset_class == "gold" <=> gold_locked=True`）及金矿股禁新增买金指令或标绿。
- **合规与物理底线**：BTC 守 `银发〔2026〕42号`（0% 只读）；禁列退市 `00011`、停申 `968118`，警示 `968001`/`02840.HK`/LOF 拟议退市；转债费率 `511380`（0.20%）vs `511180`（0.30%）；`CHART_A2` 贴水填正数；`usdjpy_3d_change_pct` 与 `usdjpy_3d_evidence` 全精度一致。
- **大库原子写盘**：三库、政策日历、审计、滚存与 RSI 必须经 `scripts/patch_state_dbs.py` 执行，禁整文件重写超大 JSON。

## 3. 常用命令（零依赖 Python）

```bash
python3 equity/lint_equity.py --plan YYYY-MM-DD_1800
python3 scripts/patch_state_dbs.py --inspect channels       # 或 etf:<code> / stock:<mkt>:<code> / policy-calendar / review-candidate
python3 scripts/patch_state_dbs.py --apply                  # 原子合并三库与 policy_calendar.json
python3 scripts/patch_state_dbs.py --prepend-equity-audit   # 头插 audit_ledger.md；RSI 用 --append-equity-rsi
python3 equity/lint_equity.py --strict                      # 必须 0 errors, 0 warnings
```
