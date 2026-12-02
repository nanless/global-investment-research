# 固收与现金模型的离线复算

北京时间 2026 年 12 月 3 日 03:24:30.079311，以正常固收入口开启全五层及历史检验，封存本次实际读取的 42 个文件。其中 24 个是利率模块读取的压缩原件，其余覆盖市场状态、政策、渠道、信用估值、基金目录、行情和产品披露，以及黄金快照和逆回购日历。复算在临时目录重建这些文件，检查实际读集并逐项比对结果。审计只接受档内数据、模型所需的运行时导入、时区和只读锁路径，并拒绝模型联网或写盘。

## 官表与模型取值

- 中国国债的 9 个档位均使用 12 月 2 日观测。其中 2 年期来自中债曲线查询，同日另外 8 项来自信用封包中的中债国债表。封包保留原表地址、收件时间和原件摘要。 [中债收益率曲线](https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_ZH)
- 美国名义收益率和通胀保值债券（TIPS）的官源底表观察日为 11 月 27 日。模型以状态中的三个名义锚点和一个实际利率锚点调整曲线。结果分别保留原表数据、锚点和推算值。 [美国财政部收益率口径](https://home.treasury.gov/policy-issues/financing-the-government/interest-rate-statistics)
- 第四层保留三条指数输入、三笔有实际收件记录的产品报价、转股价与分派的文件比对、住宅收益率参考和按揭试算假设。转股价和分派在该版计算仍按模型常数入表，另有匹配披露支持事实核对。逆回购日历保留实际读取的交易日历。 [联瑞转债公告](https://static.cninfo.com.cn/finalpage/2026-11-25/1225686387.PDF) · [南方润泽分派公告](https://static.cninfo.com.cn/finalpage/2026-11-26/1225687850.PDF)

本版经济截点为 12 月 2 日 18:33。第四层指数分片标记的写入时间是当日 18:46:05。初次实际封存在次日 03:24，18:33 的历史查询和封存前一微秒的查询均拒绝读取这份档案。模型复算与上游原件授权和历史数据覆盖分别核对，信用与部分披露封包的上游原件摘要也随读取的文件保留。

## 复算入口

在包含这版工具的隔离工作树运行。`capture` 按当前实际时钟取得输入快照，`replay` 从指定档案复算并输出五层结果、文件摘要与结果摘要。

```sh
fi_archive="$HOME/.cache/global-investment-research/fixed-income-panoramic-20261203/private-archive"
python3 scripts/fixed_income_panoramic_replay.py replay --archive "$fi_archive" --known-at 2026-12-03T03:24:30.079311+08:00
python3 scripts/fixed_income_panoramic_replay.py capture --archive "$fi_archive"
```

这次实取的清单摘要为 `bb63939d9860736cfbe940836bb5fd80890579cce1ac042ba069a1bd9a9c44b3`。普通入口与离线复算的结果摘要均为 `1ecfead34adc467fd6511f2a30a2e2dfb37231eac60902ca9e9fc9a19477cf2f`。摘要覆盖含第四层和历史检验在内的整个模型输出，复算附加的凭证信息单独存放。
