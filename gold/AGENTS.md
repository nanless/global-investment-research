# 黄金深度研报子轨规则（`gold/AGENTS.md`）

本目录是「每日黄金深度研报」与「1971–2030 全景主报告」的纯网页生产区，在 [`../AGENTS.md`](../AGENTS.md) 流水线 **Step 3** 率先落盘（零离线附件）。完整 Schema 与 6 门禁排障按需读 [`gold-research-publishing`](../.agents/skills/gold-research-publishing/SKILL.md) 与 [`daily/DAILY_FORMAT_SPEC.md`](daily/DAILY_FORMAT_SPEC.md)。本规则不硬编码实时报价或利率，一切实时值以 **`data_snapshot.json`** 与 **`master_snapshot.json`** 为唯一真相源。

## 1. SSOT 唯一写入权与 D1 双轨动态门控

- **SSOT 与红灯锁**：本轨率先更新 `data_snapshot.json`（`edition_id`、`as_of_short`/`as_of_bjt`、多指数 `index_matrix`【伦敦金 `XAU`→COMEX `GC`→沪金 `AU0`→上金 `Au99.99`/`Au(T+D)`→银】、四关 `tier1_gates[4]`、`tier_code`/`new_buy_allowed`、Cboe VIX 十日表与 `vix_daily_row_checks`、`DFII10`/`T10YIE`/TIPS 独立观察日与来源、无日期键 `etf_cn` 与纯读者中文 `data_caveats`）。当 `tier_code == "Tier 0"` 或 `new_buy_allowed == false` 时，右侧 Track B 追涨、杠杆及全部金矿股/金矿基严锁 0% 禁标绿，仅在经 `gold_dual_track_authorization` 核验 `mode == "left_base_only"` 时允许受控陈述低费实物金 ETF Track A 左侧底仓上限。BTC 守 `银发〔2026〕42号`（0% 只读）。
- **D1 左右双轨动态门控（[`entry_rules.py`](entry_rules.py)）**：退役静态 `2.72%` 悬崖，启用 **Track A 波动率目标底仓（0–7%）+ Track B 宏观趋势动量仓（TSMOM 60/120 + DFII10 分位，0–8%）**，并由 `evaluate_gold_left_right_gate` 区分三态：① **`full_red_halt`**（VIX≥35 叠 |2Y-EFFR|≥100bp / 上金所溢价≥25 元 / 非有限数）左右均锁 0%；② **`left_base_only`**（非熔断 + ≥2 项左侧触发且境内溢价出清/波动受控）放行空仓/轻仓者在 **Track A 上限内分 3 批限价建低费实物金 ETF 底仓**，而右侧 Track B 与高弹性金矿股/矿基仍严锁 0%；③ **`dual_open`**（旧四关全过）放行右侧分批 `30%+45%+25%`。每刊须左右双轨并陈（含深坑阶梯），受控表述须符合 `gold_left_track_a_clause_allowed`。
- **主报告 5 大触发与时间窗**：常规班次仅核 `master_snapshot.json`，命中 ① 换档、② 现货偏离 ≥3% 或国内料价 ≥25 元/克、③ 12 大行中位或四大央行路径实质变、④ 深熊/60 日新高止损触发、⑤ 重大税制渠道升级才同步主报告。`market_calendar.json` 覆盖 ≥30 天（核证 90 天）；`edition_validation.py` 支援 `0730`/`1130`/`1800` 单向窗 `[-5m, +6h]`（收敛为每周 11 班，保留 `1130` 兼容）。非 Cboe VIX 发布窗且无合格盘口时 `vix_live`/`vix_live_as_of` 同空。

## 2. 编辑、SVG 与合规渠道红线

1. **时区与信源**：严禁把国内 02:30 夜盘与纽约 06:00 终盘时差混作“国内溢价”；美股 `GLD`/`GDX` 守白名单（`StockAnalysis`/`Investing`/SSGA/VanEck），**禁用 `Barchart`**；单跑回退 5+1。
2. **版面与 SVG**：落实小白三层、跨资产传导链、48h 双向剧本、全量黄金政策新闻（入 `policy_calendar.json` 与 `#sec-market-news`）及 4 列 7–14 天日历；导语 ≤160 字、同数 ≤3 次、计数与 `DAILY_SIGNAL_NOISE` 一致；Layer 0–1 零感叹号（全篇 ≤5）、禁 13 煽动词、加粗 ≤14%、裸数不套反引号、零内部词/审计腔/说教口号；3 张 640px 标准 SVG + 1–2 张 `DAILY_VISUAL` 零碰撞（`L1` 静默牌暖琥珀菱形禁绿）。`SCORECARD.md` 仅登可证伪预判。
3. **合规渠道与税制（见 [`scripts/gir_core/tax_rules.py`](../scripts/gir_core/tax_rules.py)）**：境内聚焦合规场内黄金 ETF（低费 0.20% 选 `518660`/`518850`；`518880`/`159934` 属 0.60% 流动性标杆）、场外联接 **`008142`/`008143`**（按最新合同与 2026 费改核对，适用份额满 1 年免销服费，旧版 `008143` 满 30 天免赎回）、国有四大行实物金条（不拆原塑封留票证）与银行积存金，禁推已停办零售场外账户贵金属业务。按财税 2025 年 11 号公告区分场内与实物出库；`02840.HK` 明示美国 6 万美元非居民遗产税门槛并提示 `IGLN.L`/`03081.HK`。

## 3. 原子写盘与交付门禁（Step 3 → Step 5）

中小文件单份 `write_file`；增长账本 `CHANGELOG.md`/`AUDIT_LOG.md` 写 `_ledger_patch.json`（标记置于第 1 行）走 `scripts/patch_state_dbs.py --prepend-gold-ledgers`（跨月先 `--archive-gold-ledgers`）。运行 `python3 gold/lint_readability.py --strict gold/daily/<本刊>.md` 须 `0/0`；Step 5 经 `--append-gold-rsi` 追加 `rsi_metrics.json`（`RSI_PLAYBOOK.md` ≤180 行），随 `fetch_kline_data.py --scope all`、`publish_site.py`（S1–S7）与 `edition_run.py complete` 闭环上线。
