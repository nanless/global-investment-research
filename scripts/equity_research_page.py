"""Render the static, dated industry and forecast research page from local evidence."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html import escape
import json
from pathlib import Path
from urllib.parse import urlsplit

if __package__:
    from .gir_core.time_cst import parse_iso_aware
    from .providers import hkex_spread_event, taiwan50_reviews
    from .providers import jpx_core30_history, kospi200_reviews, nifty50_reviews, ndx_membership_history
    from . import (
        a_share_industries,
        company_event_research,
        cross_market_factors,
        forecast_research,
        market_observations,
        quarterly_filing_history,
    )
else:
    from gir_core.time_cst import parse_iso_aware
    from providers import hkex_spread_event, taiwan50_reviews
    from providers import jpx_core30_history, kospi200_reviews, nifty50_reviews, ndx_membership_history
    import a_share_industries, company_event_research, cross_market_factors, forecast_research, market_observations, quarterly_filing_history

MARKETS = {"a-share": "A股", "hk-stock": "港股", "us-stock": "美股"}
CST = timezone(timedelta(hours=8))
TOPIX_COMPOSITION = Path("equity/state/jpx_topix_composition/2026-10-30.json")


def esc(value):
    return escape(str(value), quote=True)


def link(url, label="原始来源"):
    if (
        isinstance(url, str)
        and urlsplit(url).scheme == "https"
        and urlsplit(url).hostname
    ):
        return f'<a href="{esc(url)}" rel="noreferrer">{esc(label)}</a>'
    return esc(label)


def fmt(value, unit="", *, signed=False, digits=2):
    if value is None:
        return "待核"
    return format(value, f"{'+' if signed else ''},.{digits}f") + unit


def stamp(value):
    instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        raise ValueError("研究数据缺少时区")
    return instant.astimezone(CST).strftime("%Y-%m-%d %H:%M")


def table(headings, rows):
    heads = "".join(f'<th scope="col">{esc(head)}</th>' for head in headings)
    body = "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>" for row in rows
    )
    return f'<div class="table-wrap"><table class="data-table"><thead><tr>{heads}</tr></thead><tbody>{body}</tbody></table></div>'


def _section(section_id, title, contents):
    return f'<section id="{section_id}" class="factor-section"><h2>{esc(title)}</h2>{contents}</section>'


def _sector_market(key, item):
    stats = item["dispersion"]
    observations = sorted(
        (r for r in item["sectors"] if r["change_pct"] is not None),
        key=lambda r: -r["change_pct"],
    )
    baseline = item["benchmark"]
    info = (
        f'<p>{esc(item["observation_date"])} · {esc(item["basis"])}。'
        f'{link(baseline["source_url"], baseline["name"])}当日{fmt(baseline["change_pct"], "%", signed=True)}，'
        f'行业上涨 {stats["up"]} 个、下跌 {stats["down"]} 个、持平 {stats["flat"]} 个。'
        f'当日最强与最弱相差 {fmt(stats["spread_pct"], " 个百分点")}。</p>'
    )
    if observations:
        strongest, weakest = observations[0], observations[-1]
        info += (
            f'<p>已取得数据中，{esc(strongest["name"])}领先（{fmt(strongest["change_pct"], "%", signed=True)}），'
            f'{esc(weakest["name"])}居后（{fmt(weakest["change_pct"], "%", signed=True)}）。</p>'
        )
    missing = [r["name"] for r in item["sectors"] if r["change_pct"] is None]
    if missing:
        info += "<p>暂缺可比收盘的行业：" + esc("、".join(missing)) + "。</p>"
    rows = (
        (
            link(r["source_url"], r["name"]),
            esc(r["code"]),
            fmt(r["change_pct"], "%", signed=True),
            fmt(r["relative_pct"], " 个百分点", signed=True),
        )
        for r in observations
    )
    info += table(["行业或行业基金", "代码", "单日涨跌", "相对本市场基准"], rows)
    info += (
        f'<p>近 {stats["session_count"]} 个共同交易日，行业同日有涨有跌 {stats["mixed_sessions"]} 天，'
        f'行业首尾差中位数为 {fmt(stats["median_spread_pct"], " 个百分点")}。当日覆盖 '
        f'{stats["covered"]}/{stats["total"]} 个行业。</p>'
    )
    return _section("market-" + key, MARKETS[key] + "行业表现", info)


def _sw_panel(store):
    view = a_share_industries.industry_view(store)
    rows = (
        (
            esc(r["name"]),
            fmt(r["change"], "%", signed=True),
            fmt(r["five"], "%", signed=True),
            fmt(r["twenty"], "%", signed=True),
            fmt(r["pe"]),
            fmt(r["pb"]),
            fmt(r["turnover"], "%"),
            fmt(r["share"], "%"),
            fmt(r["dividend"], "%"),
        )
        for r in view["rows"]
    )
    result = (
        f'<p>观察日 {esc(view["date"])}。共 {view["sessions"]} 个交易日。涨跌、估值、换手和成交额占比'
        f'取自申万一级行业日表，最近一次增补于北京时间 {stamp(store["vintages"][-1]["retrieved_at"])}。'
        + link(
            "https://www.swsresearch.com/institute_sw/allIndex/analysisIndex",
            "申万指数分析",
        )
        + "。</p>"
    )
    if view["missing_sessions"]:
        result += (
            f'<p>中证交易日历共 {view["exchange_sessions"]} 日，申万日表缺少 '
            + esc("、".join(view["missing_sessions"]))
            + "。回报按交易日历定位起止日；所需行情或前 20 个交易日换手不全时跳过对应检验。</p>"
        )
    result += table(
        [
            "申万一级行业",
            "单日",
            "五日",
            "二十日",
            "市盈率（倍）",
            "市净率（倍）",
            "换手率",
            "成交额占比",
            "股息率",
        ],
        rows,
    )
    score_rows = []
    comparisons = {}
    for horizon in (5, 20):
        trial = a_share_industries.evaluate(store, horizon)
        if len(trial) == 2:
            comparisons[horizon] = (
                trial["强弱、估值和换手等权"]["mean_ic"]
                - trial["20 日相对强弱"]["mean_ic"]
            )
        for name, score in trial.items():
            score_rows.append(
                (
                    f"{horizon} 日",
                    esc(name),
                    str(score["windows"]),
                    str(score["min_sectors"]),
                    fmt(score["mean_ic"], digits=3),
                    fmt(score["spread"], " 个百分点", signed=True),
                )
            )
    result += (
        "<h3>估值、换手和价格强弱有没有改善行业排序</h3><p>各交易日先按过去 20 日价格强弱排列行业，"
        "再试验加入相对自身过去 60 日的估值、相对前 20 日的换手活跃度，三项排名等权。"
        "对照两种排序与未来收益排名的相关程度，越接近正一代表排名越一致；分组差为最前及最后约两成行业的平均收益之差。"
        "两个方案共用同一可比较行业集合，跳过市盈率缺失或非正的观察。采用互不重叠的观察窗口，以信号日收盘为起点。"
        "此处用后来取得的指数日表重建历史，分组差未计实际成交、费用及股息。</p>"
    )
    result += table(
        ["期限", "排序依据", "窗口数", "每期最少行业", "平均排名相关", "前后组收益差"],
        score_rows,
    )
    if comparisons:
        impact = "，".join(
            f"{h} 日平均排名相关变化 {fmt(delta, signed=True, digits=3)}"
            for h, delta in comparisons.items()
        )
        result += (
            "<p><strong>与只看强弱相比，</strong>"
            + impact
            + "。相关接近零时，实际排序与事前排名几乎无关。</p>"
        )
    return _section("sw-industries", "A 股 31 个细分行业的估值与交易", result)


def _filters(label, target):
    return (
        f'<div class="factor-controls" data-filter-target="{target}"><label>市场 '
        '<select aria-label="筛选市场"><option value="">全部市场</option>'
        + "".join(f'<option value="{k}">{m}</option>' for k, m in MARKETS.items())
        + f'</select></label><label>{label} <input type="search" aria-label="{label}"></label>'
        '<span role="status" aria-live="polite"></span></div>'
    )


def _catalog(catalog):
    rows = []
    for r in catalog["industries"]:
        key = r["market"]
        xmf = r.get("cross_market_and_news") or "结合本行业高频价格与政策原件核查"
        rows.append(
            f'<tr data-market="{key}"><td>{MARKETS[key]}</td><td>{esc(r["industry"])}</td>'
            f'<td>{esc(r["indicators"])}</td><td>{esc(r["interpretation"])}</td>'
            f'<td>{esc(xmf)}</td></tr>'
        )
    csi_rows = catalog.get("csi_industries") or []
    total_count = len(catalog["industries"]) + len(csi_rows)
    info = (
        f"<p>按市场查询影响收入、成本或估值的业务指标与跨市场催化（共覆盖四套行业标准 {total_count} 个行业篮子）。表内列出待观察的机制；各指标的原始披露频率不同。</p>"
        + _filters("行业、指标或外盘催化", "factor-catalog")
        + '<div class="table-wrap"><table id="factor-catalog" class="data-table">'
        "<thead><tr><th>市场</th><th>行业</th><th>应观察的指标</th><th>同业为何分化</th><th>跨市场与新闻政策催化</th></tr></thead>"
        "<tbody>" + "".join(rows) + "</tbody></table></div>"
    )
    if csi_rows:
        csi_table = table(
            ["中证全指一级行业", "核心经营与供需指标", "内部结构分化机制", "跨市场与新闻政策催化"],
            [
                (
                    esc(r["industry"]),
                    esc(r["indicators"]),
                    esc(r["interpretation"]),
                    esc(r.get("cross_market_and_news") or "结合高频产销与政策原件核查"),
                )
                for r in csi_rows
            ],
        )
        info += (
            f"<details><summary>展开查看 A 股中证全指一级行业（{len(csi_rows)} 个宽口径行业篮子）驱动与跨市映射</summary>"
            + csi_table
            + "</details>"
        )
    info += (
        "<p>"
        + " · ".join(
            link(v["source_url"], v["name"])
            for v in catalog["classifications"].values()
        )
        + "</p>"
    )
    return _section("industry-drivers", "全市场 65 个行业篮子驱动查询", info)


def _companies(items):
    rows = []
    labels = {
        "issuer_evidence": "来源已核",
        "research_mapping": "研究归类",
        "unknown": "待核",
    }
    for key, r in sorted(items.items()):
        market, code = key.split(":", 1)
        profile = r.get("business_profile") or {}
        exps = "<br>".join(
            link(e.get("source_url"), e["label"])
            + "（报告期至 "
            + esc(e["period_end"])
            + "）　"
            + esc(e["detail"])
            for e in r.get("exposures", [])
        )
        rows.append(
            f'<tr data-market="{esc(market)}"><td>{MARKETS[market]}</td><td>{esc(code)}</td>'
            f'<td>{esc(r["name"])}</td><td>{esc(r.get("sector") or "待核")}</td>'
            f'<td>{link(r.get("sector_source_url"), labels.get(r.get("sector_basis"), "待核"))}'
            f'<br>{esc(r.get("sector_observed_on") or "")}</td>'
            f'<td>{esc(profile.get("detail") or "待补档案")}</td><td>{exps or "待补原件"}</td></tr>'
        )
    verified = sum(r["sector_basis"] == "issuer_evidence" for r in items.values())
    exposure_count = sum(bool(r.get("exposures")) for r in items.values())
    info = (
        f"<p>覆盖 {len(items)} 只证券，其中 {verified} 只可查行业成分原件，{exposure_count} 只有逐项核对的经营资料。"
        "研究档案是较早编写的业务描述；逐项证据栏给出能追到的原件。同一发行人在不同市场的证券分别显示。</p>"
        + _filters("公司、代码或业务", "company-exposures")
        + '<div class="table-wrap"><table class="data-table" id="company-exposures"><thead><tr>'
        "<th>市场</th><th>代码</th><th>公司</th><th>本地行业</th><th>归类依据</th><th>研究档案中的业务描述</th><th>已核业务及来源</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )
    return _section("companies", "个股行业归属与业务暴露", info)


def _evidence_guide(catalog):
    rows = [
        (
            "A股 · 政策和国家队",
            "跟踪发布、资金安排与执行。汇金增持宽基基金的公告可确认事件；单日放量只能记录成交，具体买家及各行业受益程度仍待核。",
            link(
                "https://www.csrc.gov.cn/csrc/c100028/c7462111/content.shtml",
                "证监会对汇金增持公告的答问",
            ),
        ),
        (
            "A股 · 流动性和成交",
            "分开观察央行操作、融资余额、融资买入与偿还、行业成交额占比和估值。涨停、跌停或停牌也会限制次日可成交性。",
            link(
                "https://www.sse.com.cn/market/othersdata/margin/sum/", "上交所两融口径"
            ),
        ),
        (
            "互联互通",
            "按交易方向和交易所披露字段取值。沪股通盘后成交总额不能换算出北向净流入；港股通的分向成交可另行核算。",
            link(
                "https://www.sse.com.cn/lawandrules/sselawsrules2025/global/hkexsc/c/c_20250613_10781806.shtml",
                "沪港通交易信息披露机制",
            ),
        ),
        (
            "港股 · 融资与公司收入",
            "联系汇率下看港元拆息、银行体系总结余、美元融资环境，再对照发行人收入地区、融资币种与南向成交。海外利率和内地需求可能朝相反方向变动。",
            link(
                "https://www.hkma.gov.hk/gb_chi/smart-consumers/frequently-asked-questions/banking/p/P12/",
                "香港金管局联系汇率制度",
            ),
        ),
        (
            "美股 · 折现率与盈利",
            "联储公告以美东发布时间入账。观察国债利率、美元、信用成本和财报指引，再对照等权与市值加权指数，区分少数大公司的贡献。",
            link(
                "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                "联储议息日历",
            ),
        ),
        (
            "外围 · 美国、日本、韩国",
            "开盘前只用已完成并已公布的报价。日、韩交易与A股早盘重叠，须分清前一交易日、当日盘中及当日收盘。韩国平准基金救市脉冲与芯片出口及存储合约价分化单独检验，下方给出外围信号对A股开盘和日内的不同结果。",
            link(
                "https://www.jpx.co.jp/english/equities/trading/domestic/01.html",
                "日本交易所交易时段",
            ),
        ),
        (
            "小作文及公司事件",
            "登记首次发现、原始出处、受影响证券和随后澄清。未经证实的消息只能说明市场在讨论什么；正式公告及时间决定能否进入可验证判断。",
            link(
                "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh",
                "披露易公告检索",
            ),
        ),
    ]
    families = catalog["factor_families"]
    contents = table(["适用市场", "使用方法与可见边界", "原始出处"], rows)
    contents += (
        "<details><summary>展开 14 类驱动因素，查看各市场差异和本系统覆盖</summary>"
    )
    contents += table(
        ["因素", "A股可观察什么", "港美差异及反例", "目前覆盖"],
        (
            [esc(r[k]) for k in ("name", "inputs", "differences", "coverage")]
            for r in families
        ),
    )
    contents += (
        "<p>"
        + " · ".join(link(r["url"], r["label"]) for r in catalog["factor_sources"])
        + "</p></details>"
    )
    return _section("market-drivers", "政策、流动性与外围消息怎么核对", contents)


def _events(root, events):
    def public_stamp(row):
        if not row.get("public_at"):
            return "未单独核时"
        if row.get("public_precision", "").startswith("仅日期"):
            return esc(row["published_on"]) + "（仅日期）"
        return esc(stamp(row["public_at"]))

    items = sorted(
        events, key=lambda r: datetime.fromisoformat(r["available_at"]), reverse=True
    )
    def event_row(r):
        title = link(r.get("source_url"), r["title"])
        status, evidence, detail = esc(r["status"]), esc(r["source_kind"]), esc(r["detail"])
        extras = []
        if r.get("transmission_chain"):
            extras.append("传导链：" + esc(r["transmission_chain"]))
        if r.get("sector_impacts"):
            extras.append("映射板块：" + esc("、".join(r["sector_impacts"])))
        if r.get("etf_codes"):
            extras.append("关联基金：" + esc("、".join(r["etf_codes"])))
        if r.get("falsification"):
            extras.append("证伪边界：" + esc(r["falsification"]))
        if extras:
            detail = detail + "（" + "；".join(extras) + "）"
        if (r["event_id"] == "schedule:global_dec1_pmi_euro_cpi_nvda_20261201"
                and r["source_kind"] == "原政策日历排期"
                and r.get("source_url") == "https://www.ismworld.org/"):
            title = "12 月 1 至 3 日海外数据与英伟达国会活动"
            status, evidence = "分项复核", "历史日历及事后核对的排期原件"
            detail = "。".join((
                link("https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm",
                     "美国持仓周报定于北京时间 12 月 1 日 04:30"),
                link("https://ec.europa.eu/eurostat/web/main/news/release-calendar?start=1796079600000&theme=2&type=listMonth",
                     "欧盟统计局将 11 月通胀初值排在 12 月 1 日"),
                link("https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar",
                     "美国制造业调查定于北京时间 12 月 1 日 23:00"),
                link("https://intelligence.house.gov/2026/11/17/jensen-huang-and-nvidia-agree-to-appear-before-congress/",
                     "众议院公告列明黄仁勋和总法律顾问分别于当地 1 日和 2 日接受访谈，未公布具体时刻"),
                link("https://www.banking.senate.gov/hearings/protecting-americas-ai-advantage-oversight-of-us-export-controls",
                     "参议院排期为北京时间 3 日 23:00"),
                "韩国贸易数据保留观察窗口，具体时刻待核",
            )) + "。"
        market_names = {**MARKETS, "gold": "黄金", "rates-bonds-core": "债券与利率",
                        "non-us-global-satellite": "非美海外市场", "kr-stock": "韩国股市",
                        "jp-stock": "日本股市", "tw-stock": "中国台湾股市", "eu-stock": "欧元区股市"}
        return (
            esc(stamp(r["available_at"])),
            public_stamp(r),
            title, status, evidence, detail,
            "、".join(esc(market_names.get(m.replace("_", "-"), m)) for m in r.get("markets", [])),
        )

    rows = (event_row(r) for r in items)
    timeline = []
    for event in items:
        if event["source_kind"] != "研究员核查原件":
            continue
        versions = company_event_research.record_history(
            root, event["event_id"], kind="event", clock="public"
        )
        if len(versions) < 2:
            continue
        entries = []
        for version in versions:
            source_day = version.get("published_on") or version["available_at"][:10]
            entries.append(
                "<li>"
                + esc(source_day)
                + " · "
                + esc(version["status"])
                + "　"
                + link(version["source_url"], version["title"])
                + "。"
                + esc(version["detail"])
                + "</li>"
            )
        timeline.append(
            "<details><summary>"
            + esc(event["title"])
            + "</summary><ol>"
            + "".join(entries)
            + "</ol></details>"
        )
    revisions = "<h3>同一事件的前后原件</h3>" + "".join(timeline) if timeline else ""
    events_tbl = table(
        [
            "项目可见（北京）",
            "来源公开（北京）",
            "事项与来源",
            "状态",
            "证据类型",
            "原文摘录或核实内容",
            "影响市场",
        ],
        rows,
    ).replace('<table class="data-table">', '<table id="event-records" class="data-table">', 1)
    events_filter = (
        '<div class="factor-controls" data-filter-target="event-records">'
        '<label>关键词 <input type="search" aria-label="筛选事件记录" placeholder="输入事件、板块、基金代码或市场…"></label>'
        '<span role="status" aria-live="polite"></span></div>'
    )
    return _section(
        "events",
        "事件核实与可见时间",
        "<p>同一事件随原始消息、正式确认或澄清更新。下表按项目实际可见时间排列。已排期只说明知道事件时间，公布值须另记。日历摘录保留原作者推断，专项核查记录会指出可由原件确认的事实。只知公告日期的记录按保守可见时刻回放。</p>"
        + revisions
        + events_filter
        + events_tbl,
    )


def _forecasts(report):
    def names(market):
        return MARKETS.get(market.replace("_", "-"), market)

    labels = {
        "idx_sh000300": "沪深300",
        "cn_pmi_new_order": "制造业新订单",
        "idx_hkHSI": "恒生指数",
        "idx_hkHSTECH": "恒生科技",
        "idx_SPX": "标普500",
        "hsi_finance_change": "恒生金融分类涨幅",
        "rate_US10Y": "十年期美债收益率",
    }

    def rule_text(rule):
        if "low" in rule and "high" in rule:
            return f'{fmt(rule["low"])} 至 {fmt(rule["high"])} 点'

        def condition(c):
            name = labels.get(c["series"], c["series"])
            return f'{esc(name)} {esc(c["op"])} {fmt(c["threshold"])}{esc(c.get("unit",""))}'

        if rule["type"] == "probability":
            return (
                condition(rule)
                + "；试验 "
                + fmt(rule["probability"] * 100, "%")
                + "，基准 "
                + fmt(rule["baseline_probability"] * 100, "%")
            )
        if rule.get("criteria"):
            return " 且 ".join(condition(c) for c in rule["criteria"])
        return esc(rule.get("description") or "见事前登记")

    rows = []
    for r in report["forecasts"]:
        observed = "；".join(
            link(o.get("source_url"), labels.get(o["series"], o["series"]))
            + " "
            + fmt(o["value"])
            + esc(o.get("unit", ""))
            for o in r["observations"]
        )
        mode = "历史原稿" if r["entry_mode"] == "archived" else "内部事前登记"
        rows.append(
            (
                esc(stamp(r["issued_at"])),
                esc(names(r["market"])),
                link(r.get("evidence_url"), r["label"]),
                f'{mode} · 第 {r["version"]} 版',
                rule_text(r["rule"]),
                esc(stamp(r["expires_at"])),
                observed or "待取到期值",
                esc(r["verdict"]),
            )
        )
    information = (
        f'<p>截至北京时间 {esc(stamp(report["as_of"]))}。已登记 {report["n_first"]} 个独立判断、'
        f'{report["n_versions"]} 个版本。首发和后续修订分别结算；同一个目标的多次修订只算一个独立判断。'
        "历史原稿按可核的公开时刻回查，内部前瞻试验按实际登记时间起算。独立二元概率到期后以预测概率与实际结果（0 或 1）的差的平方计分，越低越好。</p>"
        + table(
            [
                "发布或内部登记（北京）",
                "市场",
                "事前判断",
                "版本",
                "预测区间或判据",
                "到期时间（北京）",
                "实测值",
                "结算",
            ],
            rows,
        )
    )
    runs = (
        (
            esc(names(r["market"])),
            esc(r["target"]),
            esc(r["model"]),
            esc(r["benchmark"]),
            esc(r["start"]) + " 至 " + esc(r["end"]),
            str(r["n_test"]),
            esc(r["metric"]),
            fmt(r["model_error"], digits=4),
            fmt(r["baseline_error"], digits=4),
            fmt(r["skill_pct"], "%", signed=True),
        )
        for r in report["walk_forward"]
    )
    information += (
        "<h3>按时间向前检验</h3><p>每次估计只使用预测截点以前的样本。"
        "误差改进为正表示相对基准误差下降。历史试算与当时已公开的预测分别列示。</p>"
        + table(
            [
                "市场",
                "预测对象",
                "方法",
                "简单基准",
                "测试区间",
                "样本",
                "误差指标",
                "方法误差",
                "基准误差",
                "误差改进",
            ],
            runs,
        )
    )
    clocks = {}
    for trial in report["walk_forward"]:
        if trial.get("signal_symbol") and trial.get("clock_sources"):
            clocks.setdefault(trial["signal_symbol"], trial)
    if clocks:
        info_rows = []
        for trial in clocks.values():
            links = " · ".join(
                link(url, "交易时段" if i < 2 else "特别时段公告")
                for i, url in enumerate(trial["clock_sources"])
            )
            info_rows.append((esc(trial["model"]), esc(trial["timing_note"]), links))
        information += "<h3>日韩市场的时间如何对齐</h3>" + table(
            ["信号", "可得窗口与限制", "核对时段"], info_rows
        )
        for trial in report["walk_forward"]:
            if not trial.get("signal_symbol") or not trial.get("samples"):
                continue
            sample_rows = []
            for sample in trial["samples"]:
                predicted = sample["prediction_pct"]
                benchmark = sample["baseline_pct"]
                sample_rows.append(
                    (
                        esc(sample["target_date"]),
                        esc(stamp(sample["foreign_close_cst"])),
                        str(sample["close_to_cutoff_minutes"]),
                        fmt(sample["close_to_next_open_minutes"] / 60),
                        fmt(sample["feature_pct"], "%", signed=True),
                        fmt(sample["actual_excess_pct"], "%", signed=True),
                        (
                            "训练期"
                            if predicted is None
                            else fmt(predicted, "%", signed=True)
                        ),
                        (
                            "训练期"
                            if benchmark is None
                            else fmt(benchmark, "%", signed=True)
                        ),
                    )
                )
            information += (
                '<details class="sample-table"><summary>'
                + esc(trial["model"])
                + " · "
                + esc(trial["target"])
                + "（逐日）</summary>"
                + table(
                    [
                        "A股目标日",
                        "外市收盘（北京）",
                        "早于前一A股收盘（分钟）",
                        "距目标开盘（小时）",
                        "外市涨跌",
                        "实际相对收益",
                        "事前模型值",
                        "同期基准",
                    ],
                    sample_rows,
                )
                + "</details>"
            )
    stability = []
    for row in report["walk_forward"]:
        halves = row.get("subperiods") or []
        if len(halves) != 2:
            continue
        interval = row.get("block_skill_interval_pct")
        band = (
            "样本不足"
            if not interval
            else " 至 ".join(fmt(value, "%", signed=True) for value in interval)
        )
        stability.append(
            (
                esc(names(row["market"])),
                esc(row["target"]),
                fmt(halves[0]["skill_pct"], "%", signed=True),
                fmt(halves[1]["skill_pct"], "%", signed=True),
                band,
            )
        )
    if stability:
        information += (
            "<details><summary>分前后时段和连续交易日重采样，优势是否稳定</summary>"
            "<p>前后两段各取约一半测试时点。重采样保留相邻日期成组出现的结构。"
            "此区间描述这批历史误差的波动；模型和比较对象均在本次研究中选定。</p>"
            + table(
                ["市场", "预测对象", "前半误差改进", "后半误差改进", "重采样区间"],
                stability,
            )
            + "</details>"
        )
    return _section("forecasts", "预测逐项结算与对照", information)


def latest_observations(root, edition_snapshot):
    def order(item):
        return tuple(
            datetime.fromisoformat(item[k]) for k in ("as_of_cst", "retrieved_at")
        )

    latest = edition_snapshot
    for path in sorted((root / market_observations.ARCHIVE).glob("*.json")):
        candidate = json.loads(path.read_bytes())
        if order(candidate) > order(latest):
            latest = candidate
    market_observations.verify_snapshot(latest)
    return latest


def _trend_panel(snapshot):
    names = {
        "sse_200w": "上证指数",
        "csi300_200w": "沪深300",
        "hsi_200d": "恒生指数",
        "hstech_200d": "恒生科技",
        "sp500_200d": "标普500",
    }
    rows = []
    for key, row in snapshot["moving_averages"].items():
        if row.get("value") is None:
            continue
        rows.append(
            (
                link(row["source_url"], names.get(key, row["code"])),
                esc(row["observation_date"]),
                fmt(row["close"]),
                str(row["count"]) + (" 周" if row["frequency"] == "weekly" else " 日"),
                fmt(row["value"]),
                fmt(row["gap_pct"], "%", signed=True),
            )
        )
    return _section(
        "trends",
        "长期均线复算",
        "<p>以最近一期报告所对应的交易日复算。日线按每日收盘等权，周线每周取最后一个交易日。"
        "均线随行情更新；报告另设的固定风险阈值有独立用途。来源后续补录的时间为北京时间 "
        + stamp(snapshot["retrieved_at"])
        + "。</p>"
        + table(["指数", "交易日", "收盘", "窗口", "均线", "收盘高于或低于均线"], rows),
    )


SECTOR_DRIVERS_V2_CUTOVER = "2026-12-17_0000"


def load_sector_driver_catalog(root: Path, *, edition_id: str | None = None) -> dict:
    v1_path = root / "equity/state/sector_drivers.json"
    v2_path = root / "equity/state/sector_drivers_v2.json"
    use_v2 = (
        v2_path.is_file()
        and (edition_id is None or str(edition_id)[:15] >= SECTOR_DRIVERS_V2_CUTOVER)
    )
    if use_v2:
        return json.loads(v2_path.read_text(encoding="utf-8"))
    sealed = json.loads(v1_path.read_text(encoding="utf-8"))
    catalog = root / "equity/sector_driver_catalog.json"
    # A historical edition can have a sealed three-market input and a newer editorial catalog.
    if not sealed.get("csi_industries") and catalog.is_file():
        return json.loads(catalog.read_text(encoding="utf-8"))
    return sealed


def historical_index_reviews(root):
    """Show counts and dated source receipts. Licensed constituent files stay outside the site."""
    rows = []

    def add(name, publication, bound, effective, added, removed, received, links):
        rows.append((esc(name), esc(publication), esc(bound), esc(effective),
                     str(added), str(removed), esc(datetime.fromisoformat(received).astimezone(CST).isoformat()),
                     " · ".join(link(url, label) for url, label in links)))

    jpx = root / jpx_core30_history.MANIFEST
    if jpx.is_file():
        doc = json.loads(jpx.read_bytes())
        jpx_core30_history.verify_manifest(doc)
        for r in doc["reviews"]:
            notice, attachment = r["notice"], r["attachment"]
            received = max((notice["received_at"], attachment["received_at"]), key=datetime.fromisoformat)
            add("日本 TOPIX Core30 年度调整", r["published_date"], r["public_by"], r["effective_session"],
                r["added_count"], r["removed_count"], received,
                [(notice["url"], "JPX 公告"), (attachment["url"], "调整附件")])
    korea = root / kospi200_reviews.MANIFEST
    if korea.is_file():
        doc = json.loads(korea.read_bytes())
        kospi200_reviews.verify_manifest(doc)
        for r in doc["reviews"]:
            notice, attachment = r["notice"], r["attachment"]
            received = max((notice["received_at"], attachment["received_at"]), key=datetime.fromisoformat)
            add("韩国 KOSPI 200 定期调整", r["published_date"], r["public_by"],
                "公告计划 " + r["effective_session"] + " 生效", r["added_count"], r["removed_count"], received,
                [(notice["url"], "KRX 公告（KIF 存档）")])
    taiwan = root / taiwan50_reviews.MANIFEST
    taiwan_scope = ""
    if taiwan.is_file():
        doc = json.loads(taiwan.read_bytes())
        taiwan50_reviews.verify_manifest(doc)
        for r in doc["reviews"]:
            effective = f"公告列明 {r['implementation_close_session']} 盘后实施，{r['effective_session']} 起生效"
            add("台湾 50 定期审议", r["published_at"], r["published_at"], effective,
                r["added_count"], r["removed_count"], r["notice"]["received_at"],
                [(r["notice"]["url"], "TIP 公告（台交所受托机构）")])
        taiwan_scope = (
            "<p>台湾 50 按台北时区显示公告和实施日，以上两期为定期调入调出。"
            "发行量加权股价指数（TAIEX）、连续成份及权重须按各自范围和授权另核。</p>"
        )
    india = root / nifty50_reviews.FILE
    if india.is_file():
        doc = json.loads(india.read_bytes())
        nifty50_reviews.verify(doc)
        for r in doc["reviews"]:
            effective = r["implementation_close_session"] + " 收盘实施，" + r["effective_session"] + " 生效"
            add("印度 NIFTY 50 半年度审议", r["published_date"], r["public_by"], effective,
                r["added_count"], r["removed_count"], r["received_at"], [(r["url"], "NSE Indices 公告")])
    if (root / ndx_membership_history.STORE / "releases.json").is_file():
        for r in ndx_membership_history.verify(root)["records"]:
            o = r["observation"]
            add("美国 Nasdaq-100 年度调整", o["published_at"], o["public_by"], o["effective_session"] + " 开盘前",
                len(o["added"]), len(o["removed"]), r["received_at"], [(r["source_url"], "Nasdaq 公告")])
    if not rows:
        return ""
    return _section("index-review-history", "全球指数历次定期审议", (
        f"<p>本表收录 {len(rows)} 条审议公告版本。调入及调出按指数提供方在该次公告中列出的证券计数；"
        "数值为零表示公告明确确认该次无变更。完整成份、权重及两次定期审议之间的临时调整需要逐日期核实。</p>"
        "<p>仅公布当地日期时，历史回放从该日结束后使用该资料。精确到时刻的公告保留原时区。"
        "项目实际收件时间另列，北京时间显示；如有公告与附件，取两者收齐时刻。</p>"
        + taiwan_scope
        + table(("指数及审议类型", "公告日期或时刻（当地）", "历史回放可用起点（当地）",
                 "实施或生效交易日（当地）", "调入", "调出", "项目收齐时刻（北京）", "官方出处"), rows)
    ))


def topix_composition_summary(root):
    path = root / TOPIX_COMPOSITION
    if not path.is_file():
        return ""
    doc = json.loads(path.read_bytes())
    summary, difference, sources = doc["summary"], doc["reconciliation"], doc["sources"]
    announced = date.fromisoformat(summary["announcement_published_on"])
    observed = date.fromisoformat(summary["effective_and_weight_observation_date"])
    decision = date.fromisoformat(difference["announced_on"])
    delisted = date.fromisoformat(difference["delisted_on"])
    planned, actual = summary["announcement_member_count"], summary["actual_member_count"]
    total = Decimal(summary["published_weight_total_percent"])
    if (doc["schema_version"] != 1 or doc["index"] != "TOPIX" or observed.isoformat() != path.stem
            or not announced < decision <= delisted < observed
            or type(planned) is not int or type(actual) is not int or actual <= 0 or planned - actual != 1
            or not total.is_finite() or abs(total - 100) > Decimal("0.00005") * actual
            or set(sources) != {"announcement", "weight", "delisting_decision", "delisting_confirmed"}):
        raise ValueError("TOPIX 单日摘要与已核对口径不符")
    receipts = {key: parse_iso_aware(source["received_at"]) for key, source in sources.items()}
    jst = jpx_core30_history.JST
    lower_bound = parse_iso_aware(doc["weight_next_month_update_not_before"]).astimezone(jst)
    if (doc["weight_first_publication_time"] is not None or not observed < lower_bound.date()
            or lower_bound > receipts["weight"]
            or receipts["announcement"].astimezone(jst).date() < announced
            or receipts["delisting_decision"].astimezone(jst).date() < decision
            or receipts["delisting_confirmed"].astimezone(jst).date() < delisted):
        raise ValueError("TOPIX 公布与收件时点不符")
    weight_receipt = receipts["weight"].astimezone(CST).isoformat()
    all_received = max(receipts.values()).astimezone(CST).isoformat()
    links = [
        link(jpx_core30_history.SOURCES["2026"][0], "JPX 定期调整公告"),
        link("https://www.jpx.co.jp/english/markets/indices/topix/", "JPX 权重更新说明"),
        link(sources["delisting_decision"]["url"], "JPX 退市决定"),
    ]
    return _section("topix-composition", "TOPIX 主指数单日成分核对", (
        f"<p>{observed} 月末权重表实载 {actual} 个成分，{announced} 的调整公告拟纳入 {planned} 个。"
        f"两份原件的唯一差异是证券 {esc(difference['stock_code'])}，JPX 于 {decision} 公告其在 {delisted} 退市。"
        f"权重表公布值相加为 {total:.4f}%，按原表四位小数计算。</p>"
        f"<p>该月末权重按规则最早于 {esc(lower_bound.isoformat())} 更新，首发时刻未证实。"
        f"项目收到权重表的北京时间为 {esc(weight_receipt)}，四份原件收齐时刻为 {esc(all_received)}。"
        "核对范围为所列单日，连续历史成分和权重需另有逐期资料。</p>"
        + "<p>" + " · ".join(links) + "</p>"
    ))


def hkex_spread_evidence(root):
    archive = hkex_spread_event
    if not (root / archive.MANIFEST).is_file():
        return ""
    doc = archive.load(root)
    events = doc["event_records"]
    if not events:
        return ""
    latest_public = max(parse_iso_aware(event["published_at"]) for event in events)
    latest = archive.public_case_as_of(doc, latest_public.isoformat())
    sources = {row["id"]: row for row in doc["sources"]}
    stages = {"proposed": "暂定", "scheduled": "公告计划", "delayed": "延期", "effective": "事后确认"}
    dates = (
        ("withdrawn_scheduled_date", "撤下的目标"),
        ("scheduled_date", "公告目标"),
        ("test_date", "测试日"),
        ("implemented_date", "确认的实施日"),
        ("completion_confirmed_by", "确认日"),
    )
    sections = []
    for stream, label in (
        (archive.CASH, "现金证券最小报价单位"),
        (archive.DMR, "股票期权每日市场报告显示"),
    ):
        rows = []
        for event in events:
            if event["event_id"] != stream:
                continue
            source = sources[event["source_id"]]
            timeline = " · ".join(f"{name} {event['facts'][key]}" for key, name in dates
                                  if event["facts"].get(key))
            public_at = archive.public_bound(source["disclosed_date"]).isoformat()
            received_at = parse_iso_aware(source["received_at"]).astimezone(archive.SEHK).isoformat()
            rows.append((
                esc(source["disclosed_date"]), esc(public_at), esc(stages[event["status"]]),
                esc(event["summary"]), esc(timeline or "—"), esc(received_at),
                link(source["url"], source["official_ref"]),
            ))
        if rows:
            sections.append(
                f"<details><summary>{label}</summary>"
                + table(("公告日（香港）", "公开重建起点（香港）", "该版状态", "公告内容",
                         "目标、测试或确证日期", "项目收件（香港）", "港交所原件"), rows)
                + "</details>"
            )

    cash = latest.get(archive.CASH, {})
    facts = cash.get("facts", {})
    band = facts.get("tick_band_hkd")
    eligible = facts.get("eligible_examples")
    excluded = facts.get("excluded_examples")
    if cash.get("status") == "effective" and band and eligible and excluded:
        products = {
            "equity": "股票", "reit": "房托", "equity_warrant": "股本权证",
            "etp": "交易所买卖产品（ETP）", "debt": "债券",
            "exchange_traded_option": "交易所买卖期权", "structured_product": "结构性产品",
        }
        supported = "、".join(products[item] for item in eligible)
        outside = "、".join(products[item] for item in excluded)
        source_links = " · ".join(link(sources[key]["url"], sources[key]["official_ref"])
                                  for key in cash.get("supporting_source_ids", ()))
        sections.append(
            f"<p>确证范围为适用的港元报价{supported}。价格大于 {esc(band['lower_exclusive_hkd'])} 港元"
            f"且不超过 {esc(band['upper_inclusive_hkd'])} 港元时，最小报价单位由 "
            f"{esc(band['old_hkd'])} 改为 {esc(band['new_hkd'])} 港元。"
            f"该档调整排除{outside}。 {source_links}</p>"
        )
    report = latest.get(archive.DMR, {})
    display = report.get("facts", {})
    if (report.get("status") == "effective" and display.get("contract_quote_rules_change") is False
            and type(display.get("old_decimals")) is int and type(display.get("new_decimals")) is int):
        sections.append(
            f"<p>指定股票期权每日市场报告把标的证券收市价的显示精度从 {display['old_decimals']} 位小数"
            f"改为 {display['new_decimals']} 位小数。股票期货和期权合约的报单及成交价规则沿用原口径。</p>"
        )
    return _section("hkex-spread-evidence", "港交所报价单位与期权报表变更", (
        "<p>公告只给出香港日期，公开重建从次日零点采用该版内容。"
        "项目实际收件另列，用来核对何时取得这些原件。</p>"
        + "".join(sections)
        + "<p>本案例核对报价步长和报表显示。衡量实际买卖价差、交易成本或价格方向，仍需可比盘口和成交数据。</p>"
    ))


def render(
    root: Path, observations: dict, companies, events, forecasts, edition_snapshot
):
    sector_store = load_sector_driver_catalog(root)
    sw_store = json.loads((root / a_share_industries.FILE).read_text())
    a_share_industries.validate(sw_store)
    if Counter(r["market"] for r in sector_store["industries"]) != {
        "a-share": 31,
        "hk-stock": 12,
        "us-stock": 11,
    }:
        raise ValueError("三市行业驱动不完整")
    for market in MARKETS:
        rows = [r for r in sector_store["industries"] if r["market"] == market]
        if len({r["industry"] for r in rows}) != len(rows):
            raise ValueError("行业驱动重复")
    csi_rows = sector_store.get("csi_industries") or []
    if csi_rows and (
        len(csi_rows) != 11
        or len({r["industry"] for r in csi_rows}) != 11
    ):
        raise ValueError("中证一级行业驱动不完整或重复")
    markets = observations["markets"]
    parts = [
        '<article class="factor-page"><h1>行业、个股与预测检验</h1>',
        f'<p>三市可比收盘按各表所列交易日取值。行业历史于北京时间 {stamp(observations["retrieved_at"])} 复核。'
        "该时间与当期报告首次发布的时间分别记录。</p>",
        '<nav class="factor-links" aria-label="研究栏目">',
    ]
    targets = [("market-" + key, name) for key, name in MARKETS.items()]
    index_history = historical_index_reviews(root)
    if index_history:
        targets.append(("index-review-history", "指数调整历史"))
    topix_composition = topix_composition_summary(root)
    if topix_composition:
        targets.append(("topix-composition", "TOPIX 成分核对"))
    hkex_spread = hkex_spread_evidence(root)
    if hkex_spread:
        targets.append(("hkex-spread-evidence", "港交所规则变更"))
    if (root / quarterly_filing_history.FILE).is_file():
        targets.append(("quarterly-disclosures", "季度财报版本"))
    targets += [
        ("market-drivers", "政策与资金"),
        ("global-transmission", "全球跨市传导"),
        ("trends", "长期均线"),
        ("sw-industries", "A股细分行业"),
        ("industry-drivers", "65行业驱动"),
        ("companies", "公司业务"),
        ("events", "政策与事件"),
        ("forecasts", "预测检验"),
    ]
    parts.append(
        "".join(
            f'<a class="btn btn-sm" href="#{key}">{name}</a>' for key, name in targets
        )
        + '<a class="btn btn-sm" href="equity-accuracy.html">查看逐股与行业的准确度</a></nav>'
    )
    sector_trials = [
        r
        for r in forecasts["walk_forward"]
        if "行业相对本地宽基" in r["target"] and r["skill_pct"] is not None
    ]
    if sector_trials:
        wins = sum(r["skill_pct"] > 0 for r in sector_trials)
        parts.append(
            f"<p><strong>本次检验。</strong>过去 20 日的行业强弱用于预测未来 5 日和 20 日的相对收益，"
            f"三市共 {len(sector_trials)} 组，同期误差低于各行业历史均值的有 {wins} 组。"
            "下表同时给出市场和行业表现，方便核对指数涨跌代表了哪些证券。</p>"
        )
    for key in MARKETS:
        parts.append(_sector_market(key, markets[key.replace("-", "_")]))
    parts.extend(
        [
            _trend_panel(edition_snapshot),
            _sw_panel(sw_store),
            _evidence_guide(sector_store),
            cross_market_factors.render_research_overview(),
            _catalog(sector_store),
            _companies(companies),
            quarterly_filing_history.render(root),
            index_history,
            topix_composition,
            _events(root, events),
            hkex_spread,
            _forecasts(forecasts),
            "</article>",
        ]
    )
    return "".join(parts)


def render_from_state(root, edition_snapshot=None):
    if edition_snapshot is None:
        edition_snapshot = json.loads(
            (root / market_observations.OBSERVATIONS).read_bytes()
        )
    company_event_research.validate(root)
    forecasts = forecast_research.verify_saved_summary(root)
    return render(
        root,
        latest_observations(root, edition_snapshot),
        company_event_research.company_view(root),
        company_event_research.event_view(root),
        forecasts,
        edition_snapshot,
    )
