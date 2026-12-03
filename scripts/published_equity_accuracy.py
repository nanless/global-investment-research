"""Audit evidenced publication, historical scorecard statements, and pre-open focus lists.

This bounded audit covers the repository's launch through the November 30 Asian
close. The capture uses immutable Git blobs and successful Pages runs. Offline
checking uses the frozen JSON files. A report colour is a risk designation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import subprocess
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
INPUT = Path("equity/state/published_equity_accuracy_inputs.json")
OUTPUT = Path("equity/state/published_equity_accuracy.json")
FRAME = "2026-11-30T18:00:00+08:00"
REPO = "nanless/global-investment-research"
SCORE = "equity/daily/SCORECARD.md"
CST = ZoneInfo("Asia/Shanghai")
MARKETS = {
    "a_share": ("a", CST),
    "hk_stock": ("hk", ZoneInfo("Asia/Hong_Kong")),
    "us_stock": ("us", ZoneInfo("America/New_York")),
}
SESSIONS = {
    "a_share": (23, 24, 25, 26, 27, 30),
    "hk_stock": (23, 24, 25, 26, 27, 30),
    "us_stock": (23, 24, 25, 27),
}
COLOURS = {"🟢": "底座", "🔵": "未来主攻", "🟡": "分歧观察", "🔴": "高危回避"}
TAGS = (
    ("算力高开", "盘中路径及交易纪律"),
    ("COST", "除息制度及风险提示"),
    ("5 年期", "附条件的美债拍卖"),
    ("DELL", "财报事件及交易纪律"),
    ("中期借贷便利", "货币操作与债券判断"),
    ("CVX", "行业及两只个股的混合判断"),
    ("123080", "转债日历及操作边界"),
    ("688256", "盘中路径及交易纪律"),
    ("感恩节", "多市场混合风险"),
    ("06181", "基金及除息股风险"),
    ("小米", "盈利事实及市场风险"),
    ("513100", "场内基金交易风险"),
    ("亚盘纳指", "多市场及复牌风险"),
    ("18,058", "成交条件及仓位"),
    ("核心通胀", "流动性及交易纪律"),
    ("MSTR", "指数调仓及流量"),
    ("815", "缩量及仓位边界"),
    ("WMT", "估值及基金风险"),
    ("黄金", "非权益资产"),
    ("UNH", "监管事件"),
    ("听证", "事件日历"),
    ("03750", "两地估值及交易纪律"),
    ("恒生系列", "指数调仓及流量"),
    ("央行", "仓位及宏观事件"),
)
SCORE_ROW = re.compile(r"^\| \d{4}-\d\d-\d\d \d\d:\d\d \|")
BAR_KEYS = ("open", "high", "low", "close", "volume")
GITHUB = "https://github.com/" + REPO
DAYQUOT = "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d261127e.htm"
MEITUAN = (
    "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1127/2026112700342_c.pdf"
)
DIVIDEND = (
    "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1125/2026112500539_c.pdf"
)
PLACING = "https://www.hkexnews.hk/listedco/listconews/sehk/2026/1127/2026112700003.pdf"


def encode(data):
    return (
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()


def instant(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("出版及交易时刻必须包含时区")
    return parsed


def raw_git(root, sha, path):
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("需要完整提交号")
    return subprocess.check_output(["git", "show", f"{sha}:{path}"], cwd=root)


def parse_card(text):
    out = []
    for line_no, line in enumerate(text.splitlines(), 1):
        if SCORE_ROW.match(line):
            fields = [s.strip() for s in line.strip("|").split("|")]
            if len(fields) != 6:
                raise ValueError("记分卡表格列数不符")
            out.append(
                dict(
                    zip(
                        (
                            "locked",
                            "market",
                            "claim",
                            "deadline",
                            "label",
                            "conclusion",
                        ),
                        fields,
                    ),
                    line=line_no,
                )
            )
    return out


def ref(receipt, path, n):
    return {
        "commit": receipt["commit"],
        "available_by": receipt["completed_at"],
        "deployment_url": receipt["url"],
        "source_url": f"{GITHUB}/blob/{receipt['commit']}/{path}#L{n}",
    }


def focus_rows(text, market):
    """Recognize a labelled, single-security table row and preserve every unmatched colour row."""
    rows = []
    for line_no, line in enumerate(
        text.split("<!-- DAILY_META_JSON")[0].splitlines(), 1
    ):
        if not line.startswith("|"):
            continue
        cells = line.strip("|").split("|")
        if len(cells) < 3:
            continue
        first = cells[0]
        colours = [v for char, v in COLOURS.items() if char in first]
        if len(colours) != 1:
            continue
        pat = {
            "a_share": r"`([0-9]{6})`",
            "hk_stock": r"`([0-9]{5})(?:\.HK)?`",
            "us_stock": r"`([A-Z]{1,6}(?:\.[A-Z])?)`",
        }[market]
        codes = re.findall(pat, first)
        code = codes[0] if len(codes) == 1 else None
        if code and market == "hk_stock":
            code += ".HK"
        rows.append({"line": line_no, "code": code, "label": colours[0], "quote": line})
    return rows


def latest_before(receipts, cutoff):
    eligible = [r for r in receipts if instant(r["completed_at"]) < cutoff]
    return max(eligible, key=lambda r: instant(r["completed_at"]), default=None)


def get_web(url):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
    with urlopen(req, timeout=35) as conn:
        return conn.read()


def nasdaq_rows(ticker):
    url = (
        f"https://api.nasdaq.com/api/quote/{ticker}/historical?assetclass=stocks"
        "&fromdate=2026-11-23&todate=2026-11-25&limit=10"
    )
    data = json.loads(get_web(url))["data"]
    if data["symbol"] != ticker:
        raise ValueError("纳斯达克返回了其他证券")
    closes = {
        datetime.strptime(row["date"], "%m/%d/%Y").date().isoformat(): float(
            row["close"].strip("$").replace(",", "")
        )
        for row in data["tradesTable"]["rows"]
    }
    return {"source_url": url, "closes": closes}


def collect(root, receipts):
    frame = instant(FRAME)
    receipts = sorted(
        (r for r in receipts if instant(r["completed_at"]) <= frame),
        key=lambda r: r["completed_at"],
    )
    if not receipts:
        raise ValueError("没有发布凭证")
    last = receipts[-1]
    score_versions = {}
    for receipt in receipts:
        table = raw_git(root, receipt["commit"], SCORE)
        if table not in score_versions:
            score_versions[table] = (receipt, parse_card(table.decode()))
    current = parse_card(raw_git(root, last["commit"], SCORE).decode())
    if len(current) != len(TAGS):
        raise ValueError("审计期末记分卡结构有变化")
    for card, (needle, kind) in zip(current, TAGS):
        if needle not in card["claim"]:
            raise ValueError(f"记分卡分类失配 {card['claim']}")
        card["kind"] = kind
        card["source"] = ref(last, SCORE, card["line"])
        earlier = None
        for receipt, historical in score_versions.values():
            same = [
                r
                for r in historical
                if r["locked"] == card["locked"]
                and r["market"] == card["market"]
                and needle in r["claim"]
            ]
            if len(same) > 1:
                raise ValueError("原文匹配不唯一")
            if same:
                earlier = dict(
                    ref(receipt, SCORE, same[0]["line"]),
                    claim=same[0]["claim"],
                    label=same[0]["label"],
                )
                break
        card["first_evidence"] = earlier

    saved = raw_git(root, last["commit"], "equity/state/market_state.json")
    edition = json.loads(saved)["edition_id"]
    price_shards = {}
    for market, (shard, _) in MARKETS.items():
        path = "equity/state/klines/stocks_" + shard + ".json"
        pack = json.loads(raw_git(root, last["commit"], path))
        price_shards[market] = (path, {v["code"]: v for v in pack["series"].values()})
    sessions = []
    for market, days in SESSIONS.items():
        for day in days:
            dt = datetime(2026, 11, day, 9, 30, tzinfo=MARKETS[market][1])
            session = {
                "market": market,
                "date": dt.date().isoformat(),
                "opens_at": dt.isoformat(),
                "rows": [],
            }
            sessions.append(session)
            latest = latest_before(receipts, dt)
            if latest is None:
                session["status"] = "开盘前无本仓发布凭证"
                continue
            state = json.loads(
                raw_git(root, latest["commit"], "equity/state/market_state.json")
            )
            path = "equity/" + state["markets"][market]["latest_daily"]
            original = raw_git(root, latest["commit"], path).decode()
            session.update(source=ref(latest, path, 1), report_path=path)
            session["rows"] = focus_rows(original, market)
            session["status"] = (
                "已核表格" if session["rows"] else "当时最近一期无可提取的四色焦点股表"
            )
            for row in session["rows"]:
                row["source"] = ref(latest, path, row["line"])
                shard, stock = price_shards[market]
                quote = stock.get(row["code"], {})
                row["name"] = quote.get("name")
                bars = [b for b in quote.get("bars", []) if b[0] == session["date"]]
                if len(bars) > 1:
                    raise ValueError("个股同日行情重复")
                if bars:
                    row["bar"] = dict(
                        zip(BAR_KEYS, bars[0][1:]),
                        date=bars[0][0],
                        code=quote["code"],
                        provider=quote["provider"],
                        source_url=f"{GITHUB}/blob/{last['commit']}/{shard}",
                    )
    # These operator-reviewed probes match distinct forecasts/observations; an unquantified
    # risk and an earnings comparison are deliberately kept out of directional hit counts.
    hk = next(
        s for s in sessions if s["market"] == "hk_stock" and s["date"] == "2026-11-27"
    )
    latest = latest_before(receipts, instant(hk["opens_at"]))
    path = hk["report_path"]
    quotes = {}
    for name, needles in {
        "shenhua": ("38.10", "神华", "短压"),
        "meituan": ("1,132", "22 亿", "03690"),
        "laopu": ("🔴", "06181", "除净"),
    }.items():
        # The morning file was revised after the opening bell. Find each exact text
        # in an actually deployed revision, including revisions later that day.
        for receipt in receipts:
            if instant(receipt["completed_at"]) < instant(latest["completed_at"]):
                continue
            original = raw_git(root, receipt["commit"], path).decode().splitlines()
            candidates = [
                (i, l)
                for i, l in enumerate(original, 1)
                if all(t in l for t in needles)
            ]
            if candidates:
                i, l = candidates[0]
                quotes[name] = {"quote": l, "source": ref(receipt, path, i)}
                break
        if name not in quotes:
            raise ValueError("未找到原句：" + name)
    hk_raw = get_web(DAYQUOT)
    lines = hk_raw.decode("latin1").splitlines()
    hk_quotes = {}
    for code, label in [("1088", "CHINA SHENHUA"), ("6181", "LAOPU GOLD")]:
        for i, line in enumerate(lines[:-1]):
            if re.search(
                r"^\*?\s*"
                + code
                + r"\s+"
                + label
                + r"\s+HKD\s+[0-9.]+\s+[0-9.]+\s+[0-9.]+\s+[0-9,]+\s*$",
                line,
            ):
                a = line.split("HKD", 1)[1].split()
                b = lines[i + 1].split()
                hk_quotes[code] = {
                    "reference": float(a[0]),
                    "high": float(a[2]),
                    "close": float(b[0]),
                    "low": float(b[2]),
                    "source_url": DAYQUOT,
                    "raw_lines": [line, lines[i + 1]],
                }
                break
        if code not in hk_quotes:
            raise ValueError("港交所未返回指定证券报价 " + code)
    observations = json.loads(
        (root / "equity/state/market_observations.json").read_bytes()
    )["markets"]
    sectors = {}
    scenarios = {}
    for market, selected, days in [
        ("us_stock", {"SPY", "XLE", "XLK"}, ("2026-11-24", "2026-11-25")),
        ("a_share", {"000985", "000993"}, ("2026-11-26", "2026-11-27")),
        (
            "hk_stock",
            {"00011.00", "00011.01", "00011.08", "00011.10", "00011.02"},
            ("2026-11-26", "2026-11-27"),
        ),
    ]:
        observed = observations[market]
        for row in [observed["benchmark"], *observed["sectors"]]:
            if row["code"] in selected:
                sectors[row["code"]] = {
                    "name": row["name"],
                    "source_url": row["source_url"],
                    "closes": {d: v for d, v in row["series"] if d in days},
                }
        if market != "us_stock":
            session = next(
                s
                for s in sessions
                if s["market"] == market and s["date"] == "2026-11-27"
            )
            receipt = latest_before(receipts, instant(session["opens_at"]))
            path = session["report_path"]
            original = raw_git(root, receipt["commit"], path).decode().splitlines()
            i, l = next(
                (i, l)
                for i, l in enumerate(original, 1)
                if l.startswith("-") and "今日走势四情景" in l
            )
            scenarios[market] = {"quote": l, "source": ref(receipt, path, i)}
    return {
        "schema": 1,
        "as_of": FRAME,
        "frozen_at": datetime.now(CST).isoformat(timespec="seconds"),
        "scope": "本仓 GitHub Pages 的首次成功发布至 11 月 30 日亚洲收盘；不推定仓外读者曾提前看到原稿。",
        "edition": edition,
        "successful_runs": receipts,
        "scorecard": current,
        "focus_sessions": sessions,
        "primary_probes": {
            "quotes": quotes,
            "hk": hk_quotes,
            "sectors": sectors,
            "scenarios": scenarios,
            "nasdaq": {t: nasdaq_rows(t) for t in ("CVX", "XOM", "COST")},
            "meituan": {
                "source_url": MEITUAN,
                "original_unit": "人民币千元",
                "revenue": 115555935,
                "adjusted_profit": 1850333,
            },
            "corporate_action": {
                "dividend_source": DIVIDEND,
                "dividend_hkd": 21.05,
                "placing_source": PLACING,
                "placing_price": 38.10,
            },
        },
    }


def pct(start, end):
    if not all(
        type(n) in (int, float) and math.isfinite(n) and n > 0 for n in (start, end)
    ):
        raise ValueError("计算价格变化需要两个正数")
    return 100 * (end / start - 1)


def audit_card(cards, frame):
    # Earliest component in the published result, expressed in China time. A
    # composite can precede its nominal deadline and still include known results.
    first_components = (
        "24 09:30",
        "24 22:30",
        "25 02:00",
        "24 22:30",
        "25 09:20",
        "25 21:30",
        "26 09:30",
        "25 09:30",
        "26 09:30",
        "27 09:30",
        "25 12:15",
        "25 10:30",
        "27 10:30",
    )
    types = {
        "✅": "full",
        "⚠": "partial",
        "❌": "failed",
        "条件未触发": "untriggered",
        "⏳": "pending",
    }
    rows = []
    counts = Counter()
    for i, row in enumerate(cards):
        label = next(key for prefix, key in types.items() if prefix in row["label"])
        deadline = datetime.fromisoformat(row["deadline"]).replace(tzinfo=CST)
        first = instant(row["first_evidence"]["available_by"])
        due = deadline <= frame
        if due != (i < len(first_components)):
            raise ValueError("期限与本次审计清单不符")
        if due:
            window = datetime.fromisoformat("2026-11-" + first_components[i]).replace(
                tzinfo=CST
            )
            timing = (
                "可证实在首个核验事项发生前可读"
                if first < window
                else "可证实发布时部分事项已发生"
                if first < deadline
                else "最早核实发布已过验真节点"
            )
            counts[
                "before_first_component"
                if first < window
                else "partly_elapsed"
                if first < deadline
                else "after_deadline"
            ] += 1
        else:
            window = None
            timing = "尚未到原文验真节点"
        rows.append(
            dict(
                row,
                ordinal=i + 1,
                source_label=label,
                due=due,
                public_timing=timing,
                first_component_at=window.isoformat() if window else None,
            )
        )
        counts[label] += 1
    scored = sum(counts[k] for k in ("full", "partial", "failed"))
    return rows, dict(
        total=len(rows),
        due=sum(r["due"] for r in rows),
        editorial_scored=scored,
        **dict(counts),
        editorial_full_pct=round(100 * counts["full"] / scored, 2),
        editorial_including_partial_pct=round(
            100 * (counts["partial"] + counts["full"]) / scored, 2
        ),
        interpretation="含交易纪律、条件事件、债券、基金、行业与个股的人工复盘。百分比只复算原刊标签。",
    )


def bar_measures(row, day):
    bar = row.get("bar")
    if not row["code"]:
        return {"status": "表格缺少唯一股票代码"}
    if bar is None:
        return {"status": "封存行情缺指定交易日"}
    if bar["code"] != row["code"] or bar["date"] != day:
        raise ValueError("行情标的或日期与测试对象不符")
    o, h, l, c, v = [bar[k] for k in BAR_KEYS]
    if not all(type(x) in (float, int) and math.isfinite(x) for x in (o, h, l, c, v)):
        raise ValueError("非有限行情")
    if v == 0:
        return {"status": "无成交，开盘至收盘收益不可检验"}
    if v < 0 or l <= 0 or l > min(o, c) or h < max(o, c):
        raise ValueError("行情高低或成交量不符")
    return {
        "status": "可复算",
        "open_close_pct": round(pct(o, c), 5),
        "open_low_pct": round(pct(o, l), 5),
        "range_pct": round((h - l) / o * 100, 5),
    }


def audit_focus(inputs):
    sessions, securities, days = [], set(), set()
    by_colour = defaultdict(list)
    overall = Counter()
    spreads = []
    for session in inputs["focus_sessions"]:
        opening = instant(session["opens_at"])
        if opening.date().isoformat() != session["date"]:
            raise ValueError("开盘时刻与交易日不符")
        eligible = latest_before(inputs["successful_runs"], opening)
        if eligible and session["source"]["commit"] != eligible["commit"]:
            raise ValueError("报告未匹配实际开盘前的最后一次成功发布")
        if bool(eligible) != bool(session.get("source")):
            raise ValueError("盘前可得性与发布凭证冲突")
        seen = set()
        groups = defaultdict(list)
        rows = []
        for original in session["rows"]:
            if (
                original["source"]["commit"] != eligible["commit"]
                or instant(original["source"]["available_by"]) >= opening
            ):
                raise ValueError("开盘后稿件不能算作盘前可读")
            if original["code"] is not None and original["code"] in seen:
                raise ValueError("同一市场同一交易日个股重复")
            seen.add(original["code"])
            row = dict(original, **bar_measures(original, session["date"]))
            rows.append(row)
            overall[row["status"]] += 1
            if row["status"] == "可复算":
                securities.add((session["market"], row["code"]))
                days.add(session["date"])
                groups[row["label"]].append(row)
                by_colour[row["label"]].append(row)
        spread = None
        if groups["底座"] and groups["高危回避"]:
            spread = round(
                mean(r["open_close_pct"] for r in groups["底座"])
                - mean(r["open_close_pct"] for r in groups["高危回避"]),
                5,
            )
            spreads.append(spread)
        sessions.append(dict(session, rows=rows, base_minus_avoid_pp=spread))
    groups = {}
    for label, rows in by_colour.items():
        groups[label] = dict(
            n=len(rows),
            up=sum(r["open_close_pct"] > 0 for r in rows),
            down=sum(r["open_close_pct"] < 0 for r in rows),
            flat=sum(r["open_close_pct"] == 0 for r in rows),
            mean_open_close_pct=round(mean(r["open_close_pct"] for r in rows), 5),
            mean_open_low_pct=round(mean(r["open_low_pct"] for r in rows), 5),
            mean_range_pct=round(mean(r["range_pct"] for r in rows), 5),
        )
    summary = dict(
        market_sessions=len(sessions),
        session_status=dict(Counter(s["status"] for s in sessions)),
        row_status=dict(overall),
        rows=sum(overall.values()),
        usable=overall["可复算"],
        stocks=len(securities),
        dates=len(days),
        matched_market_sessions=len(spreads),
        base_outperformed=sum(s > 0 for s in spreads),
        equal_weight_mean_spread_pp=round(mean(spreads), 5) if spreads else None,
        groups=groups,
        interpretation="按开盘前最新公开版完整抽取四色表。档案行情来自腾讯，覆盖开收涨幅、开盘至最低和高低振幅。封存的双源复核另以未复权报价计算，除息前的百分比存在差异。风险分组未指定逐股预测期限或涨跌概率，样本集中且同股重复。",
    )
    return sessions, summary


def audit_cases(inputs):
    p = inputs["primary_probes"]
    rows = []
    card = inputs["scorecard"][5]
    original = {
        "source": card["first_evidence"],
        "quote": card["first_evidence"]["claim"],
    }

    def add(key, market, level, name, original, kind, result, interpretation, links):
        rows.append(
            dict(
                id=key,
                market=market,
                level=level,
                name=name,
                **original,
                kind=kind,
                result=result,
                interpretation=interpretation,
                primary_urls=links,
            )
        )

    def moves(codes, dates):
        result = {}
        for code in codes:
            q = p["sectors"][code]
            a, b = (q["closes"][d] for d in dates)
            result[code] = dict(
                opening_reference=a, close=b, change_pct=round(pct(a, b), 5)
            )
        return result

    def sector(key, market, name, original, codes, dates, kind, interpretation):
        result = moves(codes, dates)
        result["first_minus_second_pp"] = round(
            result[codes[0]]["change_pct"] - result[codes[1]]["change_pct"], 5
        )
        add(
            key,
            market,
            "行业",
            name,
            original,
            kind,
            result,
            interpretation,
            [p["sectors"][c]["source_url"] for c in codes],
        )

    sector(
        "us-energy-tech",
        "us_stock",
        "能源与科技",
        original,
        ("XLE", "XLK", "SPY"),
        ("2026-11-24", "2026-11-25"),
        "盘前判断可核对行业相对方向",
        "行业基金发行人单位净值提供同口径代理。一个市场日支持原文的行业分化；因果和长期效果另需证据。",
    )
    for ticker, reported in [("CVX", 1.06), ("XOM", 0.56)]:
        q = p["nasdaq"][ticker]
        start, end = q["closes"]["2026-11-24"], q["closes"]["2026-11-25"]
        actual = pct(start, end)
        add(
            ticker.lower(),
            "us_stock",
            "个股",
            ticker,
            original,
            "原刊事后涨跌事实复核",
            dict(
                previous_close=start,
                close=end,
                reported_pct=reported,
                actual_pct=round(actual, 5),
                agrees_at_published_precision=round(actual, 2) == reported,
                audit_quote=card["conclusion"],
                audited_conclusion_url=card["source"]["source_url"],
            ),
            "原稿将两家企业作为同一行业判断的例子。单股收盘表现逐只复核。",
            [q["source_url"]],
        )
    cost = inputs["scorecard"][1]
    reported = 1091.82
    actual = p["nasdaq"]["COST"]["closes"]["2026-11-24"]
    add(
        "cost",
        "us_stock",
        "个股",
        "好市多",
        {"quote": cost["conclusion"], "source": cost["source"]},
        "过期后可见的收盘事实复核",
        dict(
            reported_close=reported,
            actual_close=actual,
            difference_usd=round(actual - reported, 2),
        ),
        "除息日官收引述存在差额。此条最早可核的发布晚于验真期限。",
        [p["nasdaq"]["COST"]["source_url"]],
    )
    sector(
        "cn-info-tech",
        "a_share",
        "信息技术与全指",
        p["scenarios"]["a_share"],
        ("000993", "000985"),
        ("2026-11-26", "2026-11-27"),
        "主情景的行业背景复核",
        "原稿以五成权重给红利托底、科技缩量磨底。价格显示信息技术大幅跑赢宽基；单靠日收涨幅不能判定成交量条件，也不能结算一笔独立行业概率。",
    )
    sector(
        "hk-energy-finance",
        "hk_stock",
        "能源、金融与恒生综合行业",
        p["scenarios"]["hk_stock"],
        ("00011.01", "00011.00", "00011.08", "00011.10", "00011.02"),
        ("2026-11-26", "2026-11-27"),
        "次要情景的行业背景复核",
        "油气金融领涨属于二成情景。能源板块下跌，金融涨幅低于恒生综合，资讯科技及原材料涨得更多。能源指数覆盖范围较油气广。",
    )
    hk = p["hk"]["6181"]
    div = p["corporate_action"]["dividend_hkd"]
    add(
        "laopu",
        "hk_stock",
        "个股",
        "老铺黄金",
        p["quotes"]["laopu"],
        "盘前风险与除净参考价",
        dict(
            reference=hk["reference"],
            close=hk["close"],
            low=hk["low"],
            raw_prior_close=hk["reference"] + div,
            dividend_hkd=div,
            change_from_reference_pct=round(pct(hk["reference"], hk["close"]), 5),
            dividend_gap_filled_pct=round(
                (hk["close"] - hk["reference"]) / div * 100, 5
            ),
            traded_below_reference=hk["low"] < hk["reference"],
        ),
        "观察日最低价高于除净参考价，收盘填回部分除息价差。原文提示回避抢权，未承诺次日必跌。",
        [DAYQUOT, p["corporate_action"]["dividend_source"]],
    )
    hk = p["hk"]["1088"]
    add(
        "shenhua",
        "hk_stock",
        "个股",
        "中国神华",
        p["quotes"]["shenhua"],
        "开盘后出现的早刊修订",
        dict(
            placing_price=p["corporate_action"]["placing_price"],
            reference=hk["reference"],
            close=hk["close"],
            low=hk["low"],
            change_pct=round(pct(hk["reference"], hk["close"]), 5),
            first_evidenced_cst=instant(
                p["quotes"]["shenhua"]["source"]["available_by"]
            )
            .astimezone(CST)
            .isoformat(),
        ),
        "配售价是发行条款。「附近」未设带宽或期限，标为早刊的文字最早查见于香港开盘后，全日跌幅不能作其盘前业绩。",
        [DAYQUOT, p["corporate_action"]["placing_source"]],
    )
    for metric, estimate, name in [
        ("revenue", 1132, "营收"),
        ("adjusted_profit", 22, "经调整净利润"),
    ]:
        actual = p["meituan"][metric] / 100000
        add(
            "meituan-" + metric,
            "hk_stock",
            "公司业绩",
            "美团" + name,
            p["quotes"]["meituan"],
            "刊中引述预期对照公司公告",
            dict(
                quoted_estimate_cny_100m=estimate,
                reported_cny_100m=actual,
                actual_minus_estimate_pct=round(pct(estimate, actual), 5),
            ),
            "统一折算人民币亿元。原文注明绩前不赌，不能据此领取股价方向成绩。",
            [p["meituan"]["source_url"]],
        )
    return rows


def build(inputs):
    if inputs["as_of"] != FRAME or inputs["schema"] != 1:
        raise ValueError("输入的封存时间或格式不符")
    frame = instant(inputs["as_of"])
    runs = inputs["successful_runs"]
    if not runs or any(instant(r["completed_at"]) > frame for r in runs):
        raise ValueError("发布凭证超出封存范围")
    cards, card_summary = audit_card(inputs["scorecard"], frame)
    sessions, focus_summary = audit_focus(inputs)
    return dict(
        schema=1,
        as_of=FRAME,
        scope=inputs["scope"],
        edition=inputs["edition"],
        inputs_sha256=hashlib.sha256(encode(inputs)).hexdigest(),
        successful_runs=len(runs),
        first_publication=runs[0],
        scorecard_summary=card_summary,
        scorecard=cards,
        focus_summary=focus_summary,
        focus_sessions=sessions,
        case_checks=audit_cases(inputs),
        limits="这里逐项复核可见版本。早期仓外留档及读者实际阅读时间未知。行业代理、个股分组与公司业绩各有不同口径，案例抽查不能汇成预测胜率。",
    )


def load_verified(root=ROOT):
    root = Path(root)
    with state_read_lock(root):
        inputs = json.loads((root / INPUT).read_bytes())
        existing = json.loads((root / OUTPUT).read_bytes())
    if existing != build(inputs):
        raise ValueError("公开原稿准确性结果与封存输入不一致")
    return existing


def save(root, inputs):
    root = Path(root)
    result = build(inputs)
    with state_write_lock(root):
        if (root / INPUT).exists() and json.loads(
            (root / INPUT).read_bytes()
        ) != inputs:
            raise ValueError("已封存的发布输入发生变化，请另行核对来源修订")
        install_locked(
            root, [(root / INPUT, encode(inputs)), (root / OUTPUT, encode(result))]
        )
    return result


QUOTE_CHECK = Path("equity/state/published_equity_accuracy_quotes.json")


def other_bars(market, code):
    """Fetch unadjusted local-currency OHLC from a second distributor."""
    if market == "hk_stock":
        symbol = f"{int(code.split('.')[0]):04d}.HK"
        currency = "HKD"
    elif market == "a_share":
        symbol = code + (".SS" if code.startswith("6") else ".SZ")
        currency = "CNY"
    else:
        symbol = code.replace(".", "-")
        currency = "USD"
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?"
        "period1=1795478400&period2=1795824000&interval=1d&events=splits"
    )
    q = json.loads(get_web(url))["chart"]["result"][0]
    if q["meta"]["symbol"] != symbol or q["meta"]["currency"] != currency:
        raise ValueError("替代报价证券或币种不符")
    fields = q["indicators"]["quote"][0]
    timestamps = q["timestamp"]
    if any(len(fields[key]) != len(timestamps) for key in BAR_KEYS):
        raise ValueError("替代报价列长不符")
    days = [
        datetime.fromtimestamp(v, MARKETS[market][1]).date().isoformat()
        for v in timestamps
    ]
    if len(set(days)) != len(days):
        raise ValueError("替代报价日期重复")
    return {
        d: dict(
            date=d,
            code=code,
            provider="Yahoo Finance",
            source_url=url,
            **{k: round(fields[k][i], 6) for k in BAR_KEYS},
        )
        for i, d in enumerate(days)
    }


def capture_quote_check(inputs):
    observations = []
    fetched = {}
    for session in inputs["focus_sessions"]:
        for row in session["rows"]:
            key = session["market"], row["code"]
            if key not in fetched:
                fetched[key] = other_bars(*key)
            day = session["date"]
            observations.append(
                {
                    "market": key[0],
                    "code": key[1],
                    "date": day,
                    "bar": fetched[key].get(day),
                }
            )
    return {
        "schema": 1,
        "checked_at": datetime.now(CST).isoformat(timespec="seconds"),
        "input_sha256": hashlib.sha256(encode(inputs)).hexdigest(),
        "observations": observations,
        "summary": compare_bars(inputs, observations),
    }


def compare_bars(inputs, observations):
    indexed = {(r["market"], r["code"], r["date"]): r["bar"] for r in observations}
    original = [(s, r) for s in inputs["focus_sessions"] for r in s["rows"]]
    if len(indexed) != len(observations) or set(indexed) != {
        (s["market"], r["code"], s["date"]) for s, r in original
    }:
        raise ValueError("双源核对须逐一匹配盘前所有标的及交易日")
    compared = []
    missing = 0
    equal_prices = 0
    changed_sign = 0
    worst_diff = 0
    paired = []
    by_colour = defaultdict(list)
    for session in inputs["focus_sessions"]:
        groups = defaultdict(list)
        for row in session["rows"]:
            bar = indexed[(session["market"], row["code"], session["date"])]
            alternate = bar_measures(dict(row, bar=bar), session["date"])
            base = bar_measures(row, session["date"])
            if alternate["status"] != "可复算" or base["status"] != "可复算":
                missing += 1
                continue
            # Tencent's pre-adjusted historic OHLC can differ from raw nominal
            # quotes. Compare the three intraday percentages without mixing bases.
            gaps = {
                k: round(abs(alternate[k] - base[k]), 5)
                for k in ("open_close_pct", "open_low_pct", "range_pct")
            }
            worst_diff = max(worst_diff, *gaps.values())
            equal_prices += all(
                round(row["bar"][k], 3) == round(bar[k], 3) for k in BAR_KEYS[:4]
            )
            changed_sign += (base["open_close_pct"] > 0) != (
                alternate["open_close_pct"] > 0
            )
            groups[row["label"]].append(alternate["open_close_pct"])
            by_colour[row["label"]].append(alternate)
            compared.append(
                dict(
                    code=row["code"],
                    market=session["market"],
                    date=session["date"],
                    gaps_pp=gaps,
                )
            )
        if groups["底座"] and groups["高危回避"]:
            paired.append(mean(groups["底座"]) - mean(groups["高危回避"]))
    return dict(
        matched=len(compared),
        missing=missing,
        ohlc_match_within_display_precision=equal_prices,
        sign_changes=changed_sign,
        max_intraday_measure_difference_pp=round(worst_diff, 5),
        largest_differences=sorted(
            compared, key=lambda r: max(r["gaps_pp"].values()), reverse=True
        )[:4],
        tolerance_pp=0.01,
        all_three_within_tolerance=sum(
            max(r["gaps_pp"].values()) <= 0.01 for r in compared
        ),
        alternate_group_means={
            name: {
                k: round(mean(r[k] for r in rows), 5)
                for k in ("open_close_pct", "open_low_pct", "range_pct")
            }
            for name, rows in by_colour.items()
        },
        alternate_matched_market_sessions=len(paired),
        alternate_base_outperformed=sum(v > 0 for v in paired),
        alternate_mean_spread_pp=round(mean(paired), 5) if paired else None,
        interpretation="比较日内开收涨幅、开盘至最低和高低振幅，两家分发商的基础成交数据可能同源。港股除息前复权序列与未复权原价会给出不同的日内百分比，各项差异保留。",
    )


def load_quote_check(root=ROOT):
    root = Path(root)
    with state_read_lock(root):
        inputs = json.loads((root / INPUT).read_bytes())
        bundle = json.loads((root / QUOTE_CHECK).read_bytes())
    if bundle["input_sha256"] != hashlib.sha256(encode(inputs)).hexdigest() or bundle[
        "summary"
    ] != compare_bars(inputs, bundle["observations"]):
        raise ValueError("双源复算与封存报价不一致")
    return bundle


def scorecard_key(row):
    """Keep claim identity independent of subsequent settlement notes."""
    fields = [row[name] for name in ("locked", "market", "claim", "deadline")]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def issued_scorecard_rows(root, commit, earliest_locked, tracks):
    raw = raw_git(root, commit, SCORE)
    matched = {}
    markets = {"A股": "a_share", "港股": "hk_stock", "美股": "us_stock"}
    for row in parse_card(raw.decode()):
        if row["locked"] < earliest_locked:
            continue
        ref = {"commit": commit, "path": SCORE, "line": row["line"],
               "source_sha256": hashlib.sha256(raw).hexdigest()}
        track = tracks.get(markets.get(row["market"].replace(" ", "")), {})
        starts = {r["window_start"] for r in track.get("rules", []) if r["source_quote"] == row["claim"]}
        if len(starts) == 1:
            ref["window_start"] = starts.pop()
        matched[scorecard_key(row)] = ref
    return matched


def rolling_scorecard(root):
    folder = root / "research/baselines/4be3076"
    evidence = json.loads((folder / "first-publications.json").read_bytes())
    receipts = dict(evidence["deployments"])
    first = dict(evidence["scorecard_rows"])
    for path in sorted((root / "equity/state/editorial_forecasts").glob("*/deployment.json")):
        receipt = json.loads(path.read_bytes())
        receipts[receipt["commit"]] = receipt
        for key, ref in receipt.get("scorecard_rows", {}).items():
            if key not in first or instant(receipt["public_at"]) < instant(receipts[first[key]["commit"]]["public_at"]):
                first[key] = ref
    study = json.loads((root / OUTPUT).read_bytes())
    history = {scorecard_key(row): row for row in study["scorecard"]}
    rows = []
    for row in parse_card((root / SCORE).read_text(encoding="utf-8")):
        key = scorecard_key(row)
        ref = first.get(key)
        fixed = history.get(key)
        start = (ref or {}).get("window_start") or (fixed or {}).get("first_component_at")
        deadline = datetime.fromisoformat(row["deadline"]).replace(tzinfo=CST)
        public = instant(receipts[ref["commit"]]["public_at"]) if ref else None
        seconds_late = int((public - deadline).total_seconds()) if public and public >= deadline else None
        if seconds_late is not None:
            timing = f"事后公开，晚 {seconds_late // 60} 分 {seconds_late % 60} 秒"
        elif not public:
            timing = "首发凭证待证"
        elif not start:
            timing = "公开时点已核，观察窗口起点待证"
        elif public >= instant(start):
            timing = "公开时已有观察事项发生"
        else:
            timing = "首项观察前已公开"
        scored = any(tag in row["label"] for tag in ("✅", "⚠", "❌"))
        rows.append({**row, "publication": public, "timing": timing, "fixed": bool(fixed),
                     "eligible": scored and timing == "首项观察前已公开", "source": ref,
                     "proof": receipts[ref["commit"]]["proof"] if ref else ""})
    return rows, study


def render_rolling_scorecard(root):
    from html import escape
    def prose(value):
        return escape(re.sub(r"[\x60]|\*\*", "", value))
    rows, study = rolling_scorecard(root)
    state = json.loads((root / "equity/state/market_state.json").read_bytes())
    receipt_path = root / "equity/state/edition_research" / state["edition_id"] / "check-public.json"
    checked = "待当班回执"
    if receipt_path.is_file():
        attempt = json.loads(receipt_path.read_bytes())["attempts"][-1]
        checked = instant(attempt["finished_at"]).astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")
    covered = sum(row["fixed"] for row in rows)
    eligible = [row for row in rows if row["eligible"]]
    parts = []
    for row in rows:
        original = row["source"]
        if original:
            url = f'{GITHUB}/blob/{original["commit"]}/{SCORE}#L{original["line"]}'
            public = row["publication"].astimezone(CST).strftime("%Y-%m-%d %H:%M:%S")
            evidence = f'<a href="{url}">首发原句</a> · <a href="{escape(row["proof"], quote=True)}">{public}</a>'
        else:
            evidence = "待证"
        parts.append(f'<tr><td>{escape(row["locked"])} {escape(row["market"])}</td>'
                     f'<td>{prose(row["claim"])}</td><td>{escape(row["deadline"])}</td>'
                     f'<td>{evidence}</td><td>{escape(row["timing"])}</td>'
                     f'<td>{prose(row["conclusion"])}</td></tr>')
    gold = json.loads((root / "research/baselines/4be3076/gold-outcomes.json").read_bytes())
    groups = defaultdict(list)
    unreviewed = 0
    for line in (root / "gold/daily/SCORECARD.md").read_text(encoding="utf-8").splitlines():
        cells = line.strip("|").split("|")
        if len(cells) != 6 or not any(tag in cells[4] for tag in ("✅ 兑现", "⚠️ 部分兑现", "❌ 证伪")) or not line.startswith("| **20"):
            continue
        record = gold.get(hashlib.sha256(line.encode()).hexdigest())
        if not record:
            unreviewed += 1
            continue
        groups[tuple(record[k] for k in ("observation_date", "market", "target"))].append(record["line"])
    group_text = []
    base = "4be307669227df9aa51eccd3824838b6f0ad988f"
    for (day, market, target), lines in sorted(groups.items()):
        links = "、".join(f'<a href="{GITHUB}/blob/{base}/gold/daily/SCORECARD.md#L{n}">{n}</a>' for n in lines)
        group_text.append(f'<li>{day} · {market} · {target}，{len(lines)} 条（原账行 {links}）。</li>')
    return ('<section class="factor-section" id="publication-timing"><h2>首发时间与可计分样本</h2>'
            f'<p>固定研究样本截至北京时间 {instant(study["as_of"]).astimezone(CST):%Y-%m-%d %H:%M}，'
            f'原清单 {len(study["scorecard"])} 条，当班回放结束于 {checked}。滚动人工账 {len(rows)} 条，'
            f'其中 {len(rows)-covered} 条未按原句与固定样本匹配。</p>'
            f'<p>以逐条可查的公开时间、观察起点和已评分终值为条件，公开事前分母为 {len(eligible)} 条，'
            f'其中发布记录标为完全兑现 {sum("✅" in r["label"] for r in eligible)} 条。其余列出当时的计分与待核原因。</p>'
            '<details><summary>逐条查看首发原句、北京时间与验真结果</summary><div class="table-wrap">'
            '<table><thead><tr><th>锁定时间及市场</th><th>原判断</th><th>验真截止</th><th>首发依据</th>'
            '<th>公开时序</th><th>终值与复盘</th></tr></thead><tbody>' + "".join(parts) + '</tbody></table></div></details>'
            f'<h3>黄金刊次与终值观察组</h3><p>已核 {sum(map(len, groups.values()))} 条刊次判断，按观察日期、'
            f'市场和目标归入 {len(groups)} 组。另有 {unreviewed} 条已评分记录待核分组。各组仍可能相关，'
            '小样本不足以推断长期命中率。</p><details><summary>查看终值分组与各次发布记录</summary><ul>'
            + "".join(group_text) + '</ul></details></section>')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=("check", "rebuild", "capture", "capture-quotes", "check-quotes"),
        nargs="?",
        default="check",
    )
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    root = args.root.resolve()
    if args.command in ("capture-quotes", "check-quotes"):
        if args.command == "capture-quotes":
            inputs = json.loads((root / INPUT).read_bytes())
            bundle = capture_quote_check(inputs)
            with state_write_lock(root):
                if (root / QUOTE_CHECK).exists():
                    old = json.loads((root / QUOTE_CHECK).read_bytes())
                    bundle["checked_at"] = old["checked_at"]
                    if old != bundle:
                        raise ValueError("第二来源价格与已封存记录有差异")
                install_locked(root, [(root / QUOTE_CHECK, encode(bundle))])
        print(json.dumps(load_quote_check(root)["summary"], ensure_ascii=False))
        return
    if args.command == "capture":
        raw = subprocess.check_output(
            [
                "gh",
                "api",
                "--paginate",
                "--method",
                "GET",
                f"repos/{REPO}/actions/workflows/deploy-pages.yml/runs",
                "-f",
                "per_page=100",
                "--jq",
                '.workflow_runs[]|select(.head_branch=="main" and .conclusion=="success" and .event=="push")|[.head_sha,.updated_at,.html_url,.id]|@tsv',
            ],
            cwd=root,
            text=True,
        )
        keys = ("commit", "completed_at", "url", "run_id")
        inputs = collect(
            root, [dict(zip(keys, s.split("\t"))) for s in raw.splitlines()]
        )
        if (root / INPUT).exists():
            inputs["frozen_at"] = json.loads((root / INPUT).read_bytes())["frozen_at"]
        result = save(root, inputs)
    elif args.command == "rebuild":
        result = save(root, json.loads((root / INPUT).read_bytes()))
    else:
        result = load_verified(root)
    print(
        json.dumps(
            {
                "scorecard": result["scorecard_summary"],
                "focus": result["focus_summary"],
                "case_checks": len(result["case_checks"]),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
