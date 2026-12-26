"""Freeze SEC annual diluted EPS and the instrument and filing records that identify it."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timezone
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from math import isfinite
from pathlib import Path
import re
from threading import Event
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .company_event_research import company_view
    from .gir_core.http_transport import (
        AccessionCAS,
        HostRateLimiter,
        fetch_bytes,
        sec_accession_key,
    )
    from .gir_core.time_cst import parse_iso_aware
    from .state_transaction import install_locked, state_write_lock
else:
    from company_event_research import company_view
    from gir_core.http_transport import (
        AccessionCAS,
        HostRateLimiter,
        fetch_bytes,
        sec_accession_key,
    )
    from gir_core.time_cst import parse_iso_aware
    from state_transaction import install_locked, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/annual_valuation_evidence")
ACCESSION_CAS_DIR = Path("equity/state/accession_cas")
DEFAULT_SEC_MAX_WORKERS = 2
DEFAULT_CAS_REUSE_DAYS = 14
NY = ZoneInfo("America/New_York")
TAG = "EarningsPerShareDiluted"
TICKERS = "https://www.sec.gov/files/company_tickers.json"
TICKER_HINTS = "https://raw.githubusercontent.com/jadchaar/sec-cik-mapper/main/mappings/stocks/ticker_to_cik.json"
DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir/{}.txt"
METHODOLOGY = [
    "https://www.sec.gov/search-filings/edgar-application-programming-interfaces",
    "https://www.nasdaqtrader.com/Trader.aspx?id=SymbolDirDefs",
    "https://storage.fasb.org/aop_fas128.pdf",
]
# Fresh listings and issuer reorganizations can reach the official directory after mirrors.
CIK_HINTS = {
    "CRWV": (1769628, "https://www.sec.gov/Archives/edgar/data/1769628/000176962826000104/crwv-20251231.htm"),
    "ANT": (2130357, "https://www.sec.gov/Archives/edgar/data/2130357/000162828026074937/anthropicpbc-fwppricing.htm"),
    "XOM": (2115436, "https://www.sec.gov/Archives/edgar/data/2115436/000211543626000018/xom-20261030.htm"),
}
# Corporate redomiciliations can move an issuer to a new CIK whose annual 10-K history sits under its predecessor CIK.
PREDECESSOR_CIK_HINTS = {
    "XOM": 34088,
}
FILING_KEYS = ("accessionNumber", "filingDate", "reportDate", "acceptanceDateTime",
               "form", "primaryDocument", "items", "isXBRL")
ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"}


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                       allow_nan=False) + "\n").encode()


def urls(cik):
    base = "https://data.sec.gov"
    key = f"CIK{cik:010d}"
    return (f"{base}/submissions/{key}.json",
            f"{base}/api/xbrl/companyconcept/{key}/us-gaap/{TAG}.json")


def digest(raw):
    return sha256(raw).hexdigest()


def accession_cas(root: Path | str = ROOT) -> AccessionCAS:
    """Return the immutable `AccessionCAS` store under `equity/state/accession_cas/`."""
    return AccessionCAS(Path(root) / ACCESSION_CAS_DIR)


def _latest_submissions_accession(sub_raw: bytes) -> str | None:
    try:
        sub = json.loads(sub_raw)
        recent = (sub.get("filings") or {}).get("recent") or {}
        accns = recent.get("accessionNumber") or []
        if accns and isinstance(accns[0], str) and accns[0].strip():
            return accns[0].strip()
    except (ValueError, KeyError, TypeError, IndexError):
        pass
    return None


def _latest_concept_accession(concept_raw: bytes) -> str | None:
    try:
        report = json.loads(concept_raw)
        units = report.get("units") or {}
        best: tuple[str, str] | None = None
        for rows in units.values():
            if not isinstance(rows, list):
                continue
            for r in rows:
                if not isinstance(r, dict):
                    continue
                accn = str(r.get("accn") or "").strip()
                filed = str(r.get("filed") or "").strip()[:10]
                if accn and re.fullmatch(r"[A-Za-z0-9._-]+", accn):
                    cand = (filed, accn)
                    if best is None or cand > best:
                        best = cand
        return best[1] if best else None
    except (ValueError, KeyError, TypeError):
        return None


def _is_cas_overwrite_conflict(exc: ValueError) -> bool:
    msg = str(exc)
    return "Immutable accession" in msg or "refusing overwrite" in msg


def archive_sec_payload_to_cas(
    root: Path | str,
    cik: int,
    raw: bytes,
    *,
    url: str,
    kind: str,
    accession_number: str | None = None,
    cas: AccessionCAS | None = None,
) -> str:
    """Immutably archive raw SEC `submissions` or `companyconcept` bytes into `AccessionCAS`."""
    cas = cas if cas is not None else accession_cas(root)
    raw_sha = digest(raw)
    accn = accession_number
    if not accn:
        accn = _latest_submissions_accession(raw) if kind == "submissions" else _latest_concept_accession(raw)
    clean_accn = re.sub(r"[^A-Za-z0-9._-]+", "-", str(accn or raw_sha[:16])).strip("-")
    prefix = "sub" if kind == "submissions" else f"concept-{TAG}"
    primary_key = sec_accession_key(int(cik), f"{prefix}-{clean_accn}")
    try:
        rec = cas.put_bytes(
            primary_key,
            raw,
            url=url,
            metadata={"kind": kind, "cik": int(cik), "accession": clean_accn},
        )
        return rec.accession_key
    except ValueError as exc:
        if not _is_cas_overwrite_conflict(exc):
            raise
        disambiguated = sec_accession_key(int(cik), f"{prefix}-{clean_accn}-{raw_sha[:12]}")
        rec = cas.put_bytes(
            disambiguated,
            raw,
            url=url,
            metadata={"kind": kind, "cik": int(cik), "accession": clean_accn},
        )
        return rec.accession_key


def load_sec_payload_from_cas(
    root: Path | str,
    cik: int,
    accession_number: str,
    *,
    kind: str = "submissions",
    cas: AccessionCAS | None = None,
) -> bytes | None:
    """Load verified SEC raw payload bytes offline from `AccessionCAS` by CIK and accession."""
    cas = cas if cas is not None else accession_cas(root)
    clean_accn = re.sub(r"[^A-Za-z0-9._-]+", "-", str(accession_number).strip()).strip("-")
    prefix = "sub" if kind == "submissions" else f"concept-{TAG}"
    key = sec_accession_key(int(cik), f"{prefix}-{clean_accn}")
    return cas.get_bytes(key)


def _find_latest_cas_payload(
    cas: AccessionCAS,
    cik: int,
    *,
    kind: str,
    max_age_days: int | None = None,
    reference_now: datetime | None = None,
) -> tuple[bytes, str] | None:
    """Return the newest verified `(raw_bytes, accession_key)` archived for `cik` and `kind`.

    Raises ValueError loudly if an on-disk CAS entry is corrupted or tampered.
    """
    cik_dir = cas.root / "sec" / f"{int(cik):010d}"
    if not cik_dir.is_dir():
        return None
    prefix = "sub-" if kind == "submissions" else f"concept-{TAG}-"
    now_dt = reference_now if reference_now is not None else datetime.now(timezone.utc)
    best: tuple[datetime, str, bytes] | None = None
    for path in sorted(cik_dir.glob(f"{prefix}*.json.gz")):
        if not path.is_file():
            continue
        stem = path.name.removesuffix(".json.gz")
        key = sec_accession_key(int(cik), stem)
        rec = cas.get(key)
        if rec is None:
            continue
        rec_dt = parse_iso_aware(rec.received_at_cst).astimezone(timezone.utc)
        if max_age_days is not None:
            age_days = (now_dt.astimezone(timezone.utc) - rec_dt).total_seconds() / 86400.0
            if age_days > float(max_age_days):
                continue
        cand = (rec_dt, rec.accession_key, rec.raw_bytes)
        if best is None or (cand[0], cand[1]) > (best[0], best[1]):
            best = cand
    if best is None:
        return None
    return best[2], best[1]


class Downloader:
    """Pace all worker threads safely below EDGAR's rate limit via `gir_core.http_transport`."""

    def __init__(self, *, rate_limiter: HostRateLimiter | None = None):
        if rate_limiter is None:
            intervals = {
                **HostRateLimiter.DEFAULT_HOST_INTERVALS,
                "sec.gov": 0.35,
                "data.sec.gov": 0.35,
                "www.sec.gov": 0.35,
            }
            self.rate_limiter = HostRateLimiter(default_interval_s=0.25, host_intervals=intervals)
        else:
            self.rate_limiter = rate_limiter

    def __call__(self, url):
        return fetch_bytes(
            url,
            timeout=20,
            retries=2,
            backoff_base=2.0,
            follow_redirects=True,
            rate_limiter=self.rate_limiter,
            opener=urlopen,
        )


