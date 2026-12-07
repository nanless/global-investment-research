# 黄金研报体系·独立红队质检与法证审计账本（AUDIT_LOG）

> **档案定位**：本文件专门收纳全部跨源数据消歧、版本迭代详细修订、病毒式谣言逐条证伪与一手官方数据库索引，与面向普通读者的主报告/早午报正文**物理分离**——既确保 100% 机构级透明溯源与自动化系统继承，又不污染读者的首屏阅读体验。

---

<!-- GOLD_EDITION_REVIEW {"edition_id": "2026-12-07_1130", "as_of_short": "2026-12-07 12:15", "note": "12月7日午报完成10:15上海金早盘定盘808.71元(+0.38元)与11:30上金所纯金808.20元(-0.38元)/黄金延期807.76元(-0.82元)/沪金810.86元(+2.28元)同分钟平价核销，直连核实建行投资金条824.60/805.10元、建行积存811.08/805.40元与工行主动积存808.40元，将三十年美债官值更新为12/04财政部5.37%、金银比刷新至82.64；亚盘现货回吐至3,770.18美元(-0.65%)、四步灯维持2/4关红灯停新仓0%；外盘偏离0.65%小于3%且午盘非15:30日收，主报告五触发均未命中。", "sources": {"real_yield": ["https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json", "https://fred.stlouisfed.org/series/DFII10", "https://fred.stlouisfed.org/series/T10YIE"], "rate_spread": ["https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-07&type=rate"], "vix": ["https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"], "ny_close": ["https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20x=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU", "https://hq.sinajs.cn/list=hf_XAU"]}, "forecast_review": {"status": "none_due", "note": "本午班无新到期旧判断（最近到期项为2026-12-09 07:30），维持累计25项到期/21项计分14兑现/7部分兑现/0证伪；新增1项截至2026-12-08 18:00的中国11月官方黄金储备、上金所同分钟平价与四关红灯延续追踪。", "sources": ["https://www.sge.com.cn/graph/Dailyhq?instid=Au99.99", "https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json", "https://www.safe.gov.cn/safe/2020/1218/17833.html"]}} -->

### 2026-12-07 11:30 · 黄金午报核查与辟谣记录（截至 12:15）

- **同刻平价与直连牌价核销（2/4 关红灯停新仓 0%）**：核销 `gold_synchronous_parity_1207`——10:15 上海金早盘定盘 808.71 元较同刻平价 808.33 元溢价 +0.38 元（+0.05%），11:30 上金所纯金 808.20 元较同刻平价 808.58 元微贴 -0.38 元（-0.05%）、黄金延期 807.76 元贴水 -0.82 元、沪金 2702 午收 810.86 元（均价 802.45 / 持仓 161,440 手）溢价 +2.28 元；直连核实建行标准金条 824.60 / 回购 805.10 元（12:08）、建行积存 811.08 / 805.40 元（10:30）、工行主动积存 808.40 元（定投 811.28 元）；同步将三十年美债官值刷新至 12/04 美国财政部 5.37%、金银比刷新至 82.64（`3794.92 ÷ 45.92`）。
- **辟谣与口径消歧（+2 项，累计 65 项）**：① 驳斥“国内纯金盘中大涨 3.29% 站上 808 元代表抢购高溢价”误读，实测 11:30 同刻贴水 -0.38 元近乎平水，上涨全系补齐上周五欧美夜盘涨幅；② 澄清“白银延期午盘涨 6.04% 至 10,840 元代表强势逼空”误导，核实该涨幅对比周五日收 10,223 元，对比当日加权价 10,625 元仅 +2.02% 且亚盘伦敦银回落 -0.82% 至 45.92 美元。
- **主报告五项触发核查（全部未命中）**：红灯档位未切（2/4 关新仓 0%）；12:10 亚盘现货 3,770.18 美元较主报告 12/04 纽约官收基线 3,794.92 美元仅偏离 -0.65%（小于 3.0%），且午盘 808.20 元仅高于周五夜盘 807.78 元 +0.42 元并非 15:30 官收；机构目标中位数、深熊条件与税费规则均无变化，全景主报告严格保持锁定。

---

