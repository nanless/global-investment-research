# 投资标的、新闻来源与模型覆盖对照表

这份对照表回答三件事。仓库登记了哪些标的，某类消息应从哪里核实，现有模型实际把什么用进判断。三项分别计数。图上有价格、来源返回了标题、当班拿到了公告正文、模型给出估值和预测已经通过独立日期检验，是不同的证据。

## 从标的代码查当前覆盖

用仓库里的登记册和收件记录生成清单，无需联网或写入状态。命令中的 `--asset` 使用完整标识或已登记的别名，可以重复指定。

```bash
python3 scripts/asset_news_matrix.py --summary --check
python3 scripts/asset_news_matrix.py --asset a-share:000333 --asset fund:a-share:164824
python3 scripts/asset_news_matrix.py --asset cmd_GC --asset rates:us_2Y --asset channel:reverse_repo
python3 scripts/asset_news_matrix.py > /tmp/gir-asset-news-matrix.json
```

表中的 ID 区分商品合约、现货、指数、同一公司的不同挂牌类别和不同交易渠道的基金份额。例如 `idx_RUT` 用 IWM 行情做代理，IWM 的基金份额另有一行。印度 LOF 的交易价、场外份额和指数参考分列。汇率收盘、官方参考汇率和中间价也各用各的序列。仓库中只出现在日报历史叙述的代码、未登记的产品，以及挂牌市场全量证券不在本表分母。

**结构分母与实时口径**：基准图表目录登记 480 条，含 231 只三市股票（A 76 / 港 75 / 美 80）、181 只基金及 68 条核心指数、商品、汇率和利率线，另有 54 个行业和 12 个个人投资渠道；各模型会覆盖同一标的，模型行数不可相加。**所有实时标识总数、公告查成数、基金双源收盘/同日净值数与新闻源收件数一律以运行 `python3 scripts/asset_news_matrix.py --summary --check` 的当前输出为准**（不在此硬编码实盘计数）。`asset-news.html` 属于 `--profile lab` 内部研发工作台页面（不在公开 `--profile reader` 门户部署）。

> **历史校准样例（2026 年 12 月 3 日晚班 · 截点 21:39 CST，仅作字段语义示范）**：

| 历史样例检查项（2026-12-03_1800） | 当班实测结果（实时请重跑 `--summary --check`） |
| --- | --- |
| 可唯一检索的标识 | 当班正式登记库 789 个（当前班次实时值由 `--summary --check` 输出）；`--profile lab` 网页 `asset-news.html` 另含市场观察参照对象 |
| 正常估值入口 | 7 个入口均返回，共 548 个标识至少有一项当班模型结果 |
| 逐公司公告索引 | 231 只中 76 只查成、155 只来源不可用。查成的索引内共 20 条候选。来源不可用的 155 只不能记为无公告 |
| 基金收盘和同日净值 | 181 只中有 115 只具备两个独立收盘来源。两路收盘和合格同估值日净值同时齐全的只有 4 只 |
| 截点前封存的编辑新闻收件 | 北京时间 20:55:16 结束。33 源尝试，14 源取得 185 条线索，3 源成功但无合窗线索，16 源失败 |
| 正式事件按证券登记 | 样例中 0 个标的有已登记的结构化方向暴露。当期主题简报、逐公司索引、已审核的专项原文和该项分别计数 |

读取 JSON 时，先看 `id`、`kind`、`venue` 与 `aliases`。下列字段回答各自的问题。

| 字段 | 能核对什么 | 还需要什么 |
| --- | --- | --- |
| `kline` 与 `snapshot_sources` | 图表样本日期、分片生成时钟、计价单位与当班快照的链接 | 图表分片生成时间可以晚于模型截点。核模型实际选了哪一版和当地是否收盘 |
| `issuer_index` | 逐公司是否查过交易所公告索引、时间范围、命中的标题数和日期级标题数 | 指向公告的链接先找正文。只披露日期的文件不能定分钟方向 |
| `fund_receipts` | 截点前不同提供者的收盘证据、同估值日净值的发行人或交易所凭证 | 实际申赎开放、限额、停牌、买卖价差、费用与个人可交易性继续分列 |
| `targeted_news_lookups` | 与登记标的匹配、在当班截点前完成的逐代码查证，记录查询起点、实收时刻、候选数、是否查全时窗及失败原因 | 来源失败、只查到部分时段、只公布日期和已完整查到零条应分别记录。正文收件和正式事件另计 |
| `structured_news_exposures` | 正式事件中已登记到该标的的方向、期限、收件、正文来源和版本 | 还须看具体模型是否按已核原件、事件状态与有效期允许方向输入 |
| `models` | 哪个正常模型入口实际返回了该标的，在哪一张结果表 | 公布的判断须查登记窗口与结算，历史拟合或模型生成不能代替前瞻检验 |
| `official_rate_series`、`credit_observation` 与 `product_document` | 官表观察日、信用估值来源、产品公告正文链接和底稿摘要 | 同期限、币种、估值口径、账户条件及到账凭证仍各自核实 |

