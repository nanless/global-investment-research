# 台湾 50 指数 2026 年两期定期审议

台湾 50 由台湾证券交易所和富时合作编制。台湾指数公司（TIP）是台交所全资设立、受托维护既有指数的机构。两份样本来自 TIP 官方发布的审议结果。6 月另有富时公告，可交叉核对公告日、盘后实施日和 6 月 19 日休市。台交所新闻列表按原标题检索时，未取得同名的两期直接原件。[TIP 设立与职责](https://taiwanindex.com.tw/news/11) · [富时 6 月公告](https://research.ftserussell.com/products/index-notices/home/getnotice/?id=2620903)

| 原页公告时刻（台北） | 审议资料日 | 盘后实施日 | 公告列明的首个有效交易日 | 调入 | 调出 |
| --- | --- | --- | --- | ---: | ---: |
| 2026-06-05 17:00 | 2026-05-25 | 2026-06-18 | 2026-06-22 | 4 | 4 |
| 2026-09-04 17:00 | 2026-08-24 | 2026-09-18 | 2026-09-21 | 1 | 1 |

两行只统计台湾 50 的成分调整。候补股、同篇新闻稿中的中型 100 等指数及权重过渡期属于各自的记录。此次资料范围为上述两个季度的换样，连续成分、每日权重和发行量加权股价指数（TAIEX）另需相应数据。[6 月 TIP 公告](https://taiwanindex.com.tw/news/424) · [9 月 TIP 公告](https://taiwanindex.com.tw/news/450) · [台湾 50 指数定义](https://taiwanindex.com.tw/indexes/TW50)

公开回放按 TIP 页面标出的台北时刻（`Asia/Taipei`，分钟精度）。项目实际收到两份 TIP 原件的时点是 UTC 2026-12-02 18:11:07，换算台北为 2026-12-03 02:11:07。富时 6 月公告另有自己的收件凭证。台北、香港和上海目前同为 UTC+08:00，交易时段各按市场规则；回放只在公告列明有效交易日的台北常规开盘后标为进入生效时段。这是按公告日程表示的状态，实际指数文件仍另待取证。[TWSE 常规交易时段](https://twse-regulation.twse.com.tw/ENG/EN/law/DOC01.aspx?FLCODE=FL007304&FLNO=3) · [指数审议规则](https://www.twse.com.tw/downloads/zh/products/indices/IndexS32.pdf#page=13)

TIP 网页声明保留内容权利。仓内清单保留来源、核对数量、时刻和摘要指纹。网页、PDF 原件及证券明细留在本机的核验缓存；未取得名单或权重的再分发授权。富时完整技术通知入口要求注册，6 月公开 PDF 的工作簿附件请求在此次查询中返回 HTML，候选校验依两份 TIP 公告的正式表格。连续 TAIEX 个股成分和权重可由台交所盘后资料商品按授权提供，覆盖自 2008 年 6 月 12 日开始的日档。台湾 50 的历史成分和权重应向 TIP 或富时按该指数的许可范围取得。[TIP 权利声明](https://taiwanindex.com.tw/statement) · [TWSE 指数授权](https://www.twse.com.tw/zh/indices/indices/auth.html) · [TAIEX 盘后资料](https://eshop.twse.com.tw/zh/product/detail/63c8b6d7e1ac424993f775c7fa194eb7) · [富时历史成分和权重](https://www.lseg.com/en/ftse-russell/index-resources/indices-subscribe-data)

读清单及回放只需 Python 标准库。复验原件另需本机缓存和 PyMuPDF，用于读取富时 6 月 PDF。

```sh
python3 scripts/providers/taiwan50_reviews.py verify-manifest
python3 scripts/providers/taiwan50_reviews.py verify
python3 scripts/providers/taiwan50_reviews.py show --as-of 2026-09-18T14:00:00+08:00
python3 scripts/providers/taiwan50_reviews.py show --as-of 2026-09-18T14:00:00+08:00 --archive-known
```
