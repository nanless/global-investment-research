"""Reader-facing evidence attached to individual securities at the issue cutoff."""

from collections import Counter, defaultdict
from html import escape
from urllib.parse import quote

if "." in __package__:
    from ..source_links import is_https_source
else:
    from source_links import is_https_source


def company_disclosures(stocks, rows, window):
    """Expose indexed documents separately from any assessment of their market effect."""
    for stock in stocks:
        key = f'{stock["market"]}:{stock["code"]}'
        row = rows.get(key, {})
        documents = []
        status = "pending"
        candidate_count = 0
        if window and row.get("status") == "checked":
            status = "checked"
            candidate_count = len(row["documents"])
            for item in row["documents"]:
                if not is_https_source(item.get("url"), published_source=True, direct=True):
                    continue
                documents.append({"title": item["title"], "at": item["at"], "url": item["url"],
                                  "precision": item["precision"], "printed_date": item.get("printed_date", "")})
        summary = "公告索引待核"
        if status == "checked":
            summary = f"索引列出 {candidate_count} 份公告" if candidate_count else "所查索引未列新公告"
        stock["company_disclosures"] = {
            "status": status, "summary": summary, "documents": documents, "candidate_count": candidate_count,
            "window": window if status == "checked" else "",
        }


def company_coverage(stocks):
    coverage = defaultdict(Counter)
    for stock in stocks:
        counts = coverage[stock["market"]]
        counts["total"] += 1
        scan = stock.get("company_disclosures", {})
        if scan.get("status") == "checked":
            counts["checked"] += 1
            counts["documented"] += bool(scan["candidate_count"])
    markets = (("a-share", "A 股"), ("hk-stock", "港股"), ("us-stock", "美股"))
    parts = [f'{label} {coverage[venue]["checked"]}/{coverage[venue]["total"]}' for venue, label in markets]
    window = next((stock["company_disclosures"]["window"] for stock in stocks
                   if stock.get("company_disclosures", {}).get("window")), "")
    scoped = f"。核查区间 {window}" if window else ""
    total = sum(counts["documented"] for counts in coverage.values())
    return (
        '<p id="company-disclosure-coverage" class="sec-sub">'
        f'官方公告索引已核对 {escape("、".join(parts))}{escape(scoped)}。共有 {total} 家在所核索引列出公告。'
        '点开公司详情可查看实际条目及公布时点。'
        ' <a href="scorecard.html#edition-coverage">本期取件记录</a></p>'
    )


def fund_benchmark_text(row):
    benchmark = (row.get("fund_assessment") or {}).get("benchmark_exposure", {})
    return benchmark.get("label") or row.get("tracking_index") or "基准凭证待核"


def fund_liquidity_text(row):
    liquidity = (row.get("fund_assessment") or {}).get("liquidity", {})
    if liquidity.get("status") == "verified":
        return f'{liquidity["day"]} 成交 {liquidity["value"]:,.2f} {liquidity["currency"]}'
    return "当日成交金额待核"


_ASSET_LABELS = {
    "stock": "个股", "index": "指数", "sector": "行业", "listed_fund": "场内基金",
    "lof": "LOF", "otc_fund": "场外基金", "commodity": "黄金与商品", "fx": "外汇",
    "fx_reference": "参考汇率", "rate": "利率", "credit": "信用利差", "liquidity_reference": "资金面",
    "reference": "市场参考", "synthetic_reference": "合成指标", "repo": "回购",
    "convertible_bond": "可转债", "reit": "REIT", "channel": "投资渠道",
    "channel_product": "渠道产品与示例",
}

