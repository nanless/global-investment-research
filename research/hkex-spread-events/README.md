# 港交所 2026 年报价单位及期权报表变更

本样本从 7 份港交所原件整理出 8 条结构化修订，分别追踪现金证券最小报价单位和衍生品报表显示。两个事件都有独立标识。样本仅涵盖选定原件，不将两个实施日合为一个市场冲击。

| 公告日期（香港） | 现金证券最小报价单位 | 衍生品报表 |
| --- | --- | --- |
| 1 月 9 日 | 暂定年中左右，仍待市场准备及监管批准。[CT/003/26](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/CT00326E.pdf) | — |
| 5 月 8 日 | — | 股票期权每日市场报告原定 6 月 8 日起将标的证券收市价显示由两位小数改为三位。合约报单和成交价规则维持原口径。[MO/DT/116/26](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/MO_DT_116_26_e.pdf) |
| 5 月 29 日 | — | 原定日期撤下，另行通知。[MO/DT/131/26](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/MO_DT_131_26_e.pdf) |
| 6 月 24 日 | 暂定 8 月上旬，具体日期待定。 | 重新定于 7 月 13 日。[CT/093/26](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/CT09326E.pdf) |
| 7 月 14 日 | 目标为 8 月 3 日，安排 8 月 1 日测试及回退通知机制。 | 港交所表示上述显示调整已完成，未列完成分钟。[CT/104/26](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/CT10426E.pdf) |
| 11 月 6 日 | 季报确认 8 月 3 日已实施。这是本样本收录的事后确认，首次确认时间待考。[季报第 9 页](https://www.hkex.com.hk/-/media/HKEX-Market/News/News-Release/2026/261106news/261106news_e.pdf#page=9) | — |

对本档港元报价的适用股票、房托及股本权证，股价大于 0.50 港元且不超过 10 港元时，规则所定的最小报价单位由 0.010 改为 0.005 港元。ETP、债券、交易所买卖期权及结构性产品属于本项改动的排除类型。对同一证券，实际买卖价差、手续费和成交滑点仍须分别读取同期盘口和成交；样本尚无可比订单或对照组，也没有测得房托经营现金流或任一标的的收益变化。[适用类型和规格](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2026/MO_DT_116_26_e.pdf) · [港交所规则修订稿](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Rules-and-Forms-and-Fees/Rules/SEHK/Securities/Rule-Update_Rules-of-the-Exchange/046_26_SEHK_Minimum-Spreads-Reduction_e_markup.pdf)

历史公开回放把日级文件从香港次日零点纳入。现有结构化接口要求带时区的 `published_at`，因此该字段存保守可用边界，`date_cst` 保留版面日期，`source_publication_precision` 标记为日。`received_at` 独立记录本项目在 2026 年 12 月 3 日成功收到原件的时刻。用真实收件时钟运行原有事件选择器时，8 月或 11 月的模型输入均没有这批补档。样本留在研究目录，未追加至刊期政策日历。回放不构造价格方向、超预期数值或事后收益归因。

```sh
python3 -m scripts.providers.hkex_spread_event --at 2026-06-08T17:00:00+08:00
python3 -m scripts.providers.hkex_spread_event --at 2026-08-03T10:00:00+08:00
python3 -m scripts.providers.hkex_spread_event --at 2026-11-07T12:00:00+08:00
python3 -m unittest discover -s tests -p test_hkex_spread_event.py
```

持有原件缓存的复核者可以用 `--verify-cache <目录>` 核验原始字节、页数和原文字段。仓内仅保存原件链接、摘要、实际收件时刻及研究所需的少量事实。
