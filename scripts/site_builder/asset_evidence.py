"""Reader-facing evidence attached to individual securities at the issue cutoff."""

from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from math import isfinite
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from . import asset_brief_view

if "." in __package__:
    from .. import asset_news_matrix, audit_asset_models, edition_news_review, edition_research_page, post_edition_evidence, run_realtime_evaluation
    from ..asset_research_brief import build_research_brief
    from ..research_archive import latest_market_updates
    from ..source_links import is_https_source
else:
    import asset_news_matrix, audit_asset_models, edition_news_review, edition_research_page, post_edition_evidence, run_realtime_evaluation
    from asset_research_brief import build_research_brief
    from research_archive import latest_market_updates
    from source_links import is_https_source

_CST = ZoneInfo("Asia/Shanghai")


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


def add_later_financials(stocks, root, formal_cutoff, market_review_cutoffs):
    if not market_review_cutoffs:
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
        review_cutoff = market_review_cutoffs.get(market)
        if not review_cutoff:
            continue
        original = financials.select_releases(document, market, formal_cutoff)
        reviewed = financials.select_releases(document, market, review_cutoff)
        for key, (latest, _) in reviewed.items():
            if key in stocks_by_key and (key not in original or latest != original[key][0]):
                stocks_by_key[key]["later_fundamentals"] = financials.fundamental_assessment(latest)


def fund_benchmark_text(row):
    benchmark = (row.get("fund_assessment") or {}).get("benchmark_exposure", {})
    return benchmark.get("label") or row.get("tracking_index") or "基准凭证待核"


_LIQUIDITY_CURRENCY_UNITS = {
    "CNY": "元",
    "RMB": "元",
    "HKD": "港元",
    "USD": "美元",
    "EUR": "欧元",
    "GBP": "英镑",
    "JPY": "日元",
}


def fund_liquidity_text(row):
    liquidity = (row.get("fund_assessment") or {}).get("liquidity", {})
    if liquidity.get("status") == "verified":
        val = liquidity.get("value")
        if isinstance(val, (int, float)) and not isinstance(val, bool) and isfinite(val):
            ccy_raw = str(liquidity.get("currency") or "").strip()
            unit = _LIQUIDITY_CURRENCY_UNITS.get(ccy_raw.upper(), ccy_raw)
            if abs(val) >= 1e8:
                amt = f"{val / 1e8:.2f} 亿{unit}"
            elif abs(val) >= 1e4:
                amt = f"{val / 1e4:.1f} 万{unit}"
            else:
                amt = f"{val:,.0f} {unit}".strip()
            return f'{liquidity["day"]} 成交 {amt}'
    return "交易所成交额待补"


def fund_model_display(row, model):
    """Keep a model scenario separate from a verified fund valuation or forecast."""
    if not isinstance(model, dict):
        return None
    result = dict(model)
    assessment = row.get("fund_assessment") or model.get("fund_assessment") or {}
    nav = assessment.get("nav_comparison") or {}
    forecast = assessment.get("forecast") or {}
    model_evidence = model.get("evidence_assessment") or {}
    price = model_evidence.get("price_evidence") or {}
    chosen = (model_evidence.get("decision_basis") or {}).get("relative_valuation_pct")
    cases = result.pop("model_cases", ())
    values = [case["value"] for case in cases]
    conflict = bool(values and min(values) < 0 < max(values))
    comparable = nav.get("status") in {"discount", "par", "premium"} and nav.get("day")
    result["mispricing_pct"] = (
        chosen if comparable and not conflict and price.get("valuation_status") == "current"
        and type(chosen) in (int, float) and isfinite(chosen) else None
    )
    if forecast.get("risk_status") not in {"verified", "current"}:
        result["horizon_txt"] = ""
    if not result.get("horizon_txt") and result["mispricing_pct"] is None:
        result["drivers_txt"] = ""
    result["valuation_label"] = (
        "模型情景分歧" if conflict else "份额估值待核" if result["mispricing_pct"] is None else "本期估值"
    )
    if conflict:
        result["reference_cases"] = cases
    return result


