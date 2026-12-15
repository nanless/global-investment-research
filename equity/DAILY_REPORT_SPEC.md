# 全球权益与多元渠道纯网页出版规范（`equity/DAILY_REPORT_SPEC.md`）

> 适用于 `equity/` 三市日报、守望刊、三旗舰、21 张 SVG（`A1–U7`）、三库、政策日历、`klines/*.json` 及 `daily/{INDEX,CHANGELOG,SCORECARD}.md`。纯网页交付（零附件）；实时值以 `../gold/data_snapshot.json` 与 `state/*.json` 为 SSOT；**禁在读者可见物中泄露内部文件名/版本号/工程词**。

## 一、读者红线与 Gate 3B 量化排版
1. **零内部泄露与说教**：正文/JSON/SVG/`data_caveats` 禁版本号（`V9/V10`）、`Subagent`/红队/法证、任何 `*.py`/规则/快照/补丁/账本/RSI 文件名、`Tier A/B/C` 与 6 口号（`1 分钟定心丸`/`小白词典`/`直接抄`/`蠢事`/`保命铁律`）；禁「旧缺口清零」「核销成绩单」运维腔。
2. **反引号白名单**：证券/ETF/转债/期货/指数代码及「复算」完整行内公式可用反引号；普通数字/涨跌幅/金额/中文股名/情景条禁用。
3. **Gate 3B 量化与图件**：
   - 标题 日报 ≤27 / 旗舰 ≤36（WARN >32/>38）；一句话 ≤50（>60）；导语 ≤200（推荐 ≤160，WARN >230）；同核心数 ≤3 次。
   - 粗体 `5%–12%`（`main` WARN `<4.5%` 或 `>13.5%`）；单段 ≤130（>180）；列表 ≤160（>210）；`CHANGELOG` 单条 ≤130；表 ≤5 列（`SCORECARD` ≤6）、焦点股表 3 列。
   - `main` ≥2 SVG、`holiday_watch` ≥1、旗舰 7 张；21 标准图 `viewBox 850` / `DAILY_VISUAL` `viewBox 640`，字号 ≥9.0 零碰撞；`CHART_A2` `ann_disc` 正数=贴水、负数=升水（涨 `#c2410c`/跌 `#0f766e`）；`as_of_year_float = year + (tm_yday - 0.5) / days_in_year`（`±0.004`）。
4. **小白三层与术语**：L0（30 秒结论）→ L1（3 分钟主线 + 10 万/1 万实算）→ L2（7 维硬证 + 12 渠道/ETF/焦点股）→ L3（官方自查 + 术语速查）。`DXY`/`COT`/`CDS`/`ERP`/`IRR` 首现括注；禁裸 `ON RRP`/`IOPV`/`数字+bp`/`熊平`/`¢` 及 `_BARE_TENOR_RE` 裸期限 `1M`/`9M`/`2Y`/`3Y`/`5Y`/`10Y`。
5. **四灯双轨、物理锁与熔断**：
   - 四灯（🛡️/🟡/🟢/🚀）配 **Layer-0 排雷 × Layer-1 左侧分批抄底 × Layer-2 右侧防守** 与 6 维拆解（禁“其余均 0”）；四色锁仓 `🟢 当下底座` / `🔵 🔒未来主攻`（锚<现价） / `🟡 分歧观察` / `🔴 高危回避`。
   - 27 对 A/H 按同日、同币种折算、同股本与盈利分派口径核 `PE_A/PE_H ≈ Div_H/Div_A ≈ 1+AH溢价`；硬拦 3 误导（`159545`/`159792`“零溢价”、红筹一律 28% 税、转债末日卖出免 20% 税）。
   - **危机四阀**：VIX 连 2 日 >30 / USD/JPY 3 交易日跌幅 >3% / 10Y 美债 >5.25% / 港银总结余 <400 亿；单股 ≤8%、AI ≤20%。`usdjpy_3d_evidence` 录同源同当地时刻同价类 T 与 T−3，`100×(T÷T−3−1)` 全精度 `< -3%` 触发，缺端 `null` 标“三日变动待核”。
   - CST 为主，**07:30 美股早刊禁写 07:30 后盘后终盘**；涨跌写“上涨/下跌”+正负号（禁 `收红/收绿`）；美股带中文名 + ≤10 字标签；配置和=100%，10 点条和=10；自检卡“全选是”含 ≥2 特化项与「事前验尸」。

