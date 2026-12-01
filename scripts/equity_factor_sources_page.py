"""Reader-facing source map and worked examples for equity research."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlencode

if __package__:
    from . import cross_market_factors
    from . import equity_research_page as page
    from . import equity_sector_challenger as sectors
    from . import equity_sector_history as history
else:
    import cross_market_factors
    import equity_research_page as page
    import equity_sector_challenger as sectors
    import equity_sector_history as history


def citations(*items):
    return " · ".join(page.link(url, label) for label, url in items)


def market_sources():
    rows = [
        (
            "A股资金与估值",
            "对照行业价格、盈利和换手率。换手率高表示交易频繁，买方身份仍待核实。融资余额增加时，分别核对融资买入、偿还以及成交额。",
            "申万盈利收益率和换手率已按同行业分类排名。交易所融资数据、逆回购投放及到期量留给当班核查。",
            citations(
                (
                    "申万指数分析",
                    "https://www.swsresearch.com/institute_sw/allIndex/analysisIndex",
                ),
                (
                    "上交所融资融券统计",
                    "https://www.sse.com.cn/market/othersdata/margin/sum/",
                ),
                (
                    "央行货币政策执行报告",
                    "https://www.pbc.gov.cn/en/attachDir/2025/12/20251217.pdf",
                ),
            ),
        ),
        (
            "A股政策与行业利润",
            "一份支持产业的文件可能先改变预期，采购合同、财政拨款或企业回款随后才会出现。查发文机构、适用范围、预算、生效日期以及第一笔可核实业务。",
            "工业利润可按行业核实。统计局的规模以上工业企业与上市公司覆盖不同，月份、累计区间和利润同比需逐项对应。",
            citations(
                (
                    "国家统计局分行业利润及口径",
                    "https://www.stats.gov.cn/sj/zxfb/202611/t20261127_1965949.html",
                ),
                (
                    "上交所公司公告",
                    "https://www.sse.com.cn/disclosure/listedinfo/announcement/",
                ),
            ),
        ),
        (
            "港股资金与汇率",
            "同时查内地业务收入、美元融资环境与本地港元资金。港元拆息上升，会影响浮息借款成本。银行能否受益取决于存贷款重新定价的先后。",
            "行业概率使用滞后一个市场日期的港元一个月拆息变化。银行体系总结余、南向成交和发行人的融资结构作单独核查。",
            citations(
                (
                    "金管局联系汇率机制",
                    "https://www.hkma.gov.hk/eng/key-functions/money/linked-exchange-rate-system/how-does-the-lers-work",
                ),
                (
                    "金管局银行流动性资料",
                    "https://apidocs.hkma.gov.hk/documentation/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity/",
                ),
            ),
        ),
        (
            "互联互通和机构持仓",
            "北向是境外经互联互通买卖内地股票，南向是内地投资者经该渠道买卖港股。单边买额与卖额均可得时才能计算净买入，成交总额无法拆出方向。",
            "港交所披露安排区分南北向、盘中额度和盘后成交。北向持仓披露有自身周期。查具体日期和口径后，才与行业变化并列解读。",
            citations(
                (
                    "港交所、上交所和深交所披露安排",
                    "https://www.hkex.com.hk/News/Market-Communications/2024/2404122news?sc_lang=en",
                )
            ),
        ),
        (
            "美股通胀、利率和盈利",
            "同一次加息可能提高银行资产收益，也可能加重企业付息负担。查声明公布前市场在等什么，再看政策路径和融资成本怎样变化。",
            "行业概率使用美国10年国债收益率的前期变化。通胀数据、议息声明、记者会和会议纪要保留各自发布时间。市场预期须用公布前留存的版本。",
            citations(
                (
                    "美联储议息材料",
                    "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                ),
                (
                    "美国劳工统计局通胀发布时间",
                    "https://www.bls.gov/schedule/news_release/cpi.htm",
                ),
                (
                    "美国财政部国债收益率",
                    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates",
                ),
            ),
        ),
        (
            "日韩台产业链、韩国平准机制与国民年金",
            "美股隔夜科技股与日韩盘中行情会影响亚洲半导体风险偏好。韩国金融委员会股市稳定基金、企业价值提升计划与国民年金战略外汇对冲能迅速稳住韩股与韩元，而韩国海关前10/20天芯片出口与台积电月营收则用来核实真实算力与存储需求。",
            "严格区分韩国平准基金托底带来的纯估值反弹与存储芯片涨价扩产：前者不自动改善A股电子厂订单，后者才与A股存储、封测、面板及光模块景气同向。韩国前20天出口需剔除工作日差异，Nextrade盘前08:00报价与常规收盘分别记录。",
            citations(
                (
                    "日本交易所东证指数",
                    "https://www.jpx.co.jp/english/markets/indices/topix/",
                ),
                ("韩国金融委员会市场机制", "https://www.fsc.go.kr/eng/pr010101/83967"),
                ("韩国国民年金投资组合", "https://fund.nps.or.kr/eng/orinsm/ptflobrkdwn/getOHFD0002M0.do"),
                (
                    "韩国海关前20天初值示例",
                    "https://www.customs.go.kr/kcs/na/ntt/selectNttInfo.do?bbsId=1362&mi=2891&nttSn=10184283&nttSnUrl=5b141dccc13a13335fe32982d23af29d",
                ),
                (
                    "台积电月营收",
                    "https://investor.tsmc.com/english/monthly-revenue/2026",
                ),
            ),
        ),
        (
            "欧美汇率、监管与商品",
            "欧元或美元变动先影响哪家公司，取决于销售币种、采购币种，以及是否事先锁定汇率。能源企业还须区分产量、库存和加工价差。出口规定需看产品、目的地、最终用户和生效日期。",
            "欧洲央行参考汇率用于估值对照，成交须用实际报价。美国出口限制和油品库存按原文核查。统一给整个科技或能源板块加减分，会漏掉产业链上下游的差异。",
            citations(
                (
                    "欧洲央行参考汇率",
                    "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html",
                ),
                (
                    "美国商务部最终用途及用户规则",
                    "https://www.bis.gov/regulations/ear/744",
                ),
                (
                    "美国能源信息署每周石油数据",
                    "https://www.eia.gov/petroleum/supply/weekly/",
                ),
            ),
        ),
    ]
    return page.table(
        ("市场与问题", "为什么值得看", "这项证据怎样使用", "原始出处"), rows
    )


def businesses():
    rows = [
        (
            "A股银行 · 招商银行",
            "先比较贷款和存款重新定价的速度，再读净息差（利息收入与利息支出的差额相对生息资产的比例）、逾期贷款、为贷款损失预留的拨备和手续费收入。房地产成交改善能否变成银行利润，还要看客户偿债和实际收回金额。",
            citations(
                (
                    "招商银行业绩报告",
                    "https://www.cmbchina.com/cmbir/intro?type=report",
                ),
                (
                    "国家统计局房地产数据",
                    "https://www.stats.gov.cn/sj/zxfbhjd/202611/t20261116_1965840.html",
                ),
            ),
        ),
        (
            "A股煤炭、电力与设备",
            "用电量增加会带来发电需求。煤价变化对煤矿收入和燃煤电厂成本影响方向可能相反。再对照长协价、发电量、电价及设备订单，区分上游、发电商和设备厂。",
            citations(
                (
                    "国家能源局分产业用电量",
                    "https://www.nea.gov.cn/20261123/c7b24ed8e9f84139bfdb5dc4a37325e2/c.html",
                ),
                (
                    "统计局分行业利润",
                    "https://www.stats.gov.cn/sj/zxfb/202611/t20261127_1965949.html",
                ),
            ),
        ),
        (
            "港股金融与地产 · 汇丰",
            "查报告中的净利息收入、客户存款结构和预期信用损失。房企另看出租率、到期债务和再融资成本。两家公司的资产和负债即使都用港币计价，期限也可能相差数年。",
            citations(
                (
                    "汇丰业绩及报告",
                    "https://www.hsbc.com/investors/results-and-announcements",
                ),
                (
                    "金管局货币机制",
                    "https://www.hkma.gov.hk/eng/key-functions/money/linked-exchange-rate-system/how-does-the-lers-work",
                ),
            ),
        ),
        (
            "港股互联网 · 腾讯",
            "游戏收入、广告需求、云业务和资本开支分别影响利润。回购还要看实际回购股数、价格以及同期股份奖励，核对期末总股数才能估计每股收益变化。",
            citations(
                ("腾讯投资者业绩资料", "https://www.tencent.com/investors/"),
                (
                    "港交所披露易",
                    "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh",
                ),
            ),
        ),
        (
            "美股半导体 · 英伟达",
            "区分数据中心销售、毛利率、供应承诺和客户集中度。随后对照台积电营收以及出口许可范围。供应商收入增长也可能来自其他客户。",
            citations(
                (
                    "英伟达季度业绩",
                    "https://investor.nvidia.com/financial-info/quarterly-results/default.aspx",
                ),
                (
                    "台积电披露日历",
                    "https://investor.tsmc.com/english/financial-calendar",
                ),
                ("美国商务部出口规则", "https://www.bis.gov/regulations/ear/744"),
            ),
        ),
        (
            "美股能源、运输与银行",
            "油价上涨可能提高产油商销售单价，也可能增加航空公司燃料支出。核实产量、库存及燃料套保。银行另查放贷标准、存款成本和违约准备，通胀或油价不能代替银行的资产负债表。",
            citations(
                (
                    "美国能源信息署石油周报",
                    "https://www.eia.gov/petroleum/supply/weekly/",
                ),
                (
                    "美联储贷款官调查",
                    "https://www.federalreserve.gov/data/sloos/sloos-202610.htm",
                ),
                (
                    "美国证监会公司申报资料",
                    "https://www.sec.gov/search-filings/edgar-application-programming-interfaces",
                ),
            ),
        ),
    ]
    return page.table(("行业或公司", "下一份披露核对什么", "原始出处"), rows)


def worked_example(root, report):
    # One fixed business, chosen by its classification code and never by the size or sign of a move.
    group = next(g for g in report["groups"] if g["group"] == "shenwan")
    item = next((s for s in group["sectors"] if s["code"] == "801080"), None)
    if not item:
        return ""
    key = f"sector:a_share:shenwan:{item['code']}"
    series = next(
        r["series"] for r in sectors.trial_series(root, report) if r["key"] == key
    )
    i = next(j for j, row in enumerate(series) if row[0] == item["as_of"])
    if i < 20 or any(s is None or b is None for _, s, b in series[i - 20 : i + 1]):
        return "<p>申万电子的二十个交易日窗口有缺值，本期留待完整数据再算。</p>"
    start, p0, b0 = series[i - 20]
    end, p1, b1 = series[i]
    move = (p1 / p0 - 1) * 100
    market = (b1 / b0 - 1) * 100
    sw_url = (
        item["source_url"]
        + "?"
        + urlencode(
            {
                "start_date": start,
                "end_date": end,
                "page": 1,
                "page_size": 500,
                "index_type": "一级行业",
                "swindexcode": item["code"],
                "type": "DAY",
            }
        )
    )
    csi_url = "https://www.csindex.com.cn/csindex-home/perf/index-perf?" + urlencode(
        {
            "indexCode": group["benchmark_code"],
            "startDate": start.replace("-", ""),
            "endDate": end.replace("-", ""),
        }
    )
    return (
        f"<p>从 {page.esc(start)} 收盘到 {page.esc(end)} 收盘，申万电子从 {p0:,.2f} 点变为 {p1:,.2f} 点，涨跌幅为 {p1:,.2f} ÷ {p0:,.2f} 减 1，折合 {move:+.3f}%。同期中证全指从 {b0:,.2f} 点变为 {b1:,.2f} 点，涨跌幅为 {market:+.3f}%。两者相减，电子行业相对全市场为 {move - market:+.3f} 个百分点。这个数可以说明相对强弱，至于客户订单是否变化，还要查下一份经营披露。"
        + citations(
            ("申万电子逐日原表", sw_url),
            (
                "中证全指",
                csi_url,
            ),
        )
        + "</p>"
    )


def render(root):
    root = Path(root)
    report = json.loads((root / sectors.REPORT).read_bytes())
    long = json.loads((root / history.REPORT).read_bytes())
    covered = sum(len(g["sectors"]) for g in report["groups"])
    total = next(
        x
        for x in long["tests"]
        if (x["period"], x["target"], x["horizon"]) == ("全期", "absolute", 20)
    )
    quant = page.table(
        ("判断对象", "已经进入计算", "还需另行核查"),
        [
            (
                "大盘",
                "本地收盘涨跌、20日趋势、短期与较长波动，以及预测截点已知的海外涨跌或波动。次日方向和五个交易日区间分开计算。",
                "利率决议的意外程度、财政拨款和突发地缘消息要有公布前预期及首发时间，才能检验新增价值。",
            ),
            (
                "行业",
                f"当前共 {covered} 个本地行业篮子。按相同分类计算前一日涨幅排名、较早一段走势排名、上涨行业占比和当地利率变化。申万一级行业另加盈利收益率及换手率。",
                "盈利收益率等于正市盈率的倒数。亏损行业缺少可比的正市盈率时该项留空。市场份额、订单、库存和政策资金等业务观察列在下表。",
            ),
            (
                "个股",
                "价格、波动和相对表现按各股计算。财报只在可以核验披露时点的样本上参加试验。A股与港股采用年度盈利正负，美股部分普通股可比较每股收益与上年同期。",
                "股权稀释、回购用途、大客户变化等需读原公告。用本期和上年同期的盈利差，还需公布前的市场预期，才能判断是否意外。",
            ),
        ],
    )
    catalog = []
    for g in report["groups"]:
        catalog.append(
            "<details><summary>"
            + page.esc(g["name"])
            + f" · {len(g['sectors'])}个行业的待查经营数据</summary>"
            + page.table(
                ("行业", "下一步核查的经营指标"),
                [
                    (
                        page.esc(s["name"]),
                        page.esc(
                            "。".join(s["drivers"])
                            .replace("；", "。")
                            .replace("HIBOR", "港元银行同业拆息")
                            .replace("REIT", "房地产投资信托")
                            .replace("FFO", "扣除房产折旧及出售损益影响的营运指标")
                            .replace("FDA", "美国食品药品管理局")
                        ),
                    )
                    for s in g["sectors"]
                ],
            )
            + "</details>"
        )
    rumour = (
        "<p>例如，看到“国家队正在买银行股”的消息，先保留原帖、首次可见时间、指向的证券和数量。若银行只公告增持计划，就登记计划及有效期。收到实施公告后再登记已买数量，累计数包含首笔时要扣除重复。"
        "工商银行先披露中央汇金在2023年10月买入的首笔股份，后续公告才给出六个月内的累计数量。重建首日判断时，后一份公告仍属于未来信息。"
        + citations(
            (
                "工商银行首笔增持公告",
                "https://v.icbc.com.cn/userfiles/resources/icbcltd/download/2023/AnnounceA20231011.pdf",
            ),
            (
                "工商银行增持结果",
                "https://v.icbc.com.cn/userfiles/resources/icbcltd/download/2024/HuijinAnnounce20240412.pdf",
            ),
        )
        + "</p>"
        "<p>交易所交易基金（ETF）突然放量、股价跳涨和多家转发可能由同一条消息引起。成交盘面可以证明价格和成交量变化，买方身份要有机构或发行人披露。没有足够原始证据时，保留为待核消息。财政部门表态、监管答问和实际拨付的日期也分别记录。"
        + citations(
            (
                "证监会就汇金增持公告答问",
                "https://www.csrc.gov.cn/csrc/c100028/c7462111/content.shtml",
            ),
            (
                "美国证监会社交媒体传闻提示",
                "https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins/social-media-stock-scams",
            ),
        )
        + "</p>"
    )
    long_text = (
        f"<p>另一项检验固定采用 {page.esc(long['from'])} 至 {page.esc(long['through'])} 的美国 {long['n_sectors']} 个研究行业组合。每次预测20个交易日后是否上涨，候选方法猜对 {total['hit_pct']:.2f}%，每次都猜上涨能猜对 {total['always_positive_hit_pct']:.2f}%。这段历史说明，遇到长期上涨的市场，只读命中率容易高估方法的本领。研究组合含收益分配，本期美国行业基金按拆股校正净值观察，两组各自与本身的基准比较。"
        + citations(("达特茅斯学院行业组合编制方法", long["source_docs"][0]))
        + "</p>"
    )
    return (
        page._section(
            "driver-sources",
            "从股价回到原始证据",
            "<p>同一天，大盘上涨，仍有行业和个股下跌。读一条判断，先找它对应的证券、期限和比较基准，再核对当时已经公布的信息。下面的原始资料可以帮助判断，一项消息改变的是整个市场的资金成本，还是某家公司的收入、成本或股数。</p>"
            + quant
            + "<h3>资金、政策和海外市场从哪里看</h3>"
            + market_sources()
            + "<h3>一条传闻如何查到可验证的事件</h3>"
            + rumour
            + "<h3>同一条消息会影响哪些企业</h3>"
            + businesses()
            + "<p>下列经营指标用于跟踪各行业。要把其中一项加入行业概率，需留下连续的历史值、首次公开时间和后来的修订版本，在相同预测日期检验它是否减少误差。"
            + citations(
                (
                    "圣路易斯联储历史版本说明",
                    "https://fred.stlouisfed.org/docs/api/fred/realtime_period.html",
                ),
                (
                    "美国证监会公司财务数据说明",
                    "https://www.sec.gov/search-filings/edgar-application-programming-interfaces",
                ),
            )
            + "</p>"
            + "".join(catalog)
            + "<h3>算一遍行业相对表现，再看长期成绩</h3>"
            + worked_example(root, report)
            + long_text,
        )
        + cross_market_factors.render_accuracy_panorama()
    )