def fund_model_chips(model, *, dual_track=None):
    if not isinstance(model, dict):
        return ""
    pieces = []
    value = model.get("mispricing_pct")
    if type(value) in (int, float):
        pieces.append(f'本期估值 {value:+.1f}%')
    elif model.get("valuation_label"):
        pieces.append(model["valuation_label"])
    if model.get("horizon_txt"):
        pieces.append(model["horizon_txt"])
    if model.get("gold_locked"):
        is_phys_left = (
            isinstance(dual_track, dict)
            and dual_track.get("gold_sub_type") == "physical"
            and dual_track.get("left_tier") in ("strong_dip", "staged_value")
            and not dual_track.get("hard_block")
        )
        pieces.append("实物金左侧Track A · 右侧锁0%" if is_phys_left else "红灯停·新仓0%")
    return '<div class="val-chips">' + "".join(f'<span class="val-chip">{escape(item)}</span>' for item in pieces) + "</div>"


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


def _data_summary(row, audit=None):
    items = []
    known_sources = []
    if chart := row.get("kline"):
        dates = (audit or {}).get("source_checks", {}).get("price_history") or {}
        label = "（晚于模型截点）" if dates.get("active_chart_after_cutoff") or chart.get("known_by_cutoff") is False else ""
        items.append(f'图表最后交易日 {chart["latest_date"]}{label}' + (" · 滞后" if chart["marked_stale"] else ""))
        if (day := dates.get("latest_closed_cash_day")) and day != chart["latest_date"]:
            items.append(f'模型截点内可核收盘 {day}')
    if series := row.get("rate_series_evidence") or row.get("official_rate_series"):
        if series.get("last_observation"):
            receipt = series.get("observation_receipt") or {}
            source_class = {"official_source": "官方原始观测", "distributor": "行情分发",
                            "derived": "按各腿计算"}.get(series.get("source_class"), "来源待核")
            items.append(f'{source_class} · 观察日 {series["last_observation"]}')
            if url := receipt.get("url") or receipt.get("source_url"):
                known_sources.append(_source_link(url, "观察出处"))
            if url := series.get("method_url"):
                known_sources.append(_source_link(url, "方法说明"))
    if exposure := row.get("fund_exposure"):
        region_names = {"cn": "中国内地", "hk": "中国香港", "us": "美国", "global": "全球",
                        "jp": "日本", "eu": "欧洲", "in": "印度", "kr": "韩国", "tw": "中国台湾"}
        region = region_names.get(exposure.get("economic_region"))
        venue = asset_brief_view.MARKETS.get(exposure.get("listing_market"))
        if venue:
            items.append(f'挂牌市场 {venue}')
        if region:
            items.append(f'底层经济地区 {region}')
        if benchmark := exposure.get("disclosed_benchmark"):
            if name := benchmark.get("label"):
                known_sources.append(_source_link((benchmark.get("source") or {}).get("url"), "披露基准 " + name))
        if not exposure.get("weighted_holdings_verified"):
            items.append("底层交易场所及实际权重待核")
    if receipts := row.get("fund_receipts"):
        if receipts.get("latest_session_comparison"):
            items.append(f'{receipts["latest_completed_close_day"]} 最近收盘及同估值日净值已核')
        elif receipts.get("same_day_comparison_ready"):
            items.append(f'{receipts["target_observation"]} 有同日收盘及净值存档，本期配对待核')
        elif receipts.get("latest_nav_observation"):
            items.append(f'最近记录的净值 {receipts["latest_nav_observation"]}，同日配对待核')
        else:
            items.append("同日收盘及净值待核")
    if execution := row.get("fund_execution"):
        secondary = execution.get("secondary_trading") or {}
        primary = execution.get("primary_creation_redemption") or {}
        retail = execution.get("retail_sales") or {}
        if secondary.get("open_verified") is True:
            items.append("场内开放已有凭证")
        elif secondary.get("status") == "suspension_recorded":
            known_sources.append(_source_link((secondary.get("source") or {}).get("url"), "场内停牌时段"))
        elif execution.get("exchange"):
            items.append("场内交易状态待核")
        if execution.get("exchange"):
            primary_receipt = primary.get("source") or {}
            if primary_receipt:
                known_sources.append(_source_link(primary_receipt.get("url"), "一级市场申赎凭证"))
            else:
                items.append("一级市场申赎待核")
        if retail.get("status") == "dated_terms_only":
            source = (retail.get("reference") or {}).get("source") or {}
            known_sources.append(_source_link(source.get("url"), "已披露零售条款，当日可售待核"))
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
    result = "<br>".join([*map(escape, items), *known_sources])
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
        role = "方向候选，须经标的模型" if event.get("direction_eligible") else "方向待核"
        lines.append(headline + " · " + escape(duration + " · " + role))
    return "<br>".join(lines) or "模型截点前未找到逐标的收件记录"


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


