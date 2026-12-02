"""Check the four December 2 US fund registrations without updating tracked state."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from http.cookiejar import CookieJar
from pathlib import Path
import json
import re
import sys
from urllib.request import HTTPCookieProcessor, Request, build_opener
from zipfile import BadZipFile


ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts import market_observations, non_equity_forward as ledger, non_equity_funds as funds
from scripts import non_equity_us_nav as issuer


BASE, TARGET = "2026-12-01", "2026-12-02"
CODES = ("GLDM", "GLD", "GDX", "XLRE")
URLS = {
    code: issuer.VANECK if code == "GDX" else market_observations.SSGA + code.lower() + ".xlsx"
    for code in CODES
}


def registrations():
    folder = ROOT / ledger.DIR / "registrations/us-stock"
    records = [ledger.recheck_registration(ROOT, p, {}) for p in sorted(folder.glob(TARGET + "*.json"))]
    codes = [e["code"] for r in records for e in r["entries"]]
    if sorted(codes) != sorted(CODES) or any(r["base_day"] != BASE or r["target_day"] != TARGET for r in records):
        raise ValueError("基金登记范围与本次核对不符")
    return records


def nav_rows(code, data):
    if code == "GDX":
        rows = issuer.vaneck_rows(data, {"2026-11-27", "2026-11-30", BASE, TARGET})
    else:
        rows = market_observations.nav_history(data, code, "2026-11-27", TARGET)
    return [[day, nav] for day, nav in rows]


def catch_issuer(code, folder):
    url = URLS[code]
    try:
        opener = build_opener(HTTPCookieProcessor(CookieJar()))
        request = Request(url, headers={
            "User-Agent": "Mozilla/5.0", "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9",
        })
        with opener.open(request, timeout=18) as response:
            raw = response.read()
            received = datetime.now(funds.CST)
        digest = sha256(raw).hexdigest()
        path = folder / (digest + ".xlsx")
        path.write_bytes(raw)
        path.chmod(0o600)
        return {"url": url, "received_at": received.isoformat(), "sha256": digest,
                "bytes": len(raw), "rows": nav_rows(code, raw)}
    except (OSError, BadZipFile, ValueError, KeyError, IndexError) as exc:
        return {"url": url, "received_at": datetime.now(funds.CST).isoformat(), "error": type(exc).__name__}


def inspect(snapshot, folder):
    if (snapshot["previous"], snapshot["target"]) != (BASE, TARGET) or set(snapshot["issuers"]) != set(CODES):
        raise ValueError("基金净值版次范围不符")
    started = datetime.fromisoformat(snapshot["started_at"])
    if started.tzinfo is None:
        raise ValueError("基金净值核对时间缺时区")
    frozen = {e["code"]: e["base_nav"] for r in registrations() for e in r["entries"]}
    result = {}
    for code, record in snapshot["issuers"].items():
        received = datetime.fromisoformat(record["received_at"])
        if record["url"] != URLS[code] or received.tzinfo is None or received < started:
            raise ValueError("发行人净值地址或收件时间不符")
        if "error" in record:
            result[code] = {"error": record["error"]}
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", record["sha256"]):
            raise ValueError("基金工作簿收件摘要无效")
        raw = (folder / (record["sha256"] + ".xlsx")).read_bytes()
        if sha256(raw).hexdigest() != record["sha256"] or len(raw) != record["bytes"]:
            raise ValueError("基金工作簿收件摘要不符")
        rows = nav_rows(code, raw)
        if rows != record["rows"]:
            raise ValueError("基金工作簿读数无法复算")
        values = dict(rows)
        result[code] = {"base_matches": values.get(BASE) == frozen[code],
                        "latest_nav": rows[-1] if rows else None,
                        "target_nav": values.get(TARGET)}
    return result


def paired_preview(records, archives, cutoff):
    outcome = {e["code"]: None for r in records for e in r["entries"]}
    for row in records:
        for code, (_, values, evidence) in ledger.joined_outcomes(row, archives, cutoff).items():
            outcome[code] = {"premium_pct": values[0], "close": values[1], "nav": values[2], "sources": evidence}
    return outcome


def check_close():
    state = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
    rules = state.get("calendar_overrides", [])
    cutoff = datetime.now(funds.CST)
    if not funds.quote_sessions.closing_quote_available(TARGET, "us-stock", cutoff.isoformat(), rules):
        raise SystemExit("纽约目标日的常规交易尚未收盘，继续等候。")
    records = registrations()
    catalog = json.loads((ROOT / "equity/state/etf_universe.json").read_bytes())
    items = {row["code"]: row for row in catalog["etfs"] if row["code"] in CODES}
    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(lambda code: funds.collect(items[code], cutoff, rules), CODES))
    captured = datetime.now(funds.CST)
    snapshot = {"version": 1, "quote_cutoff": cutoff.isoformat(), "captured_at": captured.isoformat(),
                "catalog_edition": catalog["edition_id"], "rules": rules, "rows": rows}
    digest = sha256(funds.quotes.encoded(snapshot)).hexdigest()
    archives = ledger.all_archives(ROOT, {}) + [(digest, funds.evaluate(snapshot))]
    return {"captured_at": captured.isoformat(), "target": TARGET,
            "preview": paired_preview(records, archives, captured)}


def private_archive(path):
    path = path.expanduser().resolve()
    if any((candidate / ".git").exists() for candidate in (path, *path.parents)):
        raise SystemExit("发行人原件请收在本机仓库外的档案目录。")
    if path.is_dir() and path.stat().st_mode & 0o077:
        raise SystemExit("发行人原件的档案目录请设为仅本人可访问（0700）。")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify", "check-close"))
    parser.add_argument("--archive", type=Path, default=Path.home() / ".cache/global-investment-research/nav-readiness-20261203")
    parser.add_argument("--receipt", type=Path, default=Path(__file__).with_name("issuer-nav-preflight.json"))
    args = parser.parse_args()
    if args.action == "capture":
        archive = private_archive(args.archive)
        archive.mkdir(mode=0o700, parents=True, exist_ok=True)
        now = datetime.now(funds.CST)
        with ThreadPoolExecutor(4) as pool:
            arrivals = dict(zip(CODES, pool.map(lambda c: catch_issuer(c, archive), CODES)))
        doc = {"started_at": now.isoformat(), "previous": BASE, "target": TARGET, "issuers": arrivals}
        path = archive / now.strftime("issuer-nav-%Y%m%dT%H%M%S.%f.json")
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        path.chmod(0o600)
        output = {"receipt": str(path), "observed": inspect(doc, archive)}
    elif args.action == "verify":
        output = inspect(json.loads(args.receipt.read_bytes()), args.archive)
    else:
        output = check_close()
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