`--check` 会检查目录关联和普通模型入口。映射缺失、同一期数据冲突、图表分片与目录错配、事件暴露找不到唯一标识或模型执行失败时，调用返回失败。来源未发布、无同日净值、一个真实的零值与一个取数失败分别保留。当前未形成逐证券原件的主题线索继续作为缺口列示。

逐股分列财报期、行情日、档案更新日、公告覆盖和当期可用权重。按基金挂牌地、代码、币种、报价单位及份额核对各条收件。管理人公告的申赎、定投合并限额与交易所停复牌独立判断。指数代理须注明真实标的和未复权价格。具体复查见[72 项索引](EDITION_INTEGRITY.md)。

### 逐标的复算实际模型与预测

覆盖清单也能与正常估值入口、原收件和已登记终值逐行对照。下面的命令重跑模型，并用原班次截点选资料。核对后来收到的终值时，可另指定结算查证时点，原刊模型输入和同班新闻不随查证时点更新。

```bash
python3 scripts/audit_asset_models.py --summary --check
python3 scripts/audit_asset_models.py --asset a-share:000333 --asset rate_US2Y --asset fund:a-share:164824 --check
python3 scripts/audit_asset_models.py --asset fund:us-stock:XLF --asset cmd_OIL --settlement-known-at '2026-12-04T00:23:00+08:00'
```

| 输出 | 可复核的问题 |
| --- | --- |
| `source_checks` 与 `topic_source_receipts` | 本标的是否有逐证券公告查询、两个收盘来源、同估值日净值或正式原件。主题查询记录另列实际时窗、取得状态和错误，查询标题仍待核正文 |
| `model_rows` 与 `engine_evidence` | 模型实际返回的估值方法、数值、输入日期、行情分片指纹、因子调整、风险区间和交易限制。分片指纹一致只证明选择同一行情版本。因子有计算贡献还须另核输入质量、口径与原件 |
| `forecast_differences` | 同一模型同一期限的价格区间与加入全部因素后区间分别可见，可复算共同数值的差。只有一组区间时保留单组，未公布的概率不补齐 |
| `registered_trials` 与 `trial_comparisons` | 按标的、目标、误差单位和试验时窗重算终值与基准差。同一交易日多个标的不会成为相互独立的日期 |
| `news_ablation_registrations` 与 `news_ablation_protocol` | 同次登记的基础方法和加新闻方法及其预测差，分别看真实核证材料、是否已到结算时点、独立日期数和留出窗口 |
| `separate_trial_targets` | 底层登记中有独立价值但不等同于现有标的的原始序列。中证行业与申万行业、EIA现货与交易所合约、SPY净值与标普500各自核算 |
| `remaining_checks` | 每个标的还缺哪些证据。过截点行情、公告只查部分、同日净值待核、经营证据不全、尚无试验登记以及缺终值各自可查 |

> 以下为 2026 年 12 月 3–4 日历史校准样例，用于演示复算输出结构与口径边界；当班实测请直接运行上方 CLI 命令。

12 月 3 日晚班复算，548 个标的实际返回 676 条模型结果。541 条结果声明使用的行情分片指纹与独立选版相符，608 条报告至少一个非零主因子，581 条可计算价格基线与全部因素联合调整的区间差。活跃图表文件列出的 480 项均在原班截点之后写成，因此不能直接作为该刊模型输入。估值基线加模型调整及其上限的核对没有发现数值不符。上述检查覆盖对外输出和已公开的模型证据。当前模型只列主要贡献项，其他因子的逐次原件读取仍须看特定模型的封存回放。

该截点前可复算 450 份与标的清单匹配的事前登记，137 份可计分、43 份属于完整时窗之外、270 份还在等终值。可计分的记录含 35 份盘中估计，其分数单列。另外 42 种独立口径有 98 份登记和状态。新闻试验没有匹配到当时已核证的事件原件，尚无法据此估计新闻增益。把结算查证推进到 12 月 4 日 00:23 后，只对原有登记查终值。其间新登记的试验单列计数，保持原班次的模型输入和登记范围。

