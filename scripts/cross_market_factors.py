"""Structured cross-market influence sources, news-shock taxonomy, and valuation models.

Covers all 9 global equity markets, 4 sector taxonomies (65 sector baskets),
7x7 orthogonal ETFs (181+ funds), 231 individual stocks, and 12 Mainland personal
investment channels with primary-source HTTPS links, deterministic valuation/spillover
calculators, and reader-clean terminology.
"""

from __future__ import annotations

from html import escape
import math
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


def _finite(value: float, name: str) -> float:
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} 必须为有限数值")
    return val


def after_tax_dividend_yield(gross_yield_pct: float, withholding_tax_pct: float) -> float:
    """Compute net dividend yield (%) after withholding or dividend income tax."""
    gross = _finite(gross_yield_pct, "gross_yield_pct")
    tax = _finite(withholding_tax_pct, "withholding_tax_pct")
    if gross < 0:
        raise ValueError("股息率不能为负")
    if not (0.0 <= tax < 100.0):
        raise ValueError("预扣税率必须位于 [0, 100) 区间")
    return round(gross * (1.0 - tax / 100.0), 6)


def ah_tax_adjusted_parity(
    a_price_cny: float,
    h_price_hkd: float,
    hkd_cny_rate: float,
    *,
    h_tax_pct: float = 20.0,
    a_tax_pct: float = 0.0,
) -> dict[str, float]:
    """Compute nominal A/H premium and Southbound dividend-tax-adjusted parity metrics.

    For a Mainland individual holding A-shares > 1 year (`a_tax_pct=0`) vs Southbound
    H-shares (`h_tax_pct=20`, or `28` for certain red-chips), cash-dividend parity sits
    at `A / (H * FX) = 1 / (1 - h_tax_pct/100)` (= 1.25x at 20% tax, 1.3889x at 28% tax).
    """
    a_cny = _finite(a_price_cny, "a_price_cny")
    h_hkd = _finite(h_price_hkd, "h_price_hkd")
    fx = _finite(hkd_cny_rate, "hkd_cny_rate")
    h_tax = _finite(h_tax_pct, "h_tax_pct")
    a_tax = _finite(a_tax_pct, "a_tax_pct")
    if a_cny <= 0 or h_hkd <= 0 or fx <= 0:
        raise ValueError("股价与汇率必须大于零")
    if not (0.0 <= h_tax < 100.0) or not (0.0 <= a_tax < 100.0):
        raise ValueError("税率必须位于 [0, 100) 区间")
    h_cny = h_hkd * fx
    nominal_ah = a_cny / h_cny
    h_discount_pct = (1.0 - h_cny / a_cny) * 100.0
    parity_ah_multiple = (1.0 - a_tax / 100.0) / (1.0 - h_tax / 100.0)
    tax_adjusted_h_advantage_pct = (nominal_ah / parity_ah_multiple - 1.0) * 100.0
    return {
        "h_price_cny": round(h_cny, 6),
        "nominal_ah_ratio": round(nominal_ah, 6),
        "nominal_h_discount_pct": round(h_discount_pct, 4),
        "dividend_parity_ah_ratio": round(parity_ah_multiple, 6),
        "tax_adjusted_h_yield_edge_pct": round(tax_adjusted_h_advantage_pct, 4),
    }


def qdii_queue_breakeven_premium_pct(
    days_to_fill: float,
    expected_annual_excess_pct: float,
    *,
    trading_days: int = 250,
) -> float:
    """Break-even IOPV premium (%) for secondary-market immediate entry vs daily-capped OTC queuing.

    Average uninvested cash fraction during a linear `D`-day build is `0.5 * (D / trading_days)`.
    """
    days = _finite(days_to_fill, "days_to_fill")
    excess = _finite(expected_annual_excess_pct, "expected_annual_excess_pct")
    if days < 0 or trading_days <= 0:
        raise ValueError("建仓天数不能为负且年交易日必须为正")
    return round(0.5 * (days / float(trading_days)) * excess, 6)


