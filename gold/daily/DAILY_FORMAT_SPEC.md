# 黄金研报《收敛主刊与全景主报告编写宪章》（永久规范）

> **永久铁律（`CONVERGED_CUTOVER = 2026-11-26_1800`）**：按需发刊（参考 11 班/周：周一至周五 `07:30` + 周日至周五 `18:00`，兼容手动 `11:30`、周末专项与局部休市）及全景主报告均执行**纯网页直读 · 同源异构 · 双快照防撕裂 · 小白三层 · 零内部泄露 · 640px 零碰撞 SVG + 交互 K 线**。*（`< 2026-11-26_1800` 旧刊由质检器兼容校验。）*

---

## 一、六大呈现铁律与正文红线

1. **紧迫度牌 + `.sn-grid`**：首屏紧迫度牌**禁绿色**（`L1` 渲染琥珀菱形 `.dot-diamond`）：`⚪ L0 沉稳灰蓝`（无操作）、`🟡 L1 暖琥珀`（仅预案非买点）、`🚨 L2 深红警示`（正式信号）。紧接 `.sn-grid` 信号（0–2）vs 噪音（3–5），导语条数与 `DAILY_SIGNAL_NOISE` 数组长度须精确一致（Gate 0）。
2. **小白三层 × 四层洋葱收敛结构**：
   - **Layer 0（30 秒结论）**：4 张 KPI 卡（`.kpi-strip.cols-4`，兼容 4–6，`sub ≤17` 汉字）+ 静默牌 + 唯一红绿灯 + ≤80 字白话结论与底线风险（优先元/克）。
   - **Layer 1（钱包实算与行动卡）**：`.sn-grid` + 四步红绿灯（`X/4`）+ D1 左右双轨（`left_base_only` 仅低费实物金 ETF Track A 按 `gold_left_track_a_clause_allowed` 受控陈述，Track B/杠杆/金矿股锁 0%）+ 水位尺 + **10 万/1 万钱包实算**（6 周内锚现行汇率，跨年标区间）+ **A/B/D/C 卡**（A 右侧 `30%+45%+25%`、左侧 `30%+40%+30%`，落实 `008142`/`008143` 合同与费改；B1 轻仓/B2 重仓/B3 浮盈；D 宏观；C 婚庆/实体）。
   - **Layer 2（深度专题）**：须以 `# 第二部分`/`## 专题一`/`## 周末专题` 或 `DAILY_LAYER_BADGE(deep)` 起头；嵌 3 张 640px 矢量图 + 1–2 张 `DAILY_VISUAL`；覆盖全量黄金官源要闻（入 `equity/state/policy_calendar.json`，首页 `#sec-policy-calendar` 6–9 条、单页 `#sec-market-news` 无上限，核心走完 5 环传导链）+ 4 列 7–14 天全北京时间日历（纯中文级别，禁裸 `P0`/`P1`）。主报告配 7 张 640px 矢量图，不互抄。`DAILY_GLOSSARY` 可选（0–1）。
   - **Layer 3（进阶复核）**：`DAILY_LAYER_BADGE(pro)`，保留精确口径、中文档位阈值、期货/特定品种/期权适当性与官方自查；`DAILY_TRUST_BAR` 可选（0–1）；版本 Diff 与核验明细分离至 `AUDIT_LOG.md`/`CHANGELOG.md`。
   - **5 模块映射**：Layer 0 → ① 3 分钟速读与 4 卡；Layer 1 信号水位 → ② 主线、政策与传导；Layer 2 专题+3 图 → ③ 深度专题；Layer 1 钱包+卡 → ④ 实操与风控；Layer 2 日历+Layer 3 → ⑤ 日历与官方溯源。