def ticker_hints(fetch):
    try:
        raw = fetch(TICKERS)
        result = {r["ticker"]: int(r["cik_str"]) for r in json.loads(raw).values()}
        source = TICKERS
    except (HTTPError, URLError, TimeoutError):
        raw = fetch(TICKER_HINTS)
        result = {k: int(v) for k, v in json.loads(raw).items()}
        source = TICKER_HINTS
    return result, {"url": source, "sha256": digest(raw)}


def listing_directory(fetch):
    listings = {}
    sources = {}
    for name in ("nasdaqlisted", "otherlisted"):
        url = DIRECTORY.format(name)
        raw = fetch(url)
        lines = raw.decode("utf-8-sig").splitlines()
        footer = lines.pop().split("|", 1)[0]
        if not footer.startswith("File Creation Time:"):
            raise ValueError("Nasdaq 证券名册缺生成时间")
        sources[name] = {"url": url, "sha256": digest(raw), "file_time": footer}
        for row in csv.DictReader(StringIO("\n".join(lines)), delimiter="|"):
            symbol = row.get("Symbol") or row["ACT Symbol"]
            if symbol in listings:
                raise ValueError("Nasdaq 证券代码重复")
            listings[symbol] = {"directory": name, "symbol": symbol, "title": row["Security Name"].strip(),
                                "exchange": row.get("Exchange") or "Q", "etf": row["ETF"],
                                "test": row["Test Issue"]}
    return listings, sources


