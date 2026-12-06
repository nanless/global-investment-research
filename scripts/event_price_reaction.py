"""Replay the December 2026 earnings and hearing cases from compact marks or check retained provider bytes."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta, timezone
import gzip
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import re
from statistics import fmean
import subprocess
from zoneinfo import ZoneInfo

if __package__:
    from . import ah_quote_evidence as hk, news_increment_trial
    from .providers import hk_cash_calendar
else:
    import ah_quote_evidence as hk
    import news_increment_trial
    from providers import hk_cash_calendar

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "research/event-price-reactions/2026-12-04-quotes.json"
SNAP = Path("research/snapshots/2026-12-01-midday/assets/klines")
ENV_SNAPSHOT_KLINES_DIR = "GIR_SNAPSHOT_KLINES_DIR"
ENV_ARCHIVE_BRANCH = "GIR_ARCHIVE_BRANCH"
DEFAULT_ARCHIVE_BRANCH = "archive/editions"
NY = ZoneInfo("America/New_York")
HK = ZoneInfo("Asia/Hong_Kong")
HK_DAYS = ("2026-11-11", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-25")
HKD_CODES = ("00700.HK", "02800.HK", "03067.HK", "09988.HK", "09999.HK")
US_SYMBOLS = ("CRM", "NOW", "NVDA", "AMD", "SPY", "XLK")
MARKS = ("04:00", "08:59", "09:30", "09:59", "10:00", "10:30", "12:30")
RATE_SNAPSHOT = "2026-12-04T00:23:00+08:00"


def _price(value):
    if type(value) not in (int, float) or not isfinite(value) or value <= 0:
        raise ValueError("Expected a finite, positive per-unit price")
    return value


def pct(start, end):
    return 100 * (_price(end) / _price(start) - 1)


def hk_marks(raw, day):
    parsed = hk.quotation_rows(raw, day, HKD_CODES)
    if set(parsed) != set(HKD_CODES):
        raise ValueError("The official quotation table lacks a unique requested HKD counter")
    rows = {code: {"currency": "HKD", "close": row["close"], "lines_sha256": row["raw_quote"]["sha256"]}
            for code, row in parsed.items()}
    document = raw.decode("latin1")
    first = hk.QUOTE_SECTION.search(document)
    last = hk.NEXT_SECTION.search(document, first.end())
    row = re.findall(r"^\s*80700 TENCENT-R\s+CNY\s+[^\n]+\n(\s+[^\n]+)", document[first.end():last.start()], re.M)
    if len(row) != 1 or not (closing := hk.CLOSING_LINE.fullmatch(row[0])):
        raise ValueError("Expected a unique Tencent CNY counter closing quotation")
    rows["80700.HK"] = {"currency": "CNY", "close": _price(float(closing[1])),
                        "closing_line_sha256": sha256(row[0].encode()).hexdigest()}
    return rows


def nasdaq_marks(raw, symbol, received):
    data = json.loads(raw)["data"]
    asof = datetime.strptime(data["timeAsOf"], "%b %d, %Y %I:%M %p ET").replace(tzinfo=NY)
    if data["symbol"] != symbol or asof.date() != date(2026, 12, 3) or asof > received:
        raise ValueError("Unexpected quote instrument, session date or receipt clock")
    selected = {}
    for point in data["chart"]:
        label = datetime.strptime(point["z"]["dateTime"], "%I:%M %p ET").time()
        at = datetime.combine(asof.date(), label, NY)
        # This Nasdaq chart encodes Eastern wall-clock digits in x, not a UTC epoch of the trade.
        wall = datetime.fromtimestamp(point["x"] / 1000, timezone.utc).replace(tzinfo=None)
        if wall != at.replace(tzinfo=None) or at > asof:
            raise ValueError("Chart label and provider clock disagree")
        key = label.strftime("%H:%M")
        if key not in MARKS:
            continue
        value = _price(point["y"])
        if key in selected or float(point["z"]["value"].replace(",", "")) != value:
            raise ValueError("Repeated minute or mismatching chart value")
        selected[key] = value
    if set(selected) != set(MARKS):
        raise ValueError("One of the selected minutes was not quoted")
    return {"currency": "USD", "as_of": asof.isoformat(), "previous_close_day": "2026-12-02",
            "previous_close": _price(float(data["previousClose"].strip("$").replace(",", ""))), "marks": selected}


def event_sources(directory):
    receipts = json.loads((directory / "event-documents.json").read_bytes())
    if set(receipts) != {"tencent_index", "tencent_results", "crm_index", "crm_results", "senate_agenda", "senate_preservation"}:
        raise ValueError("Incomplete event source receipts")
    data = {}
    for key, rec in receipts.items():
        raw = (directory / (key + ".raw")).read_bytes()
        if len(raw) != rec["bytes"] or sha256(raw).hexdigest() != rec["sha256"]:
            raise ValueError("Event source bytes do not match receipt")
        data[key] = raw
    hk_records = json.loads(json.loads(data["tencent_index"])["result"])
    ticker_row, = [k for k in hk_records if k["STOCK_CODE"].split("<br/>") == ["00700", "80700"]
                   and k["FILE_LINK"].endswith("/2026111800449_c.pdf") and "業績公佈" in k["TITLE"]]
    filing = json.loads(data["crm_index"])
    if int(filing["cik"]) != 1108524 or "CRM" not in filing["tickers"]:
        raise ValueError("Wrong SEC issuer")
    recent = filing["filings"]["recent"]
    i, = [i for i, accession in enumerate(recent["accessionNumber"]) if accession == "0001108524-26-000258"]
    if recent["form"][i] != "8-K" or recent["primaryDocument"][i] != "crm-20261202.htm":
        raise ValueError("Wrong results filing")
    agenda = data["senate_agenda"].decode()
    if not all(term in agenda for term in ("Protecting America", "Thursday, December 3, 2026", "10:00 AM", "Huang")):
        raise ValueError("Senate agenda or scheduled clock changed")
    return {"tencent_hkex_publication": datetime.strptime(ticker_row["DATE_TIME"],"%d/%m/%Y %H:%M").replace(tzinfo=HK).isoformat(),
            "crm_sec_acceptance": recent["acceptanceDateTime"][i], "senate_scheduled_at":"2026-12-03T10:00:00-05:00",
            "senate_actual_start":None, "event_receipts":receipts}


def extract(directory):
    def read(name, ext, expected_url):
        receipt = json.loads((directory / (name + ".receipt.json")).read_bytes())
        raw = gzip.decompress((directory / (name + ext)).read_bytes())
        if (receipt["url"] != expected_url or receipt["sha256"] != sha256(raw).hexdigest()
                or len(raw) != receipt["bytes"] or datetime.fromisoformat(receipt["received_at"]).utcoffset() is None):
            raise ValueError("Original bytes, acquisition, or source URL disagree")
        return raw, receipt

    local, us = {}, {}
    for day in HK_DAYS:
        raw, receipt = read(day, ".htm.gz", hk.official_url(day))
        if day not in hk_cash_calendar.completed_sessions(day, day, receipt["received_at"])[0]:
            raise ValueError("Quotation precedes session close")
        local[day] = {"receipt": receipt, "marks": hk_marks(raw, day)}
    for symbol in US_SYMBOLS:
        asset = "etf" if symbol in ("XLK", "SPY") else "stocks"
        raw, receipt = read("nasdaq-" + symbol, ".json.gz",
                            f"https://api.nasdaq.com/api/quote/{symbol}/chart?assetclass={asset}")
        us[symbol] = {"receipt": receipt, **nasdaq_marks(raw, symbol, datetime.fromisoformat(receipt["received_at"]))}
    return {"schema_version": 1, "hkex_daily": local, "nasdaq_minutes": us, "event_sources":event_sources(directory)}


def daily_comparison(marks, start, end):
    values = {}
    for symbol in (*HKD_CODES, "80700.HK"):
        left, right = (marks[day]["marks"][symbol] for day in (start, end))
        if right["currency"] != left["currency"] or right["currency"] != ("CNY" if symbol == "80700.HK" else "HKD"):
            raise ValueError("Do not splice currencies across counters")
        values[symbol] = pct(left["close"], right["close"])
    stock = values["00700.HK"]
    return {"start_close_day": start, "end_close_day": end, "returns_pct": values,
            "stock_minus_tracker_pp": stock - values["02800.HK"], "stock_minus_tech_etf_pp": stock - values["03067.HK"],
            "stock_minus_equal_weight_peers_pp": stock - fmean(values[k] for k in ("09988.HK", "09999.HK")),
            "cny_counter_minus_hkd_counter_pp": values["80700.HK"] - stock}


def intraday_comparison(us, asset, peer):
    result = {}
    for key in MARKS:
        def change(symbol):
            prices = us[symbol]
            if (prices["currency"] != "USD" or prices["previous_close_day"] != "2026-12-02"
                    or datetime.fromisoformat(prices["as_of"]).astimezone(NY).date() != date(2026, 12, 3)):
                raise ValueError("Intraday comparison requires same-session USD marks")
            return pct(prices["previous_close"], prices["marks"][key])
        stock = change(asset)
        result[key] = {"return_since_previous_close_pct": stock, "minus_spy_pp":stock - change("SPY"),
                       "minus_xlk_pp":stock - change("XLK"), "minus_peer_pp":stock - change(peer) if peer else None}
    return result


def resolve_snapshot_klines_dir(root: Path, snapshot_dir: Path | str | None = None) -> Path:
    """Resolve historical klines directory from explicit arg, env override, or default SNAP."""
    root_path = Path(root)
    raw_override = snapshot_dir if snapshot_dir is not None else os.environ.get(ENV_SNAPSHOT_KLINES_DIR)
    if raw_override:
        candidate = Path(raw_override)
        if not candidate.is_absolute():
            candidate = root_path / candidate
        if not (candidate / "stocks_hk.json").is_file() and (candidate / "assets" / "klines").is_dir():
            return candidate / "assets" / "klines"
        return candidate
    return root_path / SNAP


def _read_klines_from_archive_branch(root: Path, archive_branch: str, filename: str) -> bytes | None:
    """Read a historical kline shard from a git archive branch without touching the working tree."""
    candidates = (
        f"{SNAP.as_posix()}/{filename}",
        f"equity/state/klines/{filename}",
    )
    for rel in candidates:
        res = subprocess.run(
            ["git", "-C", str(root), "cat-file", "blob", f"{archive_branch}:{rel}"],
            capture_output=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            return res.stdout
    return None


def historical_control(root, official, *, snapshot_dir=None, archive_branch=None, allow_missing=True):
    # Freeze both the data vintage and the out-of-time split. This vintage was acquired after the event.
    root_path = Path(root)
    klines_dir = resolve_snapshot_klines_dir(root_path, snapshot_dir)
    archive_ref = archive_branch if archive_branch is not None else os.environ.get(ENV_ARCHIVE_BRANCH)

    required = (("stocks_hk.json", "stk_00700.HK"), ("etfs_offshore.json", "etf_02800"))
    raw_by_file = {}
    missing_files = []
    for filename, _ in required:
        disk_path = klines_dir / filename
        if disk_path.is_file():
            raw_by_file[filename] = disk_path.read_bytes()
            continue
        if archive_ref:
            archived_raw = _read_klines_from_archive_branch(root_path, archive_ref, filename)
            if archived_raw is not None:
                raw_by_file[filename] = archived_raw
                continue
        missing_files.append(filename)

    if missing_files:
        if not allow_missing:
            raise FileNotFoundError(
                f"Historical control kline shards missing in {klines_dir}: {', '.join(missing_files)}"
            )
        return {
            "status": "snapshot_unavailable",
            "reason": "historical_snapshot_offloaded_or_missing",
            "expected_dir": str(klines_dir),
            "missing_files": missing_files,
            "archive_branch": archive_ref or DEFAULT_ARCHIVE_BRANCH,
            "hint": (
                f"Pass --snapshot-dir / {ENV_SNAPSHOT_KLINES_DIR} "
                f"or set {ENV_ARCHIVE_BRANCH}={DEFAULT_ARCHIVE_BRANCH}"
            ),
        }

    def prices(file, code):
        series = json.loads(raw_by_file[file])["series"][code]
        if series["id"] != code or series["currency"] != "HKD" or series["market"] != "hk-stock":
            raise ValueError("Historical control requires the same HKD securities throughout")
        bars = series["bars"]
        days = [bar[0] for bar in bars]
        if days != sorted(set(days)):
            raise ValueError("Duplicate or reversed historical session")
        return {bar[0]:_price(bar[4]) for bar in bars}
    target, benchmark = prices("stocks_hk.json","stk_00700.HK"), prices("etfs_offshore.json","etf_02800")
    event_day = date(2026,11,19)
    days = hk_cash_calendar.completed_sessions(str(event_day - timedelta(days=110)),str(event_day),
                                                "2026-12-01T19:32:32+08:00")[0][-62:]
    if len(days) != 62 or not all(day in target and day in benchmark for day in days):
        raise ValueError("Insufficient synchronized history for the fixed 40/20/session split")
    for day in [d for d in HK_DAYS if d <= str(event_day)]:
        for instrument, source in (("00700.HK", target), ("02800.HK", benchmark)):
            if source[day] != official[day]["marks"][instrument]["close"]:
                raise ValueError("Retrospective price vintage differs from an audited exchange close")
    observations = [(pct(benchmark[a],benchmark[b]), pct(target[a],target[b])) for a,b in zip(days,days[1:])]
    train, hold, event = observations[:40], observations[40:60], observations[60]
    mx, my = (fmean(x[i] for x in train) for i in (0,1))
    beta = sum((x-mx)*(y-my) for x,y in train) / sum((x-mx)**2 for x,y in train)
    intercept = my-beta*mx
    residual = lambda x,y: y-(intercept+beta*x)
    held_abs = [abs(residual(x,y)) for x,y in hold]
    return {"train_first":days[1], "train_last":days[40], "held_first":days[41], "held_last":days[60],
            "train_sessions":40,"held_sessions":20,"event_day":days[-1],"historical_market_beta":beta,
            "held_mean_abs_error_pp":fmean(held_abs), "held_flat_mean_abs_error_pp":fmean(abs(y) for _,y in hold),
            "market_conditional_return_pct":intercept+beta*event[0], "event_residual_pp":residual(*event),
            "held_abs_residuals_as_large":sum(x >= abs(residual(*event)) for x in held_abs)}


def narrow_window(us, asset, start, end, *, peer=None):
    if start >= end:
        raise ValueError("Expected a forward interval")
    changes = {key: pct(us[key]["marks"][start], us[key]["marks"][end]) for key in (asset, "SPY", "XLK", *((peer,) if peer else ()))}
    return {"start_et":start, "end_et":end,"returns_pct":changes, "stock_minus_spy_pp":changes[asset]-changes["SPY"],
            "stock_minus_xlk_pp":changes[asset]-changes["XLK"],
            "stock_minus_peer_pp":changes[asset]-changes[peer] if peer else None}


def trial_rows(root):
    end = datetime.fromisoformat(RATE_SNAPSHOT)
    selected = []
    for pair in news_increment_trial.stock_archive_pairs(root):
        if pair.instrument not in {"us-stock:CRM", "us-stock:NVDA", "hk-stock:00700.HK"} or pair.issued > end:
            continue
        observed = pair.outcome_received is not None and pair.outcome_received <= end and not pair.excluded
        selected.append({"instrument":pair.instrument,"horizon_sessions":pair.target.horizon_sessions,
                         "origin_close":pair.origin_close.isoformat(),"first_registered":pair.issued.isoformat(),
                         "target_close":pair.target_close.isoformat(),"baseline_probability":pair.baseline,
                         "news_probability":pair.with_news, "matched_event_ids":[e["event_id"] for e in pair.events],
                         "observed_up":pair.outcome if observed else None,
                         "paired_brier_gain":((pair.baseline-pair.outcome)**2 - (pair.with_news-pair.outcome)**2)
                         if observed else None})
    return sorted(selected,key=lambda p:(p["instrument"],p["origin_close"],p["horizon_sessions"]))


def event_timeline(sources):
    cutoff = datetime.fromisoformat("2026-12-03T21:39:00+08:00")
    tencent, crm, hearing = (datetime.fromisoformat(sources[key].replace("Z", "+00:00")) for key in
                              ("tencent_hkex_publication", "crm_sec_acceptance", "senate_scheduled_at"))
    receipts = sources["event_receipts"]
    def archived_by(name):
        return datetime.fromisoformat(receipts[name]["received_at"]) <= cutoff
    cash_close_day = date.fromisoformat("2026-12-02")
    regular_close = datetime.combine(cash_close_day,time(16),NY)
    return {"edition_cutoff":cutoff.isoformat(), "tencent_published_hk":tencent.astimezone(HK).isoformat(),
            "tencent_after_close_minutes":(tencent-datetime.combine(tencent.astimezone(HK).date(),time(16,10),HK)).total_seconds()/60,
            "tencent_financial_receipt_visible_at_cutoff":archived_by("tencent_results"),
            "crm_sec_accepted":crm.isoformat(),"crm_seconds_after_regular_close":(crm-regular_close).total_seconds(),
            "crm_financial_receipt_visible_at_cutoff":archived_by("crm_results"),
            "senate_agenda_visible_at_cutoff":archived_by("senate_agenda"),
            "actual_hearing_start":sources["senate_actual_start"],
            "minutes_relative_to_scheduled_hearing":{k:int((datetime.combine(hearing.astimezone(NY).date(),
            time.fromisoformat(k), NY)-hearing).total_seconds()/60) for k in MARKS}}


def report(quotes, root, *, snapshot_dir=None, archive_branch=None, allow_missing_snapshot=True):
    h,m = quotes["hkex_daily"],quotes["nasdaq_minutes"]
    return {"event_timeline":event_timeline(quotes["event_sources"]), "tencent_hkd":{"prior_1_session":daily_comparison(h,HK_DAYS[1],HK_DAYS[2]),
                           "prior_5_sessions":daily_comparison(h,HK_DAYS[0],HK_DAYS[2]),
                           "next_1_session":daily_comparison(h,HK_DAYS[2],HK_DAYS[3]),
                           "next_5_sessions":daily_comparison(h,HK_DAYS[2],HK_DAYS[4]),
                           "date_ordered_retrospective_control":historical_control(
                               root, h, snapshot_dir=snapshot_dir, archive_branch=archive_branch,
                               allow_missing=allow_missing_snapshot,
                           )},
            "salesforce_intraday":intraday_comparison(m,"CRM","NOW"), "nvidia_intraday":intraday_comparison(m,"NVDA","AMD"),
            "nvidia_around_scheduled_hearing":narrow_window(m,"NVDA","09:59","10:30",peer="AMD"),
            "forecast_archive_known_at":RATE_SNAPSHOT,"registered_forecasts":trial_rows(root)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", type=Path, default=CASE, help="Path to compact quotes JSON case file")
    p.add_argument("--originals",type=Path,help="Check compact marks against retained original acquisition files")
    p.add_argument("--snapshot-dir", type=Path, default=None, help="Override historical snapshot klines directory")
    p.add_argument("--archive-branch", default=None, help="Optional git archive branch fallback (e.g. archive/editions)")
    p.add_argument("--strict-snapshot", action="store_true", help="Fail instead of degrading if snapshot klines are absent")
    args = p.parse_args()
    quotes = json.loads(args.case.read_bytes())
    if args.originals and extract(args.originals) != quotes:
        raise ValueError("Original provider bytes do not reproduce the compact marks")
    print(json.dumps(
        report(
            quotes,
            ROOT,
            snapshot_dir=args.snapshot_dir,
            archive_branch=args.archive_branch,
            allow_missing_snapshot=not args.strict_snapshot,
        ),
        indent=2,
        ensure_ascii=False,
        allow_nan=False,
    ))


if __name__ == "__main__":
    main()
