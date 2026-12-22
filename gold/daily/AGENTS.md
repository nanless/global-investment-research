# 每日黄金研报目录专属规则（`gold/daily/`）

本目录存放黄金早/晚/午报及周末专项 Markdown、`SCORECARD.md`、`DAILY_FORMAT_SPEC.md`、`CHANGELOG.md`、`AUDIT_LOG.md`（按月归档 `archive/{CHANGELOG,AUDIT_LOG}_YYYY_MM.md`）、`RSI_PLAYBOOK.md` 与 `rsi_metrics.json`；叠加于 [`../../AGENTS.md`](../../AGENTS.md)、[`../AGENTS.md`](../AGENTS.md) 与 [`../market_calendar.json`](../market_calendar.json)，仅发布纯网页门户（零 PDF/Word）。

## 1. 五轨命名、防覆写与写盘边界

按北京时间期号与 `../market_calendar.json`（硬底线 30 天/核证 90 天）判班次与休市；**同日早/午/晚永不互覆，同班修订加 `_r2`**（如 `YYYY-MM-DD_1800_晚报_黄金深度研报_r2.md`）。单轮 ≤2 大 `write_file`，禁 `edit_file`（仅当班未发稿或 `_edition_patch.json` 纠错）；双账本、跨月归档与 `rsi_metrics.json` 须经 `scripts/patch_state_dbs.py` 写入。

| 轨道 | Gate 5 窗（`as_of_short` `[-5m,+6h]`） | 强制文件名 |
| :--- | :--- | :--- |
| **早报** | 周一至五 `07:30`（`07:25–13:30`） | `YYYY-MM-DD_0730_早报_黄金深度研报.md` |
| **午报** | 手动/历史 `11:30`（`11:25–17:30`） | `YYYY-MM-DD_1130_午报_黄金深度研报.md` |
| **晚报** | 周一至五 `18:00`（`17:55–次日00:00`） | `YYYY-MM-DD_1800_晚报_黄金深度研报.md` |
| **周末专项** | 周日 `18:00`（周六休刊） | 同上，标题标`（周末专项版）`（BTC 0% 守 `银发〔2026〕42号`） |
| **局部休市** | 工作日单边休/半日市 | 沿用当日名，标休市与复盘时点 |

*各轨行情锚点与 3 图映射详见 [`DAILY_FORMAT_SPEC.md §二`](DAILY_FORMAT_SPEC.md)；2026-11-23 旧档存 `daily/archive_v6/`；节假日与夏冬令时由 `../market_calendar.json` 驱动。*

## 2. 收敛主刊（`CONVERGED_CUTOVER = 2026-11-26_1800`）硬标准

- **版面与双轨**：三层结构、11 类 `DAILY_*` 组件、3 张 640px 矢量图 + 1–2 张 `DAILY_VISUAL` 与 `## 关键结论与失效条件` 均以 [`DAILY_FORMAT_SPEC.md`](DAILY_FORMAT_SPEC.md) 为准。`gold_dual_track` 在 `left_base_only` 仅放行 `LOW_FEE_GOLD_CODES`（`518660`/`518850`）受控陈述（`gold_left_track_a_clause_allowed`），Track B/杠杆/金矿股锁 0%。
- **纪律、防泄露与惰性加载**：统一经 `scripts/gir_core/compliance_firewall.py` + `leak_patterns.py` 阻断内部文件名/`*.gz`/版本号/裸 `P0–P2`（豁免 `A2/P2级`）与口号；Layer 0–1 零感叹号、全篇 ≤5、加粗 ≤14%；不搬运主报告，仅读 `../master_snapshot.json` 核 5 触发条件。

## 3. 记分卡、双账本与 RSI 资产

1. **`SCORECARD.md`**：历史零篡改；登记 `GOLD_EDITION_SCORECARD`，结案单列 `GOLD_SETTLEMENT.known_at`（晚到另列，待披露挂账），Gate G7 查逾期 `⏳` 与表 1/2 配平。
2. **`CHANGELOG.md` / `AUDIT_LOG.md`**：经 `--prepend-gold-ledgers` 头插 `_ledger_patch.json`，首行置 `<!-- GOLD_EDITION_CHANGELOG ... -->` / `<!-- GOLD_EDITION_REVIEW ... -->`（含 `GOLD_LEDGER_ENTRY`、三大信任资产与一手索引）；跨月先 `--archive-gold-ledgers` 归档至 `daily/archive/{CHANGELOG,AUDIT_LOG}_YYYY_MM.md`。
3. **`RSI_PLAYBOOK.md` & `rsi_metrics.json`**：`rsi_metrics.json` 与 `review_receipts/` CAS 由 `compact_rsi_metrics.py --verify` 核验；盲审、双轨追加（`RSI_PLAYBOOK.md` ≤180/200 行）与 Step 5 发布闭环见 [`../../AGENTS.md` §3](../../AGENTS.md)，每满 10 刊汇总 Meta-RSI 呈报 Tier C 提案。