def excerpts(sub_raw, concept_raw, goal):
    sub = json.loads(sub_raw)
    recent = sub["filings"]["recent"]
    filings = []
    for i, form in enumerate(recent["form"]):
        filed = recent["filingDate"][i]
        if filed >= goal or (date.fromisoformat(goal) - date.fromisoformat(filed)).days > 600:
            continue
        if form in ANNUAL_FORMS or (form in ("8-K", "8-K/A") and "4.02" in recent["items"][i]):
            filings.append({k: recent[k][i] for k in FILING_KEYS})
    evidence = {"cik": int(sub["cik"]), "issuer": sub["name"], "tickers": sub["tickers"],
                "exchanges": sub["exchanges"], "filings": filings, "submissions_sha256": digest(sub_raw)}
    if concept_raw is not None:
        report = json.loads(concept_raw)
        accessions = {x["accessionNumber"] for x in filings}
        evidence["concept"] = {"cik": report["cik"], "tag": report["tag"],
                               "taxonomy": report["taxonomy"], "unit": "USD/shares",
                               "facts": [v for v in report["units"].get("USD/shares", [])
                                         if v["accn"] in accessions],
                               "available_units": sorted(report["units"]), "sha256": digest(concept_raw)}
    return evidence


def filing_url(cik, filing):
    accession, document = filing["accessionNumber"], filing["primaryDocument"]
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) or not re.fullmatch(r"[\w.-]+\.html?", document):
        raise ValueError("年度申报编号或原文路径无效")
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{document}"


def _source_time(raw):
    if not isinstance(raw, str):
        raise ValueError("申报或实收时刻无效")
    return parse_iso_aware(raw)


