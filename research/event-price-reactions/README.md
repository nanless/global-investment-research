# 三次消息与同一证券的价格反应

腾讯及 Salesforce 的财报公开后，下一常规交易时段都可观察到公司股价跌幅超过市场基准。英伟达在参议院听证排定时间半小时前已经下跌。三个案例可以检验时间先后和相对价格，尚不足以证明新闻造成了变化，或模型凭新闻预判了走势。

## 腾讯财报后一个交易日与五个交易日

港交所正股披露索引列出 00700 和 80700 两个柜台。业绩公布于 2026 年 11 月 18 日香港时间 16:30，较常规收市竞价结束时限 16:10 晚 20 分钟。次日常规连续交易从 09:30 开始。本案例使用交易所日终证券报价，能确认次日收市时的变化。开市前竞价、第一笔成交时刻和价格发现用时缺少逐笔证明。 [港交所财报](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1118/2026111800449_c.pdf) · [11 月 18 日官报](https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261118e.htm) · [11 月 19 日官报](https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261119e.htm)

| 相对财报公布的收盘窗口 | 腾讯港元柜台 | 盈富基金 02800 | 恒生科技 ETF 03067 | 腾讯相对阿里巴巴和网易等权组合 |
| --- | ---: | ---: | ---: | ---: |
| 公布前 1 个交易日 | −0.85% | −1.01% | −0.95% | −0.34 个百分点 |
| 公布前 5 个交易日 | −8.98% | −4.02% | −7.53% | +0.83 个百分点 |
| 公布后 1 个交易日 | −6.55% | −2.05% | −2.16% | −3.42 个百分点 |
| 公布后 5 个交易日 | −9.50% | −5.55% | −9.29% | +0.95 个百分点 |

腾讯港元柜台从 372.80 港元跌到 348.40 港元，单日比盈富基金多跌 4.50 个百分点，比恒生科技 ETF 多跌 4.38 个百分点。五个交易日后，相对恒生科技 ETF 的差距缩至 0.21 个百分点，相对两家同行的差值转正。腾讯本身也在基准基金内，同行期间也可能有各自的消息。表内均为收盘价格回报。人民币柜台 80700 同日从 317.40 元跌到 295.00 元，跌幅 7.06%，较港元柜台多跌 0.51 个百分点。两个柜台分别用自己的币种和价格计算。交易时点、流动性及汇率都可能造成差异，本案缺少与两笔收盘成交同步的可交易汇率。 [11 月 11 日官报](https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261111e.htm) · [11 月 17 日官报](https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261117e.htm) · [11 月 25 日官报](https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261125e.htm)

按历史日期留出的对照使用 8 月 25 日至 10 月 21 日的 40 组日收益率拟合腾讯对盈富基金的敏感度，得到 1.298。随后 20 个交易日保留到最后检验。在已知同日基准涨跌的条件下，腾讯平均绝对误差为 0.85 个百分点，假定股价不动的误差为 1.85 个百分点。11 月 19 日基准对应的模型回报为 −2.72%，腾讯实际跌幅再多 3.83 个百分点。前面留出的 20 天里，没有一天的绝对残差达到这个数值。数据版本取自 12 月 1 日存档，拟合方法与比较证券也在事后选定，因此这是按日期留出的回看对照。20 天没有出现同等残差，不能据此计算事件的因果概率。 [历史价格存档](../snapshots/2026-12-01-midday/assets/klines/stocks_hk.json)

## Salesforce 财报后的盘前与常规交易

