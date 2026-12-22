# 全球权益与多元渠道纯网页出版规范（`equity/DAILY_REPORT_SPEC.md`）

> 适用 `equity/` 三市日报/守望刊/三旗舰/21 SVG(`A1–U7`)/三库/政策日历/`state/klines/*.json` 及 `daily/{INDEX,CHANGELOG,SCORECARD}.md`。纯网页零附件；实时 SSOT 为 `../gold/data_snapshot.json` 与 `state/*.json`；**禁向读者泄露内部文件名/版本号/工程词**。

## 一、读者红线与 Gate 3B 量化排版
1. **零泄露与说教**：见 `scripts/gir_core/leak_patterns.py`。正文/JSON/SVG/`data_caveats` 禁版本号(`V9/V10`)/`Subagent`/红队/法证/`*.py`/`*.gz`归档名/规则/快照/补丁/账本/RSI文件名/`Tier A/B/C`/6口号(`1 分钟定心丸`/`小白词典`/`直接抄`/`蠢事`/`保命铁律`)/运维腔(「旧缺口清零」「核销成绩单」)；信用评级 `A2/P2级`、`A2/P2评级` 豁免，裸 `P0`/`P1`/`P2` 仍禁。
2. **反引号白名单**：仅证券/ETF/转债/期货/指数代码及「复算」完整行内公式可用；普通数字/涨跌/金额/中文股名/情景条禁用。
3. **Gate 3B 量化与图件**：
   - 标题 日报≤27/旗舰≤36(WARN >32/>38)；一句话≤50(>60)；导语≤200(荐≤160,WARN >230)；同核心数≤3次。
   - 粗体 `5%–12%`(`main` WARN `<4.5%`/`>13.5%`)；单段≤130(>180)；列表≤160(>210)；`CHANGELOG`≤130；表≤5列(`SCORECARD`≤6)、焦点股3列。
   - `main`≥2 SVG、`holiday_watch`≥1、旗舰7张；21标准图 `viewBox 850`/`DAILY_VISUAL` `viewBox 640`，字号≥9.0零碰撞；`CHART_A2` `ann_disc` 正=贴水、负=升水(涨 `#c2410c`/跌 `#0f766e`)；`as_of_year_float = year + (tm_yday - 0.5) / days_in_year`(±0.004)。
4. **小白三层与术语**：L0(30秒结论)→L1(3分钟主线+10万/1万实算)→L2(7维硬证+12渠道/ETF/焦点股)→L3(官方自查+术语)。`DXY`/`COT`/`CDS`/`ERP`/`IRR` 首现括注；禁裸 `ON RRP`/`IOPV`/`数字+bp`/`熊平`/`¢` 及 `_BARE_TENOR_RE` 裸期限(`1M`/`9M`/`2Y`/`3Y`/`5Y`/`10Y`)。
5. **四灯双轨、物理锁与熔断**：
   - 四灯(🛡️/🟡/🟢/🚀)配 **Layer-0排雷×Layer-1左侧分批×Layer-2右侧防守** 与6维拆解(禁“其余均0”)；四色锁仓 `🟢 当下底座`/`🔵 🔒未来主攻`(锚<现价)/`🟡 分歧观察`/`🔴 高危回避`。
   - 27对 A/H 按同日/同币种/同股本与分派核 `PE_A/PE_H ≈ Div_H/Div_A ≈ 1+AH溢价`；硬拦3误导(`159545`/`159792`“零溢价”、红筹一律28%税、转债末日卖出免20%税)。
   - **危机四阀**：4阀阈值见 `../AGENTS.md` §2.1；单股≤8%、AI≤20%。`usdjpy_3d_evidence` 录同源同当地时刻同价类 T 与 T−3，`100×(T÷T−3−1)` 全精度 `< -3%` 触发，缺端 `null` 标“三日变动待核”。
   - CST 为主，**07:30美股早刊禁写07:30后盘后终盘**；涨跌用“上涨/下跌”+正负号(禁 `收红/收绿`)；美股带中文名+≤10字标签；配置和=100%、10点条和=10；自检卡“全选是”含≥2特化项与「事前验尸」。