3. **单一真相刻度**：废除 `六灯`/`X/6`（含全角 `／6`），禁「过 0–3 关即可转黄/开新仓」（Gate 5）。统一【历史水位尺】+【四步红绿灯（`X/4`；四关仅必要条件，须核正预算、时效与熔断）】。`left_base_only` 仅允许 `gold_left_track_a_clause_allowed` 单句表述，以句号 `。` 与 Track B/杠杆/金矿股 `0%` 隔开。
4. **三档词表与密度红线**：
   - 严分【客观事实】/【逻辑推论】/【概率与失效红线】，平等温和语调。
   - **一档（裸用）**：`ETF`、`VIX`（首现附恐慌指数）、`GLD`/`GDX`、`鹰派`/`鸽派`/`提保`/`轧空`/`逼空`/`上影线`。
   - **二档（首现括注或浮窗）**：`DXY`、`COT`、`CDS`、`CFTC`、`DFII10`、`2Y−FF`、`ON RRP`、`HY/CCC OAS`、`IOPV`、`bp`。
   - **三档（FAIL）**：全篇（含 Layer 2/3 与全部组件）严禁：① 内部词/版本号/文件名（`V2.x/V5.x/V6.x/V7.x`、`Subagent`、`红队`、`法证`、`master_snapshot.json`、`data_snapshot.json`、`market_state.json`、`multi_asset_channels.json`、`etf_universe.json`、`deep_dossiers.json`、`market_calendar.json`、`policy_calendar.json`、`notify*.json`、`*.sqlite3`、`_*_patch.json`、`audit_ledger.md`、`RSI_PLAYBOOK(.md)`、`rsi_metrics.json`、`sidecar.json`、`permissions.json`、`unified-edition.prompt.md`、`DAILY_FORMAT_SPEC.md`、`DAILY_REPORT_SPEC.md`、`GEMINI.md`、`AGENTS.md`、`SKILL.md` 及任意 `*.py`）；② 裸 `P0`/`P1`/`P2` 与 `.pdf`/`.docx`/`/releases/download/`；③ 6 口号（`小白词典`/`直接抄`/`蠢事`/`1分钟定心丸`/`1 分钟定心丸`/`保命铁律`）。Layer 0–1 另禁：`stop-through`/`IFRS 9`/`HQLA`/`FVOCI`/`ROTCE`/`Call Wall`/`Put Wall`/`负 Gamma`/`R²=`、未消歧人名（`Daniel Ghali`/`Michael Hsueh`）、`子代理`/`63 路`、`梭哈`/`做T`/`短线波段`/`高弹性`、`收红`/`收绿`/`翻红`/`翻绿` 及平行打分。
   - **密度**：Layer 0–1 感叹号 **0**（FAIL），新刊全篇 **≤5**；禁 13 煽动词（`神准`/`分毫不差`/`100%胜率`/`100% 胜率`/`无情推翻`/`核雷`/`拉爆`/`血洗`/`焊死`/`史诗级`/`史诗轧空`/`彻底打脸`/`惊天验证`）；Layer 0–1 段 ≤240 字、Layer 2 ≤220–250 字（Gate 4 警告 >260）、导语 ≤160 字；加粗 ≤14%；裸数字不套反引号；同核心数字 ≤3 次；禁运维腔（「旧缺口清零」「挂账核销成绩单」）。
5. **缺口、官源口径与结案纪律**：
   - 关键数配 `[读数+水位+含义]`；缺口入纯中文 `data_caveats`。每刊须含 1 句利率→汇率→信用→大宗→股票 ERP 传导链、48h 双向触发线及四情景概率（合计=100%）。
   - 日本 CPI 分日央行版（权重 9162）与欧美版（6959）；上期所夜盘分 `02:30`（金银）/`01:00`（有色）/`23:00`（黑化）；LME 守 17:00 对 17:00；禁混异时点国内外价作溢价，禁 05:00 盘后归因 02:30 内盘。
   - **黄金结案（`GOLD_SETTLEMENT`）**：验真晚于 `2026-12-15 18:00` CST 的计分行，依据栏须有且仅有 1 个 `<!-- GOLD_SETTLEMENT {"known_at":"YYYY-MM-DDTHH:MM:SS+08:00"} -->`（最晚可知时刻 ≤ 验真节点）；晚到另栏补录，旧记录另附勘误；禁加权益 `PUBLIC_FORECAST`。`SCORECARD.md` 仅记可证伪投资预判，禁混回补工单。
6. **640px 零碰撞 SVG**：全图 `viewBox="0 0 640 ..."`、主字号 ≥10.2px（辅 9.8–10.0px）、经 `svg_esc()` 剔位图 Emoji（保留 `✓`/`✕`）。图 1 `vb_h=284` + `_svg_label_pill()` 2D 避让；图 2 1:1 线性 + 动态 `x_zero` + 红涨绿跌 + `highlight` + 独立反向栏；`DAILY_VISUAL` 纳入 Gate 4B。

