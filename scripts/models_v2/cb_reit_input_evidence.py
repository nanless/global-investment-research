"""Replay evidence for selected convertible bond and mainland REIT model fields."""
from __future__ import annotations

from base64 import b64decode
from datetime import date, datetime
from hashlib import sha256
import json
import math
import re
from urllib.parse import parse_qs, urlsplit

if __package__ and "." in __package__:
    from .. import non_equity_benchmarks as benchmarks, non_equity_products as products
    from ..gir_core import news_materials
    from ..gir_core.events import cutoff_time, news_status, policy_news
    from ..gir_core.observations import available_by
else:
    import non_equity_benchmarks as benchmarks
    import non_equity_products as products
    from gir_core import news_materials
    from gir_core.events import cutoff_time, news_status, policy_news
    from gir_core.observations import available_by


def verified_product_packet(folder, chosen):
    """Require the digest-checked pointer to resolve the exact packet used by valuation."""
    try:
        packet = products.read_packet(folder)
    except (OSError, TypeError, KeyError, ValueError):
        return {}, {}
    if packet != chosen:
        return {}, {}
    try:
        docs = products.read_basis(folder, packet, "disclosures")
    except (OSError, TypeError, KeyError, ValueError):
        docs = {}
    return packet, docs


def product_quote_observation(packet, symbol, cutoff):
    """Verify identity, bytes and both clocks before exposing a distributor quote."""
    source = (packet.get("feeds") or {}).get(symbol) or {}
    try:
        name, price, stamp = products.read_quote(symbol, source["text"])
        received = datetime.fromisoformat(source["received_at"])
        archived_at = datetime.fromisoformat(packet["captured_at"])
        raw_sha = sha256(source["text"].encode("gb18030")).hexdigest()
        if (raw_sha != source["raw_sha256"] or not name or not stamp <= received <= archived_at
                or source["url"] != f"https://qt.gtimg.cn/q={symbol}"
                or not available_by(cutoff, observed_at=stamp, received_at=received)):
            return None
    except (AttributeError, OSError, IndexError, KeyError, TypeError, ValueError):
        return None
    return {"value": price, "basis": "source_quote", "observed_at": stamp.isoformat(),
            "received_at": source["received_at"], "source": source["url"], "original_sha256": raw_sha,
            "price_state": products.quote_label(symbol, stamp)}


def quote_input(packet, symbol, value, parsed, cutoff):
    if value is None:
        return {"value": None, "basis": "missing"}
    evidence = product_quote_observation(packet, symbol, cutoff) if parsed else None
    if evidence is not None and evidence["value"] == value:
        return evidence
    return {"value": value, "basis": "quote_unverified" if parsed else "model_constant"}


def index_input(value, observation_date, detail):
    if not observation_date:
        return {"value": value, "basis": "model_constant"}
    return {
        "value": value, "basis": "index_series", "observed_at": observation_date,
        "provider": detail.get("provider"), "series_written_at": detail.get("generated_at_cst"),
    }


def reit_index_inputs(root, cutoff):
    """Read a paired CSI archive that had already arrived by the edition cut-off."""
    if not cutoff:
        return {}, {}, {}
    try:
        known = benchmarks.archive(root, cutoff)
        if not known:
            return {}, {}, {}
        entry = known[-1]
        manifest, _, books = benchmarks.reopen(root, entry)
    except (OSError, TypeError, KeyError, ValueError):
        return {}, {}, {}

    series, evidence = [], {}
    official = urlsplit(benchmarks.API)
    for code in ("932047", "932006"):
        receipt = manifest["sources"].get(code, {})
        book = books.get(code, {})
        if not book:
            return {}, {}, {}
        received = receipt.get("received_at")
        try:
            location = urlsplit(receipt.get("url") or "")
        except (TypeError, ValueError):
            return {}, {}, {}
        if (
            (location.scheme, location.netloc, location.path) != (official.scheme, official.netloc, official.path)
            or location.fragment
            or parse_qs(location.query, keep_blank_values=True).get("indexCode") != [code]
            or not available_by(manifest["captured_at"], received_at=received)
        ):
            return {}, {}, {}
        series.append({day: row["close"] for day, row in book.items()})
        evidence[code] = {
            "basis": "source_quote", "received_at": received,
            "source": receipt["url"], "original_sha256": receipt["sha256"],
            "archive_sha256": entry["sha256"],
        }
    return series[0], series[1], evidence


def disclosure_comparison(doc, value, fact, *, multiplier=1):
    """Cross-check a selected numeric field without treating a citation as its receipt."""
    stated = (doc.get("facts") or {}).get(fact)
    if type(stated) not in (int, float) or not math.isclose(stated * multiplier, value, abs_tol=0.000001):
        return {}
    return {
        "disclosure_url": doc.get("url"), "disclosure_date": doc.get("date"),
        "disclosure_sha256": doc.get("document_sha256"), "terms_review_date": doc.get("terms_review_date"),
    }


