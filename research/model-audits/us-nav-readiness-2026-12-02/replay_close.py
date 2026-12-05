"""Verify the observed December 2 US fund trial using only its private objects."""

from argparse import ArgumentParser
from datetime import datetime, timedelta
from hashlib import sha256
from io import BytesIO
from math import isclose
from pathlib import Path
from re import fullmatch, search
from statistics import mean
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile
from unittest.mock import patch
import json
import sys

from probe import BASE, CODES, TARGET, funds, ledger, nav_rows

CASE = Path(__file__).with_name("postclose-evidence.json")
XLRE_NAV = "https://www.ssga.com/library-content/products/fund-data/etfs/us/navhist-us-en-xlre.xlsx"


def read_object(archive, key, size=None):
    if not fullmatch("[0-9a-f]{64}", key):
        raise ValueError("封存对象摘要格式无效")
    raw = (archive / "objects" / key).read_bytes()
    if sha256(raw).hexdigest() != key or (size is not None and len(raw) != size):
        raise ValueError(f"封存对象摘要或长度不符 {key}")
    return raw


def install(view, path, raw):
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("封存路径超出临时目录")
    path = view / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as file:
        file.write(raw)


class OfflineResponse:
    def __init__(self, raw):
        self.raw = raw

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return self.raw


def replay_initial(packet, responses, catalog, rules, archive):
    received = {response["url"]: response for response in responses}
    if len(received) != len(responses):
        raise ValueError("初次采集重复响应地址")
    cutoff = datetime.fromisoformat(packet["quote_cutoff"])
    saved_at = datetime.fromisoformat(packet["captured_at"])
    if (packet["rules"] != rules or packet["catalog_edition"] != catalog["edition_id"]
            or tuple(row["code"] for row in packet["rows"]) != CODES
            or funds.target("us-stock", cutoff, rules) != TARGET):
        raise ValueError("基金名录、日历或目标交易日不符")
    used = set()

    def open_raw(request, *args, **kwargs):
        url = request.full_url
        meta = received[url]
        arrived = datetime.fromisoformat(meta["received_at"])
        if meta["status"] != 200 or not cutoff <= arrived <= saved_at:
            raise ValueError("初次收件状态或时间不符")
        used.add(url)
        return OfflineResponse(read_object(archive, meta["sha256"], meta["bytes"]))

    def source_rows(row):
        return [row["price"], row["alternate"], row["historical_alternate"], *row["nav"]]

    items = {row["code"]: row for row in catalog["etfs"] if row["code"] in CODES}
    with patch.object(funds, "urlopen", open_raw), patch.object(
        funds.non_equity_us_nav, "build_opener", lambda *_: SimpleNamespace(open=open_raw)
    ):
        actual = [funds.collect(items[code], cutoff, rules) for code in CODES]
    if used != set(received):
        raise ValueError("初次原件与行情、净值解析入口未全部对应")
    if len(packet["rows"]) != len(actual):
        raise ValueError("初次基金观察行数不符")
    for expected, row in zip(packet["rows"], actual):
        exp_sources, act_sources = source_rows(expected), source_rows(row)
        if len(exp_sources) != len(act_sources):
            raise ValueError("初次基金来源项数量不符")
        for old, new in zip(exp_sources, act_sources):
            meta = received[old["url"]]
            delay = (datetime.fromisoformat(old["received_at"].replace("Z", "+00:00"))
                     - datetime.fromisoformat(meta["received_at"].replace("Z", "+00:00"))).total_seconds()
            if not -1 < delay < 2:
                raise ValueError("模型收件记录与原始响应时间不符")
            # 解析程序会记录本次机器时间。指标使用原响应对应的真实历史收件时间。
            new["received_at"] = old["received_at"]
        if expected != row:
            raise ValueError("初次基金观察无法逐项复算")


def follow_up(initial, captured_at, response, raw):
    cutoff = datetime.fromisoformat(initial["quote_cutoff"])
    arrival = datetime.fromisoformat(response["received_at"])
    if (response["status"] != 200 or response["url"] not in {
            XLRE_NAV + "?asOf=" + TARGET, XLRE_NAV + "?download=1"
    } or not cutoff < datetime.fromisoformat(initial["captured_at"]) < arrival <= datetime.fromisoformat(captured_at)):
        raise ValueError("XLRE精确净值收件状态、来源或截点不符")
    start = (datetime.fromisoformat(TARGET) - timedelta(days=230)).date().isoformat()
    series = funds.market_observations.nav_history(raw, "XLRE", start, TARGET)
    row = next(r for r in initial["rows"] if r["code"] == "XLRE")
    prior = dict(row["nav"][0]["series"])
    new = dict(series)
    if TARGET in prior or BASE not in prior or new.get(BASE) != prior[BASE] or TARGET not in new:
        raise ValueError("XLRE原版或较晚交易日净值不符")
    nav = {"name": "道富历史单位净值", "url": response["url"], "response_sha256": response["sha256"],
           "received_at": response["received_at"], "series": series}
    return {**initial, "captured_at": captured_at, "rows": [{**row, "nav": [*row["nav"], nav]}]}