def _audit_details(row, cutoff=None):
    if not row:
        return "核对记录待生成"
    sources = row["source_checks"]
    chart = sources.get("price_history") or {}
    lines = ['<p>模型截点 ' + asset_brief_view._clock_html(cutoff) + '（北京时间）</p>']
    if day := chart.get("latest_closed_cash_day"):
        provider = chart.get("provider") or "已收行情"
        lines.append(f'<p>模型截点前可核收盘 {escape(day)} · {escape(provider)}</p>')
    if chart.get("active_chart_after_cutoff"):
        lines.append('<p>当前行情图在正文截点后收到。行情图各自标明报价时间。</p>')
    for kind, label in (("fund_close", "收盘"), ("fund_nav", "净值")):
        for receipt in sources.get(kind, {}).get("receipts", ()):
            received = receipt.get("received_at")
            text = f'{label}出处' + (f' · 收到 {received}' if received else '')
            lines.append('<p>' + _source_link(receipt.get("url"), text) + '</p>')
    direction_events = sources["news"].get("eligible_direction_events", ())
    lines.append(f'<p>通过共用材料检查的方向候选 {len(direction_events)} 件。模型实际采用见对应的估值、评价或预测。</p>')
    attempted = len(sources["news"].get("topic_routes_with_attempts", ()))
    if attempted:
        lines.append(f'<p>相关主题有 {attempted} 个来源留下本期查询记录。 <a href="#asset-source-directory">逐项核对主题来源</a></p>')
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
            risk_status = price_state.get("risk_status")
            if risk_status in ("session_unverified", "calendar_unverified"):
                prefix = "交易时段或日历待核的参考复算"
            elif risk_status not in (None, "current"):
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
    return '<details><summary>模型方法与既有预测登记</summary>' + "".join(lines) + '</details>'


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


def _source_directory(matrix, topic_labels, receipts, updates):
    rows = []
    for name, route in matrix["news_source_routes"].items():
        records = [(at, row) for row in (*(receipts.get(name) or ()), updates.get(name, {}))
                   if (at := asset_brief_view._instant(row.get("batch_received_at")))]
        _, last = max(records, key=lambda pair: pair[0], default=(None, {}))
        source = last.get("query_url") or route["url"]
        provider = route.get("label") or urlsplit(route["url"]).hostname or name
        result = last.get("state") or "本期未见取件记录"
        if last.get("window_complete") is False and result != "取数失败":
            result += " · 查询窗口未完整覆盖"
        timing = asset_brief_view._clock_html(last.get("batch_received_at"))
        topics = "、".join(topic_labels.get(topic, topic) for topic in route["topics"])
        provenance = "官方发布或披露入口" if route.get("declared_official") else "资料或线索入口"
        rows.append('<tr><td>' + _source_link(source, provider) + f'<br>{provenance}</td><td>{escape(topics)}</td>'
                    f'<td>{escape(result)}<br>{timing}</td></tr>')
    return (
        '<details id="asset-source-directory"><summary>逐来源查询与取件记录</summary>'
        '<p>表中按主题记录实际查询。逐股公告的结果继续在每只股票下显示。</p>'
        '<div class="table-wrap"><table class="data-table"><thead><tr><th>发布入口</th><th>主题</th>'
        '<th>最近一次查询结果及结束时间（北京时间）</th></tr></thead><tbody>'
        + "".join(rows) + '</tbody></table></div></details>'
    )


def _observed_quotes(items, sources):
    quotes = []
    for item in items:
        figure = f'{item["value"]:,.{item["digits"]}f}'
        move = item.get("change_pct")
        change = f' · {move:+.2f}%' if move is not None else ''
        references = ' · '.join(f'<a href="{escape(sources[key]["url"], quote=True)}">行情来源 {i}</a>'
                                for i, key in enumerate(item["source_ids"], 1))
        clock_label = ' · 日期 ' if len(item["observed_at"]) == 10 else ' · 观察时点 '
        quotes.append('<div class="asset-observed-quote">'
                      f'<strong>{escape(figure)} {escape(item["unit"])}</strong>{change}'
                      f'<p class="brief-timing">{escape(item["basis"])}{clock_label}'
                      + asset_brief_view._clock_html(item["observed_at"])
                      + (f' · {references}' if references else '') + '</p></div>')
    return ''.join(quotes)