### `## 关键结论与失效条件`（`>= 2026-11-29_0730` 必填）
深度区以 `- **核心判断**：…` 单行列表写齐六项：核心判断、传导机制、支持证据、反面证据、复算、失效条件（注明国内/海外/跨市场与品种/单位/交易日/时区/时点）。支持与反面附**不同非裸首页直接 HTTPS 原出处**（禁包 `<code>`/`<strong>`），反面含 `research_depth.py` `_COUNTERPOINT` 转向词；`复算` 在行内反引号内含**唯一 1 条严格 2 操作数算式**（`a op b =/≈ c`）及单位含义；失效条件写清指标、方向、阈值、晚于截点的期限与动作。详见[六条样例](../../.agents/skills/equity-research-editorial-qa/references/master-research-and-sources-playbook.md#4-每篇新刊的论证与失效条件)。

---

## 二、五轨矩阵（同班次修订加 `_r2`）

| 轨道 | 文件名 | 行情锚点 | 3 图映射 |
| :--- | :--- | :--- | :--- |
| **07:30 早报** | `daily/YYYY-MM-DD_0730_早报_黄金深度研报.md` | 纽约 06:00（夏 05:00）、COMEX 02:30（夏 01:30）、国内 02:30 夜盘、隔夜宏数、07:30 亚盘 | 图 1 隔夜折线 · 图 2 跨资产 · 图 3 水位+四步灯 |
| **11:30 午报**（手动/历史） | `daily/YYYY-MM-DD_1130_午报_黄金深度研报.md` | 上金所/沪金 11:30 与 `XAU×USD/CNY÷31.1034768` 同刻溢价、金条金店、09:15–09:30 宏数；非 VIX 窗 `vix_live*` 同空 | 图 1 亚盘分时 · 图 2 亚盘分化 · 图 3 午盘水位 |
| **18:00 晚报** | `daily/YYYY-MM-DD_1800_晚报_黄金深度研报.md` | 上金所 15:30、上期所 15:00/龙虎榜、A/H 矿饰、`usd_cny_1630`、伦敦与欧数 | 图 1 亚欧分时 · 图 2 亚欧分化 · 图 3 水位+四步灯 |
| **周末专项**（参考周日 18:00） | 沿用对应文件名，主标题标`（周末专项版）` | 休市沿用周五终盘；追踪 XAUT/PAXG、BTC 只读温度计（守 `银发〔2026〕42号` 0% 禁配仓与导流）、持仓周报、线下客流、中东股市 | 图 1 五日复盘 · 图 2 全周 · 图 3 静态水位+下周门槛 |
| **局部休市叠加** | 沿用当日文件名，标休市与复盘时点 | `market_calendar.json` 驱动：A 类美休/半日（黑五/平安夜支持 VIX `provisional_close`）、B 类中休（放行金店对齐）、C 类欧英日港印 | 同对应班次 3 图，禁伪造休市日 K 线 |

---

## 三、11 个 `DAILY_*` Schema、四关与双轨凭证

所有组件置于 `<!-- DIRECTIVE_NAME { ...JSON... } -->`。`DAILY_META` 必填 `edition_id`（`YYYY-MM-DD_HHMM[_rN]`）与 `as_of_short`（`YYYY-MM-DD HH:MM`，与快照逐字一致）。**Gate 5（`gold/edition_validation.py`）校验 `as_of_short` 落于 `[-5m,+6h]`**（`MAX_EDITION_EARLY=5min`/`MAX_EDITION_LAG=6h`）；`gold_authorization.py` 校双轨同档且 `0 <= 权益 - 黄金 <= 6h`。日历 ≥30d（<60d 提示）、核证 90d。数字由 `chart_input.py` 规范化，符号文字入 `val_label`。

1. **`DAILY_META`**：`{"edition_id", "as_of_short", "tag", "timestamp", "summary", "accent", "footer_title", "kpis": [{"label", "val", "sub"} × 4–6]}`
2. **`DAILY_VERDICT`**：`{"level": "L0"|"L1"|"L2", "badge", "traffic_light", "tier_code": "Tier 0..3", "new_buy_allowed": bool, "tier1_passed": int, "headline", "bullets": [str × 3], "risk_line"}`（`badge` 禁 `🟢`）
3. **`DAILY_SIGNAL_NOISE`**：`{"title", "signals": [{"head", "body"}], "noises": [{"head", "body"}]}`
4. **`DAILY_PERSONA`**：`{"title", "cards": [{"group": "A"|"B"|"D"|"C", "heading", "subtitle", "actions": [str], "avoid"}]}`
5. **`DAILY_GLOSSARY`**（0–1）：`{"title", "terms": [{"term", "plain"}]}`
6. **`DAILY_LAYER_BADGE`**：`{"tone": "deep"|"pro", "label"}`
7. **`DAILY_TRUST_BAR`**（0–1）：`{"title", "items": [str × 3], "note"}`
8. **`DAILY_CHART_TIMELINE`**：`{"title", "subtitle", "note", "y_min", "y_max", "y_ticks"?, "unit_prefix"?, "unit_suffix"?, "ref_lines": [{"val", "label", "color", "align": "start"|"end", "x"?, "dy"}], "highlight_zones": [{"start_idx", "end_idx", "label", "fill", "text_color"}], "points": [{"time", "val", "val_label", "desc", "color", "label_pos": "above"|"below", "dx"?, "dy"?, "anchor"?, "highlight"?}]}`
9. **`DAILY_CHART_CROSS`**：`{"title", "subtitle", "note", "linear_cap_pct", "items": [{"label", "pct", "pct_label", "tag", "highlight"?}], "reverse_items": [{"label", "detail"}]}`（`label` ≤8.5 汉字，>9.5 阻断 / >9.0 警告）
10. **`DAILY_CHART_SWITCH`**：`{"title", "subtitle", "note", "status_line", "status_color"?, "gauges": [{"label", "value_text", "pct", "threshold_pct"?, "color"}], "checks": [{"id": "real_yield"|"rate_spread"|"vix"|"ny_close", "name", "passed": bool, "line1", "line2"} × 4]}`
11. **`DAILY_VISUAL`（`scripts/visual_widgets.py`，Gate 0 + 4B）**：公共必填 `{"type": "waterfall"|"bar_compare"|"anchor_range"|"flow_chain", "title"}`（可选 `subtitle`/`takeaway`/`note`）：
    - **`waterfall`**：必填 `"bars"`（2–8，禁 `items`）`[{"label", "value", "kind"?: "start"|"add"|"sub"|"total"|"compare", "val_label"?, "tag"?, "color"?}]`，可选 `"unit"`、`"benchmark": {"value", "label"?, "color"?}`；
    - **`bar_compare`**：必填 `"items"`（≥2）`[{"label", "value", "val_label"?, "tag"?, "color"?, "highlight"?}]`，可选 `"max_val"`/`"min_val"`/`"callout_badge"`/`"threshold": {"val", "label"?, "color"?}`（用 `"val"`）；
    - **`anchor_range`**：必填 `"items"`（≥1）`[{"name", "code"?, "current", "anchor_low", "anchor_high", "unit"?, "stance"?: "base"|"lock"|"watch"|"avoid", "stance_label"?, "gap_label"?, "hint"?}]`（`anchor_low <= anchor_high`）；
    - **`flow_chain`**：必填 `"steps"`（3–6，禁 `nodes`/`items`）`[{"title", "step"?, "metric"?, "desc"?, "tone"?: "red"|"orange"|"amber"|"green"|"teal"|"blue"|"slate"}]`。

### 四关证据（`tier1_gates` 与 `checks` 同序，`edition_validation.py` 复算）

| `id` | 原始精度证据与过关条件 |
| :--- | :--- |
| `real_yield` | `dfii10_fred_official_pct ≤ 2.72`，附美东 `dfii10_fred_observation_date` 与 FRED DFII10 直链 `dfii10_fred_source`。`t10yie_fred_pct` 附 `t10yie_fred_observation_date`/`t10yie_fred_source`。估算用 `dfii10_implied_estimate`（`observation_date`/`nominal_pct`/`nominal_source`/`breakeven_pct`/`breakeven_source`/`implied_real_pct`，G6 复算，无法同日则省）。 |
| `rate_spread` | `(us2y_pct - effr_pct) × 100 ≤ 55` bp，记 `effr_observation_date`、`effr_source`（纽约联储 `/api/rates/unsecured/effr/search.json?startDate=...&endDate=...` 或 FRED）与 `effr_verified_at`（≤截点、≥次营业日美东 09:00；省旧 `effr_published_at`）。延迟留前值并在 `data_caveats` 记 `id=effr_release_delayed`、`market=gold`、`category=delayed_official`，第二关不过。`spread_2y_ff_bp` 容差 ≤0.5 bp。 |
| `vix` | 10 条 Cboe 日收 `vix_10d_session_closes`（`{"date","close"}`）；自 `2026-12-01` 早班起须 `< 30` 或（较十日峰回落 `≥ 10%` 且 `< 35`），共用 `gold/entry_rules.py`。CSV 延迟时 `vix_daily_row_checks` 标 `provisional_close`（3d 核销）或 `pending`（假日 4h 复查）；`no_row_confirmed` 附 Cboe `confirmation_source` 或 `next_published_date > day`。盘中须同发布窗且 ≤30m，否则 `vix_live`/`vix_live_as_of` 同空。 |
| `ny_close` | `spot_gold_ny_close_date == tier1_gate4_target_date`（`tier1_gate4_threshold_date` 为前一有效交易日）且 `spot_gold_ny_close_usd > tier1_gate4_threshold_usd`（未舍入）。 |

*时点纪律*：沪金平价用同分钟外盘与汇率，结算价单列；持仓榜单余额变动与会员增减分列；纽约联储 SOFR 08:00 / EFFR 09:00 ET、伦敦金 10:30 / 15:00 UK（官站午夜发），逐机构换算夏冬令时。

### 双轨凭证、授权与可执行金额
1. **`gold_dual_track.input_receipts`**（`> 2026-12-15_1800` 必填）：`commodity_sha256` 核 `equity/state/non_equity_commodities/<摘要>.json`、`captured_at` 与 XAU `received_at`，取截至纽约收市 ≥200 条升序收盘（盘中价禁拼日线）；`dfii10_sha256` 核 `gold/evidence/<摘要>.csv` 与带时区 `dfii10_received_at`（均 ≤ 黄金截点），取严格早于纽约收盘日最近 2,520 条有效观测（末次滞后 ≤7d），同 `gvz_close` 复算。
2. **授权与钱包**：依 `gold/dual_track_inputs.py` 与 `gold_authorization.py` `verify_gold_execution` 复算；缺证/过期/熔断/预算为零禁新增。左侧限 `LOW_FEE_GOLD_CODES`（`518660`/`518850`）按 `left_cap_pct` 取严，余渠道/矿股不继承；`new_buy_allowed` 仅映右侧；`a_class_tranche_split` 维持 `30%+45%+25%`，左侧 `30%+40%+30%` 与账户百分比分句写。钱包先扣存量与挂单，正文/卡片/图表/自选同口径；基金/金条回购/境外税负逐合同与属地核实。

### 快照核心字段（详见[黄金快照契约](../../.agents/skills/gold-research-publishing/references/directives-and-snapshot-schema.md)）
- `gold_dual_track`、`index_matrix`（6 项 `rank` 1..6：`cmd_XAU`/`cmd_GC`/`cmd_AU0`/`cmd_Au9999`/`cmd_XAG`/`cmd_AG0`）、`etf_cn`（6 码）、`sge_same_ts_premium_rmb`、`spot_gold_2026_peak_usd`、`pboc_gold_reserves_*`、G6 字段（`fair_value_usd`/`fair_value_rmb` ≤0.6、`gdx_gld_ratio` ≤0.0006、`spot_gold_live_change_pct` ≤0.06）、`usd_cny_1630`、`cfets_fixing_date`、`bank_2027_*_sample_count`、`master_snapshot.json` 对称字段、`data_caveats`（8 枚举：`holiday_thin`/`provisional_close`/`delayed_official`/`source_conflict`/`partial_data`/`single_source`/`publication_exception`/`other`，`next_review` 严格未来班次）。

---

## 四、账本标记、门禁与发布闭环

Step 0–5 流水线、10+1 调研与权限白名单以 [`../../AGENTS.md`](../../AGENTS.md) 和 [`../AGENTS.md`](../AGENTS.md) 为准。黄金轨强制校验：
1. **三账本同期标记**：严检前须登记 `GOLD_EDITION_CHANGELOG`（含 `GOLD_LEDGER_ENTRY` 四张清单）、`GOLD_EDITION_SCORECARD`（含 `GOLD_SETTLEMENT`）与 `GOLD_EDITION_REVIEW`（必填 `edition_id`/`as_of_short`/`note`/四关 HTTPS `sources`/`forecast_review`，`status` 限 `settled`/`none_due`/`pending_evidence`，禁 `"tracked"`）；`CHANGELOG.md`/`AUDIT_LOG.md` 走 `_ledger_patch.json` + `--prepend-gold-ledgers`（跨月先 `--archive-gold-ledgers`）。
2. **6 门禁严检（`0/0`）**：`python3 <REPO_ROOT>/gold/lint_readability.py --strict <REPO_ROOT>/gold/daily/<本刊>.md`（同步改主报告时一并传入），覆盖 **Gate 0–5 / 4B / G2–G7 / S2**。
3. **盲审、复签与监测**：Step 5 按根契约跑 `edition` → K 线 → 封口前 S1–S7 → `close`/`verify` → `--inspect review-candidate` → `--append-gold-rsi` → `--append-equity-rsi`（同候选同源验签通过可 `reuse_gold_source_evidence: true`）→ `publish_site.py --edition-token <token>` → `complete <token>`。`realtime_monitor.py` / `wechat_notify.py` 只读消费快照（状态入 `.git/realtime-monitor.sqlite3`），日刊不自动启用。