def assess(row, goal):
    """Return the filed amount and an explicit missing-data reason for every excluded listing."""
    goal_day = date.fromisoformat(goal)
    evidence = row.get("sec")
    listing = row.get("listing")
    if row.get("fetch_error"):
        if evidence:
            raise ValueError("失败记录不得混入已取得的申报")
        return None, "年度申报访问受限，未核实本次更新"
    if not listing or listing["test"] != "N" or listing["etf"] != "N":
        return None, "交易所普通证券身份待核"
    ticker = row["key"].removeprefix("us-stock:")
    if listing["symbol"] != ticker:
        raise ValueError("研究标识与交易所代码冲突")
    if not evidence:
        return None, row.get("unavailable", "缺发行人申报索引")
    ticker_sec = ticker.replace(".", "-")
    matching = [e for s, e in zip(evidence["tickers"], evidence["exchanges"]) if s == ticker_sec]
    expected = {"Q": "Nasdaq", "N": "NYSE", "A": "NYSE American"}.get(listing["exchange"])
    if not expected or matching != [expected]:
        return None, "SEC当前申报主体与交易所挂牌代码未对应"
    if row["cik_hint"] != evidence["cik"]:
        raise ValueError("SEC发行人识别号不符")
    source_evidence = evidence
    filings = []
    for filing in source_evidence["filings"]:
        filed = date.fromisoformat(filing["filingDate"])
        accepted = _source_time(filing["acceptanceDateTime"])
        if filed < goal_day and accepted.astimezone(NY).date() < goal_day:
            filings.append(filing)
    reports = [f for f in filings if f["form"] in ANNUAL_FORMS and f["reportDate"]]
    pred = evidence.get("predecessor")
    if (
        not reports
        and isinstance(pred, dict)
        and pred.get("cik") == PREDECESSOR_CIK_HINTS.get(ticker)
    ):
        source_evidence = pred
        filings = []
        for filing in source_evidence["filings"]:
            filed = date.fromisoformat(filing["filingDate"])
            accepted = _source_time(filing["acceptanceDateTime"])
            if filed < goal_day and accepted.astimezone(NY).date() < goal_day:
                filings.append(filing)
        reports = [f for f in filings if f["form"] in ANNUAL_FORMS and f["reportDate"]]
    if not reports:
        return None, "当前发行人缺截点前公开的近期年度申报"
    end = max(f["reportDate"] for f in reports)
    related = [f for f in reports if f["reportDate"] == end]
    last = max(related, key=lambda f: (f["filingDate"], f["acceptanceDateTime"]))
    if last["form"] not in {"10-K", "10-K/A"}:
        return None, "境外发行人年报币种与挂牌每股单位须另行核证"
    if not (0 <= (goal_day - date.fromisoformat(end)).days <= 465):
        return None, "最近财年结束已超过465天"
    review = row.get("amendment_review")
    amendment = None
    if (review and last["form"] == "10-K/A" and last["accessionNumber"] == review["amendment_accession"]
            and review["period_end"] == end and review["cik"] == source_evidence["cik"]):
        # Review a specific pair only. An intervening or subsequent amendment needs its own examination.
        by_accession = {f["accessionNumber"]: f for f in related}
        if set(by_accession) == {review["base_accession"], review["amendment_accession"]}:
            base = by_accession[review["base_accession"]]
            if (base["form"] != "10-K" or filing_url(source_evidence["cik"], base) != review["base_url"]
                    or filing_url(source_evidence["cik"], last) != review["amendment_url"]):
                raise ValueError("年报与修订核证表来源不符")
            if review["scope"] == "mdna_corrected":
                return None, "年报修订更正管理层经营分析数据，原刊收益待复核"
            if review["scope"] not in ("part_iii_only", "mdna_only_item8_unmodified"):
                raise ValueError("未知年报修订范围")
            amendment, last = last, base
    accession = last["accessionNumber"]
    source = filing_url(source_evidence["cik"], last)
    manual = row.get("class_fact")
    if manual and manual["accession"] != accession:
        manual = None
    if manual and (manual["source_url"] != source or manual["period_end"] != end
                   or manual["cik"] != source_evidence["cik"] or manual["unit"] != "USD/shares"
                   or manual["line_item"] != "diluted_eps" or not manual["locator"] or not manual["share_class"]
                   or manual["method"] not in ("class_table", "entity_reconciled")
                   or type(manual["value"]) not in (int, float) or not isfinite(manual["value"])
                   or not 350 <= (date.fromisoformat(end) - date.fromisoformat(manual["period_start"])).days <= 378):
        raise ValueError("年报分类每股收益的文件、期间或单位不符")
    title = listing["title"].lower()
    if not manual and (re.search(r"\b(class [a-z]|depositary|registry|when.issued|preferred|warrant|units?)\b", title)
            or ticker in {"BRK.B", "V"}):
        return None, "挂牌类别与实体层稀释每股收益的对应关系待核"
    if not manual and not re.search(r"\b(common (stock|shares?)|ordinary shares?)\b", title):
        return None, "挂牌每股单位待核"
    if any(f["form"].startswith("8-K") and f["acceptanceDateTime"] > last["acceptanceDateTime"]
           and "4.02" in f["items"] for f in filings):
        return None, "年报后存在财务报表不再可信的4.02申报待核"
    basis = {"period_end": end, "filed": last["filingDate"], "accepted_at": last["acceptanceDateTime"],
             "currency": "USD", "accession": accession, "cik": source_evidence["cik"], "unit": "USD/shares",
             "source_url": source}
    if source_evidence is not evidence:
        basis["successor_cik"] = evidence["cik"]
    if amendment:
        basis.update(original_filed=last["filingDate"], original_accepted_at=last["acceptanceDateTime"],
                     filed=amendment["filingDate"], accepted_at=amendment["acceptanceDateTime"],
                     amendment_accession=amendment["accessionNumber"], amendment_url=review["amendment_url"],
                     amendment_note=review["review"])
        if review["scope"] == "mdna_only_item8_unmodified":
            continuing = Decimal(str(review["continuing_diluted_eps"]))
            discontinued = Decimal(str(review["discontinued_diluted_eps"]))
            if continuing + discontinued != Decimal(str(review["original_diluted_eps"])):
                raise ValueError("持续经营及终止经营稀释每股收益合计与总额不符")
            basis.update(continuing_diluted_eps=float(continuing),
                         discontinued_diluted_eps=float(discontinued))
    if manual:
        basis.update(share_class=manual["share_class"], filing_locator=manual["locator"])
        if manual["method"] == "class_table":
            return {**basis, "period_start": manual["period_start"], "value": manual["value"],
                    "method": "annual_filing_share_class"}, "已核年报稀释每股收益"
    report = source_evidence.get("concept")
    if not report:
        return None, "SEC缺实体层稀释每股收益标签或数据暂缺"
    if ((report["cik"], report["tag"], report["taxonomy"], report["unit"]) !=
            (source_evidence["cik"], TAG, "us-gaap", "USD/shares")):
        raise ValueError("发行人、会计标签或每股计价单位不符")
    facts = []
    for fact in report["facts"]:
        if (fact["accn"], fact["form"], fact["filed"], fact["end"]) != (
                last["accessionNumber"], last["form"], last["filingDate"], end):
            continue
        start = date.fromisoformat(fact["start"])
        if (350 <= (date.fromisoformat(end) - start).days <= 378 and fact.get("fp") == "FY"
                and end <= fact["filed"] and type(fact["val"]) in (int, float) and isfinite(fact["val"])):
            facts.append(fact)
    if not facts:
        return None, "最近年度申报或修订缺完整财年美元稀释每股收益"
    if len({(f["start"], f["val"]) for f in facts}) != 1:
        return None, "同次年度申报存在冲突的期间或稀释收益"
    if amendment and facts[0]["val"] != review["original_diluted_eps"]:
        raise ValueError("原刊结构化每股收益与修订复核记录不符")
    if manual and (manual["value"], manual["period_start"]) != (facts[0]["val"], facts[0]["start"]):
        raise ValueError("已核年报类别与结构化每股收益不一致")
    return {**basis, "value": facts[0]["val"], "period_start": facts[0]["start"],
            "concept_url": urls(evidence["cik"])[1], "tag": TAG,
            "method": "sec_entity_fact"}, "已核年报稀释每股收益"