def current_inputs(root):
    try:
        evaluation = run_realtime_evaluation.run_evaluation(root)
    except (OSError, ValueError, KeyError):
        evaluation = None
    models = {}
    matrix = asset_news_matrix.build_matrix(root, realtime_eval=evaluation, include_models=False, audit_models=models)
    audit = audit_asset_models.build_audit(root, realtime_eval=evaluation, inventory=matrix, audit_models=models)
    return evaluation, matrix, audit, build_research_brief(root, inventory=matrix, audit=audit, realtime_eval=evaluation)


def render_current(root, matrix, audit, brief):
    if "." in __package__:
        from .. import post_edition_evidence
        from ..market_observation_tape import load_latest
    else:
        import post_edition_evidence
        from market_observation_tape import load_latest

    late = audit_asset_models.read_public_late_evidence(root, matrix["edition_id"], matrix["as_of_cst"])
    updates = latest_market_updates(root, {})
    post_bundle = post_edition_evidence.load_verified_bundle(root, matrix.get("edition_id"))
    return render_matrix(matrix, edition_research_page.NEWS_TOPIC_LABELS, edition_news_review.market_move_queue(root),
                         audit, late, brief, updates=updates, market_tape=load_latest(root),
                         post_bundle=post_bundle)


def render_matrix(matrix, topic_labels, move_report=None, audit=None, late_evidence=None, brief=None, *, updates=None,
                  market_tape=None, post_bundle=None):
    formal = matrix["assets"]
    formal_ids = {row["id"] for row in formal}
    audits = {row["id"]: row for row in audit["assets"]} if audit else {}
    brief_assets = {row["id"]: row for row in (brief or {}).get("assets", ())}
    after_cutoff = [
        {"id": row["id"], "name": row["name"], "code": row.get("code") or row["id"],
         "kind": row["kind"], "venue": row["market"], "topics": (), "models": {}}
        for row in brief_assets.values() if row["id"] not in formal_ids
    ]
    rows = [*formal, *after_cutoff]
    asset_ids = formal_ids | set(brief_assets)
    official_cutoff = (brief or {}).get("as_of") or matrix.get("as_of_cst")
    research_cutoff = (brief or {}).get("research_cutoff")
    research_at = asset_brief_view._instant(research_cutoff)
    model_at = asset_brief_view._instant(official_cutoff)
    lead_cutoff = research_cutoff if research_at and (not model_at or research_at > model_at) else official_cutoff
    current_quotes = defaultdict(list)
    tape_cutoff = (market_tape or {}).get("observed_through")
    tape_at = asset_brief_view._instant(tape_cutoff)
    if tape_at and (not model_at or tape_at > model_at):
        for card in market_tape["markets"].values():
            for item in card["quotes"]:
                if (identifier := item.get("asset_id")) in asset_ids:
                    current_quotes[identifier].append(item)
    row_updates = {row["id"]: asset_brief_view.later_events(brief_assets.get(row["id"], {}), official_cutoff)
                   for row in rows}
    rows.sort(key=lambda row: (any(item.get("role") != "comparison" for item in row_updates[row["id"]]),
                               row["id"] in current_quotes, bool(row_updates[row["id"]])), reverse=True)
    shared_urls = {route["url"] for route in matrix["news_source_routes"].values()}
    late_evidence = late_evidence or {}
    late_rows = late_evidence.get("assets", {})
    late_receipts = late_evidence.get("receipts", {})
    rules = "".join(
        f'<tr><th scope="row">{escape(kind)}</th><td>{escape(news)}</td><td>{escape(impact)}</td></tr>'
        for kind, news, impact in _TRANSMISSION
    )
    kinds = sorted({r["kind"] for r in rows}, key=lambda kind: _ASSET_LABELS[kind])
    options = "".join(f'<option value="{kind}">{_ASSET_LABELS[kind]}</option>' for kind in kinds)
    lead_at = asset_brief_view._instant(lead_cutoff)
    presentation_cutoff = tape_cutoff if current_quotes and (not lead_at or tape_at > lead_at) else lead_cutoff
    report_links = {market: f"research/{quote(filename)}" for market, (stamp, filename, _) in (updates or {}).items()
                    if not lead_at or stamp.astimezone(_CST).date() >= lead_at.astimezone(_CST).date()}
    contents = []
    for row in rows:
        published = brief_assets.get(row["id"]) or {}
        scope = {**row, "market": published.get("market") or row.get("venue")}
        markets = " ".join(market for market in asset_brief_view.MARKETS if asset_brief_view.matches_market(scope, market))
        name = escape(row["name"])
        if href := _asset_link(row):
            name = f'<a href="{escape(href, quote=True)}">{name}</a>'
        code = escape(row["code"])
        topics = "、".join(dict.fromkeys(topic_labels.get(topic, topic) for topic in row["topics"]))
        quote_html = _observed_quotes(current_quotes.get(row["id"], ()), (market_tape or {}).get("sources", {}))
        evidence = asset_brief_view.asset_summary(published, official_cutoff, research_cutoff=presentation_cutoff,
                                                  shared_urls=shared_urls, report_links=report_links,
                                                  has_current_quote=bool(quote_html))
        audit_row = audits.get(row["id"])
        search_name = escape(f'{row["name"]} {row["code"]} {row["id"]}', quote=True)
        logged = row["id"] in formal_ids
        contents.append(
            f'<tr data-market="{escape(row["kind"])}" data-asset-markets="{escape(markets, quote=True)}"'
            f' data-asset-id="{escape(row["id"], quote=True)}" data-asset-code="{escape(row["code"], quote=True)}"'
            f' data-asset-search="{search_name}">'
            f'<th scope="row">{name}<br><span class="sec-sub">{code}</span>'
            f'<br><span class="sec-sub">{_ASSET_LABELS[row["kind"]]} · '
            f'{escape(asset_brief_view.MARKETS.get(scope["market"], ""))}</span>'
            + ('' if logged else '<br><span class="sec-sub">新闻观察标的</span>') + '</th>'
            f'<td>{quote_html}{evidence}<details><summary>行情、净值与公告索引</summary>'
            f'<p>{_data_summary(row, audit_row)}</p><p>{_news_summary(row)}</p>'
            + (post_edition_evidence.post_cutoff_asset_summary(row, post_bundle) if post_bundle else '')
            + (f'<p class="sec-sub">跟踪主题 · {escape(topics)}</p>' if topics else '')
            + _late_checks(late_rows.get(row["id"]), late_receipts) + '</details>'
            + (_audit_details(audit_row, official_cutoff) if logged else '<p class="brief-timing">暂无专属模型登记。</p>')
            + '</td></tr>'
        )
    market_options = "".join(f'<option value="{key}">{value}</option>' for key, value in asset_brief_view.MARKETS.items())
    report_buttons = [f'<a class="btn btn-sm" href="{escape(report_links[market], quote=True)}">{escape(label)}</a>'
                      for market, label in asset_brief_view.MARKETS.items() if market in report_links]
    report_nav = ('<nav class="factor-links" aria-label="市场研报">' + ''.join(report_buttons) + '</nav>'
                  if report_links else '')
    post_panel = post_edition_evidence.render_site_evidence_panel(post_bundle) if post_bundle else ''
    return (
        '<article class="factor-page asset-matrix" id="asset-research-page"><h1>逐标的研究</h1>'
        '<p class="asset-research-lead">'
        f'<span>研究资料截至 {asset_brief_view._clock_html(lead_cutoff)}</span>'
        + (f'<span>行情核查截至 {asset_brief_view._clock_html(tape_cutoff)}</span>' if current_quotes else '')
        + '</p><p class="brief-timing">北京时间 · '
        f'{len(rows)} 个标的与参照对象（含正式登记 {len(formal_ids)} 项与观察参照 {len(rows) - len(formal_ids)} 项）</p>'
        + report_nav + post_panel +
        '<div class="factor-controls" data-filter-target="asset-news-index" id="asset-news-filters">'
        '<label>名称或代码 <input type="search"></label>'
        f'<label>资产类型 <select data-asset-kind><option value="">全部</option>{options}</select></label>'
        f'<label>市场 <select data-asset-market><option value="">全部</option>{market_options}</select></label>'
        '<label>排序 <select data-asset-sort><option value="">核查优先</option>'
        '<option value="name">名称</option><option value="id">标识</option></select></label>'
        '<span role="status" aria-live="polite"></span></div>'
        '<div class="table-wrap accuracy-scroll" role="region" aria-label="逐标的研究表" tabindex="0">'
        '<table class="data-table" id="asset-news-index"><colgroup><col class="asset-identity-column"><col></colgroup><thead><tr>'
        '<th scope="col">标的</th><th scope="col">研究与证据</th></tr></thead>'
        '<tbody>' + "".join(contents) + '</tbody></table></div>'
        '<section class="factor-section" aria-label="核查范围与验证记录">'
        '<div class="factor-links"><a class="btn btn-sm" href="scorecard.html#edition-coverage">正式班次收件</a>'
        '<a class="btn btn-sm" href="equity-accuracy.html">股票与行业预测记录</a>'
        '<a class="btn btn-sm" href="non-equity-research.html#forward">非股票资产预测记录</a></div>'
        '<details><summary>新闻如何影响各类资产</summary><div class="table-wrap"><table class="data-table"><thead><tr>'
        '<th>资产</th><th>优先跟踪的事件</th><th>如何核对影响</th></tr></thead><tbody>' + rules + '</tbody></table></div></details>'
        + _move_summary(move_report)
        + _source_directory(matrix, topic_labels, (audit or {}).get("topic_source_receipts", {}),
                            (brief or {}).get("source_query_updates", {})) +
        '</section></article>'
    )