- 美的集团估值参考 12 月 3 日价格，风险日线用 12 月 1 日已封存版本。5 日价格区间加入全部因子后，中位数比价格基线低 0.24 个百分点，当时没有合格经营三表证据，下一会话试验仍待终值。
- 美国 2 年国债模型采用快照 12 月 2 日的 4.86%，旧历史档最后样本仍为 11 月 27 日的 4.69%。中国 10 年期原始模型输入是 1.5578%，另一官表历史序列仅保留到 1.56% 的精度。两种来源和时点各自显示。[美国财政部曲线](https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json) · [中债曲线说明](https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_zh)
- XLF 的已结算试验以发行人净值为目标。其单次模型布里尔误差比基线低约 0.01736。美国金融业仍需独立核对估值和行业目标，这笔分数只跟随基金份额。[XLF 发行人净值文件](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlf.xlsx)

可选参数 `--supplemental-market-manifest` 接受私有原件清单。清单包含版本 `schema_version: 1`、按交易地列出的两个已完成观察日及 `entries`。每项声明资料 `kind`、原件的相对路径 `raw`、适用证券代码 `code` 或观测日 `day`，以及带 URL、实收时间、字节数和 SHA-256 的 `receipt`。支持港交所日表与全日标题，以及 Nasdaq 收盘价与成交量、可见现金派息和日期级公告目录。原件收件晚于指定查证时点时不会读取。补核结果单列，原班次的来源判定、模型输出和新闻方向仍取正式输入。

