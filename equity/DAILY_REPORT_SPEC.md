# 全球权益与多元渠道纯网页出版与排版唯一规范（`equity/DAILY_REPORT_SPEC.md`）

> 适用于 `<REPO_ROOT>/equity` 全部三市日报、守望刊、三份旗舰手册、21 张矢量 SVG（`A1–A7`/`H1–H7`/`U1–U7`）、三库、政策日历、`klines/*.json` 及 `daily/{INDEX,CHANGELOG,SCORECARD}.md`。纯网页唯一交付（零离线附件）；一切实时值以 `../gold/data_snapshot.json` 与 `state/*.json` 为准，本规范不硬编码实盘数值。**严禁在任何读者可见交付物中泄露本文件名、版本号或内部工程词。**

---

## 一、读者可见红线与 Gate 3B 量化排版

1. **零内部工程/后台噪声与说教口号**：读者可见正文、JSON、SVG 与 `data_caveats` 严禁出现版本号（`V9/V10`）、`Subagent`、红队/法证、脚本名（含 `patch_state_dbs.py`/`svg_geometry.py`/`fetch_kline_data.py`）、规则/快照/补丁/账本/RSI 文件名（`AGENTS.md`/`GEMINI.md`/`DAILY_REPORT_SPEC.md`/`SKILL.md`/`sidecar.json`/`permissions.json`/`unified-edition.prompt.md`/`market_state.json`/`data_snapshot.json`/`_*_patch.json`/`audit_ledger.md`/`RSI_PLAYBOOK`/`rsi_metrics.json`/`Tier A/B/C`）与说教口号（`1 分钟定心丸`/`小白词典`/`直接抄`/`蠢事`/`保命铁律`）。标题导语禁写「旧缺口清零」「核销成绩单」等运维腔，正文仅留读者自查所需的官方出处。
2. **反引号白名单**：证券、ETF、转债、期货、指数代码（如 `000001`、`601398`、`03067`、`511380`、`IF2612`、`BRK.B`）及「复算」完整行内公式可用反引号；普通数字、涨跌幅、金额、股票中文名与情景概率条禁用反引号。
3. **Gate 3B 量化密度与图件配额**：
   - 标题目标 日报 ≤27 字 / 旗舰 ≤36 字（警告 >32/>38）；一句话结论 ≤50 字（警告 >60）；导语 ≤200 字（推荐 ≤160）；**同一核心数字正文重复 ≤3 次**。
   - 粗体占比 5%–12%（警告 >13.5%）；单段 ≤130 字（警告 >180）；列表项 ≤160 字（警告 >210）；`CHANGELOG.md` 单条 ≤130 字；常规表 ≤5 列（`SCORECARD.md` ≤6 列）、单格 ≤2 个原子信息点，日报焦点股表 3 列适配窄屏。
   - `main` 主刊必含 **≥2 张 SVG**，`holiday_watch` 建议 **≥1 张**，旗舰 **7 张**；落实“清晰四件套”（结论标题、`viewBox 850` 字号 ≥9.0 零碰撞、常态带/警戒线、图底一句话看懂）。`CHART_A2` 期指贴水 `ann_disc` 正数为折价贴水、负数为升水，柱色涨 `#c2410c`/跌 `#0f766e`；`as_of_year_float` 按 `year + day_of_year / 365` 保留 3 位小数。