class AnnualSourceUnavailable(RuntimeError):
    """Acquisition failure, distinct from an invalid or inconsistent filing."""


def _fetch_error(exc):
    return f"HTTP {exc.code}" if isinstance(exc, HTTPError) else type(exc).__name__


def capture(
    root,
    goal,
    fetch=None,
    *,
    use_cas: bool = True,
    cas: AccessionCAS | None = None,
    cas_accessions: dict[int, str | dict[str, str]] | None = None,
    max_workers: int = DEFAULT_SEC_MAX_WORKERS,
    cas_reuse_days: int = DEFAULT_CAS_REUSE_DAYS,
):
    goal_day = date.fromisoformat(goal)
    if goal_day > datetime.now(NY).date():
        raise ValueError("观察日期在未来")
    fetch = fetch or Downloader()
    cas_store = cas if cas is not None else (accession_cas(root) if use_cas else None)
    universe = sorted(k for k in company_view(root) if k.startswith("us-stock:"))
    try:
        hints, discovery = ticker_hints(fetch)
    except (HTTPError, URLError, TimeoutError):
        previous = read_snapshot(root)
        if not previous:
            raise
        hints = {r["key"].split(":", 1)[1].replace(".", "-"): r["sec"]["cik"]
                 for r in previous["rows"] if r.get("sec")}
        discovery = {"url": "prior_verified_sec_submissions", "sha256": digest(encoded(previous))}
    try:
        directory, sources = listing_directory(fetch)
    except (URLError, TimeoutError) as exc:
        raise AnnualSourceUnavailable("纳斯达克证券名册 " + _fetch_error(exc)) from exc
    class_facts_path = Path(root) / DIR / "class_filing_facts.json"
    class_facts = json.loads(class_facts_path.read_bytes()) if class_facts_path.is_file() else {}

    amendment_path = Path(root) / DIR / "amendment_reviews.json"
    amendment_reviews = json.loads(amendment_path.read_bytes()) if amendment_path.is_file() else {}

    blocked = Event()
    now_utc = datetime.now(timezone.utc)

    def _fetch_sec_pair(target_cik: int) -> tuple[bytes, bytes | None]:
        sub_url, concept_url = urls(target_cik)
        raw_hint = (cas_accessions or {}).get(int(target_cik))
        if isinstance(raw_hint, dict):
            sub_hint = raw_hint.get("submissions")
            concept_hint = raw_hint.get("concept")
        else:
            sub_hint = raw_hint
            concept_hint = raw_hint

        sub_raw: bytes | None = None
        if cas_store is not None:
            if sub_hint:
                sub_raw = load_sec_payload_from_cas(root, target_cik, sub_hint, kind="submissions", cas=cas_store)
            else:
                cached_sub = _find_latest_cas_payload(
                    cas_store, target_cik, kind="submissions", max_age_days=cas_reuse_days, reference_now=now_utc
                )
                if cached_sub is not None:
                    sub_raw = cached_sub[0]
        if sub_raw is None:
            if blocked.is_set():
                fallback_sub = (
                    _find_latest_cas_payload(cas_store, target_cik, kind="submissions", max_age_days=None)
                    if cas_store is not None
                    else None
                )
                if fallback_sub is not None:
                    sub_raw = fallback_sub[0]
                else:
                    raise URLError("SEC circuit breaker active and no CAS fallback available")
            else:
                try:
                    sub_raw = fetch(sub_url)
                    if cas_store is not None:
                        archive_sec_payload_to_cas(
                            root, target_cik, sub_raw, url=sub_url, kind="submissions",
                            accession_number=sub_hint, cas=cas_store,
                        )
                except (URLError, TimeoutError) as exc:
                    if isinstance(exc, HTTPError) and exc.code in (403, 429):
                        blocked.set()
                    fallback_sub = (
                        _find_latest_cas_payload(cas_store, target_cik, kind="submissions", max_age_days=None)
                        if cas_store is not None
                        else None
                    )
                    if fallback_sub is not None:
                        sub_raw = fallback_sub[0]
                    else:
                        raise

        concept_raw: bytes | None = None
        if cas_store is not None:
            if concept_hint:
                concept_raw = load_sec_payload_from_cas(root, target_cik, concept_hint, kind="concept", cas=cas_store)
            else:
                cached_concept = _find_latest_cas_payload(
                    cas_store, target_cik, kind="concept", max_age_days=cas_reuse_days, reference_now=now_utc
                )
                if cached_concept is not None:
                    concept_raw = cached_concept[0]
        if concept_raw is None:
            if blocked.is_set():
                fallback_concept = (
                    _find_latest_cas_payload(cas_store, target_cik, kind="concept", max_age_days=None)
                    if cas_store is not None
                    else None
                )
                if fallback_concept is not None:
                    concept_raw = fallback_concept[0]
                else:
                    raise URLError("SEC circuit breaker active and no concept CAS fallback available")
            else:
                try:
                    concept_raw = fetch(concept_url)
                    if cas_store is not None:
                        archive_sec_payload_to_cas(
                            root, target_cik, concept_raw, url=concept_url, kind="concept",
                            accession_number=concept_hint, cas=cas_store,
                        )
                except HTTPError as error:
                    if error.code == 404:
                        concept_raw = None
                    else:
                        if error.code in (403, 429):
                            blocked.set()
                        fallback_concept = (
                            _find_latest_cas_payload(cas_store, target_cik, kind="concept", max_age_days=None)
                            if cas_store is not None
                            else None
                        )
                        if fallback_concept is not None:
                            concept_raw = fallback_concept[0]
                        else:
                            raise
                except (URLError, TimeoutError):
                    fallback_concept = (
                        _find_latest_cas_payload(cas_store, target_cik, kind="concept", max_age_days=None)
                        if cas_store is not None
                        else None
                    )
                    if fallback_concept is not None:
                        concept_raw = fallback_concept[0]
                    else:
                        raise
        return sub_raw, concept_raw

    def examine(key):
        ticker = key.split(":", 1)[1]
        cik = hints.get(ticker.replace(".", "-"))
        row = {"key": key, "listing": directory.get(ticker)}
        if ticker in amendment_reviews:
            row["amendment_review"] = amendment_reviews[ticker]
        if ticker in class_facts:
            row["class_fact"] = class_facts[ticker]
        if ticker in CIK_HINTS and (not cik or discovery["url"] != TICKERS):
            cik, row["hint_filing"] = CIK_HINTS[ticker]
        if not cik:
            row["unavailable"] = "尚缺对应SEC发行人识别号"
            return row
        row["cik_hint"] = cik
        sub_raw, concept_raw = _fetch_sec_pair(cik)
        row["sec"] = excerpts(sub_raw, concept_raw, goal)
        pred_cik = PREDECESSOR_CIK_HINTS.get(ticker)
        if (
            pred_cik
            and pred_cik != cik
            and not any(f["form"] in ANNUAL_FORMS for f in row["sec"]["filings"])
        ):
            pred_sub_raw, pred_concept_raw = _fetch_sec_pair(pred_cik)
            row["sec"]["predecessor"] = excerpts(pred_sub_raw, pred_concept_raw, goal)
        return row

    def collect(key):
        # An explicit denial still allows offline CAS fallback for already-archived issuers.
        if blocked.is_set() and cas_store is None:
            return {"key": key, "fetch_error": "同源访问受限，停止后续请求"}
        try:
            return examine(key)
        except (URLError, TimeoutError) as exc:
            if isinstance(exc, HTTPError) and exc.code in (403, 429):
                blocked.set()
            if blocked.is_set() and not isinstance(exc, HTTPError):
                return {"key": key, "fetch_error": "同源访问受限，停止后续请求"}
            return {"key": key, "fetch_error": "发行人申报 " + _fetch_error(exc)}

    eff_workers = max(1, int(max_workers))
    with ThreadPoolExecutor(eff_workers) as pool:
        rows = list(pool.map(collect, universe))
    failures = Counter(row["fetch_error"] for row in rows if "fetch_error" in row)
    if failures and not any(row.get("sec") for row in rows):
        raise AnnualSourceUnavailable(str(dict(failures)))
    if not rows:
        raise ValueError("美股研究池为空")
    for row in rows:
        _, row["status"] = assess(row, goal)
    return {"version": 1, "quote_goal": goal, "captured_at": datetime.now(timezone.utc).isoformat(),
            "listing_kind": "current_universe_reconstruction", "ticker_discovery": discovery,
            "listing_sources": sources, "method_sources": METHODOLOGY, "rows": rows}