_TRANSMISSION = (
    ("指数、行业和个股", "利率、财政、产业政策、财报、合同和回购",
     "指数先看成分及权重。行业核对需求、竞争和成本。公司核对收入、利润、现金流和融资，估值与风险区间各用自己的证据。"),
    ("基金、ETF 和 LOF", "持仓变化、海外收盘、汇率、申赎公告、停复牌",
     "底层收益、净值、场内成交和交易许可分开。收盘折溢价用同一估值日，盘中差异用同一时刻的参考净值。"),
    ("主权利率、信用和外汇", "央行、通胀、就业、财政供给、评级和违约",
     "依次核对公布值与事前预期、收益率曲线、风险利差、币种和期限。政策生效跟短期报价反应各有时钟。"),
    ("黄金和其他商品", "美元、实际利率、供需库存、持仓和地缘供给扰动",
     "黄金核对美元与实际利率的同时变化。原油、金属和农产品核对各自库存、交割、运输和期限结构。"),
    ("可转债、REIT 和个人渠道", "条款、强赎、租赁、分派、存款、税费和监管",
     "核对正股和信用、经营现金流、合同适用日、持有期与退出成本。各渠道按到手现金流比较。"),
)


def _source_link(url, label):
    if is_https_source(url, published_source=True, direct=True):
        return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'
    return escape(label)


def _data_summary(row):
    items = []
    if chart := row.get("kline"):
        items.append(f'行情 {chart["latest_date"]}' + ("（滞后）" if chart["marked_stale"] else ""))
    if series := row.get("official_rate_series"):
        if series.get("last_observation"):
            items.append(f'利率或汇率 {series["last_observation"]}')
    if receipts := row.get("fund_receipts"):
        if receipts["same_day_comparison_ready"]:
            items.append(f'{receipts["target_observation"]} 同日收盘及净值已核')
        elif receipts.get("latest_nav_observation"):
            items.append(f'最近记录的净值 {receipts["latest_nav_observation"]}，同日配对待核')
        else:
            items.append("同日收盘及净值待核")
    if spread := row.get("credit_observation"):
        if spread.get("available") and spread.get("observed_on"):
            items.append(f'观察日 {spread["observed_on"]}')
    if row["kind"] in {"index", "sector"}:
        for results in row["models"].values():
            for model in results:
                coverage = (model.get("evidence_assessment") or {}).get("fundamentals", {}).get("coverage", {})
                tracked = coverage.get("tracked_securities")
                if tracked:
                    items.append(f'已核财务 {coverage["securities_with_financials"]}/{tracked} 只跟踪证券')
    result = "<br>".join(escape(item) for item in items)
    if product := row.get("product_document"):
        label = f'产品公告 {product["publication_date"]}'
        result = "<br>".join(filter(None, (result, _source_link(product.get("url"), label))))
    return result or "本期暂无逐标的日期凭证"


def _news_summary(row):
    items = []
    if scan := row.get("issuer_index"):
        if scan["status"] == "checked":
            items.append(f'公司索引 {scan["candidate_documents"]} 份公告')
        else:
            items.append("公司索引待核")
    searches = row.get("targeted_news_lookups", ())
    if searches:
        returned = sum(search["status"] != "取数失败" for search in searches)
        items.append(f'定向查询返回 {returned}/{len(searches)} 次')
    lines = [escape(item) for item in items]
    for event in row.get("structured_news_exposures", ()):
        duration = "观察期 " + str(event["horizon_sessions"]) + " 个交易日"
        headline = _source_link(event.get("source_url"), event["headline"])
        role = "有本期方向资料" if event.get("direction_eligible") else "方向待核"
        lines.append(headline + " · " + escape(duration + " · " + role))
    return "<br>".join(lines) or "本期无逐标的收件记录"


def _asset_link(row):
    kind = row["kind"]
    code = quote(row["code"], safe="")
    if kind == "stock" and row.get("kline"):
        return f'screener.html#market={quote(row["venue"], safe="")}&q={code}'
    if kind == "channel":
        return f"channels/{code}.html"
    if kind == "channel_product" and row.get("channel_id"):
        return f'channels/{quote(row["channel_id"], safe="")}.html'
    if kind in {"lof", "listed_fund"} and row.get("kline"):
        return f"etfs.html#q={code}"
    if kind == "sector" and row["venue"] in {"a-share", "hk-stock", "us-stock"}:
        return f'equity-research.html#market-{row["venue"]}'
    if chart := row.get("kline"):
        return "charts.html#sym=" + quote(chart["id"], safe="")
    return ""