4. **小白三层递进与 3 层术语**：贯彻 **L0（30 秒红绿灯结论）→ L1（3 分钟主线 + 10 万/1 万钱包实算与三步怎么买）→ L2（7 维硬证 + 12 渠道/ETF/焦点股）→ L3（官方自查 + 透明披露 + 关键词白话速查）**。`DXY`/`COT`/`CDS`/`ERP`/`IRR` 首现配白话括注或交由术语浮窗；避免裸写 `ON RRP`/`IOPV`/`数字+bp`/`熊平`/`¢` 及裸期限 `2Y..30Y`。
5. **四灯、四色锁仓、物理一致、时区与危机熔断**：
   - 统一四灯与**左右双轨并陈**：**🛡️ 红灯防守期 / 🟡 黄灯试探期 / 🟢 绿灯主攻期 / 🚀 顺风加码期** 反映右侧趋势温度；每刊须同步披露 **左侧明确抄底/价值分批窗口 × 右侧趋势防守 × Layer-0 硬排雷红线**（含四大核心市场对称深坑阶梯与 3 批分批限价纪律），逐项披露 **6 维体检拆解**（禁写“其余均 0”）；四色锁仓 `🟢 当下底座`（`●`）｜`🔵 🔒未来主攻`（`◆`+锁，解锁锚严格低于现价）｜`🟡 分歧观察`（`▲`）｜`🔴 高危回避`（`×`）。
   - 27 对 A/H 满足 `PE_A/PE_H ≈ 1+AH溢价` 且 `Div_H/Div_A ≈ 1+AH溢价`；硬拦截 3 项已证伪误导（`159545`/`159792`“零溢价”、红筹一律 28% 税、转债末日卖出免 20% 个人税）。
   - **危机四阀**：VIX 连 2 日 >30 / USD/JPY 3 交易日跌幅 >3% / 10 年美债 >5.25% / 港股叠加金管局总结余 <400 亿港元；AI 同源 ≤20%、单股 ≤8%。`usdjpy_3d_evidence` 须登记同源同当地时刻同价类的 T 与 T−3 报价（含 `source_url`/`timezone`/`local_time`/`price_type`/`available_at`/`start`/`end`，工作日休市附 `closed_dates`/`calendar_url`），`usdjpy_3d_change_pct = 100×(T÷T−3−1)` 全精度严格低于 `-3%` 触发，缺端填 `null` 标“三日变动待核”。
   - 北京时间为主，**07:30 美股早刊严禁提前写当班 07:30 后盘后终盘**；涨跌写“上涨/下跌”配正负号（禁 `收红/收绿`）；美股带中文名 + ≤10 字标签；配置列求和 = 100%，10 点条求和 = 10；自检卡 100% 正向“全选是”含 ≥2 条当期特化项与「事前验尸」。

---

## 二、每篇主刊六件套、`DAILY_VISUAL` 与结构化区段

多指数优先级按 `../AGENTS.md` §2.1 升序（A 股必以 **上证指数 `000001` #1** 领衔）。每篇 `main` 必含：
1. **跨资产传导链**：1 句「利率 → 汇率 → 信用 → 大宗 → ERP」。
2. **双层全量官源新闻 + 4 列 7–14 天日历**：取消 1–2 条上限，同步 `state/policy_calendar.json`（首页 `#sec-policy-calendar` 精选 6–9 条 `home_featured: true`，单市 `#sec-market-news` 按 `affected_markets` 无上限呈现，重磅走完 5 环传导链；日历表纯中文徽章禁裸 `P0`/`P1`，严守黄金红灯锁；简报 `source_url` 指向原文，多事实补 `source_urls`）。
3. **48 小时双向催化剧本**（上行/下行触发线与条件动作）与 **10 万/1 万元回撤压力实算**（合计 100%）。
4. **差异化四情景 10 点进度条**（禁套 `4-3-2-1`）与 **1–2 张 `<!-- DAILY_VISUAL {...} -->` 矢量图**（`waterfall` `bars` 2–8、`bar_compare` `items` ≥2、`anchor_range` `items` ≥1 且 `anchor_low<=anchor_high`、`flow_chain` `steps` 3–6）。

- **T-0 官源四铁律与 24h 焦点股扫雷**：日本 CPI 直核 `stat.go.jp` 区分日央行核心（权重 9162）与欧美版剔全食品能源（权重 6959）；香港金管局查当日 `hkma.gov.hk` 含未来两日预测；上期所夜盘严分 `02:30`（金银）/`01:00`（有色）/`23:00`（黑色化工）且 LME 守 17:00 同盘口；高溢价 QDII 严分“停申/仅赎”与“恢复申赎”；4–6 只焦点股必查近 24h 公告并按现价实算股息与 PE，同步 `deep_dossiers.json` 刷新 `updated_at`。
- **`## 关键结论与失效条件`**（每篇新稿必含，置 `DAILY_META_JSON` 前）：6 条单行列表，依次 `- **核心判断**：…`（纯白话无反引号/内部加粗）、`- **传导机制**：…`、`- **支持证据**：…`、`- **反面证据**：…`（正反附不同 HTTPS 原文并写削弱条件）、`- **复算**：…`（同口径含单位与一行内算式）、`- **失效条件**：…`（指标/方向/阈值/晚于截点期限与处置）。详例见 `.agents/skills/equity-research-editorial-qa/references/master-research-and-sources-playbook.md`。
- **`## 周末新增与下一交易日预期`**（周末新稿必含）：交代上篇截点至本班实查窗口、对象与一手链接、新增事实及传导/反证，给出下一交易日基准/上行/下行条件；周日晚汇总下周 5 交易日催化。
- **`<!-- DAILY_META_JSON {...} -->`**：置 `.md` 末尾，必填 `edition_id`、`edition_type`（纯中文灯号，可选 `data_caveats`）。

---

## 三、7 维度大盘、12 渠道、181+ ETF / 231 股与 K 线