## 二、主刊六件套、`DAILY_VISUAL` 与结构区段
多指数按 `../AGENTS.md` §2.1 升序（A 股 **上证 `000001` #1**）。每篇 `main` 必含：
1. **1 句跨资产传导链**（利率→汇率→信用→大宗→ERP）+ **48h 双向剧本** + **10 万/1 万压力实算** + **差异化 10 点条**（禁 `4-3-2-1`）+ **1–2 张 `DAILY_VISUAL`**（Schema 见 `chart_meta_schema.md`）。
2. **双层全量官源新闻 + 4 列 7–14 天日历**：同步 `state/policy_calendar.json`（首页 6–9 条 `home_featured: true`，单市 `#sec-market-news` 无上限；`events[]` 9 枚举 `category` [`top_politics`/`central_bank`/`macro_data`/`fiscal_policy`/`regulation_trade`/`geopolitics_energy`/`liquidity_treasury`/`market_structure`/`holiday_schedule`]、`region` [`CN`/`HK`/`US`/`EU`/`UK`/`JP`/`GLOBAL`]、`date_precision` [`exact`/`window_tbd`]、`horizon_days >= 14`、整数 `monitor_window_min`；纯中文徽章禁裸 `P0`/`P1`）。
3. **T-0 官源四铁律与 24h 扫雷**：日本 CPI `stat.go.jp`（9162 vs 6959）；港金管局含未来两日预测；上期所夜盘 `02:30`/`01:00`/`23:00` 与 LME 17:00 同盘口；QDII 严分停申与恢复；4–6 只焦点股核近 24h 公告，`updated_at` 仅在实际更新档案时改写。
4. **`## 关键结论与失效条件`**（每篇新稿置 `DAILY_META_JSON` 前）：6 条单行列表（`- **核心判断**` 纯白话零反引号/加粗、`传导机制`、`支持证据`、`反面证据`【不同非首页 HTTPS 直链+削弱段】、`复算`【唯一 2 操作数行内代码算式】、`失效条件`【晚于截点期限】）。
5. **`## 周末新增与下一交易日预期`**（周末新稿必含，至少 1 行含事实与非首页 HTTPS 直链）与 **`<!-- DAILY_META_JSON {...} -->`**（含 `edition_id`/`edition_type`/`index_matrix[]` 全精度字段与 `chart_live`，详见 `chart_meta_schema.md`）。

### 公开原句、登记与结案

- 对可独立计分的权益判断，在可见正文写明目标、原始单位、阈值、等号归属、交易地日期、观察时窗和缺数处理。单项触发不得替代全套交易条件。在末尾元数据前用 `<!-- PUBLIC_FORECAST {...} -->` 按 `scripts/edition_public_claims.py` 完整填写 `id, version, session_date, expires_at, window_start, label, target, source_quote, rule, scenario_weight`。原句逐字一致，时刻带时区。单项收盘条件可用 `rule.type=all`，`criteria[]` 填 `series, op, threshold, unit`，无情景权重填 `null`。只封存本刊新稿，黄金不加此声明。
- `close` 中的 `seal-public` 封存原句和摘要。后续 `collect` 的 `reconcile-public` 按实际部署提交、当时生效期号和原文补核。须满足 `public_at ≤ registered_at < window_start < expires_at` 才算可证事前登记。首轮只用从窗口起点到期内已观测、可得并登记的事实。用 `scripts/public_rule_audit.py` 只读核查。未发草稿、修订、已发各自验真，不能借别版凭证。
- 人工回验与可证事前样本分列。缺首次观察起点、迟发、迟登和未取到凭证单列，不能按误判或交易胜率解释。未留存首发后可成交价、实际持仓和费用，不报策略净收益。

### 新闻与版本

按 [收件规则](../docs/EDITION_INTEGRITY.md) 从最近可证实际部署起核 14 主题与九个非美基准异动。简报分别记官方发布时间、`received_at`、`known_at`、`verified_at`，取最晚值按金、股各自截点筛选。缺项目时钟只从日历截点展示。审稿 `checked_at` 单记。原件回执绑定链接、摘要、字节数与实收时刻，迟到拒用。缺收件证明最多作波动观察。跳刊缺口、上游失败、未查完、零命中和只有标题须分列。