def sge_parity_premium(
    shanghai_cny_per_g: float,
    xau_usd_per_oz: float,
    usd_cny_rate: float,
    *,
    troy_oz_grams: float = 31.1034768,
) -> dict[str, float]:
    """Compute Shanghai Gold Exchange physical parity and onshore spread vs London spot."""
    sge = _finite(shanghai_cny_per_g, "shanghai_cny_per_g")
    xau = _finite(xau_usd_per_oz, "xau_usd_per_oz")
    fx = _finite(usd_cny_rate, "usd_cny_rate")
    grams = _finite(troy_oz_grams, "troy_oz_grams")
    if sge <= 0 or xau <= 0 or fx <= 0 or grams <= 0:
        raise ValueError("金价、汇率与盎司克重必须大于零")
    parity = (xau * fx) / grams
    spread_cny = sge - parity
    spread_pct = (sge / parity - 1.0) * 100.0
    return {
        "parity_cny_per_g": round(parity, 4),
        "spread_cny_per_g": round(spread_cny, 4),
        "spread_pct": round(spread_pct, 4),
    }


def classify_korea_spillover(
    *,
    stabilization_fund_active: bool,
    chip_export_yoy_pct: float,
    dram_price_change_pct: float,
    nand_price_change_pct: float,
    krw_usd_change_pct: float = 0.0,
) -> dict[str, str]:
    """Classify Korean equity/FX/export news into differentiated cross-market sector signals.

    Separates:
    1) Pure domestic liquidity rescue (FSC Market Stabilization Fund / short-selling ban without
       real export or DRAM price acceleration -> do not chase A-share/HK semiconductors);
    2) AI-server vs consumer-storage divergence (chip exports + DDR5/HBM rising while NAND falls);
    3) Broad semiconductor upcycle (exports, DRAM, and NAND all rising);
    4) FX competitiveness squeeze (sharp KRW depreciation boosting Korean exporters' USD margin).
    """
    exp_yoy = _finite(chip_export_yoy_pct, "chip_export_yoy_pct")
    dram_chg = _finite(dram_price_change_pct, "dram_price_change_pct")
    nand_chg = _finite(nand_price_change_pct, "nand_price_change_pct")
    krw_chg = _finite(krw_usd_change_pct, "krw_usd_change_pct")

    fx_note = (
        "韩元显著走弱增厚韩厂美元折算毛利，注意对面板与成熟存储同业的出口报价挤压"
        if krw_chg <= -2.0
        else "韩元汇率平稳或受国民年金战略对冲约束，未构成额外贬值倾销"
    )
    if stabilization_fund_active and (exp_yoy <= 5.0 or dram_chg <= 0.0):
        return {
            "regime": "pure_liquidity_rescue",
            "hbm_dram_signal": "neutral_do_not_chase",
            "nand_consumer_signal": "cautious_weak_demand",
            "summary": "韩股反弹主要由股市稳定基金等本土流动性托底驱动，缺乏芯片出口与存储提价共振，切忌线性追涨A股与港股存储板块",
            "fx_note": fx_note,
        }
    if exp_yoy > 15.0 and dram_chg > 0.0 and nand_chg < 0.0:
        return {
            "regime": "memory_divergent_ai_boom",
            "hbm_dram_signal": "bullish_verified",
            "nand_consumer_signal": "cautious_divergent",
            "summary": "半导体出口高增叠加服务器DDR5/HBM提价而NAND回落，验证算力服务器强拉动与消费级闪存去库并存，利好算力硬件与先进封装但须回避纯消费闪存",
            "fx_note": fx_note,
        }
    if exp_yoy > 15.0 and dram_chg > 0.0 and nand_chg >= 0.0:
        return {
            "regime": "broad_semiconductor_upcycle",
            "hbm_dram_signal": "bullish_verified",
            "nand_consumer_signal": "bullish_verified",
            "summary": "芯片出口量价与DRAM/NAND合约价全面上行，确认算力与消费电子同步补库，正向支撑电子设备、封测与存储全链条",
            "fx_note": fx_note,
        }
    return {
        "regime": "contraction_or_neutral",
        "hbm_dram_signal": "defensive_wait",
        "nand_consumer_signal": "defensive_wait",
        "summary": "出口与存储价格尚未出现向上拐点，维持防守等待下一次旬度海关与合约价核验",
        "fx_note": fx_note,
    }