<!-- GOLD_EDITION_REVIEW {"edition_id": "2026-12-07_0730", "as_of_short": "2026-12-07 07:30", "note": "12月7日早报核销美国11月非农(-6千/失业率4.0%)、12/04财政部十年实际利率2.90%(名义5.01%减通胀补偿2.11%)与FRED 12/03 2.95%、12/03两年美债减有效基金利率+97基点、Cboe 12/04恐慌日收21.67及同表纽约现货金日收3,794.92美元(高于12/03前高3,777.94美元)；四步红绿灯由1/4升至2/4维持红灯停新仓0%，双轨动态模型严格服从红灯互斥锁(新仓0.0%)；因现货较12/02基线偏离+3.98%触发主报告基线同步。", "sources": {"real_yield": ["https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json", "https://fred.stlouisfed.org/series/DFII10", "https://fred.stlouisfed.org/series/T10YIE"], "rate_spread": ["https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-07&type=rate"], "vix": ["https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"], "ny_close": ["https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20x=/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU", "https://hq.sinajs.cn/list=hf_XAU"]}, "forecast_review": {"status": "settled", "note": "客观结案2项到期红灯延续判断(2026-12-03 18:00与2026-12-02 07:30均兑现)，累计21项可评分样本14兑现/7部分兑现/0证伪；新增1项截至2026-12-09 07:30的议息前红灯延续追踪。", "sources": ["https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json", "https://fred.stlouisfed.org/series/DFII10", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-07&type=rate", "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"]}} -->

### 2026-12-07 07:30 · 黄金早报核查与辟谣记录

- **四关核销（1/4 升至 2/4 · 红灯停新仓 0%）**：第四关同表 12/04 纽约现货日收 3,794.92 美元严格高于 12/03 日高 3,777.94 美元（+16.98 美元）翻绿，第三关 Cboe 12/04 官方日收 21.67 守住；前两关 12/04 财政部实际利率 2.90%（FRED 12/03 2.95%）与 12/03 两年利差 +97 基点继续卡死，双轨模型战略底仓诊断 3.42% / 战术轨 0.0% 仅作后台参考、新仓严锁 0.0%。
- **辟谣与口径消歧（+2 项，累计 63 项）**：① 驳斥“站上 3,800 美元且第四关通过即可抢跑开仓”误读，明示四关须全部同过才转黄灯；② 澄清“海事警报频发必引发油价暴涨跳空”与“跨周末 815.15 元外盘折算减 782.49 元上周五日收等于国内深度折价”两类错判，实测 07:25 布油 91.53 / 美油 83.06 美元平开，跨时段价差绝非同分钟溢价。
- **主报告五项触发复核（命中第 2 项）**：12/04 纽约完整日收 3,794.92 美元较 12/02 主报告基线 3,649.82 美元偏离 +3.98%（达到 3% 阈值），同步刷新全景主报告基线与四关读数；其余四项（未换档、四大央行未议息、油价高于 80 美元未触深熊条件、税制渠道无新变）保持原定纪律。

---

<!-- GOLD_EDITION_REVIEW {"edition_id": "2026-12-03_1800", "as_of_short": "2026-12-03 21:33", "note": "12月3日黄金晚报复核上金所完整日表、上海金主日定盘、上期所实际收盘和席位表，同时核对美国财政部12月2日曲线、12月1日同日有效基金利率比较、12月2日恐慌日线及纽约现货金完整日收。利率两项及价格突破未过，维持1/4红灯停新仓0%。未触发主报告五项更新条件，留待观察纽约当日完整日收与美国就业数据。", "sources": {"real_yield": ["https://home.treasury.gov/api/rates/daily_treasury_real_yield_curve/current.json", "https://home.treasury.gov/api/rates/daily_treasury_yield_curve/current.json", "https://www.federalreserve.gov/releases/h15/", "https://fred.stlouisfed.org/series/DFII10", "https://fred.stlouisfed.org/series/T10YIE"], "rate_spread": ["https://www.federalreserve.gov/releases/h15/", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-03&type=rate"], "vix": ["https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"], "ny_close": ["https://www.investing.com/currencies/xau-usd-historical-data", "https://hq.sinajs.cn/list=hf_XAU"]}, "forecast_review": {"status": "settled", "note": "12月2日已登记的12月3日18:00红灯延续判断兑现。原先写下的3,651.97美元固定价位已被后续同表日收越过，两项同日美国利率硬条件仍未满足，整体判断与单价格条件分列。", "sources": ["https://www.federalreserve.gov/releases/h15/", "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", "https://www.investing.com/currencies/xau-usd-historical-data"]}} -->

### 2026-12-03 21:33 · 黄金晚报

- 12月3日黄金晚报复核上金所完整日表、上海金主日定盘、上期所实际收盘和席位表，同时核对美国财政部12月2日曲线、12月1日同日有效基金利率比较、12月2日恐慌日线及纽约现货金完整日收。利率两项及价格突破未过，维持1/4红灯停新仓0%。未触发主报告五项更新条件，留待观察纽约当日完整日收与美国就业数据。
- 两期前二十名持仓榜净多差独立复算，集合可以不同。
- 日终不以晚盘成交倒算同分钟价差。
- 主报告五项分别核查红灯、价差、定价中位及央行路径、60日高位与深熊条件、税制及渠道。当前保留近期基线。

---

<!-- GOLD_EDITION_REVIEW {"edition_id": "2026-12-02_1800", "as_of_short": "2026-12-02 18:00", "note": "12月2日晚报完成12/01伦敦金定盘、12/02上期所前二十席位表pm20261202.dat及14:15/15:00/15:30三组日终同分钟境内外平价核销，白银延期翻为空付多但机构沪金净多单日减仓5,160手，欧盘十年美债5.064%锁死利率双关，维持1/4关红灯停新仓0%；同步刷新全景主报告基线至2026-12-02 18:00。", "sources": {"real_yield": ["https://www.federalreserve.gov/releases/h15/", "https://fred.stlouisfed.org/series/DFII10", "https://fred.stlouisfed.org/series/T10YIE"], "rate_spread": ["https://www.federalreserve.gov/releases/h15/", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-02&type=rate"], "vix": ["https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"], "ny_close": ["https://www.investing.com/currencies/xau-usd-historical-data", "https://hq.sinajs.cn/list=hf_XAU"]}, "forecast_review": {"status": "none_due", "note": "本晚班无新到期旧项（最近到期项为2026-12-03 07:30），维持16项可评分样本9兑现/7部分兑现/0证伪，新增1项至12/03 18:00红灯延续追踪。", "sources": ["https://www.federalreserve.gov/releases/h15/", "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", "https://www.shfe.com.cn/data/tradedata/future/dailydata/pm20261202.dat"]}} -->

### 2026-12-02 18:00 晚报核查与辟谣记录（截至 18:00）

- **四关与回补核销（1/4 红灯停）**：核销 12/01 伦敦金定盘（AM `$3,654.45` / PM `$3,631.70`）、12/02 上期所前二十席位表 `pm20261202.dat`（`au2702` 净多 51,302 手、单日减 -5,160 手；`ag2702` 净多 12,354 手、减 -4,787 手）、14:15/15:00/15:30 三组同刻平价（`Au99.99` 773.80 元仅溢价 +1.91 元、白银延期 `Ag(T+D)` 翻为空付多）及国内 6 只主力黄金基金 12/02 日收与 12/01 官表净赎回 -2.66 亿。
- **辟谣与口径澄清**：① 澄清“白银递延翻空付多等于逼空买 161226 躺赢”误导，核实 `161226` 收 1.277 元较 12/01 官净溢价达 +11.03% 且上期所沪银机构净多反减 4,787 手；② 明确第 4 关门槛严格锚定同表上一交易日高点（12/01 对标 11/30 日高 `$3,704.75`，今晚 12/02 对标 12/01 日高 `$3,651.97`），绝不沿用过时 3,690 旧口径。
- **全景基线同步**：将全景主报告《黄金跨世纪周期与 2026–2030 终审研究报告》及其锁定快照同步刷新至 2026-12-02 18:00。

---

<!-- GOLD_EDITION_REVIEW {"edition_id": "2026-12-02_1130", "as_of_short": "2026-12-02 13:15", "note": "12月2日午报提前核销Cboe 12/01官方恐慌日线19.26、上期所12/01前二十席位表及10:15/11:30/13:08三组同分钟境内外平价差，亚洲盘十年美债续冲5.072%，买金四步灯维持1/4关红灯停新仓0%；主报告五触发均未命中。", "sources": {"real_yield": ["https://www.federalreserve.gov/releases/h15/", "https://fred.stlouisfed.org/series/DFII10", "https://fred.stlouisfed.org/series/T10YIE"], "rate_spread": ["https://www.federalreserve.gov/releases/h15/", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-26&endDate=2026-12-02&type=rate"], "vix": ["https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"], "ny_close": ["https://www.investing.com/currencies/xau-usd-historical-data", "https://hq.sinajs.cn/list=hf_XAU"]}, "forecast_review": {"status": "none_due", "note": "本午班无新到期旧项（最近到期项为2026-12-03 07:30），维持16项可评分样本9兑现/7部分兑现/0证伪，新增1项至12/03 07:30的红灯延续追踪。", "sources": ["https://www.federalreserve.gov/releases/h15/", "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", "https://www.shfe.com.cn/data/tradedata/future/dailydata/pm20261201.dat"]}} -->

### 2026-12-02 11:30 午报核查与辟谣记录（截至 13:15）

- **四关与回补核销（1/4 红灯停）**：核销 `gold_synchronous_domestic_spread`（10:15 上海金早盘定盘 767.62 元较平价 +0.91 元、11:30 上金所 `Au99.99` 768.78 元较平价 767.30 元 +1.48 元、沪金主力 769.80 元跌 1.10%）与 `gold_vix_1201_csv_pending`（直连 Cboe 核销 12/01 完整行 19.26）；恢复核销上期所 12/01 前二十席位原表 `pm20261201.dat`（`au2702` 净多 56,462 手、`ag2702` 空头大幅减仓 8,667 手）；刷新 12/02 四大行金条参考均价至 785.02 元（工 787.08 / 农 785 / 建 784 / 中 783.98）与周大福 1,077 元。
- **辟谣与纠偏（+2 条，累计 61 条）**：① 驳斥“央行今日净回笼 1.19 万亿代表货币转向紧缩”误读，查明 7,060 亿隔夜逆回购利率仍稳在 1.25% 且银行间 DR001 反降至 1.2674%；② 依据国家发改委 49 号令第 73 条澄清普通人通过 QDII、港股通与跨境理财通投资境外资产获明确豁免，无需个人备案。
- **主报告 5 触发核查**：维持 1/4 关红灯未切档、12/01 国际金收 3,649.82 美元偏离 +0.40%（<3%）且国内 11:30 768.78 元偏离 -9.22 元（<25 元）、四大央行尚未议息、官方实际利率 2.78% 低于 2.95% 止损线且布油 95.08 美元远高于 80 美元、税费无新变，全部未触发主报告重编。

---

<!-- GOLD_EDITION_REVIEW {"edition_id": "2026-12-02_0730", "as_of_short": "2026-12-02 09:48", "note": "12月2日早报完成11/30美国官方利率、EFFR/SOFR/TGA、Cboe 11/30日线与CFTC 11/24顺延持仓核销，四步灯因12/01现货金日收未破11/30前高由2/4降至1/4维持红灯停；主报告五触发均未命中。", "sources": {"real_yield": ["https://fred.stlouisfed.org/series/DFII10", "https://fred.stlouisfed.org/series/DGS10", "https://fred.stlouisfed.org/series/T10YIE"], "rate_spread": ["https://fred.stlouisfed.org/series/DGS2", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-25&endDate=2026-12-01&type=rate"], "vix": ["https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"], "ny_close": ["https://www.investing.com/currencies/xau-usd-historical-data"]}, "forecast_review": {"status": "settled", "note": "核销5项到期公开预判（4兑现、1部分兑现、0证伪），同步新增1项未来48小时红灯延续追踪。", "sources": ["https://fred.stlouisfed.org/series/DFII10", "https://www.investing.com/currencies/xau-usd-historical-data", "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2026-11-25&endDate=2026-12-01&type=rate"]}} -->

### 2026-12-02 07:30 早报核查与辟谣记录（截至 09:48）

- **四关核验（1/4 红灯停）**：实际利率 11/30 官值 2.78%（未过）、两年利差 +85 基点（未过）、Cboe 11/30 官方日收 21.96（通过）、12/01 同表现货金日收 3,649.82 美元低于 11/30 日高 3,704.75 美元（由过转红）。
- **辟谣与纠偏**：① 拦截“芝商所突发保证金核弹”传闻，查明 26-389 号公告已于 11/24 生效属常规调保，12/01–12/02 三大交易所无突发新提保；② 纠正过时“12 月降息”说法，预测合约定价 12/10 议息加息 25 基点概率达 94%–95%。
- **主报告 5 触发核查**：档位未切（红灯延续）、国际金价偏离 +0.40%（<3%）且国内偏离 +1.99 元（<25 元）、四大央行尚未议息、实际利率 2.78% 低于 2.95% 止损线且布油 94.79 美元远高于 80 美元深熊条件、税费无新变，全部未触发主报告重编。

---

历史月度归档：[2026_11 审计账本归档](archive/AUDIT_LOG_2026_11.md)

---

- 2026-12-02_0730：FRED `DFII10`/`DGS2`/`DGS10`/`T10YIE`（11/30）、纽约联储 `EFFR`/`SOFR`/`SRF`、财政部 `TGA`、Cboe `VIX_History.csv`（11/30）、CFTC 11/24 持仓周报、上金所 12/01 日收、上期所 12/01 `kx20261201.dat`、道富 `GLD`/`GLDM` 12/01 净值。

---

- 2026-12-02_1130：Cboe `VIX_History.csv`（12/01 官收 `19.26`）、上期所 `pm20261201.dat` 席位原表、上海黄金交易所 10:15 早盘定盘 `767.62` 与 `11:30`/`13:08` 三组同刻平价、美联储 H.15 与纽约联储 EFFR（11/30）、央行 12/02 公开市场公告、发改委 49 号令、Farside 12/01 资金流、贝莱德 `IAUM` 与伦敦 `IGLN` 官表。

---

- 2026-12-02_1800：上金所 15:30 `Au99.99`（773.80）/ `Au(T+D)`（773.29）/ `Ag(T+D)`（10,248 空付多）与 14:15 上海金午盘定盘（772.98）；上期所 `pm20261202.dat`（`au2702` 净多 51,302 手）；12/01 伦敦金定盘（AM 3,654.45 / PM 3,631.70）；沪深 6 只黄金 ETF 12/02 日收及 12/01 份额流（-2.66 亿）；Cboe 12/01 VIX（19.26）与 SKEW（152.58）；美联储 H.15 与纽约联储 11/30 原表；新浪 17:38 欧盘贵金属/原油/汇市。

---

- 2026-12-07_0730：美国财政部 12/04 曲线（名义十年 5.01% / 实际十年 2.90% / 两年 4.79%）、FRED `DFII10`（12/03 2.95%）与 `T10YIE`（12/04 2.11%）、纽约联储 `EFFR`/`SOFR`（12/03 3.89%/3.93%）与 `ON RRP`/`SRF`（12/04）、财政部 `TGA`（12/03 8,881.26 亿美元）、Cboe `VIX`（12/04 21.67）/ `GVZ`（30.26%）/ `SKEW`（152.23）、美国劳工统计局 11 月非农（-6 千 / 失业率 4.0%）、美国期货持仓 12/01 周报、上金所 12/04 日收与定盘、上期所 12/04 `kx20261204.dat` / `pm20261204.dat` 与 12/05 金银夜盘（02:30）及沪铜夜盘（01:00）、沪深六只黄金基金 12/04 净值与份额流（-3.77 亿）、道富 `GLD` / 贝莱德 `IAUM` / VanEck `GDX` 12/04 官数、UKMTO 230-26 至 235-26 警报与 Coinbase 07:25 只读报价。

---

- 2026-12-07_1130：上金所 10:15 上海金早盘定盘（808.71）/ 上海银早盘（10,870）与 11:30 `Au99.99`（808.20）/ `Au(T+D)`（807.76）/ `Ag(T+D)`（10,840）同分钟平价；上期所 11:30 `au2702`（810.86 / OI 161,440）/ `ag2702`（10,886）/ `cu2701`（93,480）；央行 CFETS 人民币中间价（6.7073）与 11:30 在岸即期（6.6684）；建设银行官网 XML 投资金条（824.60 / 805.10）与积存金（811.08 / 805.40）、工商银行官网积存金（808.40 / 811.28）；美国财政部 12/04 曲线（补核三十年 5.37%）；新浪 12:10 亚盘现货金（3,770.18）/ 银（45.92）/ 布油（92.98）/ 美油（84.37）/ 期铜（5.5970）/ 伦铜（12,202）；沪深六只黄金基金与两只黄金股基金 11:30 午收、港股 `02840.HK` / `03081.HK` 12:00 午收；Polymarket / Kalshi 12 月美联储加息定价（97.0%–97.15%）；外管局 12:12 储备页复查（仍为 10 月末 7,830 万盎司）与 Coinbase 12:09 比特币只读报价（47,210.84 美元）。
