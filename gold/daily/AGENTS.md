# 每日黄金研报目录专属规则（`gold/daily/`）

本目录存放黄金早/晚/午报及周末专项 Markdown、`SCORECARD.md`、`DAILY_FORMAT_SPEC.md`、`CHANGELOG.md`、`AUDIT_LOG.md`（按月归档 `archive/{CHANGELOG,AUDIT_LOG}_YYYY_MM.md`）、`RSI_PLAYBOOK.md` 与 `rsi_metrics.json`；叠加于 [`../../AGENTS.md`](../../AGENTS.md)、[`../AGENTS.md`](../AGENTS.md) 与 [`../market_calendar.json`](../market_calendar.json)，仅发布纯网页门户（零 PDF/Word）。

## 1. 五轨命名、防覆写与写盘边界

按北京时间期号与 `../market_calendar.json`（硬底线 30 天/核证 90 天）判班次与休市；**同日早/午/晚永不互覆，同班修订加 `_r2`**（如 `YYYY-MM-DD_1800_晚报_黄金深度研报_r2.md`）。单轮 ≤2 大 `write_file`，禁 `edit_file`（仅当班未发稿或 `_edition_patch.json` 纠错）；双账本、跨月归档与 `rsi_metrics.json` 须经 `scripts/patch_state_dbs.py` 写入。

| 轨道 | Gate 5 窗（`as_of_short` `[-5m,+6h]`） | 强制文件名 | 核心锚点（3 图见 `DAILY_FORMAT_SPEC.md`） |
| :--- | :--- | :--- | :--- |
| **早报** | 周一至五 `07:30`（`07:25–13:30`） | `YYYY-MM-DD_0730_早报_黄金深度研报.md` | 纽约 06:00（夏 05:00）、COMEX 02:30（夏 01:30）、夜盘 02:30、亚盘 07:30 |
| **午报** | 手动/历史 `11:30`（`11:25–17:30`） | `YYYY-MM-DD_1130_午报_黄金深度研报.md` | 上金所/沪金 11:30 平价、金店牌价、09:15–09:30 宏数；非 VIX 窗 `vix_live*` 同空 |
| **晚报** | 周一至五 `18:00`（`17:55–次日00:00`） | `YYYY-MM-DD_1800_晚报_黄金深度研报.md` | 上金所 15:30、上期所 15:00/龙虎榜、A/H 矿饰、`usd_cny_1630`、伦敦/欧数 |
| **周末专项** | 周日 `18:00`（周六休刊） | 同上，标题标`（周末专项版）` | 沿用周五终盘；追踪 XAUT/PAXG、BTC 只读温度计（守 `银发〔2026〕42号` 0% 禁配仓）、中东股市 |
| **局部休市** | 工作日单边休/半日市 | 沿用当日名，标休市与复盘时点 | A 类美休/半日（支持 VIX `provisional_close`）；B 类中休（放行金店对齐）；C 类欧英日港印 |

*2026-11-23 旧档存 `daily/archive_v6/`；节假日与夏冬令时由 `../market_calendar.json` 驱动。*

## 2. 收敛主刊（`>= 2026-11-26_1800`）硬标准

- **版面与双轨**：三层结构（30 秒结论→10 万/1 万钱包账→硬证自查）；4 枚核心 KPI（`sub ≤17` 汉字）、`.sn-grid`、3 张 640px 矢量图 + 1–2 张 `DAILY_VISUAL`、6 项 `index_matrix`、`## 关键结论与失效条件`（唯一 2 操作数 `复算`）、全量黄金新闻（入 `equity/state/policy_calendar.json`，首页 6–9 条，单页无上限）及 4 列中文 7–14 天日历。`gold_dual_track` 在 `left_base_only` 仅放行 `518660`/`518850` 按 `input_receipts` 有效上限受控陈述（`gold_left_track_a_clause_allowed`），Track B/杠杆/金矿股锁 0%。
- **纪律与惰性加载**：零内部文件名、版本号（`V2.x–V7.x`）、裸 `P0–P2` 与口号；Layer 0–1 零感叹号、全篇 ≤5；加粗 ≤14%；裸数字不套反引号。不搬运主报告，仅读 `../master_snapshot.json` 核 5 触发条件。

## 3. 记分卡、双账本与 RSI 资产

1. **`SCORECARD.md`**：历史零篡改、零内部词；登记 `GOLD_EDITION_SCORECARD`，结案单列 `GOLD_SETTLEMENT.known_at`（晚到另列，待披露挂账），Gate G7 查逾期 `⏳` 与表 1/2 配平。
2. **`CHANGELOG.md` / `AUDIT_LOG.md`**：经 `--prepend-gold-ledgers` 头插 `_ledger_patch.json`，首行置 `<!-- GOLD_EDITION_CHANGELOG ... -->` / `<!-- GOLD_EDITION_REVIEW ... -->`（含 `GOLD_LEDGER_ENTRY`、三大信任资产与一手索引）；跨月经 `--archive-gold-ledgers` 归档至 `daily/archive/{CHANGELOG,AUDIT_LOG}_YYYY_MM.md`（保原序）。
3. **`RSI_PLAYBOOK.md` & `rsi_metrics.json`**：双轨过 `--strict` 后完成 `edition`→K 线→S1–S7→`close`/`verify`→`--inspect review-candidate` 盲审（6 维 `/30`），经 `--append-gold-rsi` 追加 `rsi_metrics.json` 并精炼 `RSI_PLAYBOOK.md`（≤180/200 行），签收权益后执行 `publish_site.py --edition-token <token>` 发布验真；每满 10 刊汇总 Meta-RSI 呈报 Tier C 提案。