LATE_EQUITY_PAGE = "2026-12-04-equity-evidence-2026-12-03-1800.html"


def render_dated_equity_evidence(late):
    rows = []
    for identifier, row in late["assets"].items():
        market, code = identifier.split(":", 1)
        rows.append(
            f'<tr data-market="{market}" data-asset-id="{escape(identifier, quote=True)}"'
            f' data-asset-code="{escape(code, quote=True)}" data-asset-search="{escape(identifier, quote=True)}">'
            f'<th scope="row">{escape(code)}</th><td>{asset_brief_view.MARKETS.get(market, market)}</td>'
            f'<td>{_late_checks(row, late["receipts"])}</td></tr>'
        )
    return (
        '<article class="factor-page"><h1>12 月 3 日晚报港美股后续证据</h1>'
        '<p>北京时间 2026-12-03 21:39 的正式晚报截点保持独立。'
        f'下列 {len(rows)} 只证券的报价、公告索引及出处均在截点后收到，各自保留观察日和实收时点。</p>'
        '<div class="factor-links"><a href="../daily/hk-stock-2026-12-03-1800.html">同期香港晚报</a>'
        '<a href="../daily/us-stock-2026-12-03-1800.html">同期美股晚报</a></div>'
        '<div class="factor-controls" data-filter-target="dated-equity-evidence-index">'
        '<label>市场 <select><option value="">全部</option><option value="hk-stock">港股</option>'
        '<option value="us-stock">美股</option></select></label><label>代码 <input type="search"></label>'
        '<span role="status" aria-live="polite"></span></div>'
        '<div class="table-wrap" role="region" aria-label="港美股后续证据表" tabindex="0">'
        '<table class="data-table" id="dated-equity-evidence-index"><thead>'
        '<tr><th scope="col">代码</th><th scope="col">市场</th><th scope="col">后续证据</th></tr>'
        '</thead><tbody>' + "".join(rows) + '</tbody></table></div></article>'
    )


