# 印度 NIFTY 50 半年度调整

本目录保存 NSE Indices 四次连续半年度审查的公告凭证。按印度当地日期，四份原件分别列出如下结果。

| 公告发布日 | 在前一交易日收盘实施 | 新组合生效的交易日 | 调入 | 调出 |
| --- | --- | --- | ---: | ---: |
| 2025-02-21 | 2025-03-27 | 2025-03-28 | 2 | 2 |
| 2025-08-22 | 2025-09-29 | 2025-09-30 | 2 | 2 |
| 2026-02-23 | 2026-03-27 | 2026-03-30 | 0 | 0 |
| 2026-08-10 | 2026-09-29 | 2026-09-30 | 1 | 1 |

2026 年 3 月的零变更是公告对 NIFTY 50 的明确结论。同一份公告还调整了 Nifty 500，解析时逐个辨认指数标题。另有 2026 年 9 月 15 日发布并于 9 月 30 日生效的主题指数公告，未计入本表。

原件只提供印度当地的发布日期，回放在当地该日结束后纳入该次公告。普通交易时段按生效日 09:15 开始显示新组合。收盘实施日单独保留。所有来源均在 2026 年 12 月 3 日北京时间实际回填，`--archive-known` 可按项目当时的收件时间筛选。

`reviews.json` 保存 NSE Indices 官方文件 URL、来源摘要、实际取得时间、增减计数和名单摘要。完整 PDF 存在本机私有缓存，按源文件字节核验后可以读取公告列示的历史交易代码。范围是印度一个指数四次半年度调整。每日权重、初始全样本、临时换样和公司更名后的追踪需要额外资料。

```bash
python3 -m scripts.providers.nifty50_reviews verify-manifest
python3 -m scripts.providers.nifty50_reviews capture
python3 -m scripts.providers.nifty50_reviews verify
python3 -m scripts.providers.nifty50_reviews show --as-of 2026-09-30T09:15:00+05:30 --show-codes
```

后面三条中，取原件、验原件和显示证券代码需要 PyMuPDF。默认私有缓存路径为 `~/.cache/global-investment-research/nifty50-reviews`。重新取得变更过的源字节会追加新版本，既有收件记录保留。发行人的公开资料使用范围见 [NSE Indices 条款](https://www.niftyindices.com/terms-of-use)。

## 2024 年两次半年度审查的公开证据

2026-12-03 查阅 NSE Indices 的公告，同时核对 NSE 官方档案中的对应发布。两份公告均在宽基指数半年度审查部分列有 NIFTY 50 主指数。表内时间均为印度当地，保守可用边界按公告日期次日零点记。公告首发时分和项目原件收件均缺凭证。

| 公告日 | 保守可用边界（印度时间） | 公告指定实施收盘 | 公告指定生效日 | 调入 / 调出 | 编制方原公告 |
| --- | --- | --- | --- | ---: | --- |
| 2024-02-28 | 2024-02-29 00:00 | 2024-03-27 | 2024-03-28 | 1 / 1 | [2 月公告](https://www.niftyindices.com/Press_Release/ind_prs28022024.pdf) |
| 2024-08-23 | 2024-08-24 00:00 | 2024-09-27 | 2024-09-30 | 2 / 2 | [8 月公告](https://www.niftyindices.com/Press_Release/ind_prs23082024.pdf) |

两批记录支持公告所列实施安排，事后全量组合和权重仍缺证。2024 年 9 月 23 日和 25 日的后续公告有其他指数调整，NIFTY 50 主指数仅见于机构简介。 [9 月 23 日公告](https://www.niftyindices.com/Press_Release/ind_prs23092024.pdf) · [9 月 25 日公告](https://www.niftyindices.com/Press_Release/ind_prs25092024.pdf)

编制方网站条款限制资料复制和聚合。NSE 档案所在网站的版权条款允许其内容用于个人、非商业或教育下载，另将被标为第三方版权的材料排除在外，网站使用条款也限制自动采集。现有依据未能确认项目可留存这两份编制方原件并用于回放。本节只记录公告事实和出处，四份已登记的回放凭证以 `reviews.json` 为准。 [3 月审查档案](https://nsearchives.nseindia.com/web/sites/default/files/2024-02/ind_prs28022024.pdf) · [9 月审查档案](https://nsearchives.nseindia.com/web/sites/default/files/2024-08/ind_prs23082024.pdf) · [编制方网站条款](https://www.niftyindices.com/terms-of-use) · [NSE 版权条款](https://www.nseindia.in/static/nse-copyright) · [NSE 使用条款](https://www.nse.in/static/nse-terms-of-use)

编制方提供含标识、权重和价格的收盘成分订阅。补档时须确认所需历史日期、项目留存和回放使用权限。 [NSE Indices 数据订阅](https://www.niftyindices.com/offerings/data-subscription)