## 三、7 维度、12 渠道、181+ ETF / 231 股与 K 线
- **三市 7 维度**：① 宏观配管 ② 估值/ERP/盈利 ③ 流动性/微结构 ④ 信用/衍生品（中金所/南向/CBBC/HY·CCC/VIX）⑤ 地缘政策 ⑥ 社区辟谣 ⑦ 跨市四阀与四情景。
- **12 渠道与税制**：目录见 `../AGENTS.md` §2.2，税制见 `tax_rules.py`，费率边界见 `non_equity_v2.py` 与[税费核对](../.agents/skills/equity-research-editorial-qa/references/dual_account_tax_and_rules.md)；同轮同步 `multi_asset_channels.json` 全量兄弟字段。
- **181+ ETF / 231 股 / 480+ K 线**：`etf_universe.json` 严守 `asset_class=="gold"<=>gold_locked=True`；`deep_dossiers.json`（65–85/市，基准 76/75/80=231，配 `stock_fundamentals.json` 与 `valuation/engine.py`）覆盖 7 维与低于现价安全锚；`fetch_kline_data.py --scope all` 刷新 480+ K 线过 S7。

### 逐项执行核验

1. **股票**分列行情日、财报期、档案日和公告覆盖。完整、部分、失联分别披露，保留缓存日期与覆盖范围。极端估值、亏损及缺证拦截同步筛选和详情。年度、滚动和换算市盈率标明期间、股本和币种。分派用每股证据及对应日价格，缺值留空。年度自由现金流仅用同一财年、币种、股类的经营净流入减现金资本支出，核年报股数及未复权价格。披露可用指标和实际权重。
2. **基金**逐代码核交易所、币种及报价单位，分开同日正式净值、历史净值实际日期、盘中参考值和仅报价。按核准净值复算，未舍入溢价 ≥2% 拦截。结构警示、临停、复牌和一级申赎分别核验。公告按生效日、份额、销售渠道及申购定投合并规则检查。穿透费用标权重、豁免和期间，推算值不入确定排名。
3. **跨页**按实际观察期标回撤和短样本，同日两端齐备再算利差，代理行情与官收分列。核原件、最终授权、存量和挂单，股票与多元按全选转债的最保守情形验合并上限。无预算不列操作金额。

## 四、参考节拍、休市调度与月初滚存
| 班次（CST · 运行期无挂钟阻断；快照截点守 `[-5m,+6h]`） | 刊型 | 刷新焦点与禁令 |
| :--- | :--- | :--- |
| **工作日 `07:30` 早报** | `main`（休市 `holiday_watch`） | 隔夜美盘/美债/UCITS/QDII/港夜期/A 盘前；**禁写 07:30 后美股盘后**；周一依 `us_last_cash_session`。 |
| **工作日 `18:00` 晚报** | `main`（休市 `holiday_watch`） | A/港日终（15:00/16:10/16:30/中金所/南向/两融）、美盘前、债基/转债/REITs/QDII 日终；清午盘残词。 |
| **周日 `18:00` 晚报** | `holiday_watch` | 下周 5 日催化、轮换 6–10 股、校准 12 渠道/181+ ETF/`SCORECARD.md`。 |
| **`11:30` 午报与其余周末**（兼容） | 依 `edition_plan.py` | A 11:30、港 11:15 HIBOR（12:00 南向入 `data_caveats`）、隔夜美盘后；周六早美股正常周五发 `main`。 |

- **休市、滚存与 RSI**：开工跑 `--plan <id>`；`_r2` 跨午夜切割 `05:30 CST`；旗舰 5 触发（灯号≥0.5 成 / 指数≥±5% 或破 200d·w / 评级变≥3 只 / 框架政策 / 7–14 天或月初滚存）走 `--rollover-equity-month`（同步三份 `equity/report_meta_{a_share,hk_stock,us_stock}.json` 的 `period_slug`/`version`/`page_footer`/`benchmark_time`/`chart_live.as_of_full`）；`RSI_PLAYBOOK.md`（≤180 行）与 `rsi_metrics.json` 隔离于 `state/`。
