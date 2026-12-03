# 权益经营证据与市场观察窗口

三市的正常评估入口读取[财务证据清单](../../equity/state/equity_financial_evidence.json)。个股的经营表现、相对估值、价格风险和交易许可各自给出结论。收入增长、营业利润率和经营现金流出现分化时，综合证据标为分化。交易许可继续由现有规则判定。

收入、营业利润和经营现金流各自按同一公告所列的同期比较。同比使用上期正值作分母，利润率和现金流占收入的变动以百分点表示。季度和前三季度数据各用自己的期间。腾讯公告的现金流量表只列九个月，三个月现金流同比留空。贵州茅台的合并经营现金流列明财务公司资金变动的影响，保留披露值，判断主营收现时不采用该同比。 [腾讯季度公告](https://www.tencent.com/wp-content/uploads/2026/11/C700_3Qresults.pdf) · [贵州茅台三季度报告](https://static.cninfo.com.cn/finalpage/2026-10-31/1225649896.PDF)

项目收件前不使用报告。5 日和 20 日观察窗口分别按原公告后的已完成交易日递减，仅有公告日时按当地日终计算。随后复抓同一报告不会重启窗口。持续生效的政策另展示已核证的效期和适用对象。行业映射须有当时可得的证券分类证据。事件的收益影响须有另行验证的样本外证据，本清单留空。

行业的覆盖分母是项目跟踪证券数量。指数按现有结构性行业映射展示候选传导范围。对有原件的历史成分权重注明观察日和适用止期。恒生指数公司调样文件中，2026 年 11 月 18 日列示的调样前腾讯权重为恒生指数 7.35%、恒生中国企业指数 7.30%、恒生科技指数 8.13%。12 月 7 日新调样生效时退出该适用窗口。模型继续保留当前实际成分权重空值。 [恒生指数公司原件](https://www.hsi.com.hk/content/dam/wpb/hsil/zh_cn/press_releases/content/20261120T174500.pdf)

## 实际收件边界

| 标的 | 可比期间 | 实际收件（北京时间） | 可复算结果 |
| --- | --- | --- | --- |
| 腾讯控股 | 第三季度 | 2026-12-03 21:13:35.895787 | 收入增长 7.50%，营业利润下降 6.93%，营业利润率下降 4.42 个百分点 |
| Salesforce | 第三财季 | 2026-12-03 21:46:49.070578 | 收入增长 13.36%，营业利润增长 21.44%，经营现金流下降 29.45% |
| 贵州茅台 | 前三季度 | 2026-12-04 00:18:28.513124 | 收入增长 1.96%，营业利润下降，合并经营现金流增长 120.07% |

12 月 3 日 21:39 的市场截点只取得腾讯季报原件。腾讯的 5 日窗口已结束，20 日窗口仍有效。Salesforce 的公司网站请求先返回访问拦截，实际采用 SEC 收件时间。 [Salesforce SEC 附件](https://www.sec.gov/Archives/edgar/data/1108524/000110852426000258/crm-q3fy27xexhibit991.htm)

## 离线复算

持有清单对应的四份原件时，将原字节准备为 `600519.pdf`、`00700.HK.pdf`、`CRM.htm` 和 `HSI-review.pdf`。核对脚本先检查字节数和 SHA-256，再按表内同口径的两期金额、调样前权重栏复算。PDF 复核使用项目提供的 PyMuPDF 读取接口。

```sh
python3 research/equity-financial-evidence/verify_originals.py /path/to/private-originals
python3 scripts/run_realtime_evaluation.py --no-backtest --out /tmp/equity-financial-evidence.json
python3 -m unittest tests.test_equity_financial_evidence
```

原件保存在私有核验目录。网页交付使用原始链接、来源回执和复算值。旧历史版本缺少新清单时，重放继续使用当时的完整封存输入。

## 扩展样本与价格日期

本次查了 76 只 A 股三季报索引，取到 27 份原始文件，逐份重算合并利润表和现金流量表。加上首批贵州茅台，A 股覆盖 28/76。香港新增小米、阿里巴巴、华虹半导体和港交所，美国新增英伟达、微软、超微半导体和亚马逊。加上原有报告，香港覆盖 5/75，美国覆盖 5/80。公司公告只列当季收入与营业利润、现金流表为累计口径时，当季现金流留空。只保存到整秒的收件记录使用该秒结束后的时间判断可得性。

经营记录可以直接解释发生了什么。紫金矿业前三季度矿山产金从 64,945 千克增至 70,130 千克，并披露 10 月 22 日完成赤峰黄金控制权收购。阿里巴巴重述后可比的当季 AI 云与算力服务收入从 399.14 亿元增至 609.73 亿元。AMD 数据中心当季净收入从 43.41 亿美元增至 85.46 亿美元。英伟达确认 Vera Rubin NVL72 已出货，原公告未列实际出货数量。这些记录保留经营口径和收件时间，价格影响留待样本外检验。 [紫金矿业](https://static.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-10-24/601899_20261024_VT8P.pdf) · [阿里巴巴](https://www.hkexnews.hk/listedco/listconews/sehk/2026/1119/2026111900873.pdf) · [AMD](https://ir.amd.com/news-events/press-releases/detail/1303/amd-reports-third-quarter-2026-financial-results) · [英伟达](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2027)

新版本逐个对比风险行情末日、估值价日期和挂牌地最新完成交易日。历史条件下的风险区间和估值另存。12 月 3 日 21:39 时，25 个指数、231 只个股和 11 个美股行业的风险行情落后于目标日，43 个 A 股和港股行业的风险行情日期相符。12 月 4 日 02:08 的隔离查询已能使用之后实收的数据，三市 310 个评估对象的风险行情末日符合各自目标日。当时美股仍在交易，最近完成的常规交易日为美东 12 月 2 日。

使用保留索引回执与官方原件可复核扩展样本。命令输出候选 JSON，正式状态由现有发布流程管理。

```sh
python3 research/equity-financial-evidence/build_expansion.py /path/to/private-expansion > /tmp/equity-financial-v2.json
```
