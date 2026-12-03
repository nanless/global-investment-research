# 2026 年 12 月 2 日 NVDA 收盘与 SPY 净值事后核对

纽约 12 月 2 日 16:00 的常规收盘对应北京时间 12 月 3 日 05:00。项目严格组在北京时间 09:00 截止。下表按项目实际收件记录填写，原件取得时间均晚于严格组。渠道首次公开数字的时刻仍未确认。本次只做历史对账，新登记和新结算均为零。[纽交所常规交易时段](https://www.nyse.com/trade/trading-information)

| 12 月 2 日当地记录 | 数值 | 北京时间 12 月 3 日首次实收 |
| --- | ---: | --- |
| 腾讯 NVDA 收盘，交易所原戳 16:00:01 EST | 151.72 美元 | 15:58:37.694097 |
| Yahoo Finance NVDA 日线 `close` | 151.720001 美元 | 15:58:36.983242 |
| 纳斯达克 NVDA 历史日线 `Close/Last` | 151.72 美元 | 15:59:46.869438 |
| 腾讯 NVDA `qfqday` 历史日线，同渠道辅助复核 | 151.72 美元 | 15:59:48.098664 |
| 道富 SPY 工作簿，`02-Dec-2026` 的美元单位净值 | 738.667937 美元/份 | 15:58:38.018752 |

纳斯达克首轮把起止日期都设为 12 月 2 日。服务器响应 HTTP 200，应用层返回 400（1011），且行情字段为空。改用 11 月 30 日至 12 月 2 日查询后，按当地交易日选出目标行。`Close/Last` 是历史日线字段。纳斯达克另设官方收盘价（NOCP）的历史表，本次没有取得目标日的该字段。道富产品页同日单位净值显示 738.67 美元/份，页面单列的场内官收为 738.86 美元。后续复算按原工作簿净值精度处理。[纳斯达克历史日线](https://www.nasdaq.com/market-activity/stocks/nvda/historical) · [纳斯达克历史 NOCP](https://www.nasdaq.com/market-activity/stocks/nvda/historical-nocp) · [道富 SPY 产品页](https://www.ssga.com/us/en/intermediary/etfs/state-street-spdr-sp-500-etf-trust-spy)

## 新闻与模型预检

| 门槛 | 本次留档状态 |
| --- | --- |
| 政策版本 | NVIDIA 的发行人公告于北京时间 12 月 3 日 00:09:21.332147 实收。原政策截点是 12 月 2 日 18:33。按封存版本复核，正式事件池缺该条。私有准备材料只含 5 日定性暴露，数值意外留空。 |
| 冻结模型 | 当时的正式股票模型与 SPY 宽基只到美东 12 月 1 日。12 月 2 日的两个原收盘证据虽已取得，但未在严格窗前与同起点模型完成冻结。本次也没有生成替代首发。 |
| 首发账与结算 | `check-all` 的两次输出逐字一致，2459 项登记、429 项已结算、4 项到期缺数或口径变化。窗口状态和模型资格各自保留。 |

本批报价和净值可用于历史收盘对账，以及实际收件之后进行的研究。新闻试验统计仍按原始首发和结算凭证复算。[发行人公告](https://blogs.nvidia.com/blog/aws-vera-rubin-general-availability-amazon-ec2-agentic-physical-ai/) · [本次收件与门槛凭证](evidence.json)

## 断网复核

从仓库根目录运行，`--originals` 指向本机私有档案中包含两份按时刻命名子目录的 `post-strict-reconciliation` 目录。脚本重新核对两份收件清单、十份响应的完整 SHA-256、实际收件时间及原始读数，也重新读取原政策和旧模型的封存摘要。它只读文件并输出结果。原响应与发行人工作簿留在本机。

```sh
python3 research/model-audits/nvda-spy-post-strict-2026-12-02/replay.py \
  --originals /path/to/post-strict-reconciliation
```