GLOBAL_EQUITY_MARKETS: tuple[dict[str, object], ...] = (
    {
        "id": "a-share",
        "name": "中国 A 股（沪深北 12 指数）",
        "hours": "常规 09:30–11:30、13:00–15:00（北京时间）",
        "domestic_sources": (
            "央行公开市场 7 天逆回购、买断式逆回购、证券基金保险公司互换便利（SFISF）与股票回购增持再贷款；"
            "中央汇金等机构宽基交易型开放式指数基金（ETF）增持公告与证监会风控指标调整；财政赤字、专项债、国网特高压招标与统计局分行业工业利润；"
            "中金所 IF/IH/IC/IM 期指基差与前 20 席位对冲结构、沪深北两融余额与换手率。"
        ),
        "external_spillovers": (
            "韩国股市稳定基金扩容与国民年金外汇对冲、韩国前 10/20 日及全月芯片出口与 DDR5/NAND 价格分化（直击电子与算力链）；"
            "台积电月度营收与北美云厂商资本开支（传导至光模块与高多层印制电路板）；"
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
            "闪电配售占 20 日均量吸收天数、新股冻资及披露易财报分部经营利润桥。"
        ),
        "external_spillovers": (
            "内地宏观政策与企业人民币盈利基本面（分子端）叠加美联储利率与美元隔夜融资成本（分母端）；"
            "恒指夜期 03:00 收市后至美股收盘盲窗期的中概预托证券与新加坡富时中国 A50 期货变化；"
            "同一发行人 A/H 两地挂牌价差与内地港股通 20% 至 28% 股息税后真实收益率比价。"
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
            "美联储资产负债表减财政部一般账户（TGA）及隔夜逆回购（ON RRP）构成的美元净流动性，叠加常备回购工具（SRF）用量；"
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
            ("纽约联储参考利率与回购", "https://www.newyorkfed.org/markets/desk-operations/repo"),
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
            "韩国金融委员会（FSC）股市稳定基金（Market Stabilization Fund 资金催缴与五大金融集团扩容机制）及债市稳定基金、"
            "程序化买盘熔断（Sidecar）、做空监管与企业价值提升计划（Value-Up）；韩国银行基准利率与韩国国民年金公团（NPS）战略外汇对冲比例；"
            "产业通商资源部与海关每月前 10 日、前 20 日及全月半导体出口快报；Nextrade 盘前 08:00 价格发现。"
        ),
        "external_spillovers": (
            "北美人工智能服务器高带宽内存（HBM / DDR5）提价与消费级闪存（NAND）回调的结构分化；"
            "对华与对美芯片出口额、韩元汇率波动与平准机制直接外溢至中国 A 股申万电子（存储、面板、封测）、通信硬件及港股科技板块。"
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
        "韩国股市稳定基金 / 国民年金外汇对冲 / 旬度月度芯片出口与存储分化",
        "A 股申万电子（801080：存储、显示面板、封测、设备）、通信（801770）、科创 50 及港股恒生科技",
        "必须拆开三条不同质的传导：① 若韩股大涨仅由韩国金融委员会启动股市稳定基金催缴扩容、限制做空或企业价值提升政策驱动，而芯片出口与存储价格并未同步走强，则属韩国本土流动性修复，切忌在 A 股存储板块盲目追高；② 若韩国前 10/20 日及全月半导体出口高增，但内部呈现服务器 DDR5/HBM 固定合约价上涨而消费级 NAND 合约价回落，则验证算力服务器需求强劲而传统消费电子仍在去库，应聚焦算力印制电路板、先进封测与高端设备而非纯消费级闪存；③ 若韩元走弱叠加韩国央行利率变化或触发国民年金（NPS）战略外汇对冲，须同步核算韩厂美元毛利率改善对中国同业出口报价的竞争影响。",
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
        "当财政部回补一般账户（TGA）耗尽隔夜逆回购缓冲、常备回购工具（SRF）用量激增或 10Y/30Y 美债拍卖出现显著正尾部时，长端真实利率跳升会直接触发黄金红灯锁（暂停新买黄金与金矿股）并压缩美股与港股长久期成长股估值倍数。",
        _cites(
            ("美国财政部每日实际收益率", "https://home.treasury.gov/resource-center/data-chart-center/interest-rates"),
            ("纽约联储常备回购操作", "https://www.newyorkfed.org/markets/desk-operations/repo"),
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
        "同一大宗商品涨价对产业链上下游利润符号相反：油价与铜价上行增厚上游矿企油企现金流（暂停新买黄金与金矿股的红灯锁纪律除外），却挤压航空燃油、炼化裂解与用铜制造毛利。必须核对 LME 17:00 同口径官收、上期所注册仓单增减及近远月升贴水展期损耗。",
        _cites(
            ("美国能源信息署周度石油库存", "https://www.eia.gov/petroleum/supply/weekly/"),
            ("上海期货交易所日周统计", "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/"),
            ("伦敦金属交易所库存报告", "https://www.lme.com/en/Market-data/Reports-and-data/Warehouse-and-stocks-reports"),
        ),
    ),
)


NEWS_SHOCK_TAXONOMY: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "平准基金入场、金融集团出资扩容与做空限制",
        "脉冲期 1–5 个交易日；中期取决于盈利与资金后续承接",
        "直接收敛本地宽基指数尾部波动并触发空头回补（如韩国股市稳定基金催缴与五大金融集团倍增承诺助推韩股单日急涨、中央汇金增持沪深300与A500宽基基金）；但跨市场板块不应简单复制涨幅，须核查基本面是否同步改善。",
        "若次周基金份额未见净申购、两融或外资重回净流出且现货商品或芯片价格滞涨，则判定为单次流动性脉冲，不追高外围映射股。",
        _cites(
            ("韩国金融委员会稳定机制", "https://www.fsc.go.kr/eng/pr010101/83967"),
            ("证监会汇金增持答问", "https://www.csrc.gov.cn/csrc/c100028/c7462111/content.shtml"),
        ),
    ),
    (
        "央行利率决议、公开市场净投放与养老金外汇对冲",
        "折现率重定价持续 1–3 个月；隔夜资金利率即时传导",
        "美联储议息与常备回购工具用量锚定全球长久期资产分母；人民银行逆回购净投放呵护跨月资金面；韩国央行加息或国民年金启动外汇对冲改变亚洲科技出口商本币汇率与对冲成本。",
        "严禁将单日逆回购跨月呵护等同于全面降息周期；观察 10 年期国债收益率与银行间质押式回购加权利率是否连续 5 日下移。",
        _cites(
            ("美联储货币政策日历", "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"),
            ("韩国国民年金投资组合", "https://fund.nps.or.kr/eng/orinsm/ptflobrkdwn/getOHFD0002M0.do"),
        ),
    ),
    (
        "旬度/月度贸易快报、采购经理指数与龙头月度交付",
        "持续 2–6 周直至下一期财报或次月高频数据验证",
        "国家统计局制造业采购经理指数拆分高技术制造与传统内需景气；韩国前 10/20 日及全月芯片出口与存储合约价、台积电月度营收、新势力车企 1 日交付快报直接修正电子、通信与汽车板块盈利预期。",
        "剔除法定节假日工作日天数差异与低基数效应；若出口额激增仅由高价产品提价拉动而消费级芯片单价回落，严禁全行业无差别上调预期。",
        _cites(
            ("国家统计局月度发布", "https://www.stats.gov.cn/sj/zxfb/"),
            ("台积电月度营收", "https://investor.tsmc.com/english/monthly-revenue/2026"),
        ),
    ),
    (
        "证券监管条例、基金费改与个人渠道门槛税制调整",
        "制度存续期内永久改变税后净回报与估值中枢",
        "证监会衍生品、并购与风控指标修订直接影响券商与非银资本效率；公募销售费用调降增厚长期复利；大额存单起点下调、互认基金税优顺延与红利税规则直接改变银行理财、存单与高息股比价。",
        "严格核对正式施行日（如大额存单 10 万元新规自 2027-03-21 起施行，此前在售仍为 20 万元起点），杜绝把待生效条款当成今日可执行规则。",
        _cites(
            ("证监会部门规章公报", "https://www.csrc.gov.cn/csrc/c101954/common_list.shtml"),
            ("国家税务总局政策法规", "https://www.chinatax.gov.cn/chinatax/n810341/index.html"),
        ),
    ),
    (
        "跨境关税调整、出口管制清单与国会监管听证",
        "事件窗口波动剧烈；供应链重构持续数个季度",
        "美国商务部出口管制边界与国会听证会直接冲击美股芯片龙头对华收入预期，同时双向影响 A 股国产算力设备替代订单与海外代工敞口；欧盟关税谈判影响出海整车与电网设备毛利率。",
        "区分议员口头质询、征求意见稿与联邦公报正式生效规则；按上市公司年报披露的分地区收入与客户集中度逐家测算敞口。",
        _cites(
            ("美国商务部出口管理条例", "https://www.bis.gov/regulations/ear/744"),
            ("美国参议院银行委员会听证排期", "https://www.banking.senate.gov/hearings"),
        ),
    ),
    (
        "欧佩克+产量决议、航运咽喉受阻与交易所库存异动",
        "现货与近月期货即时跳价；上下游毛利滞后 1–2 季反映",
        "欧佩克+维持或调整自愿减产、霍尔木兹与红海航道风险溢价推升油价与运价，利好油气开采与远洋油运集运，但压制航空、炼化与高耗能化工；上期所与伦敦金属交易所仓单骤降易引发近月逼仓。",
        "地缘脉冲若未造成实际装船量下降且商业原油库存回升，油价与金价溢价往往快速回吐（红灯锁期间继续暂停新买黄金与金矿股）。",
        _cites(
            ("欧佩克官方新闻公报", "https://www.opec.org/"),
            ("美国能源信息署库存周报", "https://www.eia.gov/petroleum/supply/weekly/"),
        ),
    ),
    (
        "闪电配售、大股东增减持回购、高溢价停牌与退市预警",
        "公告当日跳空重定价；配售筹码吸收期约 3–15 个交易日",
        "港股盘前折价闪电配售直接摊薄每股收益并测试承接力（以配售股数除以 20 日均量测算吸收天数）；跨境 QDII 与商品 LOF 因高溢价临时停牌一小时提示二级市场追高回撤风险；退市证券永久清出备选池。",
        "董事会回购授权上限不等于实际买入注销金额；场内基金高溢价停牌复牌后若外汇额度放宽或套利盘出货，溢价可迅速坍塌。",
        _cites(
            ("上交所基金临时公告", "https://www.sse.com.cn/disclosure/fund/announcement/"),
            ("港交所披露易公告检索", "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh"),
        ),
    ),
    (
        "未经证实的市场传闻、社交媒体小作文与官方盘后澄清",
        "盘中脉冲数十分钟至 1 个交易日；澄清后迅速均值回归",
        "多语种自媒体转发未经核实的补贴、税改、并购或停产传闻常引发量化舆情策略与散户同向抢跑，放大高换手小盘股与热门主题基金盘中偏离。",
        "未取得监管官网、交易所公告或权威通讯社一手原件前一律标记为“未证实”，严禁将传闻写入确定性结论或事后把盘后澄清倒灌进早盘样本。",
        _cites(
            ("美国证监会社交传闻风险警示", "https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins/social-media-stock-scams"),
            ("深交所上市公司公告", "https://www.szse.cn/disclosure/listed/notice/index.html"),
        ),
    ),
)