SEC 记录这份 8-K 在纽约 12 月 2 日 16:06:37 受理，较当日常规收盘晚 6 分 37 秒。SEC 受理时刻可直接核验，发行人其他新闻渠道的第一秒仍待查。当日常规收盘 192.37 美元，已在这笔受理前形成。12 月 3 日 04:00 和 09:30 的纳斯达克分钟图点均为 171.00 美元，较前收下跌 11.11%。09:30 同刻的跌幅比标普 500 ETF SPY 多 10.46 个百分点，比行业基金 XLK 多 11.27 个百分点，比软件同行 ServiceNow 多 6.69 个百分点。12:30 CRM 报 179.3188 美元，较前收的跌幅收窄至 6.78%。这些图点给出可观察到的盘前与盘中价格。12 月 2 日收盘后到次日凌晨这一段缺少完整逐笔资料，不能推出首次反应时间。 [SEC 财报](https://www.sec.gov/Archives/edgar/data/1108524/000110852426000258/crm-q3fy27xexhibit991.htm) · [SEC 受理索引](https://data.sec.gov/submissions/CIK0001108524.json) · [CRM 分钟图](https://api.nasdaq.com/api/quote/CRM/chart?assetclass=stocks) · [NOW 分钟图](https://api.nasdaq.com/api/quote/NOW/chart?assetclass=stocks)

## 英伟达听证前已经发生的跌幅

参议院银行委员会排定纽约 12 月 3 日 10:00 举行听证，即北京时间 23:00。议程在当班截点前已知，事后可查的文件保全函提到当天听证。已取得的材料没有给出实际开场的分钟，也没有宣布新的出口许可决定。 [委员会议程](https://www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls) · [议员文件保全函](https://www.scott.senate.gov/wp-content/uploads/12.3.2026-Document-Preservation-Letter-NVIDIA.pdf)

NVDA 前收 151.72 美元，09:30 图点已为 147.705 美元，跌 2.65%。09:59 为 149.11 美元，仍较前收低 1.72%。这段跌幅先于排定的现场发言，市场可能已对公开议程作出反应。09:59 到 10:30，NVDA 从 149.11 变为 148.905 美元，同窗变动 −0.14%，SPY 和 XLK 分别为 +0.08% 和 +0.27%，芯片同行 AMD 为 +0.03%。从前收到 09:30，AMD 上涨 1.97%，与 NVDA 相差 4.62 个百分点。同期亦有美国服务业调查发布窗口，无法把这半小时的变化单独归于听证。美股分钟图提供美元计价的盘中观测，09:30 图点不能代替开盘竞价逐笔成交，12:30 也不能代替当日收盘。 [NVDA 分钟图](https://api.nasdaq.com/api/quote/NVDA/chart?assetclass=stocks) · [AMD 分钟图](https://api.nasdaq.com/api/quote/AMD/chart?assetclass=stocks) · [SPY 分钟图](https://api.nasdaq.com/api/quote/SPY/chart?assetclass=etf) · [XLK 分钟图](https://api.nasdaq.com/api/quote/XLK/chart?assetclass=etf) · [美国服务业调查](https://www.ismworld.org/supply-management-news-and-reports/reports/ism-pmi-reports/services/november/)

## 项目什么时候知道，预测有没有改变

12 月 3 日晚刊截点为北京时间 21:39。腾讯财报原件在当天 21:13:35.895787 实收，可以进入当班财务评估，但无法追溯成 11 月 18 日当时项目已收到的预测信号。Salesforce 的 SEC 附件在 21:46:49.070578 实收，晚于旧刊截点。次日复查的分时行情和港交所日表也各自保留实际收件时刻。 [三家公司财务证据及复算](../equity-financial-evidence/README.md)

以北京时间 12 月 4 日 00:23 为预测账本的固定读取时点，CRM 的 1 日和 5 日上涨概率分别为 48.150896% 和 49.951999%，NVDA 为 50.680331% 和 53.413647%。这四行均在纽约 12 月 3 日 08:53:42 登记，早于常规开盘，但迟于盘前 04:00 观测。加入新闻与基线的概率逐值相同，事件列表为空，两个目标收盘都还没有结算。腾讯的四行登记同样没有匹配到本次财报，只有一行已结算，Brier 误差差值为零，其起点是 12 月 2 日。当前三个案例支持价格时序复核，尚无与相应事件匹配的已结算预测可评估新闻增益。 [双臂登记与留出检验](../../docs/NEWS_INCREMENT_TRIAL.md)

## 重放

```sh
python3 -B scripts/event_price_reaction.py
python3 -B -m unittest tests.test_event_price_reaction
python3 -B scripts/event_price_reaction.py --originals "$originals_directory"
```

公开数据保存五份港交所行情表、六份纳斯达克图表的目标价格、原件摘要、直链和实际收件时刻，以及六份事件资料的回执。默认命令从这些记录重算所有表格，并验读仓内首发及结算记录。持有完整原件时，第三条命令复查摘要并重新抽取数值。纳斯达克图表链接随交易日滚动，研究日期的固定图点见[本次报价记录](2026-12-04-quotes.json)。