def pin_research_links(site):
    """Keep older review references on their historical edition."""
    targets = {
        "2026-12-01-publication-review.html": (("gold", "a-share", "hk-stock", "us-stock"), "2026-11-30"),
        "2026-12-03-gold-1800-2026-12-04-price-review.html": (("gold",), "2026-12-03"),
        "2026-12-03-a-share-1800-2026-12-04-source-review.html": (("a-share",), "2026-12-03"),
        "2026-12-03-hk-stock-1800-2026-12-04-price-review.html": (("hk-stock",), "2026-12-03"),
        "2026-12-03-us-stock-1800-2026-12-04-price-review.html": (("us-stock",), "2026-12-03"),
    }
    for filename, (markets, day) in targets.items():
        path = site / "research" / filename
        if not path.is_file():
            continue
        before = path.read_text(encoding="utf-8")
        after = before
        for market in markets:
            after = after.replace(f'href="../daily/{market}-latest.html"', f'href="../daily/{market}-{day}-1800.html"')
        if (day == "2026-12-03" and markets[0] in {"hk-stock", "us-stock"}
                and (site / "research" / LATE_EQUITY_PAGE).is_file()):
            evidence_ref = f"{LATE_EQUITY_PAGE}?market={markets[0]}#dated-equity-evidence-index"
            after = after.replace('href="../asset-news.html"', f'href="{evidence_ref}"')
            if LATE_EQUITY_PAGE not in after:
                after = after.replace("</nav>", f' · <a href="{evidence_ref}">'
                                      "同期后续证据</a></nav>", 1)
        if after != before:
            path.write_text(after, encoding="utf-8")
