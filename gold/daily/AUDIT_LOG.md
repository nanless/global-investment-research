# 黄金研报体系·独立红队质检与法证审计账本（AUDIT_LOG）

> **档案定位**：本文件专门收纳全部跨源数据消歧、版本迭代详细修订、病毒式谣言逐条证伪与一手官方数据库索引，与面向普通读者的主报告/早午报正文**物理分离**——既确保 100% 机构级透明溯源与自动化系统继承，又不污染读者的首屏阅读体验。

---

<!-- GOLD_EDITION_REVIEW {
  "edition_id": "2026-12-01_1130",
  "as_of_short": "2026-12-01 15:05",
  "note": "跨月首班午报完成 11 月双账本归档与四关全量重算：① FRED DFII10 已补齐 11/27 官值 2.79%，美国财政部 11/30 实际曲线 2.78%（名义 4.93% 减 FRED 11/30 T10YIE 2.15% = 2.78%），第 1 关未过；② 财政部 11/30 两年美债 4.74% 减纽约联储已公布 11/27 EFFR 3.88% = +86 基点，第 2 关未过；③ Cboe 官方 CSV 核实 11/30 收 21.96（-7.77%），第 3 关通过；④ 新浪同源日线 11/30 收 3,626.59 美元（盘中高 3,704.27），未过 11/27 高点 3,685.11 美元，第 4 关转未过；合计 1/4 关红灯停新仓 0%，全景主报告 0/5 维持锁定。同步核销 12/01 上海金早盘 770.32 元、CFETS 中间价 6.7069、SPDR GLD 1,032.44 吨（+4.56 吨）及 CFTC 截至 11/24 顺延周报（期金净多 101,411 手、期银 -915 手）。",
  "sources": {
    "real_yield": [
      "https://fred.stlouisfed.org/series/DFII10",
      "https://fred.stlouisfed.org/series/T10YIE",
      "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_real_yield_curve&field_tdr_date_value_month=202611"
    ],
    "rate_spread": [
      "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_yield_curve&field_tdr_date_value_month=202611",
      "https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?startDate=2025-01-01&endDate=2026-12-01&type=rate"
    ],
    "vix": [
      "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
    ],
    "ny_close": [
      "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/x/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU",
      "https://www.sge.com.cn/",
      "https://www.spdrgoldshares.com/usa/gld/"
    ]
  },
  "forecast_review": {
    "status": "settled",
    "note": "集中结案 4 项到期预测：11/28 早报、11/28 晚报与 11/29 早报关于周一美债交割与地缘脉冲难破前高及实际利率门槛的 3 项判断均为兑现（11/30 现货金收 3,626.59 美元、财政部十年实际利率 2.78%、两年利差 +86 基点，维持红灯停）；11/28 午报因缺四大行早盘同刻带时戳完整牌价记为证据不足不计分。累计计分 14 项（8 兑现 / 6 部分兑现 / 0 证伪）。",
    "sources": [
      "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_real_yield_curve&field_tdr_date_value_month=202611",
      "https://stock2.finance.sina.com.cn/futures/api/jsonp.php/x/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU",
      "https://publicreporting.cftc.gov/stories/s/Commitments-of-Traders/r4w3-av2u/"
    ]
  }
} -->

## 2026-12-01 11:30 午报一手核查记录（截点 2026-12-01 15:05）

- **四关重算与跨月归档**：11 月双账本已完整归档至 `archive/CHANGELOG_2026_11.md` 与 `archive/AUDIT_LOG_2026_11.md`。本期核实 11 月 30 日国际现货金冲高 3,704.27 美元后收于 3,626.59 美元，未过 11 月 27 日高点 3,685.11 美元，第四关转未过；配合两年美债 4.74%（利差 +86 基点）与实际利率 2.78%–2.79%，买金由 2/4 退回 1/4 关红灯停（新仓 0%）。
- **新核销与顺延边界**：已核销 FRED `DFII10` 11/27 官值 2.79%、纽约联储 11/27 `EFFR` 3.88%、Cboe 11/30 `VIX` 21.96、道富 `GLD` 11/30 持仓 1,032.44 吨（+4.56 吨）及顺延 CFTC 持仓周报（截至 11/24 期金净多 101,411 手、期银 -915 手）；上金所 15:30 日终表与 11/30 美联储序列归晚班核对。

[美国财政部实际收益率](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/TextView?type=daily_treasury_real_yield_curve&field_tdr_date_value_month=202611) · [CFTC 持仓公开报告](https://publicreporting.cftc.gov/stories/s/Commitments-of-Traders/r4w3-av2u/)

---

历史月度归档：[2026_11 审计账本归档](archive/AUDIT_LOG_2026_11.md)