def runze_distribution_notice(doc, as_of):
    """Read the announced cash amount and settlement dates for the 180901 sample."""
    if not isinstance(doc, dict) or doc.get("name") != "南方润泽数据中心REIT分红公告":
        return None
    facts = doc.get("facts")
    if not isinstance(facts, dict):
        return None
    try:
        publication, record, ex_date, payment = (
            date.fromisoformat(day)
            for day in (doc["date"], facts["register"], facts["on_ex"], facts["on_pay"])
        )
        value = facts["per_ten"]
        source = urlsplit(doc["url"])
        digest = doc["document_sha256"]
    except (KeyError, TypeError, ValueError):
        return None
    route = rf"/finalpage/{publication.isoformat()}/\d+\.PDF"
    if (publication > as_of or not publication <= record <= ex_date <= payment
            or type(value) not in (int, float) or not math.isfinite(value) or value < 0
            or source.scheme != "https" or source.netloc != "static.cninfo.com.cn"
            or not re.fullmatch(route, source.path, flags=re.IGNORECASE)
            or not isinstance(digest, str) or not re.fullmatch(r"(?!0{64})[a-f0-9]{64}", digest)):
        return None
    return {
        "disclosure_url": doc["url"], "disclosure_date": publication.isoformat(),
        "disclosure_sha256": digest, "per_ten_units_rmb": value,
        "record_on": record.isoformat(), "listed_ex_date": ex_date.isoformat(),
        "listed_payment_scheduled_on": payment.isoformat(),
    }


def _holder_election_windows(text, bond, issuer):
    text = re.sub(r"\s+", "", text)
    if (not re.search(rf"证券代码[:：]{issuer}(?!\d)", text)
            or not re.search(rf"转债代码[:：]{bond}(?!\d)", text) or "转债承继安排的公告" not in text):
        return []
    terms = (
        ("holder_repurchase", "回购请求权", r"(?:对应价格为|行权价格)(\d+(?:\.\d+)?)元/张"),
        ("principal_interest", "还本付息", r"本金和利息合计(\d+(?:\.\d+)?)元/张"),
    )
    windows = []
    for kind, label, amount_pattern in terms:
        ranges = set(re.findall(rf"{label}申报期间(?:为)?[：:]?(\d{{4}})年(\d{{1,2}})月(\d{{1,2}})日"
                                r"至(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日", text))
        amounts = {float(value) for value in re.findall(amount_pattern, text)}
        if len(ranges) != 1 or len(amounts) != 1:
            continue
        y, m, d, ey, em, ed = next(iter(ranges))
        try:
            start, end = date(int(y), int(m), int(d)), date(int(ey or y), int(em), int(ed))
        except ValueError:
            continue
        amount = next(iter(amounts))
        if start <= end and math.isfinite(amount) and amount > 0:
            windows.append({"kind": kind, "label": label, "start_on": start.isoformat(), "end_on": end.isoformat(),
                            "announced_gross_rmb_per_bond": amount})
    return windows


def confirmed_convertible_elections(root, calendar, cutoff):
    """Read bondholder options from the original exchange announcement available at cutoff."""
    if not cutoff:
        return []
    current_day = cutoff_time(cutoff).date().isoformat()
    relevant = [row for row in calendar.get("event_records") or ()
                if isinstance(row, dict) and row.get("indicator") == "cn_convertible_holder_election"]
    materials = {}

    def read_once(path):
        if path not in materials:
            materials[path] = news_materials.read_material(root, path)
        return materials[path]

    records = policy_news({**calendar, "event_records": relevant, "policy_briefs": []}, cutoff, material_reader=read_once)
    results = {}
    for row in records:
        if row.get("source_kind") != "exchange" or news_status(row) not in {"confirmed", "effective"}:
            continue
        bond, issuer = row.get("bond_code"), row.get("issuer_code")
        if not all(isinstance(code, str) and re.fullmatch(r"\d{6}", code) for code in (bond, issuer)):
            continue
        location = urlsplit(row["source_url"])
        route = (rf"(?:/site/cht/www\.sse\.com\.cn)?/disclosure/listedinfo/announcement/c/new/"
                 rf"\d{{4}}-\d{{2}}-\d{{2}}/{issuer}_\d{{8}}_[A-Za-z0-9]+\.pdf")
        if (location.netloc not in {"www.sse.com.cn", "static.sse.com.cn", "big5.sse.com.cn"}
                or not re.fullmatch(route, location.path)):
            continue
        originals = [item for item in relevant if all(item.get(key) == row.get(key)
                     for key in ("event_id", "revision", "source_url", "received_at"))]
        if len(originals) != 1 or "primary" not in news_materials.checked_material_roles(originals[0], read_once):
            continue
        original, = originals
        proof = next(doc for doc in original["material"]["documents"] if doc["role"] == "primary")
        try:
            envelope = json.loads(read_once(news_materials.material_path(proof["receipt_sha256"])))
            if envelope["media"] != "pdf":
                continue
            text = news_materials._source_text(b64decode(envelope["body_b64"], validate=True), "pdf")
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            continue
        seen = cutoff_time(original["material"]["verified_at"])
        for window in _holder_election_windows(text, bond, issuer):
            if window["end_on"] < current_day:
                continue
            key = (bond, window["kind"])
            if key in results and seen <= results[key][0]:
                continue
            results[key] = (seen, {**window, "code": bond, "source_url": row["source_url"],
                                  "received_at": row["received_at"], "verified_at": seen.isoformat(),
                                  "primary_receipt_sha256": proof["receipt_sha256"],
                                  "status": "scheduled" if current_day < window["start_on"] else "within_announced_dates"})
    return [row for _, row in results.values()]
