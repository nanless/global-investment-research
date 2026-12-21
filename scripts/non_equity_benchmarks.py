"""中证境内REITs和可转债指数：收盘评价、同口径滚动检验和首次登记回放。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
import gzip
import json
import math
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener, ProxyHandler
from zoneinfo import ZoneInfo

if __package__:
    from . import non_equity_rates as common
    from .fetch_kline_data import parse_csindex_perf
    from .gir_core import http_transport
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import non_equity_rates as common
    from fetch_kline_data import parse_csindex_perf
    from gir_core import http_transport
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_benchmarks")
BJ = ZoneInfo("Asia/Shanghai")
API = "https://www.csindex.com.cn/csindex-home/perf/index-perf"
INCREMENTAL_LOOKBACK_DAYS = 60
FETCH_TIMEOUT_SECONDS = 25
PDF = "https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/indices/detail/files/zh_CN/"
NAMES = {
    "932047": "中证REITs全收益指数",
    "932006": "中证REITs（收盘）指数",
    "000832": "中证可转换债券指数",
}
METHOD_URL = {c: PDF + c + "_Index_Methodology_cn.pdf" for c in NAMES}
METHOD_URL["000832"] = PDF + "000832factsheet.pdf"
CONVERTIBLE_METHOD = "https://pdf.dfcfw.com/pdf/H2_AN202502251643475838_1.pdf"
METHOD = {
    "932047": "沪深基础设施公募REITs，按上市时间和流动性选样、按季调整。样本除息时修正除数，计入分红再投资。",
    "932006": "同一套上市时间、流动性、权重上限与季调规则。用收盘价观察价格变化，分配现金须另查公告。",
    "000832": "沪深上市人民币可转债全价（净价加应计利息）按发行量加权、按月调样。债券的转股期权、信用变化和赎回条款都会影响指数。",
}
REIT_DRIVERS = [
    "底层项目租金或通行收入、出租率、剩余经营期限和资本开支",
    "可供分配现金、分配公告、扩募与负债再融资",
    "国债收益率、估值折现率、成交与解禁压力",
]
CB_DRIVERS = [
    "正股走势、转股价值与转股溢价率",
    "信用利差、剩余期限、票息及债底",
    "强赎、回售、下修及退市公告，存量供给与成交深度",
]
FLAGS = ("open", "high", "low", "close", "change", "tradingVol", "consNumber")


def series(raw, code, received):
    payload = json.loads(raw)
    rows = payload.get("data")
    if str(payload.get("code")) != "200" or not rows:
        raise ValueError(f"{code}中证指数无有效回包")
    if any(r["indexCode"] != code or r["indexNameCnAll"] != NAMES[code] for r in rows):
        raise ValueError("指数代码或名称不符")
    if received.tzinfo is None:
        raise ValueError("收件时间缺时区")
    bars = parse_csindex_perf(raw.decode("utf-8"))
    if len(rows) != len(bars):
        raise ValueError("行情日期或点位错误")
    if sorted(r["tradeDate"] for r in rows) != [r["tradeDate"] for r in rows] or len(
        set(r["tradeDate"] for r in rows)
    ) != len(rows):
        raise ValueError("中证日期重复或乱序")
    marks = [tuple(r.get(k) for k in FLAGS) for r in rows]
    dates = {}
    for i, (r, b) in enumerate(zip(rows, bars)):
        d = date.fromisoformat(b[0])
        # The source pads requested boundaries on closed days with its neighbouring trading record.
        if (i == 0 and len(rows) > 1 and marks[0] == marks[1]) or (
            i == len(rows) - 1 and i > 0 and marks[-1] == marks[-2]
        ):
            continue
        if d.weekday() >= 5 or received < datetime.combine(d, time(16), BJ):
            continue
        close = float(b[4])
        if not math.isfinite(close) or close <= 0:
            raise ValueError("指数点位无效")
        dates[b[0]] = {
            "close": close,
            "constituents": r.get("consNumber"),
            "change": r.get("change"),
            "source_change_pct": r.get("changePct"),
        }
    if not dates:
        raise ValueError("未收到已收盘的指数观察")
    return dates


def _parse_csindex_trade_date(raw_td) -> date | None:
    s = str(raw_td or "").strip()
    if len(s) == 8 and s.isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8]))
        except ValueError:
            return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    return None


def _strip_csindex_boundary_padding(rows: list[dict]) -> list[dict]:
    if len(rows) <= 1:
        return list(rows)
    marks = [tuple(r.get(k) for k in FLAGS) for r in rows]
    if len(rows) == 2:
        if marks[0] == marks[1]:
            d0 = _parse_csindex_trade_date(rows[0].get("tradeDate"))
            d1 = _parse_csindex_trade_date(rows[1].get("tradeDate"))
            if d0 is not None and d0.weekday() >= 5 and (d1 is None or d1.weekday() < 5):
                return [rows[1]]
            if d1 is not None and d1.weekday() >= 5 and (d0 is None or d0.weekday() < 5):
                return [rows[0]]
            return [rows[1]]
        return list(rows)
    start_idx = 1 if marks[0] == marks[1] else 0
    end_idx = len(rows) - 1 if marks[-1] == marks[-2] else len(rows)
    return list(rows[start_idx:end_idx]) if start_idx < end_idx else [rows[min(start_idx, len(rows) - 1)]]


def _latest_prior_trade_date(prior_raw: bytes | None) -> date | None:
    if not prior_raw:
        return None
    try:
        payload = json.loads(prior_raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(payload, dict) or str(payload.get("code")) != "200":
        return None
    rows = payload.get("data")
    if not isinstance(rows, list) or not rows:
        return None
    stripped = _strip_csindex_boundary_padding([r for r in rows if isinstance(r, dict)])
    valid_dates = [
        d for r in stripped if (d := _parse_csindex_trade_date(r.get("tradeDate"))) is not None
    ]
    return max(valid_dates) if valid_dates else None


def merge_csindex_payloads(prior_raw: bytes | None, delta_raw: bytes, code: str) -> bytes:
    """Merge an incremental 60-day CSIndex JSON payload onto a prior verified snapshot."""
    if prior_raw is None:
        return delta_raw
    prior_payload = json.loads(prior_raw)
    delta_payload = json.loads(delta_raw)
    prior_rows = prior_payload.get("data")
    delta_rows = delta_payload.get("data")
    if str(prior_payload.get("code")) != "200" or not prior_rows:
        return delta_raw
    if str(delta_payload.get("code")) != "200" or not delta_rows:
        raise ValueError(f"{code}中证指数增量回包无效")
    if any(r.get("indexCode") != code or r.get("indexNameCnAll") != NAMES[code] for r in delta_rows):
        raise ValueError("指数代码或名称不符")

    by_date: dict[str, dict] = {}
    for r in _strip_csindex_boundary_padding(prior_rows):
        td = str(r.get("tradeDate") or "").strip()
        if td:
            by_date[td] = r
    for r in _strip_csindex_boundary_padding(delta_rows):
        td = str(r.get("tradeDate") or "").strip()
        if td:
            by_date[td] = r
    merged = [by_date[k] for k in sorted(by_date)]
    return json.dumps(
        {"code": "200", "data": merged},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")


def fetch(
    code,
    today,
    *,
    start_date: date | None = None,
    prior_raw: bytes | None = None,
    fetcher=None,
):
    # Incremental fetch bounded by prior snapshot's latest trading date (never silently stitch >60d gaps);
    # fall back to full 2-year window if prior snapshot is >180 days stale or has no valid dates.
    if start_date is not None:
        start = start_date
    elif prior_raw is not None:
        last_prior_date = _latest_prior_trade_date(prior_raw)
        if last_prior_date is None or (today - last_prior_date).days > 180:
            start = date(today.year - 1, 1, 1)
        else:
            start = min(
                today - timedelta(days=INCREMENTAL_LOOKBACK_DAYS),
                last_prior_date - timedelta(days=7),
            )
    else:
        start = date(today.year - 1, 1, 1)
    url = (
        API
        + "?"
        + urlencode(
            dict(
                indexCode=code,
                startDate=start.strftime("%Y%m%d"),
                endDate=today.strftime("%Y%m%d"),
            )
        )
    )
    headers = {
        "Referer": "https://www.csindex.com.cn/",
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
    }
    problem = "RuntimeError"
    attempts = (
        [(fetcher, None)]
        if fetcher is not None
        else [
            (None, build_opener(ProxyHandler({})).open),
            (None, None),
        ]
    )
    for custom_fetcher, custom_opener in attempts:
        try:
            if custom_fetcher is not None:
                raw_data = custom_fetcher(url)
            else:
                raw_data = http_transport.fetch_bytes(
                    url,
                    headers=headers,
                    timeout=FETCH_TIMEOUT_SECONDS,
                    retries=2,
                    opener=custom_opener,
                )
            stamp = datetime.now(timezone.utc)
            merged_data = (
                merge_csindex_payloads(prior_raw, raw_data, code)
                if prior_raw is not None
                else raw_data
            )
            series(merged_data, code, stamp)
            return {
                "received_at": stamp.isoformat(),
                "url": url,
                "sha256": common.sha(merged_data),
            }, merged_data
        except (OSError, ValueError, KeyError) as exc:
            problem = type(exc).__name__
    return {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "url": url,
        "issue": problem,
    }, None


def next_day(base):
    d = date.fromisoformat(base) + timedelta(days=1)
    while d.weekday() > 4:
        d += timedelta(days=1)
    return d


def evaluate(manifest, raw):
    stamp = datetime.fromisoformat(manifest["captured_at"])
    if stamp.tzinfo is None or manifest.get("version") != 1:
        raise ValueError("指数快照时钟或版本有误")
    rows = []
    books = {}
    for code, name in NAMES.items():
        source = manifest["sources"][code]
        received = datetime.fromisoformat(source["received_at"])
        if received > stamp:
            raise ValueError("来源接收时间迟于快照")
        row = {
            "id": code,
            "code": code,
            "name": name,
            "unit": "点",
            "group": "境内公募REITs指数" if code != "000832" else "境内可转债指数",
            "method": METHOD[code],
            "method_url": METHOD_URL[code],
            "source_url": source["url"],
            "received_at": source["received_at"],
            "captured_at": manifest["captured_at"],
            "quality": "官方日终收盘",
            "observed_on": None,
            "value": None,
            "forecast": None,
            "forecast_window": None,
            "tests": [],
            "drivers": REIT_DRIVERS if code != "000832" else CB_DRIVERS,
            "driver_scope": (
                "回包可复核指数收盘、成分数量和波动；逐项目分配、经营数据与估值差额需另查。"
                if code != "000832"
                else "回包可复核转债指数收盘和成分数量；当日逐券转股溢价、信用和强赎条款需另查。"
            ),
            "assessment": "尚未取得已收盘的官方观察。",
            "availability": "指数当地交易日收盘，保守在北京16:00后纳入；逐次登记实际收到数据的时间。",
        }
        if code == "000832":
            row["calculation_source_url"] = CONVERTIBLE_METHOD
        rows.append(row)
        if "issue" in source:
            row["quality"] = "待核"
            continue
        book = series(raw[code], code, received)
        books[code] = book
        points = [(day, r["close"]) for day, r in book.items()]
        base, value = points[-1]
        n = len(points)
        row.update(
            value=value,
            observed_on=base,
            n_observations=n,
            observed_from=points[0][0],
            constituents=book[base]["constituents"],
        )
        row["assessment"] = f"{base} 收盘 {value:.2f} 点。"
        if n >= 2:
            previous, old = points[-2]
            daily = 100 * (value / old - 1)
            row.update(previous_on=previous, previous_value=old, daily_change_pct=daily)
            row["assessment"] += f"相对{previous}涨跌 {daily:+.2f}%。"
        if n >= 21:
            returns = [
                math.log(t[1] / p[1]) for p, t in zip(points[-21:-1], points[-20:])
            ]
            avg = sum(returns) / 20
            vol = 100 * math.sqrt(252 * sum((v - avg) ** 2 for v in returns) / 19)
            row.update(
                change_20obs_pct=100 * (value / points[-21][1] - 1),
                realized_20obs_vol_pct=vol,
            )
            row[
                "assessment"
            ] += f"近20个收盘涨跌{row['change_20obs_pct']:+.2f}%，同期日波动按252个交易日折成年率约{vol:.1f}%。"
        row["tests"] = common.backtest(
            points, "fx"
        )  # Same positive-index log-return units as exchange-rate levels.
        for test in row["tests"]:
            test.update(
                method="过去五次指数收盘平均对数变动外推",
                target="同一指数未来收盘的对数回报",
                history_kind="按本次取得的历史日终数据回放，可能含修订。",
            )
        target = next_day(base)
        beginning = datetime.combine(target, time(9, 15), BJ)
        if (
            row["tests"]
            and stamp < beginning
            and (date.fromisoformat(base) - date.fromisoformat(points[-6][0])).days < 16
        ):
            row["forecast"] = {
                "base_date": base,
                "base_value": value,
                "target": "下一次官方指数收盘对数回报",
                "target_date": target.isoformat(),
                "unit": "对数变动基点",
                "model_change": round(10000 * math.log(value / points[-6][1]) / 5, 7),
                "baseline_change": 0.0,
                "registered_at": manifest["captured_at"],
                "method": "过去五次收盘平均对数变动",
                "baseline": "指数水平不变",
                "target_rule": "目标日应是下一次真实收盘；若休市或资料缺报则单列。",
            }
            row["forecast_window"] = {
                "kind": "full_session",
                "label": "完整交易日前瞻",
                "window_start": beginning.isoformat(),
            }
    return rows, books


def compare_reits(books):
    a, b = (books.get(k, {}) for k in ("932047", "932006"))
    same = sorted(a.keys() & b.keys())
    result = {
        "scope": "两份编制方案的样本筛选、权重上限和调整频率一致；收盘回包只能核对样本数量，未逐券重建每日权重。",
        "interpretation": "分别显示同日指数涨幅。个人分配到账金额及收益率还需逐券份额、持仓日期、权重、除息公告、税费与跟踪误差。",
        "common_observations": len(same),
    }
    if len(same) < 2:
        return result
    start, end = same[-2:]
    result.update(
        start=start,
        end=end,
        total_return_pct=100 * (a[end]["close"] / a[start]["close"] - 1),
        price_return_pct=100 * (b[end]["close"] / b[start]["close"] - 1),
        total_constituents=a[end]["constituents"],
        price_constituents=b[end]["constituents"],
    )
    return result


def archive(root, known_at=None):
    directory = Path(root) / DIR
    cutoff = datetime.fromisoformat(known_at) if isinstance(known_at, str) else known_at
    if cutoff is not None and cutoff.tzinfo is None:
        raise ValueError("回放截点缺时区")
    with state_read_lock(Path(root)):
        p = json.loads((directory / "latest.json").read_bytes())
    docs = p["captures"]
    if not docs or p["sha256"] != docs[-1]["sha256"]:
        raise ValueError("指数清单末期不一致")
    times = [datetime.fromisoformat(x["captured_at"]) for x in docs]
    if any(t.tzinfo is None for t in times) or times != sorted(set(times)):
        raise ValueError("指数历史时点错误")
    return [d for d, t in zip(docs, times) if not cutoff or t <= cutoff]


def reopen(root, entry):
    manifest, raw = common.read_archive(Path(root) / DIR, entry["sha256"])
    if manifest["captured_at"] != entry["captured_at"]:
        raise ValueError("指数登记时点与索引不符")
    rows, books = evaluate(manifest, raw)
    if manifest["forecasts"] != {r["id"]: r["forecast"] for r in rows if r["forecast"]}:
        raise ValueError("指数冻结预测与复算不符")
    return manifest, rows, books


def load_verified(root, known_at=None):
    docs = archive(root, known_at)
    if not docs:
        raise ValueError("该时点尚未取得指数凭证")
    manifest, rows, books = reopen(root, docs[-1])
    return {
        "captured_at": manifest["captured_at"],
        "rows": rows,
        "comparison": compare_reits(books),
        "diagnostics": [
            {"code": k, **v}
            for k, v in manifest["sources"].items()
            if "issue" in v or "refresh_issue" in v
        ],
    }


def forward_results(root, known_at=None):
    rows = {}
    for doc in archive(root, known_at):
        m, observed, books = reopen(root, doc)
        for (code, target), row in rows.items():
            if row["settlement"] is not None or code not in books:
                continue
            ref = m["sources"][code]
            row["settlement"] = common.settle_observation(
                row["forecast"],
                {d: r["close"] for d, r in books[code].items()},
                "fx",
                m["captured_at"],
                ref["received_at"],
                ref["url"],
                doc["sha256"],
            )
        for r in observed:
            f = r["forecast"]
            if not f:
                continue
            key = r["id"], f["target_date"]
            if key in rows:
                continue
            rows[key] = {
                "id": r["id"],
                "name": r["name"],
                "forecast": f,
                "registered_at": f["registered_at"],
                "registration_sha256": doc["sha256"],
                "forecast_window": r["forecast_window"],
                "settlement": None,
            }
    values = list(rows.values())
    decided = [r for r in values if r["settlement"]]
    scored = sum(r["settlement"]["status"] == "已计分" for r in decided)
    return {
        "registered": len(rows),
        "settled": len(decided),
        "scored": scored,
        "excluded": len(decided) - scored,
        "pending": len(rows) - len(decided),
        "rows": values,
    }


def capture(root=ROOT):
    root = Path(root)
    d = root / DIR
    today = datetime.now(BJ).date()
    prior_raws: dict[str, bytes] = {}
    with state_read_lock(root):
        latest_path = d / "latest.json"
        if latest_path.exists():
            try:
                prev_idx = json.loads(latest_path.read_bytes())
                if prev_idx.get("captures"):
                    _, prior_raws = common.read_archive(d, prev_idx["sha256"])
            except (OSError, ValueError, KeyError):
                prior_raws = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        results = dict(
            zip(NAMES, ex.map(lambda c: fetch(c, today, prior_raw=prior_raws.get(c)), NAMES))
        )
    with state_write_lock(root):
        latest = d / "latest.json"
        p = json.loads(latest.read_bytes()) if latest.exists() else {"captures": []}
        old, oldraw = (
            common.read_archive(d, p["sha256"])
            if p["captures"]
            else ({"sources": {}}, {})
        )
        src = {}
        raw = {}
        for c, (ref, b) in results.items():
            if b is not None and c in oldraw:
                old_at = datetime.fromisoformat(old["sources"][c]["received_at"])
                new_at = datetime.fromisoformat(ref["received_at"])
                if new_at < old_at or max(series(b, c, new_at)) < max(
                    series(oldraw[c], c, old_at)
                ):
                    ref = {"issue": "当前回包落后于已存版本"}
                    b = None
            if b is None and c in oldraw:
                ref = {**old["sources"][c], "refresh_issue": ref["issue"]}
                b = oldraw[c]
            src[c] = ref
            if b is not None:
                raw[c] = b
        if not raw or all("issue" in v or "refresh_issue" in v for v in src.values()):
            raise ValueError("本次三个指数均未取到新回包")
        stamp = datetime.now(timezone.utc).isoformat()
        if p["captures"] and datetime.fromisoformat(
            p["captures"][-1]["captured_at"]
        ) >= datetime.fromisoformat(stamp):
            raise ValueError("指数采集时钟早于已存版本")
        m = {"version": 1, "captured_at": stamp, "sources": src}
        rows, _ = evaluate(m, raw)
        m["forecasts"] = {r["id"]: r["forecast"] for r in rows if r["forecast"]}
        manifest = common.encoded(m)
        h = common.sha(manifest)
        writes = [
            (d / "raw" / (s + ".gz"), gzip.compress(b, mtime=0))
            for b in raw.values()
            for s in [common.sha(b)]
            if not (d / "raw" / (s + ".gz")).exists()
        ]
        p["captures"].append({"captured_at": stamp, "sha256": h})
        p["sha256"] = h
        install_locked(
            root,
            writes
            + [(d / "captures" / (h + ".json"), manifest), (latest, common.encoded(p))],
        )
    return load_verified(root, stamp)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["capture", "check", "forward"])
    parser.add_argument("--known-at")
    args = parser.parse_args()
    if args.action == "forward":
        print(
            json.dumps(
                {
                    k: v
                    for k, v in forward_results(ROOT, args.known_at).items()
                    if k != "rows"
                },
                ensure_ascii=False,
            )
        )
    else:
        result = (
            capture()
            if args.action == "capture"
            else load_verified(ROOT, args.known_at)
        )
        print(
            result["captured_at"],
            [
                (r["code"], r["value"], r["observed_on"], len(r["tests"]))
                for r in result["rows"]
            ],
            result["diagnostics"],
        )
