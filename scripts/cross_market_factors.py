"""Structured cross-market influence sources, transmission chains, and valuation models.

Covers all 9 global equity markets, 4 sector taxonomies (65 sector baskets),
7x7 orthogonal ETFs (181+ funds), 231 individual stocks, and 12 Mainland personal
investment channels with primary-source HTTPS links and reader-clean terminology.
"""

from __future__ import annotations

from html import escape
from urllib.parse import urlsplit


def _esc(value: object) -> str:
    return escape(str(value), quote=True)


def _link(url: str, label: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.hostname:
        return f'<a href="{_esc(url)}" rel="noreferrer">{_esc(label)}</a>'
    return _esc(label)


def _cites(*pairs: tuple[str, str]) -> str:
    return " · ".join(_link(url, label) for label, url in pairs)


def _table(headings: tuple[str, ...] | list[str], rows: list[tuple[str, ...]], *, table_id: str = "") -> str:
    id_attr = f' id="{_esc(table_id)}"' if table_id else ""
    heads = "".join(f'<th scope="col">{_esc(h)}</th>' for h in headings)
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows
    )
    return (
        f'<div class="table-wrap"><table{id_attr} class="data-table">'
        f"<thead><tr>{heads}</tr></thead><tbody>{body}</tbody></table></div>"
    )


