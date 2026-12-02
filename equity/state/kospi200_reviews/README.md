# KOSPI 200 定期调整档案

本档案收录韩国交易所（KRX）发布、韩国金融研究院（KIF）保存的两期非连续公告。研究时通过 KIF 取得目录和附件，KRX 直连当时返回 HTTP 403。PDF 标有韩国交易所及其指数部门，KIF 目录记录了发文机构、日期及附件链接，两份记录保留各自的实际收件时间和 SHA-256。[2025 年目录](https://www.kif.re.kr/KIF/Publication/OthersDetail.aspx?ControlNo=349279&NodeID=402) · [2026 年目录](https://www.kif.re.kr/KIF/Publication/OthersDetail.aspx?ControlNo=369925&NodeID=402)

| 首尔公告日 | 公告列出的生效交易日 | 纳入 | 剔除 |
| --- | --- | ---: | ---: |
| 2025-05-27 | 2025-06-13 | 8 | 8 |
| 2026-11-18 | 2026-12-11 | 11 | 12 |

第二期的方向数量取自 KOSPI 200 专表。公告新闻导语写明涉及 12 个证券，专表分别列出 11 项纳入和 12 项剔除。档案覆盖这两次定期调整，完整成份、权重、其他定期或临时调整，以及同一份公告中的 KOSDAQ 150、KRX 300 和其他指数均不在范围内。

公告只有日级时间。公开可得回放保守取公告次日首尔 00:00，项目收件回放取目录与附件均已收到的时刻。查询晚于公告所列生效交易日的首尔常规开盘 09:00 时，程序按公告日程标为已进入生效时段。该状态依据公告日程，以实际行情或后续公告确认执行需要另取证据。[韩国交易所交易时间](https://global.krx.co.kr/contents/GLB/06/0602/0602010201/GLB0602010201T1.jsp)

公开清单只含来源和指纹、时点及数量。PDF、页面原件和证券明细用于私下核验。重算原件需要 PyMuPDF 和已取得的本地原件。公开清单检查使用 Python 标准库。[KIF 使用条款](https://kif.re.kr/kif4/service/terms?mid=70&mode=0) · [KRX 指数许可说明](https://openapi.krx.co.kr/contents/OPP/DATA/OPPDATA005.jsp)

```sh
python3 scripts/providers/kospi200_reviews.py verify-manifest
python3 scripts/providers/kospi200_reviews.py verify
python3 scripts/providers/kospi200_reviews.py show --as-of 2026-12-03T08:30:00+09:00
python3 scripts/providers/kospi200_reviews.py show --as-of 2026-12-03T08:30:00+09:00 --archive-known
```
