"""Reader-facing coverage and exact editorial forecast records for the scorecard."""

from __future__ import annotations

from datetime import datetime
from html import escape
import json
import re

if __package__:
    from . import edition_research as runs
    from .equity_research_page import stamp, table
    from .gir_core.cas import read_cas_json
    from .gir_core.events import event_record_error, policy_news
else:
    import edition_research as runs
    from equity_research_page import stamp, table
    from gir_core.cas import read_cas_json
    from gir_core.events import event_record_error, policy_news


def ready(rows, key):
    return f"{sum(r.get(key) is not None for r in rows)} / {len(rows)}"


def render_event_evidence(root, state):
    path = root / "equity/state/policy_calendar.json"
    if not path.is_file():
        return ""
    calendar = json.loads(path.read_bytes())
    if calendar.get("edition_id") != state["edition_id"]:
        return ""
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
        return ""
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
    return text + "</section>"


def render(root, state, assets):
    edition = state["edition_id"]
    if edition[:15] < runs.FIRST_EDITION:
        return ""
    cutoff = datetime.fromisoformat(state["as_of_cst"])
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
            + table(("项目", "相对正文截点", "核对结束（北京）", "实际覆盖或查阅位置"), rows) + "</section>")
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
