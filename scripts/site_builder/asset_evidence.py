"""Reader-facing evidence attached to individual securities at the issue cutoff."""

from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from math import isfinite
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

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


def add_later_financials(stocks, root, formal_cutoff, review_cutoff):
    if not review_cutoff:
        return
    if "." in __package__:
        from ..models_v2 import equity_financial_evidence as financials
    else:
        from models_v2 import equity_financial_evidence as financials
    document = financials.read_releases(root)
    if not document:
        return
    stocks_by_key = {f'{stock["market"]}:{stock["code"]}': stock for stock in stocks}
    for market in ("a-share", "hk-stock", "us-stock"):
        original = financials.select_releases(document, market, formal_cutoff)
        reviewed = financials.select_releases(document, market, review_cutoff)
        for key, (latest, _) in reviewed.items():
            if key in stocks_by_key and (key not in original or latest != original[key][0]):
                stocks_by_key[key]["later_fundamentals"] = financials.fundamental_assessment(latest)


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


_MODEL_NAMES = {
    "ashare": "A 股估值与风险", "hk": "港股估值与风险", "us": "美股估值与风险",
    "global_satellite": "非美市场评估", "commodity": "贵金属与商品评估",
    "fixed_income": "固收及产品评估", "channels": "渠道与合同评估",
}
_CREDIT_METHODS = {
    "layer1_sovereign_curves": "当天可得收益率和公允收益率比较，分期限模拟回归与利率冲击",
    "layer2_credit_spreads": "按期限模拟信用利差向历史中枢回归及事件影响",
    "layer2_credit_spreads/onshore_credit_etf_ols": "用历史行情估计对利率和信用利差的敏感度",
}


def _audit_details(row):
    if not row:
        return "核对记录待生成"
    sources = row["source_checks"]
    chart = sources.get("price_history") or {}
    lines = []
    if day := chart.get("latest_closed_cash_day"):
        provider = chart.get("provider") or "已收行情"
        lines.append(f'<p>本期截点可见的现金收盘 {escape(day)} · {escape(provider)}</p>')
    if chart.get("active_chart_after_cutoff"):
        lines.append('<p>当前行情图在正文截点后收到。行情图各自标明报价时间。</p>')
    for kind, label in (("fund_close", "收盘"), ("fund_nav", "净值")):
        for receipt in sources.get(kind, {}).get("receipts", ()):
            received = receipt.get("received_at")
            text = f'{label}出处' + (f' · 收到 {received}' if received else '')
            lines.append('<p>' + _source_link(receipt.get("url"), text) + '</p>')
    direction_events = sources["news"].get("eligible_direction_events", ())
    lines.append(f'<p>本期可接入方向模型的已核事件 {len(direction_events)} 件。</p>')
    attempted = len(sources["news"].get("topic_routes_with_attempts", ()))
    if attempted:
        lines.append(f'<p>相关主题有 {attempted} 个来源留下本期收件记录。 <a href="#asset-source-directory">逐项核对主题来源</a></p>')
    for model in row["model_rows"]:
        name = _MODEL_NAMES.get(model.get("engine"), "标的模型")
        method = _CREDIT_METHODS.get(model.get("table"), model.get("valuation_method"))
        method = method if isinstance(method, str) else "本行的详细估值公式待核"
        lines.append(f'<h4>{escape(name)}</h4><p>{escape(method)}</p>')
        factors = [item.get("name_zh") for item in model.get("reported_factor_contributions", ()) if item.get("name_zh")]
        if factors:
            lines.append('<p>模型报告的主要因子 · ' + escape("、".join(factors)) + '</p>')
        results = []
        for horizon, cone in model.get("forecast_differences", {}).items():
            delta = cone.get("delta", {}).get("median_pct")
            if type(delta) in (int, float) and isfinite(delta):
                label = f'{horizon[:-1]} 日' if horizon.endswith("d") and horizon[:-1].isdigit() else horizon
                results.append(f'{label} {delta:+.2f} 个百分点')
        if results:
            price_state = (model.get("evidence_assessment") or {}).get("price_evidence", {})
            if price_state.get("risk_status") in {"stale", "unavailable", "future", "missing"}:
                date_label = price_state.get("risk_history_through")
                prefix = f'历史样本截至 {date_label} 的复算' if date_label else "已归档样本复算"
            else:
                prefix = "区间中位数"
            lines.append(f'<p>{escape(prefix)} · 全部模型调整相对纯价格基准的变化 · '
                         + escape("、".join(results)) + '</p>')
    trials = row["registered_trials"]
    scored = sum(item["status"] == "scored" for item in trials)
    if trials:
        lines.append(f'<p>有 {len(trials)} 条同标的登记，其中 {scored} 条已按各自期限计分。</p>')
    else:
        lines.append('<p>同标的的正式预测登记待补。</p>')
    return '<details><summary>查看本期模型与数据</summary>' + "".join(lines) + '</details>'


