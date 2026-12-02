# 黄金研报体系·独立红队质检与法证审计账本（AUDIT_LOG）

> **档案定位**：本文件专门收纳全部跨源数据消歧、版本迭代详细修订、病毒式谣言逐条证伪与一手官方数据库索引，与面向普通读者的主报告/早午报正文**物理分离**——既确保 100% 机构级透明溯源与自动化系统继承，又不污染读者的首屏阅读体验。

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