def verified(state, known_at=None):
    goal = state["quote_goal"]
    if state["version"] != 1 or not state["rows"]:
        raise ValueError("年报快照版本或覆盖清单无效")
    captured = _source_time(state["captured_at"])
    if captured.astimezone(NY).date() < date.fromisoformat(goal):
        raise ValueError("年报快照采集时刻无效")
    if known_at is not None:
        limit = _source_time(known_at)
        if limit < captured:
            return {}
    result, seen = {}, set()
    for row in state["rows"]:
        key = row["key"]
        if not re.fullmatch(r"us-stock:[A-Z0-9.-]+", key) or key in seen:
            raise ValueError("年报挂牌标识无效或重复")
        seen.add(key)
        value, status = assess(row, goal)
        if row["status"] != status:
            raise ValueError("留存年报状态与重算不符")
        if value:
            result[key] = {**value, "captured_at": state["captured_at"], "quote_goal": goal}
    return result


def read_pinned(directory, checksum):
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("年报证据摘要无效")
    raw = (directory / f"{checksum}.json").read_bytes()
    if digest(raw) != checksum:
        raise ValueError("年报证据摘要不符")
    return json.loads(raw)


def snapshot_with_digest(root, known_at=None):
    """Select the verified annual evidence bytes that were already available."""
    directory = Path(root) / DIR
    pointer = directory / "latest.json"
    if not pointer.is_file():
        return None, None
    checksum = json.loads(pointer.read_bytes())["sha256"]
    state = read_pinned(directory, checksum)
    if known_at is None:
        return state, checksum

    limit = _source_time(known_at)
    current = _source_time(state["captured_at"])
    if current <= limit:
        return state, checksum
    eligible = []
    for path in directory.glob("*.json"):
        candidate_sha = path.stem
        if candidate_sha == checksum or not re.fullmatch(r"[0-9a-f]{64}", candidate_sha):
            continue
        try:
            candidate = read_pinned(directory, candidate_sha)
            captured = _source_time(candidate["captured_at"])
        except (OSError, KeyError, TypeError, ValueError):
            continue
        if captured <= limit:
            eligible.append((captured, candidate_sha, candidate))
    for _, candidate_sha, candidate in sorted(eligible, key=lambda item: (item[0], item[1]), reverse=True):
        try:
            verified(candidate, known_at)
        except (KeyError, TypeError, ValueError):
            continue
        return candidate, candidate_sha
    return None, None