def _late_checks(row, receipts):
    if not row:
        return ""

    def source(key):
        receipt = receipts[key]
        at = datetime.fromisoformat(receipt["received_at"]).astimezone(ZoneInfo("Asia/Shanghai"))
        return _source_link(receipt["url"], f'来源 · {at:%m-%d %H:%M:%S} 收到')

    parts = []
    for price in row["prices"]:
        info = f'{price["date"]} 收盘 {price["close"]:,.4f}'.rstrip("0").rstrip(".")
        info += f' {price["currency"]}，成交 {price["shares_traded"]:,} 股。'
        parts.append(f'<li>{escape(info)} {source(price["receipt"])}</li>')
        if price.get("entitlement_status") == "listed" and price.get("entitlement"):
            parts.append(f'<li>{escape(price["date"])} 交易所除权资料 · {escape(price["entitlement"])}</li>')
    prices = row["prices"]
    if len(prices) == 2 and (reference := prices[1].get("previous_close_printed")) not in (None, prices[0]["close"]):
        parts.append(f'<li>交易所次日比较参考价 {reference:g}，按除权资料单独复核。</li>')
    for entry in row.get("news_index", ()):
        if entry.get("provider") == "HKEX":
            label = "港交所公告索引"
        else:
            label = "公开公告目录线索，发布时间待核"
        amount = entry["candidate_count"]
        parts.append(f'<li>{label} {amount} 条。 {source(entry["receipt"])}</li>')
    if cash := row.get("cash_actions"):
        for item in cash.get("records") or ():
            label = f'{item["ex_date"]} 每股现金分派 {item["cash_per_share"]:g}'
            parts.append(f'<li>{escape(label)} {source(cash["receipt"])}</li>')
        if cash.get("status") == "source_data_unavailable":
            parts.append('<li>当前来源的逐股现金分派记录待核。</li>')
    return '<details><summary>正文截点后的核查</summary><ul>' + "".join(parts) + '</ul></details>'


def _source_directory(matrix, topic_labels, receipts):
    rows = []
    for name, route in matrix["news_source_routes"].items():
        source = route["url"]
        provider = urlsplit(source).hostname or name
        received = receipts.get(name) or ()
        last = received[-1] if received else {}
        result = last.get("state") or "本期未见取件记录"
        timing = last.get("batch_received_at") or ""
        topics = "、".join(topic_labels.get(topic, topic) for topic in route["topics"])
        provenance = "官方发布或披露入口" if route.get("declared_official") else "资料或线索入口"
        rows.append('<tr><td>' + _source_link(source, provider) + f'<br>{provenance}</td><td>{escape(topics)}</td>'
                    f'<td>{escape(result)}<br>{escape(timing)}</td></tr>')
    return (
        '<details id="asset-source-directory"><summary>逐来源查询与取件记录</summary>'
        '<p>表中按主题记录实际查询。逐股公告的结果继续在每只股票下显示。</p>'
        '<div class="table-wrap"><table class="data-table"><thead><tr><th>发布入口</th><th>主题</th>'
        '<th>最近一次收件</th></tr></thead><tbody>' + "".join(rows) + '</tbody></table></div></details>'
    )


def render_matrix(matrix, topic_labels, move_report=None, audit=None, late_evidence=None):
    rows = matrix["assets"]
    audits = {row["id"]: row for row in audit["assets"]} if audit else {}
    late_evidence = late_evidence or {}
    late_rows = late_evidence.get("assets", {})
    late_receipts = late_evidence.get("receipts", {})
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
            f'<td>{_news_summary(row)}</td><td>{_data_summary(row)}{_late_checks(late_rows.get(row["id"]), late_receipts)}</td>'
            f'<td>{_audit_details(audits.get(row["id"]))}</td></tr>'
        )
    return (
        '<article class="factor-page"><h1>标的、新闻与数据覆盖</h1>'
        f'<p>{escape(matrix["edition_id"])} 登记 {len(rows)} 项。栏目列出各标的的新闻查找方向、已取得的标的专属记录，以及行情、净值或文件日期。'
        '市场新闻可影响多个资产，传导须经过行业、持仓、币种、期限或合同现金流逐项核对。'
        '点开最后一列，核对各自的估值方法、因子或预测登记。全部模型调整的差值包含多类因素，新闻单独造成的变化需要成对检验。</p>'
        + (f'<p>这期另有 {len(late_rows)} 只股票的后续核查。报价日与收到原件的时间分别列示。</p>' if late_rows else '') +
        '<div class="factor-links"><a class="btn btn-sm" href="scorecard.html#edition-coverage">查本期取件结果</a>'
        '<a class="btn btn-sm" href="equity-accuracy.html">查股票与行业预测记录</a>'
        '<a class="btn btn-sm" href="non-equity-research.html#forward">查非股票资产预测记录</a></div>'
        '<details><summary>新闻如何影响各类资产</summary><div class="table-wrap"><table class="data-table"><thead><tr>'
        '<th>资产</th><th>优先跟踪的事件</th><th>如何核对影响</th></tr></thead><tbody>' + rules + '</tbody></table></div></details>'
        + _move_summary(move_report) + _source_directory(matrix, topic_labels, (audit or {}).get("topic_source_receipts", {})) +
        '<div class="factor-controls" data-filter-target="asset-news-index">'
        f'<label>资产类型 <select><option value="">全部</option>{options}</select></label>'
        '<label>名称或代码 <input type="search"></label><span role="status" aria-live="polite"></span></div>'
        '<div class="table-wrap accuracy-scroll"><table class="data-table" id="asset-news-index"><thead><tr>'
        '<th>标的</th><th>类型</th><th>查找方向</th><th>本期标的记录</th><th>行情与资料</th><th>模型与验证</th></tr></thead>'
        '<tbody>' + "".join(contents) + '</tbody></table></div></article>'
    )
