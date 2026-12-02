"""逐班核对基金目录的实际收盘、同日净值及境内交易所公布的份额。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlencode

if __package__:
    from .fund_observations import premium_observation
    from . import non_equity_funds as funds
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from fund_observations import premium_observation
    import non_equity_funds as funds
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/edition_inventory")
SSE = "https://query.sse.com.cn/commonQuery.do"
SZSE = "https://www.szse.cn/api/report/ShowReport/data"


def edition_name(edition):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d_(?:0730|1130|1800)(?:_r[1-9]\d*)?", edition):
        raise ValueError("期号无效")
    return edition


def check_capture_window(edition, stamp):
    edition_name(edition)
    slot = datetime.strptime(edition[:15], "%Y-%m-%d_%H%M").replace(tzinfo=funds.CST)
    if stamp.tzinfo is None or not slot - timedelta(
        minutes=5
    ) <= stamp <= slot + timedelta(hours=6):
        raise ValueError("核查时间不在本班窗口内")


def share_count(code, day):
    target_day = date.fromisoformat(day)
    if code.startswith("5"):
        referer = "https://www.sse.com.cn/"
        last_url = ""
        last_exc = None
        for lag in range(0, 6):
            probe = (target_day - timedelta(days=lag)).isoformat()
            url = (
                SSE
                + "?"
                + urlencode(
                    {
                        "sqlId": "COMMON_SSE_ZQPZ_ETFZL_ETFJBXX_JJGM_SEARCH_L",
                        "SEC_CODE": code,
                        "STAT_DATE": probe,
                        "isPagination": "false",
                    }
                )
            )
            last_url = url
            try:
                data = funds.get(url, referer=referer)
                value = None
                for row in json.loads(data)["result"]:
                    if (
                        str(row.get("SEC_CODE", "")).strip() == code
                        and row.get("STAT_DATE") == probe
                    ):
                        value = float(str(row["TOT_VOL"]).replace(",", ""))
                        break
                if value is not None:
                    if not isfinite(value) or value < 0:
                        raise ValueError("份额无效")
                    res = {
                        "source_url": url,
                        "day": day,
                        "units_10k": value,
                        "response_sha256": sha256(data).hexdigest(),
                    }
                    if probe != day:
                        res["share_day"] = probe
                    return res
                last_data = data
            except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
                last_exc = exc
                break
        if last_exc is not None:
            return {
                "source_url": last_url,
                "day": day,
                "units_10k": None,
                "issue": type(last_exc).__name__,
            }
        return {
            "source_url": last_url,
            "day": day,
            "units_10k": None,
            "response_sha256": sha256(last_data).hexdigest(),
        }

    kind = "ETF" if code.startswith("159") else "LOF"
    start_day = (target_day - timedelta(days=7)).isoformat()
    url = (
        SZSE
        + "?"
        + urlencode(
            {
                "SHOWTYPE": "JSON",
                "CATALOGID": "scsj_fund_jjgm",
                "jjlb": kind,
                "txtStart": start_day,
                "txtEnd": day,
                "txtDm": code,
            }
        )
    )
    referer = "https://www.szse.cn/"

    def extract(raw):
        best_day, best_val = None, None
        for block in json.loads(raw):
            for row in block.get("data", []):
                row_day = row.get("size_date")
                if (
                    str(row.get("fund_code", "")).strip() == code
                    and isinstance(row_day, str)
                    and start_day <= row_day <= day
                ):
                    if best_day is None or row_day > best_day:
                        best_day = row_day
                        best_val = float(str(row["current_size"]).replace(",", ""))
        return best_day, best_val

    try:
        data = funds.get(url, referer=referer)
        found_day, value = extract(data)
        if value is not None and (not isfinite(value) or value < 0):
            raise ValueError("份额无效")
        res = {
            "source_url": url,
            "day": day,
            "units_10k": value,
            "response_sha256": sha256(data).hexdigest(),
        }
        if found_day is not None and found_day != day:
            res["share_day"] = found_day
        return res
    except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
        return {
            "source_url": url,
            "day": day,
            "units_10k": None,
            "issue": type(exc).__name__,
        }


def compact(row):
    def receipt(source):
        return {
            k: source[k]
            for k in (
                "name",
                "url",
                "response_sha256",
                "retained_from",
                "received_at",
                "issue",
                "error",
            )
            if k in source
        }

    day = row["goal"]
    sources = [receipt(row["price"]), receipt(row["alternate"])]
    navs = [receipt(v) for v in row["nav"] if any(d == day for d, n in v["series"])]
    return {
        "code": row["code"],
        "name": row["name"],
        "channel": row["channel"],
        "currency": row["currency"],
        "asset_class": row["asset_class"],
        "day": day,
        "close": row["close"],
        "quality": row["quality"],
        "price_sources": sources,
        "nav": row["reported_nav"],
        "nav_sources": navs,
        "deviation_pct": row["premium_pct"],
        "fee": row["fee"],
        "fee_evidence": row["fee_sources"],
        "last_nav_date": row["nav_day"],
    }


def citation_day(root):
    return json.loads((root / "equity/state/market_state.json").read_bytes())


def capture(root, edition):
    edition = edition_name(edition)
    cutoff = datetime.now(funds.CST)
    check_capture_window(edition, cutoff)
    with state_read_lock(root):
        market = citation_day(root)
        catalog = json.loads((root / "equity/state/etf_universe.json").read_bytes())[
            "etfs"
        ]
    rules = market.get("calendar_overrides", [])
    verified = funds.load_verified(root)
    cached = {r["code"]: r for r in verified["rows"]}

    def collect(item):
        code = item["code"]
        venue_info = funds.VENUES.get(item["channel"])
        if venue_info is None:
            return {
                "code": code,
                "name": item.get("name", code),
                "channel": item["channel"],
                "asset_class": item.get("asset_class"),
                "quality": "excluded_non_exchange",
                "issue": "unsupported_channel",
            }
        venue, ccy, zone = venue_info
        goal = funds.target(venue, cutoff, rules)
        history = cached.get(code)
        if (
            history
            and history["goal"] == goal
            and history["currency"] == ccy
            and history["channel"] == item["channel"]
            and datetime.fromisoformat(verified["captured_at"]).date() == cutoff.date()
        ):
            result = compact(history)
            result["quote_received_at"] = verified["captured_at"]
        else:
            raw = funds.collect(item, cutoff, rules)
            received = datetime.now(funds.CST).isoformat(timespec="seconds")
            view = funds.evaluate(
                {
                    "version": 1,
                    "rules": rules,
                    "captured_at": received,
                    "quote_cutoff": cutoff.isoformat(),
                    "rows": [raw],
                }
            )
            result = compact(view["rows"][0])
            result["quote_received_at"] = received
        observed = premium_observation(item, result.get("day"), cutoff.isoformat())
        if observed:
            result["iopv_observation"] = observed
        if venue == "a-share":
            result["shares"] = share_count(code, goal)
        return result

    with ThreadPoolExecutor(max_workers=10) as workers:
        rows = list(workers.map(collect, catalog))
    if not any(r["close"] is not None for r in rows):
        raise ValueError("本轮未取得基金收盘，保留原凭证")
    packet = {
        "version": 1,
        "edition": edition,
        "started_at": cutoff.isoformat(timespec="seconds"),
        "captured_at": datetime.now(funds.CST).isoformat(timespec="seconds"),
        "rows": rows,
    }
    content = funds.quotes.encoded(packet)
    digest = sha256(content).hexdigest()
    folder = root / DIR / edition
    with state_write_lock(root):
        if (folder / "latest.json").exists() and read_packet(folder)[
            "started_at"
        ] > packet["started_at"]:
            raise ValueError("已有更晚的目录核查")
        install_locked(
            root,
            [
                (folder / (digest + ".json"), content),
                (folder / "latest.json", funds.quotes.encoded({"sha256": digest})),
            ],
        )
    return packet


def read_packet(folder, *, digest=None):
    if digest is None:
        digest = json.loads((folder / "latest.json").read_bytes())["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("基金目录回执摘要无效")
    raw = (folder / (digest + ".json")).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("基金目录回执被修改")
    data = json.loads(raw)
    if data["edition"] != folder.name or len({r["code"] for r in data["rows"]}) != len(
        data["rows"]
    ):
        raise ValueError("基金期号或代码重复")
    started = datetime.fromisoformat(data["started_at"])
    captured = datetime.fromisoformat(data["captured_at"])
    check_capture_window(data["edition"], started)
    if captured.tzinfo is None or captured < started or not data["rows"]:
        raise ValueError("基金目录收件时间或覆盖范围无效")
    for row in data["rows"]:
        quote_time = datetime.fromisoformat(row["quote_received_at"])
        if (
            quote_time.tzinfo is None
            or quote_time > captured
            or row["day"] > quote_time.astimezone(funds.CST).date().isoformat()
        ):
            raise ValueError("收盘来自收件时间之后")
        pct = row["deviation_pct"]
        if pct is not None and (
            row["quality"] != "双渠道收盘相符"
            or not isfinite(pct)
            or row["nav"] is None
            or row["nav"] <= 0
            or row["close"] is None
            or row["close"] <= 0
            or row["last_nav_date"] != row["day"]
            or not row["nav_sources"]
            or abs(100 * (row["close"] / row["nav"] - 1) - pct) > 0.000001
        ):
            raise ValueError("基金报价或估值日期不符")
    return data


def select_as_of(folder, cutoff):
    """Return the exact digest and packet available by the requested instant."""
    if cutoff.utcoffset() is None:
        raise ValueError("基金目录查询截点缺时区")
    pointer = folder / "latest.json"
    if not pointer.is_file():
        return None
    latest_digest = json.loads(pointer.read_bytes())["sha256"]
    latest = read_packet(folder, digest=latest_digest)
    if datetime.fromisoformat(latest["captured_at"]) <= cutoff:
        return latest_digest, latest
    candidates = []
    for path in folder.glob("*.json"):
        if re.fullmatch(r"[a-f0-9]{64}", path.stem):
            packet = read_packet(folder, digest=path.stem)
            captured = datetime.fromisoformat(packet["captured_at"])
            if captured <= cutoff:
                candidates.append((captured, path.stem, packet))
    return max(candidates)[1:] if candidates else None


def read_as_of(folder, cutoff):
    selected = select_as_of(folder, cutoff)
    return selected[1] if selected else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "check"))
    parser.add_argument("--edition", required=True)
    args = parser.parse_args()
    ed = edition_name(args.edition)
    if args.action == "capture":
        capture(ROOT, ed)
    with state_read_lock(ROOT):
        record = read_packet(ROOT / DIR / ed)
    rows = record["rows"]
    print(
        ed,
        record["captured_at"],
        "逐只核查",
        len(rows),
        "，双源收盘",
        sum(r["quality"] == "双渠道收盘相符" for r in rows),
        "，同日净值偏离",
        sum(r["deviation_pct"] is not None for r in rows),
        "，境内交易所份额",
        sum(r.get("shares", {}).get("units_10k") is not None for r in rows),
    )


if __name__ == "__main__":
    main()
