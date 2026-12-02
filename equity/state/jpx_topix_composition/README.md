# TOPIX 主指数 2026 年 10 月末成分与权重

日本交易所集团于 10 月 7 日公布首轮定期调整。附件第 3 节列出拟于 10 月 30 日采用的全部 1,669 个成分。10 月 30 日月末权重文件实载 1,668 个，市场分布为 Prime 1,511 个、Standard 144 个、Growth 13 个。唯一差异为新光商事（8141）。交易所于 10 月 9 日公告，并在退市名单确认其 10 月 29 日退市。 [调整公告](https://www.jpx.co.jp/english/news/6030/20261007-01.html) · [退市决定](https://www.jpx.co.jp/english/news/1023/20261009-11.html) · [已退市名单](https://www.jpx.co.jp/english/listing/stocks/delisted/)

官网 CSV 中的百分比表示各股占指数的权重，保留四位小数，公布值合计 100.0019%。该列不提供自由流通比例或指数计算股数。官网规则为次月最后一个营业日日本时间 16:20 起更新。该 CSV 这次返回的 HTTP Last-Modified 是 11 月 30 日 16:20:21 JST，只作为版本线索。当前没有首次对外可见到秒的凭证，项目收件时刻见清单。 [权重与更新说明](https://www.jpx.co.jp/english/markets/indices/topix/) · [指数方法](https://www.jpx.co.jp/english/markets/indices/line-up/files/e_cal2_30_topix.pdf)

当前只验证了这一日的全量成分和月末权重。其余日期暂无完整快照，连续月末成分主表可从 J-Quants DataCube 依授权取得。四份原件保留在本机不发布的缓存。仓库仅保存出处、摘要、时间和核对统计，使用私有原件运行以下复验。 [JPX 指数许可说明](https://www.jpx.co.jp/english/markets/indices/licence/index.html) · [JPX 数据目录](https://db-ec.jpx.co.jp/client_info/JPX_DLSITE/html/data_detail_en.pdf#page=26)

~~~bash
python3 -m scripts.providers.jpx_topix_composition
python3 -m scripts.providers.jpx_topix_composition --as-of '2026-12-03T01:02:00+08:00'
~~~
