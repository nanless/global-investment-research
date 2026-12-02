"""Reader-facing coverage and exact editorial forecast records for the scorecard."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
from html import escape
import json
from math import isfinite
import re
from urllib.parse import urlsplit

if __package__:
    from . import edition_research as runs
    from .equity_research_page import stamp, table
    from .gir_core.cas import read_cas_json
    from .gir_core.events import event_record_error, policy_news
    from .news_candidates import SOURCE_NAMES
else:
    import edition_research as runs
    from equity_research_page import stamp, table
    from gir_core.cas import read_cas_json
    from gir_core.events import event_record_error, policy_news
    from news_candidates import SOURCE_NAMES


NEWS_SOURCE_STATES = ("取得线索", "没有符合时窗的线索", "取数失败")


def ready(rows, key):
    return f"{sum(r.get(key) is not None for r in rows)} / {len(rows)}"


def _received_hosts(sources, cutoff):
    hosts = set()
    for entry in sources:
        if not isinstance(entry, dict):
            continue
        try:
            url = urlsplit(entry.get("url", ""))
            stamp = datetime.fromisoformat(entry.get("received_at", ""))
        except (TypeError, ValueError):
            continue
        digest = entry.get("response_sha256", "")
        if (url.scheme == "https" and url.hostname and not url.username and not url.password
                and stamp.tzinfo is not None and stamp <= cutoff
                and isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest)):
            hosts.add(url.hostname)
    return hosts


def _current_fund_evidence(record, cutoff):
    def price_value(key):
        value = record.get(key)
        return type(value) in (int, float) and isfinite(value) and value > 0

    close = "缺少"
    if price_value("close"):
        two_sources = len(_received_hosts(record.get("price_sources") or (), cutoff)) >= 2
        close = "凭证齐" if record.get("quality") == "双渠道收盘相符" and two_sources else "部分"
    try:
        nav_day = date.fromisoformat(record["last_nav_date"])
        target_day = date.fromisoformat(record["day"])
    except (KeyError, TypeError, ValueError):
        nav_day = target_day = None
    if nav_day and nav_day < target_day:
        nav = "只有旧值"
    elif price_value("nav"):
        confirmed = nav_day and nav_day == target_day and _received_hosts(record.get("nav_sources") or (), cutoff)
        nav = "凭证齐" if confirmed else "部分"
    else:
        nav = "缺少"
    fee = "部分" if re.search(r"\d\s*[%％]", str(record.get("fee"))) else "缺少"
    return close, nav, fee


def render_fund_source_coverage(root, state, records):
    path = root / "equity/state/etf_universe.json"
    if not path.is_file():
        return ""
    catalog = json.loads(path.read_bytes())
    if catalog.get("edition_id") != state["edition_id"]:
        return ""
    classes = {
        "equity": "股票", "fixed_income": "固定收益", "gold": "黄金",
        "cash_mmf": "货币与现金管理", "commodity": "非黄金商品",
        "convertible_bond": "可转债", "reits": "公募不动产投资信托",
    }
    lookup = {(r["channel"], r["code"], r.get("asset_class")): r for r in records}
    cutoff = datetime.fromisoformat(state["as_of_cst"])
    totals = Counter()
    counts = defaultdict(lambda: [Counter(), Counter(), Counter()])
    for fund in catalog["etfs"]:
        asset_class = fund["asset_class"]
        totals[asset_class] += 1
        record = lookup.get((fund["channel"], fund["code"], asset_class), {})
        for count, status in zip(counts[asset_class], _current_fund_evidence(record, cutoff)):
            count[status] += 1
    if not totals:
        return ""
    rows = []
    for asset_class, amount in sorted(totals.items(), key=lambda item: (-item[1], item[0])):
        for field, count in zip(("收盘", "同估值日单位净值", "费用资料"), counts[asset_class]):
            rows.append((escape(classes.get(asset_class, asset_class)), field, str(amount),
                         *(str(count[key]) for key in ("凭证齐", "部分", "只有旧值", "缺少"))))
    return (
        '<details id="etf-source-field-coverage"><summary>本期 ETF 逐类资料与缺口</summary>'
        f'<p>按本期登记的 {sum(totals.values())} 只基金和各自交易地的目标估值日计数。'
        '收盘须有两个不同来源的同日核对及截点前收件凭证。'
        '同日净值须有原始响应摘要和截点前收件时刻。只记录目标估值日前净值的列为旧值。'
        '费用有比例的记为部分，待核适用份额、条款版本及生效区间。'
        '管理托管费、经常性开支和总费用率应各按原有口径比较。</p>'
        + table(("基金类别", "字段", "适用数", "凭证齐", "部分", "只有旧值", "缺少"), rows)
        + "</details>"
    )


def _news_source_result(source):
    state = source["state"]
    if state == "取数失败":
        status = source.get("http_status")
        if type(status) is int and 400 <= status <= 599:
            return f"{state}（HTTP {status}）"
        reason = {"timeout": "超时", "connection": "连接失败", "format": "格式无法读取"}.get(source.get("error_kind"))
        if reason:
            return f"{state}（{reason}）"
    return state


def _checked_news_sources(collection):
    states = {}
    for source in collection["sources"]:
        if (not isinstance(source, dict) or source.get("name") not in SOURCE_NAMES
                or source.get("state") not in NEWS_SOURCE_STATES or source["name"] in states):
            raise ValueError("编辑线索收件来源或取数状态无效")
        states[source["name"]] = source["state"]
    with_leads = {name for name, state in states.items() if state == "取得线索"}
    observed_sources = set()
    for lead in collection["candidates"]:
        if not isinstance(lead, dict) or lead.get("feed") not in SOURCE_NAMES:
            raise ValueError("编辑线索缺少已知来源")
        observed_sources.add(lead["feed"])
    if observed_sources != with_leads:
        raise ValueError("编辑线索与逐源取数状态不符")
    return Counter(states.values())


def render_news_receipt_coverage(root, state):
    collections = runs.read_sealed_news_collections(root, state["edition_id"])
    if not collections:
        return ""
    cutoff = datetime.fromisoformat(state["as_of_cst"])
    details = []
    for collection in collections:
        started = datetime.fromisoformat(collection["started_at"])
        received = datetime.fromisoformat(collection["finished_at"])
        period = "截至正文截点" if received <= cutoff else "正文截点后"
        counts = _checked_news_sources(collection)
        responded = counts["取得线索"] + counts["没有符合时窗的线索"]
        failed = counts["取数失败"]
        leads = len(collection["candidates"])
        start_text = started.astimezone(runs.CST).strftime("%Y-%m-%d %H:%M:%S")
        receive_text = received.astimezone(runs.CST).strftime("%Y-%m-%d %H:%M:%S")
        details.append(
            f'<details><summary>{period} · {receive_text} 收件 · '
            f'{responded} 源返回 · {failed} 源失败 · {leads} 条待核线索</summary>'
            f'<p>采集从北京时间 {start_text} 开始，本次尝试 {len(collection["sources"])} 个来源。</p>'
            + table(("来源标识", "取数结果"), [
                (escape(source["name"]), escape(_news_source_result(source))) for source in collection["sources"]
            ]) + "</details>"
        )
    return (
        '<section class="factor-section" id="news-receipt-coverage"><h2>本期新闻线索收件</h2>'
        '<p>各次采集按北京时间结束时刻与正文截点比较。线索仍须核对原始出处，再按事件流程登记。</p>'
        + "".join(details) + "</section>"
    )


def render_event_evidence(root, state):
    coverage = render_news_receipt_coverage(root, state)
    path = root / "equity/state/policy_calendar.json"
    if not path.is_file():
        return coverage
    calendar = json.loads(path.read_bytes())
    if calendar.get("edition_id") != state["edition_id"]:
        return coverage
    records = [r for r in calendar.get("event_records", ()) if event_record_error(r) is None]
    available = policy_news({"event_records": records}, state["as_of_cst"], include_inactive=True)
    rows = []
    for record in sorted(available, key=lambda r: datetime.fromisoformat(r["received_at"]), reverse=True):
        status = {
            "confirmed": "已确认", "effective": "已生效", "rumor": "线索待核",
            "proposed": "拟议中", "scheduled": "待公布", "delayed": "延期",
            "denied": "已否认", "withdrawn": "已撤回", "superseded": "已有替代版本",
        }.get(record["status"].lower(), "待核")
        rows.append((
            escape(record["headline"]), escape(status), escape(stamp(record["published_at"])),
            escape(stamp(record["received_at"])),
            '<a href="' + escape(record["source_url"], quote=True) + '">原始来源</a>',
        ))
    briefs = calendar.get("policy_briefs") or ()
    if not briefs and not records:
        return coverage
    dated = sum(bool(b.get("time_cst") or b.get("published_at")) for b in briefs)
    text = ('<section class="factor-section" id="event-evidence"><h2>新闻的来源与时间</h2>'
            f'<p>本期 {len(briefs)} 条简报中，{dated} 条单列公布时刻。'
            f'结构化事件共保存 {len(records)} 份版本，下表列 {len(rows)} 条事件的最近状态。'
            '间接线索仅用来提示风险。</p>')
    if rows:
        text += table(("事件", "状态", "公布（北京）", "收到（北京）", "出处"), rows)
    for record in available:
        exposures = record.get("exposures") or ()
        if not exposures or record["status"].lower() not in {"confirmed", "effective"}:
            continue
        text += '<details><summary>' + escape(record["headline"]) + '的传导假设</summary>'
        text += table(("标的", "期限（交易日）", "机制", "失效条件"), [
            (escape(row["instrument_id"]), str(row["horizon_sessions"]),
             escape(row["mechanism"]), escape(row["invalidation"])) for row in exposures
        ]) + "</details>"
    return text + "</section>" + coverage


def render(root, state, assets):
    edition = state["edition_id"]
    if edition[:15] < runs.FIRST_EDITION:
        return ""
    cutoff = datetime.fromisoformat(state["as_of_cst"])
    fund_records = []
    counts = {}
    for key in ("commodities", "rates", "credit", "benchmarks"):
        counts[key] = ready(assets[key]["rows"], "value") + " 项有数值"
    counts["funds"] = ready(assets["funds"]["rows"], "premium_pct") + " 只有同日净值偏离可算"
    counts["products"] = f"{len(assets['products']['rows'])} 类产品和工具，{len(assets['products']['examples'])} 项实算"
    counts["equity-settle"] = "到期终值和基准对照见三市准确度页"
    labels = ("markets", "industries", "valuations", "filings", "inventory", "commodities",
              "rates", "credit", "benchmarks", "funds", "products", "equity-settle")
    if edition[:15] >= runs.CHALLENGERS_FROM:
        labels += tuple(runs.CHALLENGER_COMMANDS)
        counts.update(dict.fromkeys(runs.CHALLENGER_COMMANDS, "查股市判断检验页的对象、资料日期和到期成绩"))
    rows = []
    for key in labels:
        record = runs.read_record(root, edition, key)
        entry = record["attempts"][-1] if record else None
        if not entry:
            rows.append((escape(runs.LABELS[key]), "待收取", "—", "待核"))
            continue
        received = datetime.fromisoformat(entry["finished_at"])
        status = ("正文截点前已处理" if received <= cutoff else "正文截点后复核")
        if entry["status"] != "ok":
            gap = runs.caveat_for(state, key) or {}
            status = "本次未取得完整资料"
            counts[key] = gap.get("item", "等待复核")
        elif key in {"filings", "inventory"}:
            directory = "edition_disclosures" if key == "filings" else "edition_inventory"
            folder = root / runs.MARKET.parent / directory / edition
            pointer = json.loads((folder / "latest.json").read_bytes())["sha256"]
            if not re.fullmatch("[0-9a-f]{64}", pointer):
                raise ValueError("当期研究资料摘要无效")
            source = read_cas_json(folder, pointer)
            data = source["rows"]
            if key == "filings":
                checked = sum(r["status"] == "checked" for r in data)
                detail = []
                for market, label in (("a-share", "A股"), ("hk-stock", "港股"), ("us-stock", "美股")):
                    pool = [r for r in data if r["key"].startswith(market + ":")]
                    done = sum(r["status"] == "checked" for r in pool)
                    detail.append(f"{label}已核 {done}/{len(pool)}，待补 {len(pool)-done}")
                counts[key] = f"{checked} / {len(data)} 家查到索引或取得空结果。" + "；".join(detail)
            else:
                fund_records = data
                double = sum(r["quality"] == "双渠道收盘相符" for r in data)
                counts[key] = f"{double} / {len(data)} 只的双渠道收盘相符"
        elif key == "markets":
            counts[key] = "三市行业分化及来源见行业研究页"
        elif key == "industries":
            counts[key] = "核对申万一级行业的交易日与历史修订"
        elif key == "valuations":
            counts[key] = "逐只收盘、财年、股份类别见三市准确度页"
        rows.append((escape(runs.LABELS[key]), escape(status), escape(stamp(entry["finished_at"])), escape(counts.get(key, ""))))
    text = ('<section class="factor-section" id="edition-coverage"><h2>这一班查到了哪些资料</h2>'
            f'<p>正文的信息截点为北京时间 {escape(stamp(state["as_of_cst"]))}。下表列核对结束的时刻。'
            '官方收盘、基金净值和年度盈利各用自己的观察日；晚于正文截点的核对留给后续跟踪。</p>'
            + table(("项目", "相对正文截点", "核对结束（北京）", "实际覆盖或查阅位置"), rows)
            + render_fund_source_coverage(root, state, fund_records) + "</section>")
    folder = root / "equity/state/editorial_forecasts"
    latest = folder / edition / "manuscripts.json"
    if not latest.is_file():
        return text + render_event_evidence(root, state)
    sealed = json.loads(latest.read_bytes())
    names = {"gold": "黄金", "a_share": "A 股", "hk_stock": "港股", "us_stock": "美股"}
    text += '<section class="factor-section" id="edition-judgments"><h2>本期原文的判断与失效条件</h2><p>可逐笔核算的条件单独登记。保留原句的定性判断用于复核，不进入命中率。</p>'
    for market, track in sealed["tracks"].items():
        text += (f'<details><summary>{names[market]}</summary><p>{escape(track["judgment"])}</p>'
                 f'<p>失效条件　{escape(track["invalidation"])}</p></details>')
    evidence = []
    for path in sorted(folder.glob("*/deployment.json"), reverse=True)[:12]:
        receipt = json.loads(path.read_bytes())
        proof = receipt["proof"]
        if not proof.startswith("https://api.github.com/repos/nanless/global-investment-research/deployments/"):
            raise ValueError("公开时间的凭据地址不符")
        evidence.append((escape(receipt["edition_id"].replace("_", " ")), escape(stamp(receipt["public_at"])),
                         str(receipt["rules_evidenced_before_window"]), str(receipt["rules_already_started"]),
                         f'<a href="{escape(proof, quote=True)}">复核公开记录</a>'))
    if evidence:
        text += table(("期号", "已公开时间（北京）", "窗口开始前有据", "窗口已开始", "出处"), evidence)
    return text + "</section>" + render_event_evidence(root, state)
