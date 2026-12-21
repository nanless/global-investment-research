"""逐班核对基金目录的实际收盘、同日净值及境内交易所公布的份额。"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from hashlib import sha256
from http.client import HTTPException
import json
from math import isfinite
from pathlib import Path
import re
from urllib.parse import urlencode

if __package__:
    from .gir_core.time_cst import EDITION_ID_RE, EDITION_REVISION_PATTERN, edition_window, parse_edition_id
    from .fund_observations import current_fund_evidence, premium_observation
    from . import non_equity_funds as funds
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from gir_core.time_cst import EDITION_ID_RE, EDITION_REVISION_PATTERN, edition_window, parse_edition_id
    from fund_observations import current_fund_evidence, premium_observation
    import non_equity_funds as funds
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/edition_inventory")
AVAILABILITY = "availability.json"
SSE = "https://query.sse.com.cn/commonQuery.do"
SZSE = "https://www.szse.cn/api/report/ShowReport/data"


def edition_name(edition):
    if not isinstance(edition, str) or not EDITION_ID_RE.fullmatch(edition):
        raise ValueError("期号无效")
    return edition


def check_capture_window(edition, stamp):
    edition_name(edition)
    if stamp.utcoffset() is None:
        raise ValueError("核查时间缺时区")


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
            except (ValueError, OSError, HTTPException, TypeError, KeyError, IndexError) as exc:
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
    except (ValueError, OSError, HTTPException, TypeError, KeyError, IndexError) as exc:
        return {
            "source_url": url,
            "day": day,
            "units_10k": None,
            "issue": type(exc).__name__,
        }


def compact(row):
    day = row["goal"]

    def receipt(source, observation=day):
        result = {
            k: source[k]
            for k in (
                "name",
                "url",
                "response_sha256",
                "retained_from",
                "received_at",
                "issue",
                "error",
                "http_status",
                "ft_request",
                "nav_identity",
                "price_identity",
                "liquidity_identity",
            )
            if k in source
        }
        if any(observed == observation for observed, _ in source.get("series", ())):
            result["observation_date"] = observation
            for identity in source.get("nav_identities", ()):
                if identity["observation_date"] == observation:
                    result["nav_identity"] = identity
        return result

    sources = [receipt(row["price"]), receipt(row["alternate"])]
    navs = [receipt(v) for v in row["nav"] if any(d == day for d, n in v["series"])]
    result = {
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
    if exchange := row.get("exchange_price"):
        result["exchange_liquidity"] = receipt(exchange)
    official_refs = funds.official_nav_fields(row["code"], row["venue"])
    if official_refs and (row.get("exchange_price") is not None or any(source.get("nav_identities") or source.get("nav_identity") for source in row["nav"])):
        references = []
        for source in row["nav"]:
            identities = source.get("nav_identities") or ([source["nav_identity"]] if source.get("nav_identity") else [])
            if source["url"] in official_refs and identities:
                identity = max(identities, key=lambda entry: entry["observation_date"])
                references.append(receipt(source, identity["observation_date"]))
        result["official_nav_references"] = references
    return result


def citation_day(root):
    return json.loads((root / "equity/state/market_state.json").read_bytes())


def _prior_slot_rows(root, edition, cutoff):
    """Load checksum-verified rows from an earlier same-slot revision captured today <= cutoff."""
    base_slot = re.sub(rf"{EDITION_REVISION_PATTERN}$", "", edition)
    parent = root / DIR
    if not parent.is_dir():
        return {}
    best = None
    for sibling in sorted(parent.iterdir()):
        if not sibling.is_dir() or sibling.name == edition or not EDITION_ID_RE.fullmatch(sibling.name):
            continue
        if re.sub(rf"{EDITION_REVISION_PATTERN}$", "", sibling.name) != base_slot:
            continue
        try:
            selected = select_as_of(sibling, cutoff)
        except (ValueError, OSError, KeyError, TypeError):
            continue
        if not selected:
            continue
        packet = selected[1]
        captured = datetime.fromisoformat(packet["captured_at"])
        if captured.date() != cutoff.date():
            continue
        if best is None or captured > best[0]:
            best = (captured, packet)
    if best is None:
        return {}
    return {row["code"]: row for row in best[1].get("rows", ()) if isinstance(row, dict) and "code" in row}


def capture(root, edition):
    edition = edition_name(edition)
    cutoff = datetime.now(funds.CST)
    check_capture_window(edition, cutoff)
    with state_read_lock(root):
        market = citation_day(root)
        catalog = json.loads((root / "equity/state/etf_universe.json").read_bytes())[
            "etfs"
        ]
        prior_rows = _prior_slot_rows(root, edition, cutoff)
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
                "close": None,
            }
        venue, ccy, zone = venue_info
        goal = funds.target(venue, cutoff, rules)
        history = cached.get(code)
        prior = prior_rows.get(code)
        if (
            history
            and history["goal"] == goal
            and history["currency"] == ccy
            and history["channel"] == item["channel"]
            and datetime.fromisoformat(verified["captured_at"]).date() == cutoff.date()
            and (venue != "uk-stock" or history["alternate"].get("ft_request"))
            and (venue != "a-share" or not funds.exchange_fund_price_url(code) or bool(history.get("exchange_price")))
        ):
            result = compact(history)
            result["quote_received_at"] = verified["captured_at"]
        elif (
            prior
            and prior.get("day") == goal
            and prior.get("currency") == ccy
            and prior.get("channel") == item["channel"]
            and prior.get("quality") == "双渠道收盘相符"
            and prior.get("quote_received_at")
            and datetime.fromisoformat(prior["quote_received_at"]).date() == cutoff.date()
            and datetime.fromisoformat(prior["quote_received_at"]) <= cutoff
            and (venue != "uk-stock" or any(s.get("ft_request") for s in prior.get("price_sources", ())))
            and (venue != "a-share" or not funds.exchange_fund_price_url(code) or bool(prior.get("exchange_liquidity")))
        ):
            result = json.loads(json.dumps(prior))
            result.pop("iopv_observation", None)
            result.pop("shares", None)
            result["name"] = item.get("name", result.get("name", code))
            result["asset_class"] = item.get("asset_class", result.get("asset_class"))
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

    with ThreadPoolExecutor(max_workers=20) as workers:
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
        pointer_path = folder / "latest.json"
        if pointer_path.exists():
            if datetime.fromisoformat(read_packet(folder)["started_at"]) > datetime.fromisoformat(packet["started_at"]):
                raise ValueError("已有更晚的目录核查")
        index_path = folder / AVAILABILITY
        availability = _indexed_availability(index_path) if index_path.is_file() else verified_inventory_availability(folder)
        availability[digest] = packet["captured_at"]
        install_locked(
            root,
            [
                (folder / (digest + ".json"), content),
                (index_path, funds.quotes.encoded({"version": 1, "receipts": availability})),
                (pointer_path, funds.quotes.encoded({"sha256": digest})),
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
        if row.get("quality") == "excluded_non_exchange" and row.get("channel") not in funds.VENUES:
            if row.get("close") is not None or row.get("nav") is not None or row.get("deviation_pct") is not None:
                raise ValueError("非交易所基金含未经核查的报价")
            continue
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


def _packet_paths(folder):
    return (path for path in sorted(folder.glob("*.json")) if re.fullmatch(r"[a-f0-9]{64}", path.stem))


def verified_inventory_availability(folder):
    """Derive the legacy clock index only from checksum-verified, readable packets."""
    return {path.stem: read_packet(folder, digest=path.stem)["captured_at"] for path in _packet_paths(folder)}


def _indexed_availability(index_path):
    index = json.loads(index_path.read_bytes())
    if not isinstance(index, dict) or index.get("version") != 1 or not isinstance(index.get("receipts"), dict):
        raise ValueError("基金目录收件索引结构无效")
    entries = index["receipts"]
    for digest, captured in entries.items():
        if (not re.fullmatch(r"[a-f0-9]{64}", digest) or not isinstance(captured, str)
                or datetime.fromisoformat(captured).utcoffset() is None):
            raise ValueError("基金目录收件索引无效")
    return dict(entries)


def select_as_of(folder, cutoff):
    """Return the exact digest and packet available by the requested instant."""
    if cutoff.utcoffset() is None:
        raise ValueError("基金目录查询截点缺时区")
    index_path = folder / AVAILABILITY
    if index_path.is_file():
        entries = _indexed_availability(index_path)
        visible = [(captured, digest) for digest, instant in entries.items()
                   if (captured := datetime.fromisoformat(instant)) <= cutoff]
        if not visible:
            return None
        captured, digest = max(visible)
        packet = read_packet(folder, digest=digest)
        if datetime.fromisoformat(packet["captured_at"]) != captured:
            raise ValueError("基金目录收件时间与索引不符")
        return digest, packet
    # Before the first indexed capture, legacy files carry time only inside the verified packet.
    pointer = folder / "latest.json"
    if not pointer.is_file():
        return None
    latest_digest = json.loads(pointer.read_bytes())["sha256"]
    latest = read_packet(folder, digest=latest_digest)
    if datetime.fromisoformat(latest["captured_at"]) <= cutoff:
        return latest_digest, latest
    candidates = []
    for path in _packet_paths(folder):
        if path.stem == latest_digest:
            continue
        packet = read_packet(folder, digest=path.stem)
        captured = datetime.fromisoformat(packet["captured_at"])
        if captured <= cutoff:
            candidates.append((captured, path.stem, packet))
    return max(candidates)[1:] if candidates else None


def read_as_of(folder, cutoff):
    selected = select_as_of(folder, cutoff)
    return selected[1] if selected else None


def resolve_folder_as_of(root, cutoff, preferred_edition=None):
    """Return the newest eligible edition inventory folder visible at or before cutoff.

    Checks `preferred_edition` first when provided, then falls back to the newest prior eligible
    edition directory matching `etf_inventory_helper.load_enriched_etf_inventory` when the current
    edition's inventory capture did not finish before cutoff.
    """
    if cutoff is None or cutoff.utcoffset() is None:
        return None
    inventory_root = Path(root) / DIR
    if not inventory_root.is_dir():
        return None
    if preferred_edition:
        preferred = inventory_root / preferred_edition
        if preferred.is_dir():
            try:
                if select_as_of(preferred, cutoff) is not None:
                    return preferred
            except (OSError, TypeError, ValueError, KeyError):
                return preferred
    editions = []
    for folder in inventory_root.iterdir():
        if not folder.is_dir():
            continue
        try:
            parsed = parse_edition_id(folder.name)
            start, _ = edition_window(folder.name)
        except ValueError:
            continue
        if start <= cutoff:
            editions.append((parsed, folder))
    for _, folder in sorted(editions, reverse=True):
        try:
            if select_as_of(folder, cutoff) is not None:
                return folder
        except (OSError, TypeError, ValueError, KeyError):
            return folder
    return None


def capture_selection(closure, folder, cutoff):
    """Keep the exact indexed selection or both the legacy pointer and its selection."""
    index = folder / AVAILABILITY
    pointer = folder / "latest.json"
    legacy_digest = None
    if index.is_file():
        closure.read(index)
    elif pointer.is_file():
        legacy_digest = closure.read(pointer)["sha256"]
        closure.source(folder, legacy_digest, allow_gzip=False)
    selected = select_as_of(folder, cutoff)
    if selected and selected[0] != legacy_digest:
        closure.source(folder, selected[0], allow_gzip=False)
    return selected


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
    received = datetime.fromisoformat(record["captured_at"])
    evidence = [current_fund_evidence(row, received) for row in rows]
    print(
        ed,
        record["captured_at"],
        "逐只核查",
        len(rows),
        "，双源收盘凭证齐",
        sum(close == "凭证齐" for close, _, _ in evidence),
        "，同日收盘及净值凭证齐",
        sum(close == nav == "凭证齐" for close, nav, _ in evidence),
        "，境内交易所份额",
        sum(r.get("shares", {}).get("units_10k") is not None for r in rows),
    )


if __name__ == "__main__":
    main()