GLOBAL_EQUITY_MARKETS: tuple[dict[str, object], ...] = (
    {
        "id": "a-share",
        "name": "中国 A 股（沪深北 12 指数）",
        "hours": "常规 09:30–11:30、13:00–15:00（北京时间）",
        "domestic_sources": (
            "央行公开市场 7 天逆回购、买断式逆回购、证券基金保险公司互换便利（SFISF）与股票回购增持再贷款；"
            "中央汇金等机构宽基交易型开放式指数基金（ETF）增持公告；财政赤字、专项债与统计局分行业工业企业利润；"
            "中金所 IF/IH/IC/IM 期指基差与前 20 席位对冲结构、沪深北两融余额与换手率。"
        ),
        "external_spillovers": (
            "韩国股市稳定基金与国民年金外汇对冲、韩国前 10/20 日半导体出口及存储合约价（直击电子与算力链）；"
            "台积电月度营收与北美云厂商资本开支（传导至光模块与印制电路板）；"
            "美债 10 年期真实利率、中美利差、在岸与离岸人民币汇率及美国关税与出口管制规则。"
        ),
        "links": (
            ("央行货币政策执行报告", "https://www.pbc.gov.cn/en/attachDir/2025/12/20251217.pdf"),
            ("证监会汇金增持答问", "https://www.csrc.gov.cn/csrc/c100028/c7462111/content.shtml"),
            ("上交所两融统计", "https://www.sse.com.cn/market/othersdata/margin/sum/"),
            ("国家统计局工业利润", "https://www.stats.gov.cn/sj/zxfb/202611/t20261127_1965949.html"),
        ),
    },
    {
        "id": "hk-stock",
        "name": "中国香港股市（离岸双轨折价腿）",
        "hours": "常规 09:30–12:00、13:00–16:08/16:10 随机收市竞价（香港时间）",
        "domestic_sources": (
            "香港金管局 7.75–7.85 联系汇率兑换保证与银行体系总结余；香港银行公会 11:15 港元拆息曲线；"
            "南向港股通宽基基金与高息/科技个股分向净买卖；主板卖空成交占比、牛熊证密集街货区、"
            "闪电配售占 20 日均量吸收天数及披露易财报分部经营利润桥。"
        ),
        "external_spillovers": (
            "内地宏观政策与企业人民币盈利基本面（分子端）叠加美联储利率与美元隔夜融资成本（分母端）；"
            "恒指夜期 03:00 收市后至美股收盘盲窗期的中概预托证券与新加坡富时中国 A50 期货变化；"
            "同一发行人 A/H 两地挂牌价差与内地港股通股息税后真实收益率比价。"
        ),
        "links": (
            ("香港金管局联系汇率", "https://www.hkma.gov.hk/eng/key-functions/money/linked-exchange-rate-system/how-does-the-lers-work"),
            ("港交所市场统计与收市竞价", "https://www.hkex.com.hk/Global/Exchange/FAQ/Securities-Market?sc_lang=en"),
            ("披露易上市公司公告", "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh"),
        ),
    },
    {
        "id": "us-stock",
        "name": "美国股市（全球无风险折现锚）",
        "hours": "常规 09:30–16:00（美东时间）",
        "domestic_sources": (
            "美联储资产负债表减财政部一般账户（TGA）及隔夜逆回购（ON RRP）构成的美元净流动性；"
            "财政部季度再融资声明与 2Y/10Y/30Y 国债拍卖尾部及间接投标占比；"
            "10 年期真实利率与盈亏平衡通胀拆解；高收益债利差（区分全市场与低评级）及科技巨头信用违约互换；"
            "标普等权与市值加权广度、企业回购静默期与期权做市商对冲敞口。"
        ),
        "external_spillovers": (
            "日元套息交易平仓（日本央行加息或财务省干预引发的跨市场降杠杆）；"
            "台积电月度营收与韩国存储芯片出口对人工智能资本开支回报周期的实物验证；"
            "欧洲主权债利差、中东能源航运冲击与全球跨境关税反制。"
        ),
        "links": (
            ("美联储议息与资产负债表", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"),
            ("纽约联储参考利率", "https://www.newyorkfed.org/markets/reference-rates/additional-information-about-reference-rates"),
            ("美国财政部收益率曲线", "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"),
            ("美国证监会公司财务接口", "https://www.sec.gov/search-filings/edgar-application-programming-interfaces"),
        ),
    },
    {
        "id": "jp-stock",
        "name": "日本股市（日元套息枢纽与治理改革）",
        "hours": "常规 09:00–11:30、12:30–15:30（东京时间，盘前委托 08:00 起）",
        "domestic_sources": (
            "日本央行政策利率与国债购买计划；总务省统计局双口径消费者物价指数（区分日央行核心与欧美核心权重）；"
            "春斗薪资谈判涨幅；东京证券交易所改善市净率与交叉持股清理披露；"
            "日本政府养老投资基金（GPIF）季度股债组合再平衡与财务省外汇干预月度核实记录。"
        ),
        "external_spillovers": (
            "美日 10 年期国债利差决定日元汇率与出口车企、半导体设备商折算利润；"
            "全球半导体资本开支周期与中国制造业景气对日本精密机械、自动化及化工材料的订单拉动。"
        ),
        "links": (
            ("日本交易所交易规则", "https://www.jpx.co.jp/english/equities/trading/domestic/01.html"),
            ("日本财务省外汇干预披露", "https://www.mof.go.jp/english/policy/international_policy/reference/feio/index.html"),
            ("日本政府养老投资基金组合", "https://www.gpif.go.jp/en/performance/latest-results.html"),
        ),
    },
    {
        "id": "kr-stock",
        "name": "韩国股市（平准基金、国民年金与存储先行指标）",
        "hours": "韩国交易所常规 09:00–15:30；Nextrade 替代交易系统 08:00–20:00（首尔时间）",
        "domestic_sources": (
            "韩国金融委员会（FSC）股市稳定基金（Market Stabilization Fund）与债市稳定基金流动性托底机制、"
            "做空禁令与企业价值提升计划（Value-Up）；韩国国民年金公团（NPS）战略外汇对冲比例与韩国银行外汇互换额度；"
            "韩国海关每月前 10 日、前 20 日及全月半导体与显示面板出口快报；Nextrade 盘前 08:00 价格发现。"
        ),
        "external_spillovers": (
            "北美人工智能服务器高带宽内存（HBM）与传统动态随机存取存储器（DRAM/NAND）价格周期；"
            "韩元汇率波动与平准机制直接外溢至中国 A 股申万电子（存储、面板、封测）、通信硬件及港股科技板块。"
        ),
        "links": (
            ("韩国金融委员会 Nextrade 与市场机制", "https://www.fsc.go.kr/eng/pr010101/83967"),
            ("韩国交易所市场数据", "https://global.krx.co.kr/contents/GLB/06/0602/0602020204/GLB0602020204T1.jsp"),
            ("韩国国民年金投资组合", "https://fund.nps.or.kr/eng/orinsm/ptflobrkdwn/getOHFD0002M0.do"),
            ("韩国海关前20天出口初值", "https://www.customs.go.kr/kcs/na/ntt/selectNttInfo.do?bbsId=1362&mi=2891&nttSn=10184283&nttSnUrl=5b141dccc13a13335fe32982d23af29d"),
        ),
    },
    {
        "id": "tw-stock",
        "name": "中国台湾股市（晶圆代工与服务器高频总账）",
        "hours": "常规 09:00–13:30（台北时间，盘前委托 08:00 起）",
        "domestic_sources": (
            "台积电每月 10 日公布的合并月度营收与季度法说会资本开支指引；"
            "电子代工大厂月度出货与外销订单统计；外资现货净买卖及台指期未平仓净额、本地高股息基金申赎。"
        ),
        "external_spillovers": (
            "美股云服务商与芯片设计龙头订单排期、美国商务部先进制程及先进封装出口许可边界、"
            "新台币兑美元汇率波动对晶圆代工毛利率的影响。"
        ),
        "links": (
            ("台湾证交所交易制度", "https://www.twse.com.tw/en/products/system/trading.html"),
            ("台积电月度营收公报", "https://investor.tsmc.com/english/monthly-revenue/2026"),
        ),
    },
    {
        "id": "eu-stock",
        "name": "欧元区股市（德国 DAX / 法国 CAC 40 / 斯托克 50）",
        "hours": "常规 09:00–17:30，指数日终分发至 18:00–18:05（中欧时间）",
        "domestic_sources": (
            "欧洲央行存款便利利率与缩表节奏；德国财政支出与制造业新订单（注意德国 DAX 为股息再投资全收益指数）；"
            "法国与德国 10 年期主权债利差（OAT-Bund）及意大利利差（BTP-Bund）；欧洲基准天然气库存与电价。"
        ),
        "external_spillovers": (
            "欧元兑美元汇率、美国汽车与工业品关税政策，以及中国工业投资与高端消费需求对欧洲化工、机械、车企和奢侈品营收的拉动。"
        ),
        "links": (
            ("欧洲央行汇率与利率", "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"),
            ("德国 DAX 指数编制规则", "https://www.stoxx.com/document/News/2024/July/DAX%20Equity%20Index%20Calculation%20Guide_V1.3.pdf"),
        ),
    },
    {
        "id": "uk-stock",
        "name": "英国股市（富时 100 跨国资源金融权重）",
        "hours": "常规 08:00–16:30，指数收盘确认至 16:35（伦敦时间）",
        "domestic_sources": (
            "英格兰银行基准利率与通胀粘性；英国长端金边债券（Gilt）收益率波动及养老金负债驱动投资（LDI）久期压力；"
            "富时 100 指数内跨国能源、矿业、大型银行与医药龙头的现金分红与回购。"
        ),
        "external_spillovers": (
            "布伦特原油与伦敦金属交易所（LME）17:00 官方收盘铜铝价格；富时 100 成分股逾七成收入来自海外，"
            "英镑贬值往往抬升本币折算每股收益。"
        ),
        "links": (
            ("富时英国指数编制准则", "https://www.lseg.com/content/dam/ftse-russell/en_us/documents/ground-rules/ftse-uk-index-series-ground-rules.pdf"),
            ("伦敦金属交易所仓储与收盘规则", "https://www.lme.com/en/Market-data/Reports-and-data/Warehouse-and-stocks-reports"),
        ),
    },
    {
        "id": "in-stock",
        "name": "印度股市（本土定投缓冲与收盘竞价新规）",
        "hours": "常规 09:15–15:30；2026-12-07 起收盘竞价（CAS）延至 15:30–15:40（印度时间）",
        "domestic_sources": (
            "印度储备银行政策利率与银行体系流动性；本土共同基金月度定投（SIP）与本土机构（DII）对冲外资机构（FII）资金流出；"
            "财政基建支出与季风降水对食品通胀及农村消费的影响；印度国家证交所收盘竞价机制切换。"
        ),
        "external_spillovers": (
            "国际原油价格（印度为原油净进口国，高油价直接扩大经常账户逆差并压制卢比）；"
            "美国信息技术外包支出对印度软件服务龙头的订单传导；境内投资者另须警惕深市印度 LOF 场内高溢价与拟议退市规则。"
        ),
        "links": (
            ("印度国家证交所收盘竞价制度", "https://www.nseindia.com/static/products-services/closing-auction-session"),
            ("印度国家证交所大宗交易规则", "https://nsearchives.nseindia.com/web/sites/default/files/inline-files/NSE_FAQs_on_Block_Deal.pdf"),
        ),
    },
)


CROSS_MARKET_TRANSMISSIONS: tuple[tuple[str, str, str, str], ...] = (
    (
        "韩国股市稳定基金 / 国民年金外汇对冲 / 旬度芯片出口",
        "A 股申万电子（801080：存储、显示面板、封测、设备）、通信（801770）、科创 50 及港股恒生科技",
        "必须拆开三条方向相反或不同质的传导：① 若韩股反弹仅由韩国股市稳定基金入场、限制做空或企业价值提升政策托底驱动，而 DRAM/NAND 现货价与前 20 日芯片出口量并未同步回升，则属于韩国本土流动性修复，不能线性外推为全球存储景气反转，切忌在 A 股存储与封测板块盲目追涨；② 若韩国海关前 10/20 日半导体出口额（剔除工作日差异后）与 HBM/DRAM 合约价同步加速，才是算力与消费电子补库的真实需求信号，正向验证 A 股存储模组、先进封测、服务器印制电路板及科创芯片设备订单；③ 若韩元急贬触发韩国国民年金（NPS）启动战略外汇对冲，仍须核算韩元弱势对三星、海力士与韩国面板厂美元毛利率的提振及对中国同业出口报价的竞争挤压。",
        _cites(
            ("韩国金融委员会市场机制", "https://www.fsc.go.kr/eng/pr010101/83967"),
            ("韩国国民年金投资组合", "https://fund.nps.or.kr/eng/orinsm/ptflobrkdwn/getOHFD0002M0.do"),
            ("韩国海关前20天初值", "https://www.customs.go.kr/kcs/na/ntt/selectNttInfo.do?bbsId=1362&mi=2891&nttSn=10184283&nttSnUrl=5b141dccc13a13335fe32982d23af29d"),
        ),
    ),
    (
        "台积电月度营收与先进封装（CoWoS）排期 + 北美云厂商资本开支",
        "美股费城半导体（SOX）→ A 股通信光模块、高多层 PCB、半导体设备与港股硬件代工",
        "台积电每月 10 日披露上月合并营收，比美股与 A 股季报领先 3 至 6 周揭示先进制程稼动率。核查时须扣除新台币汇率折算与苹果消费电子季节性备货，并对照北美云巨头自由现金流覆盖资本开支的比例，区分“算力真实扩产”与“单客提前拉货”。",
        _cites(
            ("台积电月度营收", "https://investor.tsmc.com/english/monthly-revenue/2026"),
            ("美国证监会财报披露", "https://www.sec.gov/search-filings/edgar-application-programming-interfaces"),
        ),
    ),
    (
        "日本央行利率与政府养老投资基金再平衡 / 财务省外汇干预",
        "美元兑日元三日跌幅 → 美股科技权重、日经 225、韩国 KOSPI、台股及港股恒生科技",
        "全球宏观基金长期借入低息日元配置美股科技与高息新兴资产。一旦美元兑日元在三个有效交易日内跌幅超过 3%，或日本央行加息叠加美债波动放大，被动去杠杆会无差别抛售高拥挤度科技股。盘面须核对日本财务省事后干预月报与跨市相关性熔断阈值。",
        _cites(
            ("日本财务省外汇干预表", "https://www.mof.go.jp/english/policy/international_policy/reference/feio/index.html"),
            ("日本政府养老投资基金", "https://www.gpif.go.jp/en/performance/latest-results.html"),
        ),
    ),
    (
        "美联储净流动性（总资产 − TGA − ON RRP）与美债拍卖尾部",
        "10 年期美债真实利率（DFII10）→ 黄金四关门禁、美股纳指估值、港股无风险折现率与跨境债基久期",
        "当财政部回补一般账户（TGA）耗尽隔夜逆回购缓冲、或 10Y/30Y 美债拍卖出现显著正尾部且间接投标下滑时，长端真实利率跳升会直接触发黄金红灯锁（暂停新买黄金与金矿股）并压缩美股与港股长久期成长股估值倍数。",
        _cites(
            ("美国财政部每日实际收益率", "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"),
            ("纽约联储逆回购与参考利率", "https://www.newyorkfed.org/markets/reference-rates/additional-information-about-reference-rates"),
        ),
    ),
    (
        "中央汇金宽基增持 + 央行互换便利（SFISF）与股票回购增持再贷款",
        "沪深 300 / 中证 A500 / 上证 50 → 中金所 IF/IH/IC/IM 期现基差 → A/H 银行与红利现金流底座",
        "宽基基金成交额突增只证明盘面交投活跃，必须回查发行人份额变动与汇金或上市公司增持回购正式公告。当平准属性资金托住大盘指数下沿而中小盘换手分化时，还须同步核对中金所期指前 20 席位净空变化究竟来自升水正套/量化中性对冲还是单边空头。",
        _cites(
            ("证监会汇金增持答问", "https://www.csrc.gov.cn/csrc/c100028/c7462111/content.shtml"),
            ("上交所公司公告", "https://www.sse.com.cn/disclosure/listedinfo/announcement/"),
        ),
    ),
    (
        "香港金管局银行总结余 + 11:15 港元拆息与美元隔夜利率差",
        "港股本地银行净息差、香港商业地产与公用事业融资成本、南向高息央企税后利差",
        "港元触及 7.85 弱方兑换保证会促使金管局回收港元总结余（低于 400 亿港元时港元拆息对边际资金需求极度敏感）。拆息跳升短期重压高负债地产与未盈利生物科技，而大型国际银行需核对活期存款占比与信贷拨备后才能判定净利影响。",
        _cites(
            ("金管局每日银行流动性接口", "https://apidocs.hkma.gov.hk/documentation/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity/"),
            ("金管局联系汇率说明", "https://www.hkma.gov.hk/eng/key-functions/money/linked-exchange-rate-system/how-does-the-lers-work"),
        ),
    ),
    (
        "欧洲主权债利差（法德 OAT-Bund）+ 欧洲天然气 + 跨境关税与出口管制",
        "欧元区工业与奢侈品 → A 股电力设备（出海电网/逆变器）、新能源汽车链、化工及机械出口",
        "欧洲气价回升抬高当地化工与冶炼成本，常使具备煤化工与绿电成本优势的中国龙头获得份额替代；但欧盟电网招标本地化条款、法德财政整顿及美国商务部出口管制规则会直接分化海外收入占比高的设备与算力公司，须逐份核查原产地与产能布局披露。",
        _cites(
            ("欧洲央行统计公报", "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html"),
            ("美国商务部出口管理条例", "https://www.bis.gov/regulations/ear/744"),
        ),
    ),
    (
        "伦敦金属交易所（LME）17:00 官收铜铝 + EIA 原油库存 + 上期所交割仓单",
        "A/港有色与油气上游现金流 ↔ 中游铜材线缆、电力火电、航空航运及化工下游成本剪刀差",
        "同一大宗商品涨价对产业链上下游利润符号相反：油价与铜价上行增厚上游矿企油企现金流（金铜矿股仍须遵守黄金红灯锁不新追），却挤压航空燃油、炼化裂解与用铜制造毛利。必须核对 LME 17:00 同口径官收、上期所注册仓单增减及近远月升贴水展期损耗。",
        _cites(
            ("美国能源信息署周度石油库存", "https://www.eia.gov/petroleum/supply/weekly/"),
            ("上海期货交易所日周统计", "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/"),
            ("伦敦金属交易所库存报告", "https://www.lme.com/en/Market-data/Reports-and-data/Warehouse-and-stocks-reports"),
        ),
    ),
)


ASSET_LAYER_MODELS: tuple[tuple[str, str, str, str], ...] = (
    (
        "全球大盘层（9 大市场 · 28 条核心指数）",
        "本币收盘序列、200 日与 200 周均线偏离、前瞻与滚动股权风险溢价（盈利收益率减同币种 10 年期国债收益率）、跨市场已收盘先行信号（标普、日经、韩股、VIX 相对 20 日均值）。",
        "次日方向采用历史频率加多特征收缩估计（概率严格裁剪于 0 至 1），五日风险范围采用 5 日与 22 日混合波动率缩放历史残差分位数；全部指数按 10 阶 Bartlett 自相关修正与 Holm 多重比较检验把关，并在当地首个委托或替代交易窗口前封存登记。",
        "避免跨时区偷看未收盘数据（印度自 2026-12-07 起按 15:40 收盘竞价核对，韩国盘前登记严守 08:00 Nextrade 开启前）。",
    ),
    (
        "行业板块层（4 套分类 · 65 个行业篮子）",
        "A 股申万一级 31 行业（含市盈率、市净率、股息率、换手率与成交占比）、中证一级 11 行业、港股恒生 12 行业、美股标普 GICS 11 行业，以及本市十年期国债或港元拆息前期变动。",
        "在同分类内部按前一日强弱、中期相对趋势、上涨行业广度、估值盈利收益率（1/PE）与换手率分组向基准频率收缩，同时逐行业绑定统计局利润、海关出口、能源局用电量等实体高频核验指标。",
        "亏损行业不强算负市盈率排名；把韩国存储出口、煤电长协价、创新药审批与电网招标分别映射到对应细分行业，拒绝笼统板块加减分。",
    ),
    (
        "交易所基金层（7 大资产 × 7 大区域 · 181+ 只 ETF）",
        "场内双源核对收盘价、基金公司同日同币种正式单位净值、盘中参考净值（IOPV）、管理费与托管费、跨境互挂底层基金总费率（TER）、外管局额度与申赎限额公告、债券组合有效久期。",
        "场内折溢价模型以过去 20 个配对交易日收盘相对正式净值偏离中位数检验均值回归；跨境限购按机会成本公式 0.5 × (建仓天数 ÷ 250) × 年化超额收益核算场外排队与场内高溢价盈亏平衡；债券基金按有效久期测算利率平行移动一阶价格冲击。",
        "黄金属性基金与黄金红灯锁双向绑定（红灯期暂停新买）；严禁混用 T 日市价与 T-1 日净值算溢价；核查 511360 等债券基金年报披露的企业债利息源头代扣税项。",
    ),
    (
        "核心个股层（三市 231 只股票 · 7 维档案）",
        "腾讯与雅虎同日未复权收盘双源比对、SEC XBRL 原始申报每股收益（兼容 12/13 周及 16/17 周零售财季，剔除多季累计混淆）、巨潮与披露易年报原件、27 对 A/H 同股同权实时汇率折算、近 24 小时官方公告索引。",
        "按同市同行业可比公司盈利收益率中位数定位估值高低；美股年报按美国会计准则 ASC 260-10-55-12 区分财报披露前已追溯重述的拆股与披露后新发拆股；结合个股价格强弱与披露日后生效的盈利同比变化生成 1/5/20 日概率。",
        "A/H 孪生股强制校验市盈率比与股息率倒数物理守恒；港股互联网与金融股拆解核心主业经营利润与公允价值波动；高息股除净日按复权基准核对涨跌。",
    ),
    (
        "多元渠道与非股资产层（12 大合规渠道 · 债汇商）",
        "中债与美债收益率曲线、信用利差（中短票与企业债、美债期权调整利差）、上金所同分钟平价、上期所具名交割月结算价与注册仓单、CFTC 持仓与 EIA 库存、银行理财净值与商业银行存款存单规则。",
        "商品分月合约以近远月期限结构检验同一具名交割月未来结算表现；储蓄险按退保现金价值反算真实内部收益率（IRR）；公募基础设施基金区分产权类净营运收入（NOI）与特许经营权类中债真实 IRR；可转债比较转股价值、强赎边界与税后到期兑付额。",
        "严守央行虚拟货币 0% 配置合规红线；跟进大额存单 10 万元新规、互认基金税优顺延与公募销售费改合同整改节点。",
    ),
)


CHANNEL_REGULATORY_UPDATES: tuple[tuple[str, str, str, str], ...] = (
    (
        "人民币大额存单（渠道 02）",
        "中国人民银行公告〔2026〕第30号《大额存单管理办法》（2026-11-27 发布，2027-03-21 施行）",
        "2027-03-21 起个人投资人认购大额存单起点金额由不低于 20 万元降至不低于 10 万元（机构由 1,000 万元降至 500 万元），浮动利率基准在上海同业拆借利率（Shibor）基础上新增存款类机构间债券回购利率（DR），并规范存单转让服务。在 2027-03-21 正式施行前，现行在售个人大额存单仍执行 20 万元起点；二手转让单提前支取仅按原票面活期计息的本金亏损红线与单家独立法人银行 50 万元存款保险上限保持不变。",
        _cites(("新华网央行公布大额存单管理办法", "https://www.news.cn/fortune/20261127/70789d77822242cc82216f51a416f872/c.html")),
    ),
    (
        "公募基金销售费率（渠道 04 / 05 / 08）",
        "证监会《公开募集证券投资基金销售费用管理规定》（2026-01-01 施行，存量合同 12 个月调整期至 2027-01-01）",
        "指数基金与债券基金代销申购费上限锁为 0.30%，C 类销售服务费上限锁为 0.20%/年且适用份额持续持有满一年免收继续计提的销售服务费；尚未完成合同修改的存量旧份额（如黄金联接 C 类旧合同）须在 2027-01-01 前完成调整，申购前逐只核对最新招募说明书与费率公告。",
        _cites(("证监会销售费用管理规定", "https://www.csrc.gov.cn/csrc/c101954/c7606091/content.shtml")),
    ),
    (
        "香港北向互认基金与跨境 LOF（渠道 08 / 11）",
        "财政部 税务总局 中国证监会公告 2023 年第 23 号 · 沪深交易所 LOF 征求意见稿",
        "内地个人投资者通过基金互认买卖香港基金份额取得的转让差价所得，暂免征收个人所得税政策顺延至 2027-12-31；但香港基金向内地个人分配收益仍由内地代理人按 20% 代扣个税（严禁推荐已暂停申购的 968118，对每月派息份额 968001 须提示谨慎核对分配构成与税负）。另须警惕高溢价跨境与商品 LOF 在拟议退市或转型规则下的溢价归零风险。",
        _cites(("上海市税务局转发 2023 年第 23 号公告", "https://shanghai.chinatax.gov.cn/zcfw/zcfgk/grsds/202308/t468397.html")),
    ),
    (
        "债券与债券 ETF 税项（渠道 04）",
        "2025-08-08 新发利率债增值税新老划断 · 基金年度报告税项附注",
        "个人直接持有国债与地方政府债利息免个税，直接持有公司债利息扣 20% 个税；公募债基与短融 ETF（如 511360）须同时核查基金端增值税简易计税与持仓企业债付息端代扣税项，不能笼统宣称全品种完全免税。",
        _cites(
            ("511360 年度报告税项披露", "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-03-31/511360_20260331_CO8M.pdf"),
            ("财政部税政司政策发布", "https://szs.mof.gov.cn/zhengcefabu/"),
        ),
    ),
    (
        "个人养老金与境外所得申报（渠道 07 & 跨境账户）",
        "人社部财政部个人养老金实施办法 · 国家税务总局境外所得分类计税规则",
        "个人养老金自然年度缴费上限 12,000 元据实税前扣除，投资环节暂免个税，领取时单独按 3% 计税（综合所得边际税率 10% 及以上人群节税显著，收入未达起征点者倒贴 3% 领取税不宜盲缴）。居民个人取得境外股息、利息等分类所得依法按 20% 申报并抵免合规已缴预扣税；严禁把已于 2026-01-27 退市的 00011 列入可选港股名单。",
        _cites(
            ("人社部个人养老金实施办法", "https://www.mohrss.gov.cn/wap/zc/zcwj/202211/t20221104_489352.html"),
            ("国家税务总局境外所得指引", "https://www.chinatax.gov.cn/chinatax/n810219/n810744/n3752930/n3752974/c5143076/content.html"),
        ),
    ),
)


def render_market_influence_cards() -> str:
    """Render the 9-market domestic + external influence panorama cards."""
    cards = []
    for item in GLOBAL_EQUITY_MARKETS:
        links_html = _cites(*item["links"])  # type: ignore[arg-type]
        cards.append(
            f'<div class="xmf-card" data-market="{_esc(item["id"])}">'
            f'<div class="xmf-head"><strong>{_esc(item["name"])}</strong>'
            f'<span class="xmf-tag">{_esc(item["hours"])}</span></div>'
            f'<p class="xmf-row"><strong>本地核心定价源：</strong>{_esc(item["domestic_sources"])}</p>'
            f'<p class="xmf-row"><strong>跨市场外溢输入：</strong>{_esc(item["external_spillovers"])}</p>'
            f'<div class="xmf-links">{links_html}</div>'
            "</div>"
        )
    return '<div class="xmf-grid">' + "".join(cards) + "</div>"


def render_transmission_table() -> str:
    """Render the 8-chain cross-market spillover & sector differentiation table."""
    return _table(
        ("跨国政策 / 资金 / 产业链源头", "直接受影响的股市、板块与标的", "状态识别与正反双向传导机制", "一手核验出处"),
        list(CROSS_MARKET_TRANSMISSIONS),
        table_id="cross-market-transmission-table",
    )


def render_asset_layer_models() -> str:
    """Render the 5-layer investment target evaluation & valuation model summary table."""
    return _table(
        ("投资标的层级与覆盖规模", "核心输入信息源", "估值模型与前瞻检验方法", "口径红线与排雷边界"),
        list(ASSET_LAYER_MODELS),
        table_id="asset-layer-models-table",
    )


def render_accuracy_panorama() -> str:
    """Render the full cross-market & multi-layer source section for equity-accuracy.html."""
    return (
        '<section id="cross-market-transmission" class="factor-section">'
        "<h2>全球九大股市跨市场传导与全标的评估体系</h2>"
        "<p>任何单一市场、行业板块、交易所基金或个股的定价，都同时受本地货币财政、产业供需与海外机构资金外溢的共同作用。"
        "例如韩国启动股市稳定基金、国民年金调整战略外汇对冲或发布前 20 日半导体出口初值，会通过风险偏好、汇率比价与存储芯片合约价三条不同路径影响 A 股电子、算力硬件与港股科技龙头。"
        "下表把九大股票市场、八条跨市场传导链与五层资产估值模型逐一对应到原始核验出处。</p>"
        "<h3>九大股票市场的本地定价源与跨国输入</h3>"
        + render_market_influence_cards()
        + "<h3>跨国平准机制、养老金对冲与高频产销如何传导至板块和个股</h3>"
        + render_transmission_table()
        + "<h3>全品类投资标的估值模型与预测检验总表</h3>"
        + render_asset_layer_models()
        + "</section>"
    )


def render_research_overview() -> str:
    """Render the compact cross-market transmission section for equity-research.html."""
    return (
        '<section id="global-transmission" class="factor-section">'
        "<h2>全球九大市场外溢与板块交叉验证</h2>"
        "<p>分析 A 股、港股与美股行业分化时，不能只看单一市场内部消息。韩国股市稳定基金与国民年金外汇对冲、台积电月度合并营收、"
        "日本央行利率与日元套息平仓、美联储净流动性与美债拍卖尾部、欧洲能源价格及伦敦金属交易所官方收盘价，都会在盘前或盘中改变特定板块的收入预期与资金成本。"
        "做判断时须区分境外救市托底带来的纯估值修复与上下游产销数据证实的真实订单拐点。</p>"
        + render_transmission_table()
        + "<details><summary>展开查看全球九大股市的本地数据源、交易时段与跨国输入全景</summary>"
        + render_market_influence_cards()
        + "</details>"
        + "</section>"
    )


def render_channel_regulatory_matrix() -> str:
    """Render the 12-channel & non-equity regulatory/tax update section for non-equity-research.html."""
    return (
        '<section id="channel-regulations" class="factor-section">'
        "<h2>个人投资渠道制度新规与税后估值红线</h2>"
        "<p>非股票资产与个人投资渠道的真实回报高度依赖合同条款、起存门槛、基金端与持有人端税负以及交收日历。"
        "下表汇总近期直接影响大额存单、公募基金费率、香港互认基金、债券基金与个人养老金的现行及已公布待施行法规原文。</p>"
        + _table(
            ("适用渠道", "法规或公告依据", "核心制度变化、生效节点与实操防雷要点", "官方核验链接"),
            list(CHANNEL_REGULATORY_UPDATES),
            table_id="channel-regulatory-table",
        )
        + "</section>"
    )