def _move_summary(report):
    if not report or report.get("status") != "available":
        return '<p>本期资产异动筛查资料待核。</p>'
    names = {"stock": "个股", "fund": "场内基金", "global_index": "非美指数", "rate": "利率"}
    coverage = []
    for kind, label in names.items():
        counts = report["coverage"].get(kind, {})
        eligible = counts.get("comparable", 0) + counts.get("unusual_move", 0)
        total = sum(counts.values())
        coverage.append(f"{label} {eligible}/{total}")
    alerts = []
    for item in report["alerts"]:
        unit = " 个基点" if item["move_unit"] == "bp" else "%"
        description = f'{item["name"]} {item["previous_day"]} 至 {item["observation_day"]} {item["move"]:+.2f}{unit}'
        alerts.append(f'<li>{escape(description)}</li>')
    result = (
        '<ul>' + "".join(alerts) + '</ul>' if alerts else '<p>具备同口径比较的观察中，本期未触发补查。</p>'
    )
    return (
        '<details><summary>异动补查与可比分母</summary><p>截点前有同口径实收行情且能比较历史波幅的项目为 '
        + escape("、".join(coverage)) + '。触发的价格变化需要查公告、新闻和可替代解释。</p>' + result + '</details>'
    )


def render_matrix(matrix, topic_labels, move_report=None):
    rows = matrix["assets"]
    rules = "".join(
        f'<tr><th scope="row">{escape(kind)}</th><td>{escape(news)}</td><td>{escape(impact)}</td></tr>'
        for kind, news, impact in _TRANSMISSION
    )
    kinds = sorted({r["kind"] for r in rows}, key=lambda kind: _ASSET_LABELS[kind])
    options = "".join(f'<option value="{kind}">{_ASSET_LABELS[kind]}</option>' for kind in kinds)
    contents = []
    for row in rows:
        name = escape(row["name"])
        if href := _asset_link(row):
            name = f'<a href="{escape(href, quote=True)}">{name}</a>'
        code = escape(row["code"])
        topics = "、".join(dict.fromkeys(topic_labels.get(topic, topic) for topic in row["topics"]))
        contents.append(
            f'<tr data-market="{row["kind"]}"><td>{name} <span class="sec-sub">{code}</span></td>'
            f'<td>{_ASSET_LABELS[row["kind"]]}</td><td>{escape(topics)}</td>'
            f'<td>{_news_summary(row)}</td><td>{_data_summary(row)}</td></tr>'
        )
    return (
        '<article class="factor-page"><h1>标的、新闻与数据覆盖</h1>'
        f'<p>{escape(matrix["edition_id"])} 登记 {len(rows)} 项。栏目列出各标的的新闻查找方向、已取得的标的专属记录，以及行情、净值或文件日期。'
        '市场新闻可影响多个资产，传导须经过行业、持仓、币种、期限或合同现金流逐项核对。'
        '暂缺逐标的记录时，仍可核对已经取得的其他资料。</p>'
        '<div class="factor-links"><a class="btn btn-sm" href="scorecard.html#edition-coverage">查本期取件结果</a>'
        '<a class="btn btn-sm" href="equity-accuracy.html">查股票与行业预测记录</a>'
        '<a class="btn btn-sm" href="non-equity-research.html#forward">查非股票资产预测记录</a></div>'
        '<details><summary>新闻如何影响各类资产</summary><div class="table-wrap"><table class="data-table"><thead><tr>'
        '<th>资产</th><th>优先跟踪的事件</th><th>如何核对影响</th></tr></thead><tbody>' + rules + '</tbody></table></div></details>'
        + _move_summary(move_report) +
        '<div class="factor-controls" data-filter-target="asset-news-index">'
        f'<label>资产类型 <select><option value="">全部</option>{options}</select></label>'
        '<label>名称或代码 <input type="search"></label><span role="status" aria-live="polite"></span></div>'
        '<div class="table-wrap accuracy-scroll"><table class="data-table" id="asset-news-index"><thead><tr>'
        '<th>标的</th><th>类型</th><th>查找方向</th><th>本期标的记录</th><th>行情与资料</th></tr></thead>'
        '<tbody>' + "".join(contents) + '</tbody></table></div></article>'
    )