## 二、主刊六件套、`DAILY_VISUAL` 与结构区段
多指数按 `../AGENTS.md` §2.1 升序（A 股 **上证 `000001` #1**）。每篇 `main` 必含：
1. **1句跨资产传导链**(利率→汇率→信用→大宗→ERP)+**48h双向剧本**+**10万/1万实算**+**差异化10点条**(禁 `4-3-2-1`)+**1–2张 `DAILY_VISUAL`**(Schema 见 `chart_meta_schema.md`)。
2. **双层官源新闻 + 4列7–14天日历**：同步 `state/policy_calendar.json`(首页6–9条 `home_featured: true`，单市 `#sec-market-news` 无上限；`events[]` 规范枚举见 `equity/lint_equity.py`；`horizon_days >= 14`、整数 `monitor_window_min`；纯中文徽章禁裸 `P0`/`P1`/`P2`)。
3. **T-0 官源四铁律与24h扫雷**：日 CPI `stat.go.jp`(9162 vs 6959)；港金管局含未来两日预测；上期所夜盘 `02:30`/`01:00`/`23:00` 与 LME 17:00 同盘口；QDII 严分停申与恢复；4–6只焦点股核24h公告，`updated_at` 仅实改档案时更新。
4. **`## 关键结论与失效条件`**(置 `DAILY_META_JSON` 前)：6条单行列表(`- **核心判断**` 纯白话零反引号/加粗、`传导机制`、`支持证据`、`反面证据`[不同非首页HTTPS直链+削弱段]、`复算`[唯一2操作数行内代码算式]、`失效条件`[晚于截点])。
5. **`## 周末新增与下一交易日预期`**(周末新稿必含，≥1行含事实与非首页HTTPS直链)与 **`<!-- DAILY_META_JSON {...} -->`**(`edition_id`/`edition_type`/`index_matrix[]`/`chart_live`，见 `chart_meta_schema.md`)。

### 公开原句、登记与结案
- 可计分权益判断须在正文写明目标/原始单位/阈值/等号归属/交易地日期/观察时窗/缺数处理(单项不代全套条件)。末尾元数据前用 `<!-- PUBLIC_FORECAST {...} -->` 按 `scripts/edition_public_claims.py` 填全 `id, version, session_date, expires_at, window_start, label, target, source_quote, rule, scenario_weight`(原句逐字一致、时刻带时区；单项收盘可用 `rule.type=all`+`criteria[]`填 `series, op, threshold, unit`，无权重填 `null`；仅本刊新稿，黄金不加)。
- `close` 的 `seal-public` 封存原句与摘要；后续 `collect` 的 `reconcile-public` 按实际部署/生效期号/原文补核，须 `public_at ≤ registered_at < window_start < expires_at` 方算事前登记(首轮仅用窗内已观测可得并登记事实)。只读核查 `scripts/public_rule_audit.py`；草稿/修订/已发各自验真。
- 人工回验与事前样本分列；缺首观/迟发/迟登/缺证单列，禁按误判或胜率解释；无成交价/实仓/费用不报净收益。

### 新闻与版本
按 [收件规则](../docs/EDITION_INTEGRITY.md) 从上次可证部署核14主题与9非美基准异动；分记官发/`received_at`/`known_at`/`verified_at`，取最晚值按金/股截点筛(缺时钟按日历截点，审稿 `checked_at` 单记)。回执绑链接/摘要/字节/实收，迟到拒用；缺证最多作波动观察；跳刊/失联/漏查/零命中/仅标题分列。