1. **三市 7 维度大盘**：① 宏观与政策配管；② 估值、ERP 与盈利；③ 流动性、广度与微结构；④ 信用与衍生品（中金所贴水/席位、港股夜期与 CBBC、美债/HY/CCC/VIX）；⑤ 地缘关税政策；⑥ 社区/预测市场与辟谣；⑦ 跨市场联动、四阀熔断与四情景。
2. **12 大合规渠道**：目录见 `../AGENTS.md` §2.2，税制唯一实现见 `scripts/gir_core/tax_rules.py` 与 `dual_account_tax_and_rules.md`。每班核验 `multi_asset_channels.json` 红黄绿灯/小白一句话/今日避坑，日报汇报异动（含大额存单 20 万 vs `2027-03-21` 10 万新规、`qdii_mrf` 10 元起普惠分轨与 LOF 拟议退市、`511380` 0.20% vs `511180` 0.30%、债基 2025-08-08 增值税、个养 1.2 万/3%）。
3. **181+ ETF、231 股与 480+ K 线**：`etf_universe.json`（配 `etf_fundamentals.json`）强制校验正交 `asset_class × region` 枚举与 **`asset_class == "gold" <=> gold_locked=True`**；`deep_dossiers.json`（配 `stock_fundamentals.json` 与 `scripts/valuation/engine.py` 8 范式）弹性维护 65–85 只/市（基准 231 只：A 76/港 75/美 80），禁模板套话，覆盖 ① 护城河、② 财务/FCF/债墙、③ 估值/无风险锚/AH 比价、④ 股东回报/筹码、⑤ 政策与财报日历、⑥ 空头证伪底线、⑦ 低于现价的 IF→THEN 安全锚（叠加 K 线）与 ETF 替身；`klines/*.json` 由 `fetch_kline_data.py --scope all` 刷新 480+ 标的（68 核心基准，生成时刻 ≥ 权益截点）过 Gate S7。

---

## 四、收敛节拍、休市调度、旗舰 5 触发与后台隔离

| 班次（CST · 窗 `[-5m, +6h]`） | 定位与刊型 | 刷新焦点与硬禁令 |
| :--- | :--- | :--- |
| **工作日 `07:30` 早报**（主力） | 三市 `main`（≥2 图）；休市 `holiday_watch`（≥1 图） | 隔夜美盘/美债/汇率/UCITS、美股 QDII、外币存理、港股夜期（核当夜开市）、A 股盘前逆回购/转债、4–6 只焦点股。**禁写当班 07:30 后美股盘后**；周一依 `us_last_cash_session` 封账。 |
| **工作日 `18:00` 晚报**（主力） | 三市 `main`（≥2 图）；休市 `holiday_watch` | 封账 A/港日终（15:00/16:10/16:30 汇率/中金所/南向/前日两融）、美股盘前与滞后盘后、债基/转债/REITs/非金商品与 QDII 日终、4–6 只焦点股。禁残留午盘过时措辞。 |
| **周日 `18:00` 晚报**（周度主力） | 三市 `holiday_watch`（≥1 图） | 汇总下周 5 交易日催化，轮换 6–10 只重点股，校准 12 渠道、181+ ETF 与 `SCORECARD.md`；休市保留原交易日。 |
| **`11:30` 午报与其余周末**（兼容） | 依 `edition_plan.py` 判定 | 午班锁 A 股 11:30 官收/午盘基差/10:30 QDII 复牌、港股 11:30–11:45 与 11:15 HIBOR（12:00 南向入 `data_caveats`）、隔夜美股盘后与亚盘期货；周六早美股遇正常周五发 `main`。 |

- **休市与 `_r2`**：开工跑 `equity/lint_equity.py --plan <edition_id>`；美股 `0730`/`1130` 按 `day - 1` 判定休市；同场补发加 `_r2`，跨午夜切割线 `05:30 CST`；非 Cboe VIX 窗且无合格盘口双轨 `vix_live`/`vix_live_as_of` 同空。
- **旗舰 5 触发与月初滚存**：① 灯号/仓位变 ≥0.5 成；② 核心指数偏离 ≥±5% 或破 200 日/200 周线；③ 四色评级变 ≥3 只或增删；④ 重磅政策改框架；⑤ 7–14 天刷新或月初滚存（走 `--rollover-equity-month`；更新 `report_meta_a_share.json` 同步 `edition_id`/`as_of_cst`）。
- **透明披露与 RSI 隔离**：缺数挂 `pending_backfills` 并入 `data_caveats`；`SCORECARD.md` 仅登可证伪预判；`RSI_PLAYBOOK.md`（≤180 行）与 `rsi_metrics.json`（`--append-equity-rsi`）隔离于 `state/`（Tier A/B/C）。