def network_off(event, _args):
    if event.startswith(("socket.", "subprocess.")) or event in {"os.system", "os.posix_spawn"}:
        raise RuntimeError("基金结算复验限离线文件")


def target_rows(result):
    return {row["code"]: row for row in result["rows"]
            if row["venue"] == "us-stock" and row["target_day"] == TARGET and row["code"] in CODES}


def check_close_origins(evidence, raw_by_sha, result):
    """Confirm the venue-close labels without using the bid/ask or indicative fields."""
    close = evidence["regular_closes_usd"]
    products = {
        "GLDM": "/us/en/individual/etfs/spdr-gold-minishares-gldm",
        "GLD": "/us/en/individual/etfs/spdr-gold-shares-gld",
        "XLRE": "/us/en/institutional/etfs/state-street-real-estate-select-sector-spdr-etf-xlre",
    }
    diagnostic = {r["url"]: r for r in evidence["diagnostics"]}
    date_label = datetime.fromisoformat(TARGET).strftime("%b %d %Y")
    for code, path in products.items():
        row = diagnostic["https://www.ssga.com" + path]
        body = raw_by_sha[row["sha256"]].decode()
        head = search(r"Fund Market Price\s*<span[^>]*>as of " + date_label + r"</span>", body)
        if not head:
            raise ValueError(f"发行人页面缺目标交易日的挂牌收盘 {code}")
        table = body[head.end():].split("</table>", 1)[0]
        quote = search(r"Primary Listing Exchange\.</p>[\s\S]+?<td class=\"data\">\$([0-9.]+)</td>", table)
        if row["status"] != 200 or not quote or float(quote[1]) != close[code]:
            raise ValueError(f"挂牌所官方收盘字段无法复算 {code}")
    gdx_nav = result["GDX"]["evidence"]["nav"][0]
    with ZipFile(BytesIO(raw_by_sha[gdx_nav["response_sha256"]])) as book:
        strings = ["".join(cell.itertext()) for cell in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        target_sheet = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
        def cell(ref):
            element = target_sheet.find(f".//{{*}}c[@r='{ref}']")
            value = element.findtext("{*}v")
            return strings[int(value)] if element.get("t") == "s" else value
        if (cell("E2") != "Last Trade"
                or datetime.strptime(cell("A3"), "%m/%d/%Y").date().isoformat() != TARGET
                or float(cell("E3")) != close["GDX"]):
            raise ValueError("VanEck原件目标交易日成交字段无法复算")

    # Nasdaq distributes these other-venue ETFs as Close/Last, not Nasdaq NOCP.
    for code in CODES:
        rows = [r for r in evidence["diagnostics"] if
                urlsplit(r["url"]).hostname == "api.nasdaq.com"
                and urlsplit(r["url"]).path == f"/api/quote/{code}/historical"]
        if len(rows) != 1 or rows[0]["status"] != 200:
            raise ValueError(f"纳斯达克日线回执缺失 {code}")
        raw = raw_by_sha[rows[0]["sha256"]]
        if (json.loads(raw)["data"]["tradesTable"]["headers"]["close"] != "Close/Last"
                or dict(funds.nasdaq_days(raw, code)).get(TARGET) != close[code]):
            raise ValueError(f"纳斯达克日线常规场收盘无法复算 {code}")


def replay(evidence, archive, view):
    if evidence["version"] != 1 or evidence["target_day"] != TARGET:
        raise ValueError("核验案例版次不符")
    by_sha = {}
    for batch in ("initial_responses", "diagnostics"):
        for response in evidence[batch]:
            key = response["sha256"]
            by_sha[key] = read_object(archive, key, response["bytes"])
    for entry in evidence["baseline"]:
        install(view, entry["path"], read_object(archive, entry["sha256"]))
    catalog = json.loads((view / "equity/state/etf_universe.json").read_bytes())
    rules = json.loads((view / "equity/state/market_state.json").read_bytes()).get("calendar_overrides", [])
    base = ledger.load_verified(view)
    previous_targets = target_rows(base)
    if set(previous_targets) != set(CODES) or any(x["outcome"] for x in previous_targets.values()):
        raise ValueError("原始未结算分母或既有账不符")
    original_pointer = (view / funds.DIR / "latest.json").read_bytes()
    initial_id, next_id = evidence["initial_snapshot_sha256"], evidence["xlre_follow_up_snapshot_sha256"]
    initial = json.loads(read_object(archive, initial_id))
    replay_initial(initial, evidence["initial_responses"], catalog, rules, archive)

    xlre, second_route = evidence["xlre_follow_up"], evidence["xlre_second_route"]
    if (xlre["url"] == second_route["url"] or xlre["sha256"] != second_route["sha256"]
            or xlre not in evidence["diagnostics"] or second_route not in evidence["diagnostics"]):
        raise ValueError("XLRE两条发行人下载地址回执不符")
    follow_up_at = evidence["xlre_follow_up_captured_at"]
    exact_workbook = by_sha[xlre["sha256"]]
    later = follow_up(initial, follow_up_at, xlre, exact_workbook)
    follow_up(initial, follow_up_at, second_route, exact_workbook)
    if funds.quotes.encoded(later) != read_object(archive, next_id):
        raise ValueError("后续XLRE观察无法逐字节复算")

    for digest in (initial_id, next_id):
        install(view, funds.DIR / (digest + ".json"), read_object(archive, digest))
    hashes = {}
    for code, digest in evidence["outcome_hashes"].items():
        if code not in CODES:
            raise ValueError("结算记录超出核验范围")
        dest = ledger.DIR / "outcomes/us-stock" / TARGET / (code + ".json")
        content = read_object(archive, digest)
        hashes[code] = (dest, digest, content, json.loads(content))
    if set(hashes) != set(CODES):
        raise ValueError("本案例应有四份独立基金结算")
    if hashes["XLRE"][3]["input_sha256"] != next_id or any(
        hashes[code][3]["input_sha256"] != initial_id for code in CODES if code != "XLRE"
    ):
        raise ValueError("首次采集与XLRE后到净值混淆")

    archives = ledger.all_archives(view, {})
    cutoff = datetime.fromisoformat(later["captured_at"])
    registrations = view / ledger.DIR / "registrations/us-stock"
    for path in sorted(registrations.glob(TARGET + "*.json")):
        record = ledger.recheck_registration(view, path, {})
        initial_at = datetime.fromisoformat(initial["captured_at"])
        if ledger.joined_outcomes(record, archives, initial_at - timedelta(microseconds=1)):
            raise ValueError("初次快照前已出现当日配对")
        just_before = ledger.joined_outcomes(record, archives, cutoff - timedelta(microseconds=1))
        expected = {e["code"] for e in record["entries"]} - {"XLRE"}
        if set(just_before) != expected:
            raise ValueError("XLRE提早进入结算或早先三只丢失")
    for dest, digest, content, _ in hashes.values():
        install(view, dest, content)
        install(view, dest.with_suffix(".sha256"), (digest + "\n").encode())
    after = ledger.load_verified(view)
    current = target_rows(after)
    if ((view / funds.DIR / "latest.json").read_bytes() != original_pointer
            or [r for r in base["rows"] if r not in previous_targets.values()]
            != [r for r in after["rows"] if r not in current.values()]
            or after["settled"] != base["settled"] + len(CODES)
            or after["physical_gold"]["complete_days"] != base["physical_gold"]["complete_days"] + 1):
        raise ValueError("生产指针、其他试验或目标日分母不符")
    independent_day = {r["target_day"] for r in current.values()}
    result = {code: current[code]["outcome"] for code in CODES}
    if len(independent_day) != 1 or any(not isclose(
        result[code]["close"], evidence["regular_closes_usd"][code], abs_tol=0.00001, rel_tol=0
    ) for code in CODES):
        raise ValueError("当日收盘或独立日期分母不符")
    check_close_origins(evidence, by_sha, result)
    for code in CODES:
        for nav in result[code]["evidence"]["nav"]:
            raw = by_sha[nav["response_sha256"]]
            dates = (funds.gld_reference(raw, TARGET)["series"]
                     if nav["url"] == funds.commodities.GLD_ARCHIVE else nav_rows(code, raw))
            if dict(dates).get(TARGET) != result[code]["nav"]:
                raise ValueError(f"发行人原件目标日净值不符 {code}")
    return {
        "captured_at": initial["captured_at"],
        "xlre_follow_up_captured_at": later["captured_at"],
        "target_day": TARGET, "independent_dates": len(independent_day),
        "quotes_verified": {code: {
            k: result[code][k] for k in ("close", "nav", "realized_premium_pct", "absolute_error_pp", "baseline_error_pp")
        } for code in CODES},
        "model_mae_pp": mean(o["absolute_error_pp"] for o in result.values()),
        "baseline_mae_pp": mean(o["baseline_error_pp"] for o in result.values()),
        "settled_before": base["settled"], "settled_in_isolated_view": after["settled"],
        "physical_gold_complete_dates_before": base["physical_gold"]["complete_days"],
        "physical_gold_complete_dates_in_isolated_view": after["physical_gold"]["complete_days"],
        "original_ledger_written": False,
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    args = parser.parse_args()
    sys.addaudithook(network_off)
    with TemporaryDirectory(prefix="fund-settlement-replay-") as folder:
        output = replay(json.loads(CASE.read_bytes()), args.archive.expanduser(), Path(folder))
    print(json.dumps(output, ensure_ascii=False, indent=2))
