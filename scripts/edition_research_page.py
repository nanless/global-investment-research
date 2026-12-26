"""Reader-facing coverage and exact editorial forecast records for the scorecard."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, datetime
from html import escape
import json
import re

if __package__:
    from . import edition_research as runs
    from .equity_research_page import stamp, table
    from .gir_core.cas import read_cas_json
    from .gir_core.events import event_record_error, policy_news
    from .fund_observations import current_fund_evidence as _current_fund_evidence
    from .news_candidates import TOPIC_LIMITS, is_news_source_name
else:
    import edition_research as runs
    from equity_research_page import stamp, table
    from gir_core.cas import read_cas_json
    from gir_core.events import event_record_error, policy_news
    from fund_observations import current_fund_evidence as _current_fund_evidence
    from news_candidates import TOPIC_LIMITS, is_news_source_name


NEWS_SOURCE_STATES = ("取得线索", "没有符合时窗的线索", "取数失败")
NEWS_TOPIC_LABELS = {
    "a_share": "A股", "hk_stock": "港股", "us_stock": "美股", "global_satellite": "其他海外市场",
    "sectors": "行业和产业链", "companies": "公司公告", "funds": "基金", "rates": "利率和债券",
    "fx": "外汇", "gold": "黄金", "commodities": "大宗商品", "macro": "宏观经济",
    "politics": "时政和监管", "channels": "个人投资渠道",
}


def ready(rows, key):
    return f"{sum(r.get(key) is not None for r in rows)} / {len(rows)}"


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
    if batch := source.get("batch"):
        names = {"a-share": "A 股", "hk-stock": "港股", "us-stock": "美股"}
        counts = batch.get("issuer_counts", {})
        parts = []
        for market, name in names.items():
            row = counts.get(market, {})
            checked, assigned = row.get("checked"), row.get("assigned")
            if type(checked) is int and type(assigned) is int and 0 <= checked <= assigned:
                parts.append(f"{name} {checked}/{assigned}")
        if parts:
            state += " · 公告索引已核对 " + "、".join(parts)
    if source.get("window_clock_precision") == "day":
        state += " · 索引按日期"
    elif source.get("window_clock_precision") == "timestamp" and not source.get("window_complete"):
        state += " · 时段未查全"
    return state


def _checked_news_sources(collection):
    states = {}
    for source in collection["sources"]:
        if (not isinstance(source, dict) or not is_news_source_name(source.get("name"))
                or source.get("state") not in NEWS_SOURCE_STATES or source["name"] in states):
            raise ValueError("编辑线索收件来源或取数状态无效")
        states[source["name"]] = source
    with_leads = {name for name, source in states.items() if source["state"] == "取得线索"}
    observed_sources = Counter()
    for lead in collection["candidates"]:
        if not isinstance(lead, dict) or not is_news_source_name(lead.get("feed")):
            raise ValueError("编辑线索缺少已知来源")
        observed_sources[lead["feed"]] += 1
    if set(observed_sources) != with_leads:
        raise ValueError("编辑线索与逐源取数状态不符")
    version = collection.get("schema_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("编辑线索收件版本无效")
    if version == 2:
        _check_news_scope(collection, states, observed_sources)
    return Counter(source["state"] for source in states.values())


def _check_news_scope(collection, sources, observed):
    coverage = collection.get("coverage")
    if not isinstance(coverage, dict) or coverage.keys() != TOPIC_LIMITS.keys():
        raise ValueError("新闻主题覆盖清单无效")
    for name, source in sources.items():
        topics = source.get("topics")
        count = source.get("candidate_count")
        if (not isinstance(topics, list) or not topics
                or any(not isinstance(topic, str) or topic not in TOPIC_LIMITS for topic in topics)
                or len(set(topics)) != len(topics)
                or type(source.get("window_complete")) is not bool
                or type(count) is not int or count != observed[name]
                or (source["state"] == "取数失败" and source["window_complete"])):
            raise ValueError("逐源新闻主题或计数无效")
    if any(lead.get("topics") != sources[lead["feed"]]["topics"] for lead in collection["candidates"]):
        raise ValueError("新闻线索主题与来源不符")
    for topic, scope in coverage.items():
        expected = {name for name, source in sources.items() if topic in source["topics"]}
        failed = {name for name in expected if sources[name]["state"] == "取数失败"}
        if not isinstance(scope, dict):
            raise ValueError("新闻主题覆盖清单无效")
        groups = {}
        for label in ("planned_sources", "attempted_sources", "successful_sources", "failed_sources"):
            names = scope.get(label)
            if (not isinstance(names, list) or not all(is_news_source_name(name) for name in names)
                    or len(set(names)) != len(names)):
                raise ValueError("新闻主题来源清单无效")
            groups[label] = set(names)
        remainder = scope.get("unsearched")
        count = scope.get("candidate_count")
        if (groups["attempted_sources"] != expected or not expected <= groups["planned_sources"]
                or groups["failed_sources"] != failed or groups["successful_sources"] != expected - failed
                or type(count) is not int or count != sum(observed[name] for name in expected)
                or not isinstance(remainder, list) or not remainder or not all(
                    isinstance(line, str) and line.strip() for line in remainder
                )):
            raise ValueError("新闻主题结果与逐源回执不符")


def _news_source_label(name):
    if name == "edition_filings_batch":
        return "三市逐股公告索引"
    family, _, code = name.partition(":")
    label = {
        "szse_stock": "深交所股票公告", "szse_fund": "深交所基金公告",
        "sse_stock": "上交所股票公告", "sse_fund": "上交所基金公告", "bse_stock": "北交所股票公告",
        "hkex_stock": "港交所股票公告", "hkex_fund": "港交所基金公告",
        "us_stock": "美国证监会公司披露", "us_fund": "美国证监会基金披露",
        "jp_stock": "日本交易所公司披露", "jp_fund": "日本交易所基金披露",
        "twse_stock": "台湾证交所公司披露", "chinaamc_fund": "华夏基金公告",
    }.get(family)
    return f"{label}（{code.partition('@')[0]}）" if label else name


def _news_scope_table(collection):
    if collection.get("schema_version") != 2:
        return ""
    coverage = collection["coverage"]
    rows = []
    for topic, label in NEWS_TOPIC_LABELS.items():
        scope = coverage[topic]
        rows.append((
            escape(label), f'{len(scope["attempted_sources"])} / {len(scope["planned_sources"])}',
            str(len(scope["failed_sources"])), str(scope["candidate_count"]),
            escape("。".join(scope["unsearched"]).rstrip("。") + "。"),
        ))
    return (
        '<details><summary>按主题查看已经查过的范围和缺口</summary>'
        '<p>一条线索可以关联多个主题。近期订阅和公告首页只能反映取件时可见的内容。</p>'
        + table(("查找方向", "已查来源", "失败", "待核线索", "本轮资料边界"), rows) + "</details>"
    )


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
                (escape(_news_source_label(source["name"])), escape(_news_source_result(source)))
                for source in collection["sources"]
            ]) + _news_scope_table(collection) + "</details>"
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
    available = policy_news({**calendar, "event_records": records, "policy_briefs": []}, state["as_of_cst"],
                            include_inactive=True, evidence_root=root)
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
    record_summary = (
        f'结构化事件共保存 {len(records)} 份版本，下表列 {len(rows)} 条事件的最近状态。'
        if rows
        else f'结构化事件共保存 {len(records)} 份版本，截至正文截点暂无可列示的结构化事件记录。'
    )
    text = ('<section class="factor-section" id="event-evidence"><h2>新闻的来源与时间</h2>'
            f'<p>本期 {len(briefs)} 条简报中，{dated} 条单列公布时刻。'
            f'{record_summary}'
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
    _md_link_re = re.compile(r"\[([^\]]+)\]\((https://[^)\s]+)\)")
    _md_code_re = re.compile(r"`([^`\n]+)`")
    _md_bold_re = re.compile(r"\*\*([^*\n]+)\*\*")

    def _esc_bold(text_seg: str) -> str:
        parts: list[str] = []
        cursor = 0
        for bm in _md_bold_re.finditer(text_seg):
            parts.append(escape(text_seg[cursor:bm.start()]))
            parts.append(f"<strong>{escape(bm.group(1))}</strong>")
            cursor = bm.end()
        parts.append(escape(text_seg[cursor:]))
        return "".join(parts)

    def _esc_inline(chunk: str) -> str:
        parts: list[str] = []
        cursor = 0
        for cm in _md_code_re.finditer(chunk):
            parts.append(_esc_bold(chunk[cursor:cm.start()]))
            parts.append(f"<code>{escape(cm.group(1))}</code>")
            cursor = cm.end()
        parts.append(_esc_bold(chunk[cursor:]))
        return "".join(parts)

    def _esc_with_md_links(raw_txt: str) -> str:
        out: list[str] = []
        pos = 0
        for m in _md_link_re.finditer(raw_txt):
            out.append(_esc_inline(raw_txt[pos:m.start()]))
            out.append(f'<a href="{escape(m.group(2), quote=True)}" rel="noreferrer">{_esc_inline(m.group(1))}</a>')
            pos = m.end()
        out.append(_esc_inline(raw_txt[pos:]))
        return "".join(out)

    text += '<section class="factor-section" id="edition-judgments"><h2>本期原文的判断与失效条件</h2><p>可逐笔核算的条件单独登记。保留原句的定性判断用于复核，不进入命中率。</p>'
    for market, track in sealed["tracks"].items():
        text += (f'<details><summary>{names[market]}</summary><p>{_esc_with_md_links(track["judgment"])}</p>'
                 f'<p>失效条件　{_esc_with_md_links(track["invalidation"])}</p></details>')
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