截至 12 月 4 日 01:53，这个入口用新增的私有原件逐只核对了 75 只港股和 80 只美股的价格与量。港交所日表同时列除权说明。Nasdaq 的 `Close/Last` 保留为该来源标签，分红目录只覆盖可见现金派息。未取得通用拆分核证时仍将它标成未核。Nasdaq 公共目录的日期级标题继续记为第三方线索，SEC 原件完整核对另算。[港交所 12 月 3 日官方日表](https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261203e.htm) · [Nasdaq 历史报价示例](https://www.nasdaq.com/market-activity/stocks/aapl/historical)

公开补核样本保留这 155 只股票的 310 条价格及成交记录，连同 243 份去重后的源回执。港股 24 小时窗口中有 25 条逐证券候选，美国目录日期重合的线索有 86 条，其具体公布时点未核。页面读取公开样本并核对固定摘要、原班截点、证券代码和每项来源。完整回包和私人目录地址未编入样本。持有原件与 `--supplemental-market-manifest` 同格式清单的维护者，可以在原班次检出目录用下例复算。[公开补核样本](../research/market-source-audits/2026-12-04-hk-us.json)

```bash
python3 - /path/to/private-market-manifest.json > /tmp/gir-rebuilt-public-late.json <<'PY'
import json
from pathlib import Path
import sys
from scripts.audit_asset_models import publishable_late_evidence

sample = publishable_late_evidence(Path.cwd(), sys.argv[1], known_at="2026-12-04T01:53:00+08:00")
print(json.dumps(sample, ensure_ascii=False, indent=2, allow_nan=False))
PY
cmp /tmp/gir-rebuilt-public-late.json research/market-source-audits/2026-12-04-hk-us.json
```

### 逐标的常规查证与第二次检索

新版入口从 2026 年 12 月 4 日早班起，在沪、深、北、港、美、日、台各安排一个逐代码查证名额，另留一个基金管理人公告入口。股票和基金按班次轮换，并尝试读取当班全部 231 只三市股票的目录收件结果。查询结束后按源记实际完成情况。12 月 3 日晚班仍按旧入口留存，表中的 33 个来源和 185 条线索均为该班实际收件。常规采集入口现按 `scripts/news_candidates.py` 的动态来源目录（合并实时与研究 `FEEDS`、免密钥官方 `PUBLIC_SEARCHES`、逐市场定向焦点查询与全池公告批次）运行，当班实际尝试来源数与线索数以每次 `collect_candidates()` 实收摘要为准，不再写死静态总数。部分官方源若在隔离环境连接未完成或返回访问拒绝，均在 `sources[].state` 与 `error_kind` 中如实留痕。

> **第五阶段后目录基线**：`scripts/news_candidates.py` 登记 **74 项 `SOURCE_NAMES`**（`33 FEEDS` + `41 PUBLIC_SEARCHES`）；`scripts/providers/l1_registry.py` 与 `scripts/providers/l1_official_pack.py` 登记 **20 项 L1 官方源**（12 项核心 + 8 项扩展）、1 项 L2 参考与 10 项 L4 停用条目；`equity/state/sector_drivers_v2.json`（`2026-12-17_0000` 切换）覆盖 **65 个行业**（54 项主覆盖行业 + 11 项中证行业）。

第二次检索可用同一班次截点前已取得的异动证据，在同一交易地优先补查一只证券，其他交易地和基金管理人照常查。新加入的证券、上次取数失败或时窗未查全的证券从原窗口起点查起。时间窗和原收件保留，候选标题还须核对正文。

### 从价格异常找到需要补核的新闻

`python3 scripts/asset_news_alerts.py` 使用当班截点前可用的行情，产生单股、基金、非美指数及关键利率的补核队列。每项比较相邻的两个已完成观察日。股票和基金要看到有效成交量，基金还要两个交易日分别有双来源收盘证据并与历史序列价格核对。利率要求相同官表、期限和观察单位，用基点计算。

队列使用标的前 80 个相邻日变动的绝对值，至少有 40 个有效历史变动。仅当本次变化超出此前的经验第 95 百分位才提示补查，今天的变动不进入自己的基准。每条显示价格两端、样本数、采用的行情版本和实收边界。历史波幅无需解释变动原因，编辑还须查公告、政策和反证。缺资料的分类不会触发方向、交易提醒或发前必审。

在 12 月 3 日 21:39 的实际资料里，可比数为个股 0/231、场内基金 0/181、非美指数 0/9、利率 3/7。已可比的三条中国国债收益率均未超过历史阈值。其余标的缺合格的两日价格或实收凭证，尚无法判断是否异常。可用 `--known-at '2026-12-03T23:00:00+08:00'` 复查事后资料，保留原班次观察日并标出后来收件的三只异动股。这三只仅供事后诊断，当班第二次检索仍只接收原截点前可用的证据。

该晚班的全量行情分片在 21:50:29 生成，晚于 21:39。独立逐股价核与基金盘点即使提前取到价格，也需要验证最新两个完成交易日的成交和价格口径，再与旧序列合并。股票价核目前记录分拆但未覆盖现金分红或当日成交量，基金部分品种才有交易所成交额凭证。如果旧序列用前复权价，直接接入未复权收盘会把分红除权或份额拆并混进市场涨跌。现行队列保留这部分缺口。

## 各市场怎样定价、看什么消息

| 对象 | 定价与容易误读的输入 | 时间与应查原件 | 当前研究和预测边界 |
| --- | --- | --- | --- |
| **A 股主要指数**，12 项含中证转债 | 成分权重、分红、盈利预期和股票要求回报。转债指数观察票息与转股价值，不能借普通股票估值解释 | 盘中、日终和期指结算分别取。政策核发布、适用条款和生效日。指数权重、变更和基准价由编制方确认。[中证指数](https://www.csindex.com.cn/) · [上交所](https://www.sse.com.cn/) · [深交所](https://www.szse.cn/) · [北交所](https://www.bse.cn/) · [证监会](https://www.csrc.gov.cn/) | 大盘全景和风险区间已接。盘中资金成交、其方向和归因用不同字段。指数成分与实际权重缺证时只能使用披露的估计 |
| **A 股申万一级行业**，31 项 | 行业收益、估值、利润、订单和库存。行业内部常有利率、商品价格或汇率暴露方向相反的公司 | 政策发布时间、产业指标观察期、执行名单、季报和行业指数收盘各有时钟。[申万指数](https://www.swsresearch.com/institute_sw/allIndex/releasedIndex/releasedIndex.html) · [国家统计局数据发布](https://www.stats.gov.cn/sj/zxfb/) | 行业估值、因子传导及历史比较已有入口。政策涉及行业不能自动等同每个相关个股都上涨 |
| **A 股个股**，76 只 | 收入、利润、现金流、资本支出、信用与股权结构。金融股、周期股和高成长股的量纲不同。回购需核用途、执行及是否注销 | 查交易所正文及巨潮备份，分别记录首次公布、正文实收、执行和变更。交易日与前后复权、现金分红、停牌分别核对。[上交所公司公告](https://www.sse.com.cn/disclosure/listedinfo/announcement/) · [深交所公司公告](https://www.szse.cn/disclosure/listed/notice/index.html) · [巨潮资讯](https://www.cninfo.com.cn/) | 有逐只索引和估值模型。标题不直接形成回购收益。事前登记的个股新闻试验仍以独立日期为分母 |
| **港股指数、行业与 75 只个股** | 中国资产、联汇融资、南向、盈利质量、股本和分红共同影响。恒生科技再平衡、A/H 股息税后比较分别核对 | 香港交易时钟、恒指成分生效、披露易公布与股息除权不可互用。[恒生指数公司](https://www.hsi.com.hk/) · [披露易](https://www.hkexnews.hk/) · [香港金管局市场统计](https://www.hkma.gov.hk/eng/data-publications-and-research/data-and-statistics/) · [香港银行公会 HIBOR](https://www.hkab.org.hk/en/rates/hibor) | 手头有指数、行业、ETF、个股与部分公告解析。笼统「翌日披露」只说明有股本事项可查 |
| **美股指数、11 个 GICS 行业与 80 只个股** | 利率、实际盈利、行业集中度、财报预期变化、回购和稀释共同影响。ADR 与本地挂牌的股份比率另核 | 当地现金会话、盘前盘后、SEC 受理时间、公司新闻稿和下一份报告的期间分别核对。[SEC EDGAR](https://www.sec.gov/search-filings) · [标普 500 指数](https://www.spglobal.com/spdji/en/indices/equity/sp-500/) · [Cboe VIX](https://www.cboe.com/tradable_products/vix/) · [劳工统计局发布计划](https://www.bls.gov/schedule/) | 备查文件类型是线索。采用年度摊薄收益的估值保留年度口径。ETF代理可以用于观察，精确指数胜负需对应基准的同日原价 |
| **非美全球九项现金指数及沙特合成参考** | 先算当地资产的现金流与价格，再算投资人的计价货币。日债、欧洲财政与能源、台韩科技出口、印度估值与进口能源成本影响各不相同 | 日本、欧洲、英国、台湾、韩国、印度按当地最终会话。沙特会话与国内交易日不同。[日本交易所 TOPIX](https://www.jpx.co.jp/english/markets/indices/topix/) · [STOXX 指数](https://stoxx.com/) · [伦交所指数资料](https://www.lseg.com/en/ftse-russell) · [台湾证券交易所](https://www.twse.com.tw/en/) · [韩国交易所](https://global.krx.co.kr/) · [印度 NSE](https://www.nseindia.com/) · [沙特交易所](https://www.saudiexchange.sa/) | 九项现金指数和 17 只 ETF 有全景模型。合成沙特参考单列。无可核央行概率时为空，欧央行维持利率等措辞不能当成方向。未到期事件可增加波动观察 |
| **境内 ETF、港股通基金、跨境 QDII ETF、LOF 和场外联接** | 场内价格、单位净值、估算净值、基金底层资产和汇率构成不同价差。限购、停牌、申购和赎回应分别核对 | 同一基金份额、币种和估值日配对。外盘收盘、当地假期及基金确认时钟另记。底层市场未收或净值未公布时，估计值仍是情景。[上交所 ETF](https://etf.sse.com.cn/) · [深交所基金公告](https://www.szse.cn/www/disclosure/notice/fund/) · [LOF 管理人净值接口示例](https://www.icbcubs.com.cn/gyrx-product/app/fund/netValue/getList?fundCode=164824) | 逐只费率、净值、收盘和执行状态覆盖不相同。比较数据要有两个独立收盘来源和同日官方净值。本班 164824 未配同日净值 |
| **离岸美股、香港和爱尔兰基金** | 组合净值、分红、总费率和底层费用、汇率、不同挂牌计价及税务身份。比较份额必须一致 | 核交易所时点与发行人最终净值。官方当日净值可晚于收盘。港股双柜台和 UCITS 多币种挂牌分别看代码及实际币种。[香港交易所产品目录](https://www.hkex.com.hk/Products/Securities/Exchange-Traded-Products?sc_lang=en) · [先锋发行人产品页示例](https://investor.vanguard.com/investment-products/etfs/profile/vwo) · [伦交所交易型产品](https://www.londonstockexchange.com/en/markets-products/asset-classes/exchange-traded-products) | 部分产品已验证发行人直接序列，部分只有图表或历史净值。价格涨跌、资金流和估值差未能全量配齐 |
| **黄金、白银及其他贵金属** | 伦敦现货、上金所交易品、COMEX 合约和国内连续合约分别计价。实际收益率、融资、外汇、ETF份额、央行储备、期货交割和地区价差是不同因素 | 日终价格、定盘、期货结算、周持仓、已公布储备分开。境内外溢价须匹配同一时刻美元金价、在岸汇率和克重。[上金所每日官方价](https://www.sge.com.cn/sjzx/quotation_daily_new) · [CME 黄金合约](https://www.cmegroup.com/markets/metals/precious/gold.html) · [CFTC 持仓](https://www.cftc.gov/MarketReports/CommitmentsofTraders/index.htm) · [LBMA 价格](https://www.lbma.org.uk/prices-and-data/precious-metal-prices) · [外汇管理局官方储备](https://www.safe.gov.cn/safe/whcc/index.html) | 黄金四关与资产配置限制按已核时点执行。金银共同上涨可能伴随避险、美元或杠杆调整，走势一致本身不能证明哪条新闻发起 |
| **能源、有色、农产品与商品基金** | 合同月份、交割品级、地区、运输成本、库存、期限结构和移仓成本都影响收益。能源库存变化和航道通行是两种证据。金属矿企股票另有成本与资本支出 | 核交易所合约官结、库存观察周、消息首播及卖出旧合约买入新合约的时点。油气官方现货可用作独立基准。[EIA 周度石油报告](https://www.eia.gov/petroleum/supply/weekly/) · [上期所交易数据](https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/) · [大商所](https://www.dce.com.cn/) · [郑商所](https://www.czce.com.cn/) · [OPEC 公报](https://www.opec.org/) | 有商品带动与风险区间、部分同口径终值、基金摩擦估算。没有连续逐合约凭证的品种不能拆出真实展期损益。EIA现货不能补合约结算 |
| **外汇与只读数字资产观察** | 报价方向、在岸离岸、现汇点差、远期套保、当日参考汇率和主要币种组合分别计量。BTC与ETH只作为市场温度观察 | 央行定盘、纽约日线、在岸 16:30、香港交割与跨市场币种换算分列。监管公告查原文和生效日。[中国外汇交易中心](https://www.chinamoney.com.cn/) · [欧洲央行汇率方法](https://data.ecb.europa.eu/methodology/exchange-rates) · [日本财务省外汇干预](https://www.mof.go.jp/english/policy/international_policy/reference/feio/) · [Coinbase 市场行情接口](https://docs.cdp.coinbase.com/api-reference/exchange-api/rest-api/products/get-product-candles) | 汇率路径和跨境现金流部分可算，境内加密资产执行配置为零。央行月度干预统计与盘中汇率分开，汇率波动不能证明官方干预 |
| **国债、真实利率、资金与信用** | 名义期限、实际收益、信用利差、曲线凸度和资金占用用各自单位。违约概率需要发行人数据、优先级、担保和真实回收信息 | 中债正式曲线、美国财政部及联储 H.15、纽约联储 EFFR/SOFR、香港资金与中证指数，各按真实观察和实收日期。债券期限利差核同币种同日。[中债曲线说明](https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_zh) · [美国财政部利率数据](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics) · [联储 H.15](https://www.federalreserve.gov/releases/h15/) · [纽约联储参考利率说明](https://www.newyorkfed.org/markets/reference-rates/additional-information-about-reference-rates) | 有利率曲线、信用、债券基金、回购及部分结算试验。最大发行人、零售成交盘口、近实时票息、信用利差及真期限风险的覆盖仍不同 |
| **个券可转债、公募 REIT 和发行事件** | 转债有债底、转股价、强赎、赎回税和回购费。REIT 分开产权租金和有限期特许经营权，分配基数、份额、派发和券商到账独立 | 初次披露、修改、生效、股权登记、除权、交易和计划支付分别核对。转债票面、报价面额与当期利息单位确定后才计算。[上交所 REITs 专区](https://www.sse.com.cn/reits/home/) · [深交所公司与基金披露](https://www.szse.cn/disclosure/) · [巨潮资讯](https://www.cninfo.com.cn/) | 已有个案的现金和条款复算，市场全体个券、各信用档、REIT实际流动性和实际税后现金尚不齐 |

## 十二类个人渠道核查项

| 渠道 | 新闻和配套原件应核实 | 定价或执行时钟与当前界限 |
| --- | --- | --- |
| 活钱与现金管理 `reverse_repo` | 逆回购交易所规则与沪深实际报价，货币基金净值收益、到账与额度 | GC001 与 DR001 参与者和报价不同。单笔按实际占款日、费用、可用和可取日期测算。[上交所债券回购规则](https://www.sse.com.cn/lawandrules/sselawsrules2025/bond/trading/currency/c/c_20250606_10781048.shtml) |
| 人民币存款 `large_cds` | 当期银行同法人分行和期限、转让条款、提前支取排期、结构性挂钩条件、存保 | 填同日可得合同后逐段算现金。缺产品原件就没有当班执行分。[中国人民银行](https://www.pbc.gov.cn/) · [金融监管总局](https://www.nfra.gov.cn/) |
| 外币存款与理财 `fx_deposits_wm` | 合同币种、利率、居民购汇与用途约束、现汇买卖报价、套保费用 | 持有至到期与提前退出分别换回人民币。银行现汇牌价不能代替个人成交。[外汇管理局](https://www.safe.gov.cn/) · [中国银行外汇牌价](https://www.boc.cn/sourcedb/whpj/) |
| 债券与债券 ETF `bonds` | 财政部储蓄国债发行和终止计息，基金底层久期、信用、净值与费率 | 官曲与可执行报价分列，投资人收益含价差、净值、分配和持有费用。[财政部国债管理](https://gks.mof.gov.cn/ztztz/guozaiguanli/) · [中债](https://yield.chinabond.com.cn/) |
| 公募基金、理财及投顾 `funds_wm` | 销售费率、生效日、实际可购份额、银行理财净值、开放日和破净样本 | 理财事后收益、预期和合同承诺分别列。无周窗与样本分母不认当班破净率。[证监会](https://www.csrc.gov.cn/) · [中国理财网](https://www.chinawealth.com.cn/) |
| 储蓄型保险 `savings_insurance` | 保险条款与真实现金价值表、保单红利实际实现、退保与豁免 | 用个人年龄与实际缴款日算现金流收益，含费用和退保。基准利率不直接替代具体保单。[金融监管总局](https://www.nfra.gov.cn/) |
| 养老金及税优账户 `tax_advantaged_accounts` | 资格、个人边际税率、可购清单、缴费与领取税制 | 在应税年度比较税后现金流，封闭期与其他投资回报另列。[个人养老金实施通知](https://www.csrc.gov.cn/csrc/c100028/c7524086/content.shtml) · [个人所得税公告](https://app.www.gov.cn/govdata/gov/202412/13/522679/article.html) |
| QDII、互认基金及理财通 `qdii_mrf` | 基金公告、两条销售渠道的限额、场内停复牌、原始估值日及官方跨境资格 | 买卖、认购或申购、赎回分开。一条渠道的限额不能推广到另一条。[证监会](https://www.csrc.gov.cn/) · [香港证监会](https://www.sfc.hk/) · [香港金管局跨境理财通](https://www.hkma.gov.hk/eng/key-functions/international-financial-centre/wealth-management-connect/) |
| 可转债 `convertible_bonds` | 转股价格变更、赎回条款、信用公告及股价；基金跟踪规则和费率 | 条款变更日与正股报价时点配对。触发条件、申报窗口、计划到账和实际到账分别记录。[上海交易所](https://www.sse.com.cn/disclosure/) · [巨潮资讯](https://www.cninfo.com.cn/) |
| 公募 REIT `c_reits` | 现金流、已宣告分派、资金回收条款、份额、产权或经营权、市场成交 | 公告的预估分配和报告实际只比较同口径。分配与价格收益独立。没有市场共同观察日时留空。[上交所 REITs 专区](https://www.sse.com.cn/reits/home/) · [中证指数](https://www.csindex.com.cn/) |
| 非黄金商品与铂钯 `commodity_etfs` | 合约、结算、持仓/库存、基金展期和底层费用、LOF公告 | 按基金持有合约观察期复算，现货与跨月价差不能混用。黄金相关暴露继续受限制。[上期所](https://www.shfe.com.cn/) · [EIA 周度原件](https://www.eia.gov/petroleum/supply/weekly/) |
| 私募与标品信托 `private_funds_trust` | 管理人备案、依法适用的门槛、约定赎回、分层、费用及合同真实文本 | 能复算的是合同里有明确日期和费用的现金流。公募基准不能代替未公开净值或穿透实时持仓。[中国证券投资基金业协会公示](https://gs.amac.org.cn/) · [金融监管总局](https://www.nfra.gov.cn/) |

## 真实反例怎样验证

1. **黄金涨了，初请晚于第一段。** 12 月 3 日北京时间 17:33–18:03 国际现货黄金从 3,663.04 涨到 3,715.90 美元每盎司。21:30 初请公布时第一波已形成。美元、国债期货、股指期货和币价提供独立时序，油价同期下行削弱了单一航运供应解释。官方警告、市场反应和直接资金流分开。[本仓当班追踪页](https://nanless.github.io/global-investment-research/research/2026-12-03-gold-1800-intraday-news.html) · [美国劳工部初请原表](https://www.dol.gov/ui/data.pdf)
2. **美国 2Y 与有效基金利差不能跨日拼。** 当班可见 12 月 2 日美债 2Y 官收 4.86%，当时用于同日利差的是 12 月 1 日的美债 4.84% 与 EFFR 3.89%。因此两份数据状态并存，利差是 95 个基点。同日两腿及收件缺失时不从另一日凑一个数。[美国财政部曲线](https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json) · [纽约联储 11 月末至 12 月初 EFFR](https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-03&type=rate)
3. **「翌日披露」不能直接当回购。** 12 月 2 日的港股模型旧分类给收回股份因子 0.55 原始强度。阅读实际标题和可见正文后，本次复算该因子不触发，29 只港股和 50 条候选索引仍保留。原时点没有的正文不能在历史回放中倒填。[实证审计文件](../research/model-audits/2026-12-03-hk-disclosure-title-comparison.json) · [披露易](https://www.hkexnews.hk/)
4. **不同时区的日线不能只比较日期字符串。** 12 月 2 日北京时间 18:33，德国、法国、欧元区和英国四个现金指数尚未完成当地会话，复算保留前一交易日已完成价。亚洲五个指数的当日最终值则可用。把尚未收盘的报价放大后，正确模型的原结果应保持。[真实回放见证](../research/model-audits/2026-12-03-first-satellite-model-replay.json)
5. **164824 不能用旧净值或征求意见代替当班交易结果。** 12 月 4 日凌晨直接复查发行人历史净值，最新观察仍是 12 月 2 日，深交所另有 12 月 3 日价格，所以两腿不能算当日溢价。季度报告标明的基金比较基准也不能简单换成 NIFTY 50。实际退出日期保留为空，只有启用征求意见压力情景才计算模拟折减。[发行人净值](https://www.icbcubs.com.cn/gyrx-product/app/fund/netValue/getList?fundCode=164824) · [深交所净值披露](https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID=1785_child&TABKEY=tab1&txtDm=164824) · [季度报告第 2 页](https://disc.static.szse.cn/disc/disk03/finalpage/2026-10-27/2d2a5d34-5a8d-4529-92cb-c26fdf677197.PDF#page=2)
6. **REIT 计划派发不等于个人实际到账。** 180901 的公告写明每十份 0.533 元，场内登记日为 11 月 30 日，12 月 1 日除息、12 月 3 日安排支付，场外支付日不同。价格、份额资格、现金到账和税费另验。[分派金额第 2 页](https://static.cninfo.com.cn/finalpage/2026-11-26/1225687850.PDF#page=2) · [两种支付时点第 3 页](https://static.cninfo.com.cn/finalpage/2026-11-26/1225687850.PDF#page=3)

## 怎样证明比现在更完整、更准确

1. **逐标的核信息。** 每类证券登记现有上市地及份额。指数核官方成分和调整，股票核报表、股本和管理层，基金核底层、费率、同日净值与执行状态，商品核合约、库存、展期、交割，合同型产品核条款、现金流和资格。主题媒体可补线索。关键数字落回原件，并能追到收到的版本。
2. **按实际已知时点重跑。** 记录事发、观察、公布、实收、模型及预计生效或终止时点。盘后文件、改期、澄清与撤回应保留前后版本。按旧截点重跑不得读后收版本。没有公布或只返回首屏时在资产清单中留下状态。
3. **确认信息怎样作用于资产。** 用具体证券标识、方向、影响期限、机制和失效条件表达。需要意外值时，事前预期与实际值使用同单位和同期间。跨市场事件要有各受影响资产的独立解释。不能只因官方原文有某个关键词就推出同一种价格反应。
4. **核模型新增信息是否真有用。** 在同一目标、单位和基准上比较行情基线、增加基本面、增加核证消息和增加可比意外。另看错配、反向和重复转载对照。每个版本保存独立日期、样本覆盖、未结凭证及含成本结果。合同类产品比较真实可兑现现金流。评级或排名缺少决定性字段时降低信息强度，不用补出的数字形成方向。
5. **别把仓库登记数当作全市场结构。** 仍缺全市场逐公司原件、所有基金与渠道状态、完整逐合约远月交割、全期限信用曲线和个人合同资料。公开逐日更新证明具备基本信息来源。要证明模型更全面且更准，还需观察更多不重叠的未来日期和不同市场压力。 [研究证据与回放说明](RESEARCH_EVIDENCE.md) · [每日新闻复核入口](EDITION_NEWS_REVIEW.md)