ETF_AND_STOCK_VALUATION_MODELS: tuple[tuple[str, str, str, str], ...] = (
    (
        "宽基与行业股票 ETF（本币股票 · 沪深港美）",
        "二级市场收盘价相对同日正式基金单位净值（NAV）及盘中参考净值（IOPV）偏离度；底层指数滚动盈利收益率减本币 10 年期国债收益率（股权风险溢价 ERP）。",
        "中央汇金或机构大额申购时核查场内份额日变动；成分股停牌或涨跌停集中时须修正 IOPV 失真。",
        "严禁混用 T 日收盘价与 T-1 日海外净值计算折溢价；剔除跟踪误差长期超标的迷你基金。",
    ),
    (
        "跨境 QDII 与互挂股票 ETF（美日韩欧印跨时区）",
        "隔夜底层指数涨跌幅 × 即期汇率变动推算实时公允净值；场外限额排队机会成本 = 0.5 × (建仓天数 ÷ 250) × 预期年化超额收益，与场内溢价率直接比价。",
        "外管局新增额度、基金公司下调单日申购上限或上交所发布高溢价停牌公告会瞬间改变套利通道。",
        "场内溢价高于机会成本盈亏平衡线时坚决不追高；印度与海外主题 LOF 警惕高溢价回归及拟议退市规则。",
    ),
    (
        "黄金与商品期货 ETF / LOF（贵金属 · 有色 · 能源）",
        "上海金平价 = 伦敦现货金美元价 × 美元兑人民币汇率 ÷ 31.1034768 克；期货型基金另计近远月展期收益（升水损耗或贴水增厚）减管理托管费。",
        "美债真实利率、央行购金与地缘避险驱动金价；上金所延期补偿费方向（多付空或空付多）反映境内实物交割紧平衡。",
        "黄金四关未达绿灯期间严格执行暂停新买黄金与金矿股纪律；白银等高溢价商品 LOF 警惕临时停牌与溢价坍塌。",
    ),
    (
        "利率债、政金债与信用债 ETF（短融 · 国债 · 美债）",
        "利率平行与非平行移动净值变化 ≈ −有效久期 × Δ收益率 + 0.5 × 凸性 × (Δ收益率)² + 静态票息 − 运作费率 − 底层企业债源头代扣税。",
        "央行公开市场净投放、降准与财政发债供给冲击收益率曲线；信用违约事件放大低等级利差。",
        "核查短融基金年报附注中的企业债利息代扣税项；已暂停申购的 968118 严禁列入新买清单，每月派息的 968001 须提示谨慎核对分配构成与税负。",
    ),
    (
        "场内货币与同业存单基金（流动性现金管理底座）",
        "七日年化收益率与万份收益对照银行间 7 天期质押式回购利率（DR007）及 1 年期 AAA 同业存单到期收益率，扣除买卖佣金与冲击成本。",
        "季末月末跨节资金面收紧时场内回购利率常脉冲走高，节前最后交易日买入折价货基需核对份额确认计息时点。",
        "场内货币基金出现溢价买入会直接吞噬数日票息，须核对盘口买一卖一价差。",
    ),
    (
        "成长与算力硬件个股（半导体 · 光模块 · 软件 · 电新）",
        "同市场同行业可比公司盈利收益率（1/PE）分位数与研发调整经营现金流回报率；美股严格按会计准则 ASC 260 区分披露前已重述拆股与披露后新拆股。",
        "韩国旬度芯片出口、DDR5 与 NAND 价格分化、台积电月度营收及云厂商资本开支指引构成跨季订单先行验证。",
        "拒绝用单季低基数同比增速线性外推远期终值；剔除大额一次性非经常损益与未确认回款的框架协议。",
    ),
    (
        "银行、电信与公用事业高息个股（现金流红利底座）",
        "税后真实股息率 = 税前股息率 × (1 − 投资者适用预扣税率)；结合自由现金流分红覆盖率、银行核心一级资本充足率与净息差重定价节奏估值。",
        "长端国债收益率下行抬升类债资产配置吸引力；存款挂牌利率下调与煤电容量电价落地稳住利润下沿。",
        "分红超出自由现金流即属借债派息不可持续；已于 2026-01-27 退市的 00011 严禁误作现行港股银行标的。",
    ),
    (
        "27 对 A/H 同股同权孪生股（跨市场套利与比价）",
        "名义比价 = A 股人民币价 ÷ (H 股港元价 × 港元兑人民币汇率)；港股通个人 20% 红利税下分红等值平价在 1.25 倍（28% 红筹税率下约 1.39 倍）。",
        "南向资金集中流入、两地市场流动性温差与港元拆息变动驱动比价围绕税盾中枢摆动。",
        "物理守恒红线：同一基准日同口径每股收益下，A/H 市盈率比与税前股息率倒数比必须等于汇率折算股价之比。",
    ),
    (
        "资源、化工与航运重资产周期股（上游矿油 · 中游加工）",
        "中周期正常化净资产收益率对应市净率（PB-ROE）与企业价值倍数（EV/EBITDA），逐周跟踪产品减原材料及能源的即时裂解价差。",
        "欧佩克+产量决议、伦敦金属交易所库存、产地安监及欧洲气价波动直接改写边际成本曲线。",
        "盈利高点往往对应最低静态市盈率（周期顶部估值陷阱）；金铜矿企在黄金红灯锁期间严守暂停新买黄金与金矿股纪律。",
    ),
    (
        "未盈利创新药械与困境反转股（港股 18A · 科创生物医药）",
        "分管线临床成功概率调整净现值（rNPV）加账面净现金；生存安全垫 = (货币资金 + 已锁定里程碑首付款) ÷ 年度研发与经营净现金消耗（现金跑道月数）。",
        "关键临床揭盲、药监局获批、跨国药企对外授权大单与港股盘前闪电配售融资直接重塑估值。",
        "负市盈率失去排序意义；现金跑道不足 18 个月且美债港元融资高企时高度警惕折价配售摊薄。",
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
        "在同分类内部按前一日强弱、中期相对趋势、上涨行业广度、估值盈利收益率（1/PE）与换手率分组向基准频率收缩，同时逐行业绑定统计局利润、韩国芯片出口、能源局用电量与国网招标等实体高频指标。",
        "亏损行业不强算负市盈率排名；把韩国平准基金救市与存储出口提价、煤电长协价与电网招标分别映射到对应细分行业，拒绝笼统板块加减分。",
    ),
    (
        "交易所基金层（7 大资产 × 7 大区域 · 181+ 只 ETF）",
        "场内双源核对收盘价、基金公司同日同币种正式单位净值、盘中参考净值（IOPV）、管理费与托管费、跨境互挂底层基金总费率（TER）、外管局额度与申赎限额公告、债券组合有效久期。",
        "场内折溢价模型以过去 20 个配对交易日收盘相对正式净值偏离中位数检验均值回归；跨境限购按机会成本公式 0.5 × (建仓天数 ÷ 250) × 年化超额收益核算场外排队与场内高溢价盈亏平衡；债券基金按有效久期测算利率平行移动一阶价格冲击。",
        "黄金属性基金与红灯锁双向绑定（红灯期暂停新买黄金与金矿股）；严禁混用 T 日市价与 T-1 日净值算溢价；核查短融债券基金年报披露的企业债利息源头代扣税项。",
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
        "指数基金与债券基金代销申购费上限锁为 0.30%，C 类销售服务费上限锁为 0.20%/年且适用份额持续持有满一年免收继续计提的销售服务费；尚未完成合同修改的存量旧份额须在 2027-01-01 前完成调整，申购前逐只核对最新招募说明书与费率公告。",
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


def render_news_shock_matrix() -> str:
    """Render the 8-class news, policy, corporate, and geopolitical shock matrix."""
    rows = [
        (_esc(cat), _esc(decay), _esc(impact), _esc(guard), cites)
        for cat, decay, impact, guard, cites in NEWS_SHOCK_TAXONOMY
    ]
    return _table(
        ("新闻 / 政策 / 公告冲击类别", "有效半衰期", "大盘 · 板块 · ETF · 个股差异化传导", "证伪阈值与防雷纪律", "权威核验入口"),
        rows,
        table_id="news-shock-taxonomy-table",
    )


def render_valuation_model_matrix() -> str:
    """Render the 10-regime ETF & individual stock quantitative valuation matrix."""
    rows = [
        (_esc(target), _esc(formula), _esc(shock), _esc(guard))
        for target, formula, shock, guard in ETF_AND_STOCK_VALUATION_MODELS
    ]
    return _table(
        ("细分标的谱系（覆盖 181+ 只 ETF 与 231 只个股）", "核心估值方程与定价锚", "新闻 / 政策 / 跨市冲击修正项", "口径红线与排雷纪律"),
        rows,
        table_id="etf-stock-valuation-models-table",
    )


def render_asset_layer_models() -> str:
    """Render the 5-layer investment target evaluation & valuation model summary table."""
    rows = [
        (_esc(layer), _esc(inputs), _esc(model), _esc(guard))
        for layer, inputs, model, guard in ASSET_LAYER_MODELS
    ]
    return _table(
        ("投资标的层级与覆盖规模", "核心输入信息源", "估值模型与前瞻检验方法", "口径红线与排雷边界"),
        rows,
        table_id="asset-layer-models-table",
    )


def render_accuracy_panorama() -> str:
    """Render the full cross-market, news-shock, and valuation section for equity-accuracy.html."""
    return (
        '<section id="cross-market-transmission" class="factor-section">'
        "<h2>全球九大股市跨市场传导、新闻冲击分类与全标的估值体系</h2>"
        "<p>任何单一市场、行业板块、交易所基金或个股的定价，都同时受本地货币财政、产业供需、突发政策公告与海外机构资金外溢的共同作用。"
        "例如韩国启动股市稳定基金扩容、国民年金调整战略外汇对冲或发布芯片出口与存储价格快报，会通过本土流动性脉冲、汇率比价以及服务器 DDR5 与消费级 NAND 合约价分化三条截然不同的路径影响 A 股电子、算力硬件与港股科技龙头。"
        "以下全景模块将九大股票市场、八条跨市场传导链、八类突发新闻冲击与十类细分标的估值模型逐一对应到原始核验出处。</p>"
        "<h3>九大股票市场的本地定价源与跨国输入</h3>"
        + render_market_influence_cards()
        + "<h3>跨国平准机制、养老金对冲与高频产销如何传导至板块和个股</h3>"
        + render_transmission_table()
        + "<h3>突发新闻、监管新规与公司公告的八类传导半衰期与证伪规则</h3>"
        + render_news_shock_matrix()
        + "<h3>交易所基金（ETF）与核心个股的十类细分估值定价模型</h3>"
        + render_valuation_model_matrix()
        + "<h3>全品类五层投资标的预测检验总表</h3>"
        + render_asset_layer_models()
        + "</section>"
    )


def render_research_overview() -> str:
    """Render the compact cross-market transmission & news-shock section for equity-research.html."""
    return (
        '<section id="global-transmission" class="factor-section">'
        "<h2>全球九大市场外溢、新闻冲击与估值交叉验证</h2>"
        "<p>分析 A 股、港股与美股行业分化时，不能只看单一市场内部消息。韩国股市稳定基金与国民年金外汇对冲、韩国旬度与月度芯片出口及存储合约价分化、"
        "台积电月度合并营收、日本央行利率与日元套息平仓、美联储净流动性与美债拍卖尾部、欧洲能源价格及伦敦金属交易所官方收盘价，都会在盘前或盘中改变特定板块的收入预期与资金成本。"
        "做判断时须严格区分境外救市托底带来的纯估值修复与上下游产销数据证实的真实订单拐点。</p>"
        + render_transmission_table()
        + "<details><summary>展开查看八类突发新闻/政策/公告冲击半衰期与证伪纪律</summary>"
        + render_news_shock_matrix()
        + "</details>"
        + "<details><summary>展开查看交易所基金（ETF）与个股十类细分估值定价模型</summary>"
        + render_valuation_model_matrix()
        + "</details>"
        + "<details><summary>展开查看全球九大股市的本地数据源、交易时段与跨国输入全景</summary>"
        + render_market_influence_cards()
        + "</details>"
        + "</section>"
    )


def render_channel_regulatory_matrix() -> str:
    """Render the 12-channel & non-equity regulatory/tax update section for non-equity-research.html."""
    rows = [
        (_esc(ch), _esc(law), _esc(rule), cites)
        for ch, law, rule, cites in CHANNEL_REGULATORY_UPDATES
    ]
    return (
        '<section id="channel-regulations" class="factor-section">'
        "<h2>个人投资渠道制度新规与税后估值红线</h2>"
        "<p>非股票资产与个人投资渠道的真实回报高度依赖合同条款、起存门槛、基金端与持有人端税负以及交收日历。"
        "下表汇总近期直接影响大额存单、公募基金费率、香港互认基金、债券基金与个人养老金的现行及已公布待施行法规原文。</p>"
        + _table(
            ("适用渠道", "法规或公告依据", "核心制度变化、生效节点与实操防雷要点", "官方核验链接"),
            rows,
            table_id="channel-regulatory-table",
        )
        + "</section>"
    )
