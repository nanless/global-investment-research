# 2026 年 12 月 2 日四只美国基金的净值核对

截至北京时间 12 月 3 日 02:47，四份发行人工作簿中的最新单位净值日期均为纽约当地 12 月 1 日。逐项复算与首发登记的起点净值相同。四项登记的目标均为纽约 12 月 2 日。

| 美国份额 | 12 月 1 日单位净值（美元/份） | 本轮实际收件（北京） | 下次核对入口 |
|---|---:|---|---|
| GLDM | 71.820274 | 02:47:26.628394 | [道富历史净值工作簿](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-gldm.xlsx) · [发行人净值页](https://www.ssga.com/us/en/individual/etfs/spdr-gold-minishares-gldm) |
| GLD | 332.708959 | 02:47:26.738797 | [道富历史净值工作簿](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-gld.xlsx) · [发行人净值页](https://www.ssga.com/us/en/individual/etfs/spdr-gold-shares-gld) |
| GDX | 78.1993 | 02:47:37.407385 | [VanEck 美国份额历史净值工作簿](https://www.vaneck.com/us/en/investments/gold-miners-etf-gdx/downloads/fundhistoprices/?vecs=true) |
| XLRE | 43.578688 | 02:47:26.537387 | [道富历史净值工作簿](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlre.xlsx) · [发行人净值页](https://www.ssga.com/us/en/institutional/etfs/state-street-real-estate-select-sector-spdr-etf-xlre) |

02:49 补查的道富产品页也各自标示 12 月 1 日。SPDR 的 GLD 官方档案以 `NAV/Share at 10:30am NYT` 字段复核起点，与道富精度一致。档案另外列示纽约 16:15 的指示性份额价值和买卖中间价。VanEck 美国概览页在本次直取中反复重定向，官方历史工作簿已成功取得，首行和工作表名称均标示 12 月 1 日。[GLD 发行人历史档案](https://api.spdrgoldshares.com/api/v1/historical-archive?product=gld&exchange=NYSE&lang=en) · [VanEck 美国份额资料](https://www.vaneck.com/us/en/investments/gold-miners-etf-gdx/literature/)

NYSE Arca 的常规交易在纽约 16:00 结束，对应北京时间 12 月 3 日 05:00。收盘后仍需取得目标日的正式单位净值，以及相互独立且吻合的两份常规收盘报价，才能计算收盘对净值溢价。官方净值的实际收件记录决定可用时点。[纽约交易所常规交易时段](https://www.nyse.com/trade/trading-information)

## 手工核对

在含本目录与原登记的隔离工作树运行。`verify` 以 [本次收件摘要](issuer-nav-preflight.json) 重算四个基数，默认从外部缓存读取私存工作簿。`capture` 重新下载四份官方工作簿，记录实际收件和文件摘要。`check-close` 在常规收盘后对这四项调用现有报价和基金账本的核验函数，输出各自的证据预览。`null` 表示目标日分子或分母尚未通过核验。

```sh
python3 research/model-audits/us-nav-readiness-2026-12-02/probe.py verify
python3 research/model-audits/us-nav-readiness-2026-12-02/probe.py capture
python3 research/model-audits/us-nav-readiness-2026-12-02/probe.py check-close
```

前两项使用 `~/.cache/global-investment-research/nav-readiness-20261203`，也可通过 `--archive` 指定仓库外的本机档案目录。需要复核另一次收件时，给 `verify` 传入 `--receipt` 指向那次的 JSON。第三项输出本次预览，并按原账本核对最早可用的同日收盘和净值。不满条件时，原登记仍处于待结算状态。

## 同一截点的非美国待定记录

现有指数和管理人产品账本的目标均已结案。中国利率 16 项、信用利差 15 项及商品 22 项仍等待 12 月 3 日的下一次观察，其中上期所体系的 12 项分月合约（含上期能源原油）需要原登记月份的交易所结算价。世界银行商品表在北京时间 02:22 再取后，11 条月均价仍只到 10 月 31 日。[世界银行商品数据](https://www.worldbank.org/en/research/commodity-markets)