def read_snapshot(root, known_at=None):
    return snapshot_with_digest(root, known_at)[0]


def load_verified(root, known_at=None):
    """Select one complete capture by actual receipt time, then replay its determinations."""
    state = read_snapshot(root, known_at)
    return verified(state, known_at) if state else {}


def save(root, state):
    verified(state)
    payload = encoded(state)
    checksum = digest(payload)
    directory = Path(root) / DIR
    with state_write_lock(Path(root)):
        previous = read_snapshot(root)
        if previous:
            prior_time = datetime.fromisoformat(previous["captured_at"].replace("Z", "+00:00"))
            new_time = datetime.fromisoformat(state["captured_at"].replace("Z", "+00:00"))
            if prior_time > new_time or (prior_time == new_time and encoded(previous) != payload):
                raise ValueError("已有更新的采集或同刻内容冲突")

        install_locked(Path(root), [(directory / f"{checksum}.json", payload),
                                    (directory / "latest.json", encoded({"sha256": checksum}))])
    return checksum


def refresh(root, goal, fetch=None):
    """Keep the last verified capture intact during outages. Report partial coverage as a gap."""
    try:
        snapshot = capture(root, goal, fetch)
    except (AnnualSourceUnavailable, URLError, TimeoutError) as exc:
        previous = read_snapshot(root)
        detail = str(exc) if isinstance(exc, AnnualSourceUnavailable) else "发行人索引 " + _fetch_error(exc)
        fallback = "无已核缓存"
        if previous:
            count = len(verified(previous))
            fallback = (f"沿用采集于 {previous['captured_at']} 的原快照，行情目标日 {previous['quote_goal']}，"
                        f"已核 {count}/{len(previous['rows'])} 家")
        print(f"本次年度申报采集失败，{detail}。{fallback}。")
        return 1
    failures = Counter(row["fetch_error"] for row in snapshot["rows"] if "fetch_error" in row)
    save(root, snapshot)
    if failures:
        print(f"本次年度申报未完整取得，缺 {sum(failures.values())}/{len(snapshot['rows'])} 家，"
              f"失败项不计入新证据。{dict(failures)}")
        return 1
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("capture").add_argument("--quote-date", required=True)
    sub.add_parser("verify")
    args = parser.parse_args()
    if args.mode == "capture" and refresh(ROOT, args.quote_date):
        raise SystemExit(1)
    snap = read_snapshot(ROOT)
    if not snap:
        parser.error("尚无年报证据快照")
    print(json.dumps({"quote_goal": snap["quote_goal"], "captured_at": snap["captured_at"],
                      "captured": len(snap["rows"]), "verified": len(verified(snap)),
                      "status": dict(Counter(r["status"] for r in snap["rows"]))}, ensure_ascii=False))
