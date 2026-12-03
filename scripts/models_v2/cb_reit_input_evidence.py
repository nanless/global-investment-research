"""Replay evidence for selected convertible bond and mainland REIT model fields."""
from __future__ import annotations

from datetime import datetime
from hashlib import sha256
import math
from urllib.parse import parse_qs, urlsplit

if __package__ and "." in __package__:
    from .. import non_equity_benchmarks as benchmarks, non_equity_products as products
    from ..gir_core.observations import available_by
else:
    import non_equity_benchmarks as benchmarks
    import non_equity_products as products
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


def quote_input(packet, symbol, value, parsed, cutoff):
    row = {"value": value, "basis": "quote_unverified" if parsed else "model_constant"}
    source = (packet.get("feeds") or {}).get(symbol) or {}
    if not source or not parsed:
        return row
    try:
        name, price, stamp = products.read_quote(symbol, source["text"])
        received = datetime.fromisoformat(source["received_at"])
        archived_at = datetime.fromisoformat(packet["captured_at"])
        raw_sha = sha256(source["text"].encode("gb18030")).hexdigest()
        if price != value or raw_sha != source["raw_sha256"] or not name or not stamp <= received <= archived_at:
            return row
        if source["url"] != f"https://qt.gtimg.cn/q={symbol}":
            return row
    except (AttributeError, OSError, IndexError, KeyError, TypeError, ValueError):
        return row
    row.update(
        basis="source_quote" if available_by(cutoff, observed_at=stamp, received_at=received) else "quote_unverified",
        observed_at=stamp.isoformat(),
        received_at=source["received_at"],
        source=source["url"],
        original_sha256=raw_sha,
        price_state=products.quote_label(symbol, stamp),
    )
    return row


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
