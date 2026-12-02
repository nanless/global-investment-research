"""Verify one archived JPX TOPIX selection and its realized month-end weights."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
import unicodedata

from ..gir_core.pdf_text import open_pdf_bytes
from ..gir_core.time_cst import parse_iso_aware
from .jpx_core30_history import Notice

ROOT = Path(__file__).resolve().parents[2]
RECEIPT = ROOT / "equity/state/jpx_topix_composition/2026-10-30.json"
CACHE = Path.home() / ".cache/global-investment-research/topix-full-20261203"
JPX = "https://www.jpx.co.jp/"
SOURCES = {
    "announcement": ("topix_e.pdf", JPX + "english/markets/indices/topix/tvdivq00000030ne-att/topix_e.pdf"),
    "weight": ("topixweight_e.csv", JPX + "automation/english/markets/indices/topix/files/topixweight_e.csv"),
    "delisting_decision": ("8141-decision.html", JPX + "english/news/1023/20261009-11.html"),
    "delisting_confirmed": ("delisted.html", JPX + "english/listing/stocks/delisted/"),
}
WEIGHT_COLUMNS = ["Date", "Issue", "Code", "Sector", "Component Weight (TOPIX)", "New Index Series Code"]
CODE = r"[1-9][0-9A-Z]{3}"


def parse_announcement(text: str) -> tuple[date, date, dict[str, str]]:
    layout = unicodedata.normalize("NFKC", text)
    start = re.search(r"(?m)^\(3\)Constituent Issues\(As of ([A-Za-z]+ \d{1,2}, \d{4})\)$", layout)
    printed = re.search(r"(?m)^Published on ([A-Za-z]+ \d{1,2}, \d{4})$", layout)
    if not start or not printed:
        raise ValueError("The JPX all-constituent section or publication date is missing")
    rows = re.findall(rf"(?m)^(\d+)\n({CODE})\n(Prime|Standard|Growth)$", layout[start.end():])
    members = {code: segment for _, code, segment in rows}
    if not rows or len(members) != len(rows) or [int(n) for n, _, _ in rows] != list(range(1, len(rows) + 1)):
        raise ValueError("The JPX all-constituent sequence is incomplete or duplicated")
    published = datetime.strptime(printed[1], "%B %d, %Y").date()
    effective = datetime.strptime(start[1], "%B %d, %Y").date()
    if published >= effective:
        raise ValueError("The JPX publication date does not precede the effective date")
    return published, effective, members


def parse_weights(raw: bytes, cutoff: date) -> dict[str, Decimal]:
    reader = csv.DictReader(StringIO(raw.decode("cp932"), newline=""))
    if reader.fieldnames != WEIGHT_COLUMNS:
        raise ValueError("Unexpected TOPIX weight column names")
    weights = {}
    ended = False
    for row in reader:
        literal = row["Date"]
        if not re.fullmatch(r"\d{8}", literal or ""):
            if row["Code"] or row["Component Weight (TOPIX)"]:
                raise ValueError("Malformed JPX weight row")
            ended = True
            continue
        code, weight = row["Code"], row["Component Weight (TOPIX)"]
        if ended or literal != cutoff.strftime("%Y%m%d") or not re.fullmatch(CODE, code or ""):
            raise ValueError("JPX weights do not identify one correctly dated month-end list")
        if code in weights or not re.fullmatch(r"\d{1,3}\.\d{4}%", weight or ""):
            raise ValueError("Duplicated JPX member or invalid percentage unit")
        value = Decimal(weight[:-1])
        if not 0 < value <= 100:
            raise ValueError("Invalid TOPIX row weight")
        weights[code] = value
    # Each row is rounded to four decimal percentage points. Do not renormalize.
    tolerance = Decimal("0.00005") * len(weights)
    if not weights or abs(sum(weights.values()) - 100) > tolerance:
        raise ValueError("TOPIX percentage total lies outside the published precision")
    return weights


def _cached_inputs(receipt: dict, cache: Path) -> dict[str, bytes]:
    if set(receipt["sources"]) != set(SOURCES):
        raise ValueError("Missing or unknown JPX source roles")
    objects = {}
    for role, (filename, url) in SOURCES.items():
        ref = receipt["sources"][role]
        if ref["url"] != url:
            raise ValueError("Unrecognized JPX source URL")
        received = parse_iso_aware(ref["received_at"])
        last_modified = ref.get("http_last_modified_at")
        if last_modified and parse_iso_aware(last_modified) > received:
            raise ValueError("JPX HTTP version is later than the project receipt")
        raw = (cache / filename).read_bytes()
        if len(raw) != ref["bytes"] or sha256(raw).hexdigest() != ref["sha256"]:
            raise ValueError(f"JPX original differs from its receipt: {role}")
        objects[role] = raw
    return objects


def _notice_text(raw: bytes) -> str:
    notice = Notice()
    notice.feed(raw.decode("utf-8"))
    return " ".join(" ".join(notice.text).split())


def archive_available(receipt: dict, as_of: str) -> bool:
    cutoff = parse_iso_aware(as_of)
    return all(cutoff >= parse_iso_aware(receipt["sources"][role]["received_at"]) for role in SOURCES)


def verify(receipt: dict, cache: Path = CACHE) -> dict:
    if receipt.get("index") != "TOPIX" or receipt.get("schema_version") != 1:
        raise ValueError("Unknown TOPIX composition receipt")
    originals = _cached_inputs(receipt, cache)
    with open_pdf_bytes(originals["announcement"]) as doc:
        published, effective, planned = parse_announcement("\n".join(p.get_text(sort=False) for p in doc))
    realized = parse_weights(originals["weight"], effective)
    exception = receipt["reconciliation"]
    code, decision, delisted = exception["stock_code"], exception["announced_on"], exception["delisted_on"]
    if not published < date.fromisoformat(decision) <= date.fromisoformat(delisted) < effective:
        raise ValueError("The separately announced delisting does not explain the version sequence")
    announced = datetime.strptime(decision, "%Y-%m-%d").strftime("%b. %d, %Y")
    executed = datetime.strptime(delisted, "%Y-%m-%d").strftime("%b. %d, %Y")
    decision_text = _notice_text(originals["delisting_decision"])
    confirmed_text = _notice_text(originals["delisting_confirmed"])
    if (f"{announced} TSE Decision on Delisting" not in decision_text or
            f"(Code: {code}," not in decision_text or f"Delisting Date {executed}" not in decision_text or
            not re.search(rf"{re.escape(executed)} [^\n]{{1,100}}? {re.escape(code)} Prime Acquisition", confirmed_text)):
        raise ValueError("JPX decisions and completed delisting listing do not reconcile")
    if set(planned) - set(realized) != {code} or set(realized) - set(planned):
        raise ValueError("The independent TOPIX files have unexplained membership differences")
    summary = {
        "announcement_published_on": published.isoformat(),
        "effective_and_weight_observation_date": effective.isoformat(),
        "announcement_member_count": len(planned),
        "actual_member_count": len(realized),
        "actual_segments": dict(Counter(planned[member] for member in realized)),
        "published_weight_total_percent": format(sum(realized.values()), ".4f"),
    }
    if summary != receipt["summary"]:
        raise ValueError("The recomputed TOPIX summary differs from the archived receipt")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, default=CACHE)
    parser.add_argument("--as-of", help="Check the project-known cutoff with a timezone")
    args = parser.parse_args()
    receipt = json.loads(RECEIPT.read_bytes())
    if args.as_of and not archive_available(receipt, args.as_of):
        parser.exit(1, "The project did not yet hold all originals at this cutoff.\n")
    print(json.dumps(verify(receipt, args.cache), ensure_ascii=False))
