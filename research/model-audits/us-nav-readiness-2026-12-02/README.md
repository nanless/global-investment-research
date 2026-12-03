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

## 12 月 2 日正式收盘后的隔离复算

四只基金的原目标均是纽约 2026 年 12 月 2 日常规盘。GLDM、GLD、GDX 的原登记为北京时间 12 月 2 日 13:03:17，XLRE 的同日追加登记为 18:11:52。折溢价试验的截止是当日美东 09:30（北京时间 22:30）。两份登记均早于此时。目标日常规盘于美东 16:00（北京时间 12 月 3 日 05:00）收盘。[NYSE Arca 交易安排](https://www.nyse.com/trade/hours-calendars)

| 基金 | 正常盘收盘（美元） | 当日单位净值（美元） | 观察到的折溢价 | 模型绝对误差（百分点） | 沿用上日折溢价的误差（百分点） |
| --- | ---: | ---: | ---: | ---: | ---: |
| GLDM | 72.43 | 72.305619 | +0.172021% | 0.610440 | 0.771121 |
| GLD | 335.41 | 334.955182 | +0.135786% | 0.593716 | 0.763651 |
| GDX | 79.58 | 79.4156 | +0.207015% | 0.163967 | 0.282848 |
| XLRE | 43.79 | 43.801858 | -0.027070% | 0.050693 | 0.015811 |

折溢价按「正常盘收盘价 ÷ 同日单位净值 − 1」计算。表的收盘价采用美分显示，模型重放保留来源日线的数值精度。三只 State Street 基金的产品页标明挂牌所正式收盘，与买卖报价中点和指示净值各有独立字段。VanEck 美国 GDX 工作簿分别提供 `Last Trade` 和 `NAV`。四只的 Yahoo、腾讯和 Nasdaq 历史日线相符。Nasdaq 给的是其发布的历史 `Close/Last` 字段。这四只是 NYSE Arca 挂牌，Nasdaq 日线用于交叉核对。[GLDM](https://www.ssga.com/us/en/individual/etfs/spdr-gold-minishares-gldm)、[GLD](https://www.ssga.com/us/en/individual/etfs/spdr-gold-shares-gld)、[美国版 GDX](https://www.vaneck.com/us/en/investments/gold-miners-etf-gdx/)、[XLRE](https://www.ssga.com/us/en/institutional/etfs/state-street-real-estate-select-sector-spdr-etf-xlre)

北京时间 12 月 3 日 16:39:40.752581 的初次封存可结算前三只。当时 XLRE 的默认历史工作簿只列到 12 月 1 日，稍早的产品页虽已显示 12 月 2 日净值 43.80，只有两位小数。16:40:29.421620 和 16:40:29.468301 分别实收同一发行人历史文件的两个查询地址，响应字节完全相同，含 12 月 2 日净值 43.801858。该读数于 16:43:29.799181 进入独立补充封存，初次封存的值与时间照旧。记录中的时间均为本次真实收件或封存时间。发行人的取数精度及缓存差异请见两份原件摘要和时间。[State Street 默认下载](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlre.xlsx)、[同源日期查询](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlre.xlsx?asOf=2026-12-02)、[同源下载查询](https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlre.xlsx?download=1)

### 离线复验

[收件与封存清单](postclose-evidence.json) 公开地址、实收时间和 SHA-256。授权持有者将对应原件按其 SHA-256 文件名放在私有封存目录的 `objects/` 下。命令需要该私有目录。原件缺失、摘要不符、解析结果不同或观察当时尚未可得，复验会失败。

```bash
python3 research/model-audits/us-nav-readiness-2026-12-02/replay_close.py \
  --archive /path/to/private/close-evidence
```

程序关闭网络，在临时目录恢复既有冻结底账，用正常采集解析入口重读响应，再调用正常结算读者校验四份带证据的文档。两份观察各自提前一微秒时拒绝新增结果。旧有 30 份结算和生产指针保持逐字一致，隔离视图显示 34 份结算。四只基金只增加一个独立目标日。实物黄金子组只计 GLDM 和 GLD，也只增加一个完整目标日。四只平均绝对误差由沿用上日的 0.458358 降至 0.354704 个百分点，XLRE 单项误差大于沿用上日。这个对比只覆盖一个目标日。
