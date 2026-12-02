# 韩国 KOSPI 主指数历史来源

2026-12-03 核查。KOSPI 是韩国有价证券市场的代表行情指数，按上市普通股的市值计算。基准日是 1980-01-04，基点为 100。KRX 历史沿革记载 KOSPI 于 1983 年发布，KOSPI 200 于 1994 年发布。仓库已经核验的两期定期调整只覆盖 KOSPI 200。 [韩国政府指标说明](https://www.index.go.kr/unify/idx-info.do?idxCd=1080) · [KRX 指数沿革](https://index.krx.co.kr/contents/OPN/02/02010100/OPN02010100.jsp) · [KOSPI 200 既有凭证](../../equity/state/kospi200_reviews/README.md)

## 有日期的历史发布规则

KRX 于 2020-10-06 公布，拟自 2020-12-07 将包括 KOSPI 在内的实时指数盘中首发时刻从首尔时间 09:01 提前到 09:00:10。公告同时把 KOSPI 主指数列入每 10 秒计算的行情指数档。由 2 秒缩短为 1 秒的是 KOSPI 200 等公告另列的指数。2020-10-06 是公告标示的发稿日，首发分钟未知。2020-12-07 是公告所列实施日，首日数据流尚未核到。 [KIF 保存的 KRX 公告预览](https://vwserver.kif.re.kr/flexer/viewer.jsp?cno=277822&dir=km&fk=2020013396SO&ftype=hwp)

政府指标页另登记了 2025-09-23 上架的 KOSPI 指数行情文件，覆盖 2024 年下半年至 2025 年上半年。该产品的日期可以追溯，提供的仍是指数行情。 [韩国政府指标目录](https://www.index.go.kr/unify/idx-info.do?idxCd=1080)

## 历史成分和权重的取得路径

| 来源 | 可证明的覆盖 | 当前缺口 |
| --- | --- | --- |
| [KRX 指数信息产品](https://openapi.krx.co.kr/contents/OPP/DATA/OPPDATA005.jsp) | 收盘基准和翌日基准的指数数据各有相应文件。成分文件列有证券、计入指数的股数、价格、纳入权重和自由流通比例。另有指数调整文件记录股数及成分变化。 | 尚未获得 KOSPI 主指数某一历史日的两版文件，实际交付时间、历史覆盖及更正顺序均待向 KRX 核实。 |
| [KRX Data Marketplace 成分查询](https://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0201010106) | 基础统计提供指数成分查询入口。 | 该入口尚未证明有可回放的 KOSPI 主指数历史权重版本。 |
| [KRX Open API 服务目录](https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd) | KOSPI 系列日行情从 2010-01-04 起提供。 | 该接口的行情覆盖不提供上述成分权重文件。 |
| [韩国金融委员会指数行情接口](https://www.data.go.kr/en/data/15094807/openapi.do) | KOSPI 等主要股指的开高低收、涨跌和成交量，数据在下一营业日 13:00 后更新。 | 仅指数行情，适用韩国公共著作物第 4 类许可。该许可要求署名、非商业且禁止改作。接口说明还限制向第三方提供及再分发。 |

KRX Data Marketplace 自 2026-08-29 起施行的网站条款第 10 条和第 12 条限制未授权的自动采集与复制，数据商品另适用购买和使用条款。KRX Open API 条款要求非商业使用并禁止将 KRX 提供的数据转给第三方。KIF 对资料复制有另行限制。此次只记录公告事实和来源，尚无新的原件收件或权重档案。 [KRX Marketplace 条款](https://data.krx.co.kr/contents/MDC/INFO/informationController/MDCINFO003.cmd) · [KRX Open API 条款](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO005.jsp) · [KIF 条款](https://kif.re.kr/kif4/service/terms?mid=70&mode=0)

取得适用授权后，首个核验样本应包含同一历史交易日的收盘基准成分文件、翌日基准成分文件及对应的调整文件。首发或交付时间、计划适用时间、修订时间和项目实际收件应分别记录。这样才能把收盘已生效的权重与下一交易日才适用的权重分开。