## 三、7 维度、12 渠道、181+ ETF / 231 股与 K 线
- **三市 7 维度**：① 宏观配管 ② 估值/ERP/盈利 ③ 流动性/微结构 ④ 信用/衍生品（中金所/南向/CBBC/HY·CCC/VIX）⑤ 地缘政策 ⑥ 社区辟谣 ⑦ 跨市四阀与四情景。
- **12渠道与税制**：目录见 `../AGENTS.md` §2.2，税制与存保见 `scripts/gir_core/{tax_rules,deposit_insurance}.py`，费率见 `scripts/models_v2/non_equity_v2.py` 与 `dual_account_tax_and_rules.md`；同轮同步 `multi_asset_channels.json` 全量兄弟字段。
- **181+ ETF / 231股 / 480+ K线与门户锚点**：`etf_universe.json` 守 `asset_class=="gold"<=>gold_locked=True`；`deep_dossiers.json`(65–85/市，76/75/80=231，配 `stock_fundamentals.json` & `valuation/engine.py`)含7维与低于现价锚；`fetch_kline_data.py --scope all` 刷480+ K线过S7。Wave 4–5：`sector_drivers_v2.json`(`2026-12-17_0000`切65板块)、`equity/state/corrections/*.json`(`correction_registry.py --verify`,S6)、默认 `--profile reader`、`#sec-do-not-act`(`do_not_act_card.py`)、五轴面板(`regime_axes_panel.py`)、K线叠层(`MA`/`BOLL`/`EMA`/`ANCHOR`、7常驻副图 `VOL`/`MACD`/`RSI`/`KDJ`/`ATR`/`BIAS`/`DD` + 2条件 `RATIO`/`AH`、键盘/表格切换)、自选X-Ray(`app.js`)、`@layer` CSS与WCAG 2.2 AA(S5)、四臂v5(`issuer-news-four-arm-v5`，v1 `equity_forward_trial.py`冻结)。

### 逐项执行核验
1. **股票**：分列行情日/财报期/档案日/公告覆盖；完整/部分/失联分别披露，留缓存日期与范围；极端估值/亏损/缺证同步筛选与详情。年度/滚动/换算PE标期间/股本/币种；分派用每股证据与对应日价，缺留空；年FCF仅用同财年/币种/股类经营净流入减现金资本开支，核年报股数与未复权价；披露可用指标与实权重。
2. **基金**：逐代码核交易所/币种/报价单位，分列同日官净/历史净值日/盘中参考/仅报价；按核准净值复算，未舍入溢价≥2%拦截；结构警示/临停/复牌/一级申赎分核；公告按生效日/份额/渠道/申购定投合并核查；穿透费标权重/豁免/期间，推算不入确定排名。
3. **跨页**：按实际观察期标回撤与短样本，同日两端齐备再算利差，代理与官收分列；核原件/授权/存量/挂单，股与多元按全选转债最保守核合并上限；无预算不列金额。

## 四、参考节拍、休市与滚存
| 班次(CST·无挂钟阻断;截点守`[-5m,+6h]`) | 刊型 | 刷新焦点与禁令 |
| :--- | :--- | :--- |
| **工作日 `07:30` 早报** | `main`(休市`holiday_watch`) | 隔夜美盘/美债/UCITS/QDII/港夜期/A盘前；**禁写07:30后美股盘后**；周一依`us_last_cash_session`。 |
| **工作日 `18:00` 晚报** | `main`(休市`holiday_watch`) | A/港日终(15:00/16:10/16:30/中金所/南向/两融)、美盘前、债基/转债/REITs/QDII日终；清午盘残词。 |
| **周日 `18:00` 晚报** | `holiday_watch` | 下周5日催化、轮换6–10股、校准12渠道/181+ ETF/`SCORECARD.md`。 |
| **`11:30` 午报与其余周末**(兼容) | 依 `edition_plan.py` | A 11:30、港 11:15 HIBOR(12:00南向入`data_caveats`)、隔夜美盘后；周六早美股正常周五发`main`。 |

- **休市/滚存/RSI**：开工跑 `--plan <id>`；`_r2` 跨午夜切 `05:30 CST`；旗舰5触发(灯号≥0.5成/指数≥±5%或破200d·w/评级变≥3只/框架政策/7–14天或月初)走 `--rollover-equity-month`(同步三份 `report_meta_{a_share,hk_stock,us_stock}.json` 的 `period_slug`/`version`/`page_footer`/`benchmark_time`/`chart_live.as_of_full`)；`RSI_PLAYBOOK.md`(≤180行)与 `rsi_metrics.json` 隔离于 `state/`。
- **常驻交互自动交付**：日刊/专题/代码过本地严检与测试后，自动提交→推送→盯CI至绿→`--verify-live`/`complete <token>`，不中途停问。
