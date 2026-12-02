"""Replay HKEX spread and report-display evidence without backdating archive receipts."""

from __future__ import annotations

import argparse
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if __package__ and "." in __package__:
    from ..gir_core.events import cutoff_time, event_record_error, policy_news
    from ..gir_core.pdf_text import open_pdf_bytes
else:
    from gir_core.events import cutoff_time, event_record_error, policy_news
    from gir_core.pdf_text import open_pdf_bytes

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = Path("research/hkex-spread-events/phase2.json")
SEHK = ZoneInfo("Asia/Hong_Kong")
CASH = "hkex-2026-phase2-cash-tick"
DMR = "hkex-2026-stock-options-dmr-display"

SOURCE_MARKERS = {
    "january": ("CT/003/26", "09/01/2026", "tentatively around mid-2026", "regulatory approval"),
    "dmr-initial": ("MO/DT/116/26", "08/05/2026", "8 June 2026", "from 2 decimal places to 3 decimal places",
                    "trade price of Stock Futures and Stock Options contracts will remain unchanged",
                    "Real Estate Investment Trusts", "debt securities", "Exchange Traded Options",
                    "0.005"),
    "dmr-delay": ("MO/DT/131/26", "29/05/2026", "8 June 2026", "rescheduled until further notice"),
    "june": ("CT/093/26", "24/06/2026", "13 July 2026", "tentatively scheduled for early August 2026"),
    "july": ("CT/104/26", "14/07/2026", "smooth rollout of the display adjustments", "3 August 2026",
             "Confirmation of Phase 2 rollout after PRT"),
    "q3": ("On 3 August 2026", "successfully implemented Phase 2 of the minimum spreads reduction initiative"),
    "rule-table": ("Spread Table", "Over 0.50 to 10.00", "0.010", "0.005"),
}


def public_bound(day):
    return datetime.combine(date.fromisoformat(day) + timedelta(days=1), time(), SEHK)


def load(root=ROOT):
    data = json.loads((root / MANIFEST).read_bytes())
    if data.get("schema") != 1 or data.get("use") != "retrospective_public_evidence_only":
        raise ValueError("unsupported HKEX evidence archive")
    sources = {source["id"]: source for source in data["sources"]}
    if len(sources) != len(data["sources"]):
        raise ValueError("duplicate source ID")
    for source in sources.values():
        url = urlsplit(source["url"])
        if (
            url.scheme != "https"
            or url.netloc != "www.hkex.com.hk"
            or url.fragment
            or not url.path.lower().endswith(".pdf")
            or not re.fullmatch(r"[0-9a-f]{64}", source["sha256"])
        ):
            raise ValueError("invalid HKEX original source reference")
    versions = {}
    for event in data["event_records"]:
        if problem := event_record_error(event):
            raise ValueError(problem)
        identifier = event["event_id"]
        if identifier not in {CASH, DMR} or event["revision"] != versions.get(identifier, 0) + 1:
            raise ValueError("invalid event revision order")
        versions[identifier] = event["revision"]
        if any(key not in sources for key in event.get("supporting_source_ids", ())):
            raise ValueError("unknown supporting source")
        source = sources[event["source_id"]]
        if (
            event["source_url"] != source["url"]
            or event["date_cst"] != source["disclosed_date"]
            or cutoff_time(event["published_at"]) != public_bound(event["date_cst"])
            or event["source_publication_precision"] != "day"
            or event["received_at"] != source["received_at"]
        ):
            raise ValueError("event source date or real receipt differs from source archive")
        if any(exposure["direction"] != "uncertain" for exposure in event["exposures"]):
            raise ValueError("this sample does not establish price direction")
        if "expectation" in event or "actual" in event:
            raise ValueError("the scheduled rule is not an independent market-surprise observation")
    return data


def public_case_as_of(data, cutoff):
    """Explain dated public information while retaining each original project receipt."""
    instant = cutoff_time(cutoff)
    latest = {}
    for event in data["event_records"]:
        if public_bound(event["date_cst"]) <= instant:
            latest[event["event_id"]] = event
    return latest


def replay(data, cutoff):
    """Show retrospective public records and the separately input-eligible event records."""
    eligible = policy_news({"event_records": data["event_records"]}, cutoff)
    return {
        "cutoff": cutoff,
        "public_evidence_reconstruction": public_case_as_of(data, cutoff),
        "model_visible_if_archive_loaded": [
            {**record, "time_precision": record["source_publication_precision"]}
            for record in eligible
        ],
    }


def verified_tick_change(data, cutoff, instrument_class, price_hkd):
    """Return the confirmed minimum quote step change for the in-scope sample only."""
    cash = public_case_as_of(data, cutoff).get(CASH)
    if not cash or cash["status"] != "effective":
        return None
    facts = cash["facts"]
    band = facts["tick_band_hkd"]
    price = Decimal(str(price_hkd))
    if instrument_class not in facts["eligible_examples"] or not price.is_finite():
        return None
    if not Decimal(band["lower_exclusive_hkd"]) < price <= Decimal(band["upper_inclusive_hkd"]):
        return None
    return {"old_hkd": band["old_hkd"], "new_hkd": band["new_hkd"], "effective_date": band["effective_date"]}


def verify_cache(data, cache):
    for source in data["sources"]:
        payload = (cache / (source["sha256"] + ".pdf")).read_bytes()
        if len(payload) != source["bytes"] or sha256(payload).hexdigest() != source["sha256"]:
            raise ValueError(f"wrong exact source bytes: {source['id']}")
        with open_pdf_bytes(payload) as document:
            if len(document) != source["pages"]:
                raise ValueError(f"wrong page count: {source['id']}")
            pages = (document[index - 1].get_text() for index in source["source_pages"])
            compact = " ".join(" ".join(pages).split())
        if missing := [marker for marker in SOURCE_MARKERS[source["id"]] if marker not in compact]:
            raise ValueError(f"changed source fields: {source['id']} {missing}")
    return len(data["sources"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--at", required=True, help="historical ISO timestamp with offset")
    parser.add_argument("--verify-cache", type=Path, help="verify private original HKEX documents")
    args = parser.parse_args()
    data = load()
    if args.verify_cache:
        verify_cache(data, args.verify_cache)
    print(json.dumps(replay(data, args.at), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
