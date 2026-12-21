"""Audit the registered investment universe against the receipts and models actually available."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import re
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import edition_disclosures, edition_inventory, edition_research, non_equity_credit, non_equity_funds
from scripts import non_equity_products, non_equity_rates
from scripts.edition_research_page import NEWS_TOPIC_LABELS
from scripts.fund_observations import fund_close_receipts, fund_nav_receipts, latest_official_reference, official_fund_turnover
from scripts.gir_core.events import event_record_error, news_status, policy_news
from scripts.models_v2 import ashare_valuation, channel_scorer_v2, commodity_factor_graph, commodity_valuation, fixed_income_valuation
from scripts.models_v2 import fixed_income_factor_graph, global_satellite_valuation, hk_valuation, us_valuation
from scripts.models_v2.etf_inventory_helper import fund_execution_evidence, latest_fund_close_day, validated_premium_observation
from scripts.news_candidates import FEEDS, PUBLIC_SEARCHES, _source_topics
from scripts.screener_facts import _catalogue_evidence, _known_fund_profile


ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state")
TOPIC_LABELS = NEWS_TOPIC_LABELS
VENUES = {
    "境内场内": "a-share", "境内QDII": "a-share", "境内非QDII港股通": "a-share",
    "离岸美股": "us-stock", "离岸港交所": "hk-stock", "爱尔兰UCITS": "uk-stock",
}
CHART_MARKETS = {"A股": "a-share", "港股": "hk-stock", "美股": "us-stock", "非美全球": "global"}
INDICES = {"a_index", "hk_index", "us_index", "global_index"}
US_CHART_PROXY = {
    "idx_RUT": ("IWM", "iShares Russell 2000 ETF"),
    "idx_SPXEW": ("RSP", "Invesco S&P 500 Equal Weight ETF"),
}
RATE_ALIASES = {
    "cn_2Y": "rate_CN2Y", "cn_10Y": "rate_CN10Y", "cn_30Y": "rate_CN30Y",
    "us_2Y": "rate_US2Y", "us_10Y": "rate_US10Y", "us_30Y": "rate_US30Y", "tips_10Y": "rate_DFII10",
    "gc": "repo:204001",
}
CHANNEL_TOPICS = {
    "reverse_repo": ("rates", "channels"), "large_cds": ("rates", "channels"),
    "fx_deposits_wm": ("fx", "rates", "channels"), "bonds": ("rates", "funds", "channels"),
    "funds_wm": ("funds", "rates", "channels"), "savings_insurance": ("rates", "politics", "channels"),
    "tax_advantaged_accounts": ("politics", "funds", "channels"), "qdii_mrf": ("fx", "funds", "channels"),
    "convertible_bonds": ("a_share", "rates", "channels"), "c_reits": ("rates", "funds", "channels"),
    "commodity_etfs": ("commodities", "funds", "channels"), "private_funds_trust": ("rates", "channels"),
}
MARKET_TOPICS = {"a-share": "a_share", "hk-stock": "hk_stock", "us-stock": "us_stock", "global": "global_satellite"}
ASSET_TOPICS = {"gold": "gold", "commodity": "commodities", "fixed_income": "rates",
                "cash_mmf": "rates", "convertible_bond": "rates", "reits": "rates"}
FOCUS_VENUES = {
    "szse": "a-share", "sse": "a-share", "bse": "a-share", "chinaamc": "a-share",
    "hkex": "hk-stock", "us": "us-stock", "jp": "jp-stock", "twse": "tw-stock",
}
OBSERVATION_MODELS = {
    "cn": non_equity_rates.METHODS["cgb"], "us": non_equity_rates.METHODS["treasury"],
    "tips": non_equity_rates.METHODS["treasury"], "eu": non_equity_rates.METHODS["eurocurve"],
    "fx": non_equity_rates.METHODS["ecb"], "fix": non_equity_rates.METHODS["cfets"],
    "spot": non_equity_rates.METHODS["dr"], "onshore": non_equity_rates.METHODS["dr"],
    "effr": non_equity_rates.METHODS["funding"], "sofr": non_equity_rates.METHODS["funding"],
    "gc": non_equity_rates.METHODS["gc"], "disc": non_equity_rates.METHODS["hkma"],
    "closing": non_equity_rates.METHODS["hkma"], "hibor": non_equity_rates.METHODS["hkma"],
    "hkab": non_equity_rates.METHODS["hkab"], "breakeven": non_equity_rates.METHODS["treasury"],
    "live": non_equity_rates.METHODS["cnh"],
}


def read(root, path):
    return json.loads((root / path).read_bytes())


def row_id(kind, venue, code):
    return f"{kind}:{venue}:{code}"


def equity_topics(venue, kind):
    return (MARKET_TOPICS.get(venue, "global_satellite"), kind)


def stock_identifier(rows, market, code):
    identifier = f"{market}:{code}"
    if market == "hk-stock" and identifier not in rows and code.removesuffix(".HK").isdecimal():
        digits = code.removesuffix(".HK").zfill(5)
        matching = [key for key, row in rows.items()
                    if row["kind"] == "stock" and row["venue"] == market
                    and row["code"].removesuffix(".HK").zfill(5) == digits]
        if len(matching) == 1:
            return matching[0]
    return identifier


def add(rows, identifier, kind, code, name, topics, **fields):
    if identifier in rows:
        raise ValueError(f"重复标的标识 {identifier}")
    rows[identifier] = {
        "id": identifier, "kind": kind, "code": code, "name": name, "topics": sorted(set(topics)),
        "aliases": [], "models": {}, **fields,
    }
    return rows[identifier]


def chart_kind(chart):
    group, identifier = chart["group"], chart["id"]
    if group in INDICES:
        return "index", CHART_MARKETS[chart["market"]], equity_topics(CHART_MARKETS[chart["market"]], "sectors")
    if group == "rates_reits":
        return ("index" if identifier.startswith("idx_") else "rate"), "rates", ("rates",)
    if identifier.startswith("fx_"):
        return "fx", "global", ("fx", "macro")
    if identifier.startswith("crypto_"):
        return "reference", "global", ("macro", "politics")
    if group in {"gold_metal", "macro_cmd"}:
        topics = ("gold", "commodities") if group == "gold_metal" else ("commodities",)
        return "commodity", "global", topics
    raise ValueError(f"未识别的K线分类 {identifier}")


def chart_quality(chart, shard, cutoff):
    source = shard["series"].get(chart["id"])
    bars = source and source.get("bars")
    if not source or len(bars or ()) != chart["bars_count"] or source.get("latest_date") != chart["latest_date"]:
        raise ValueError(f"K线分片与目录不一致 {chart['id']}")
    if bars and bars[-1][0] != chart["latest_date"]:
        raise ValueError(f"K线日期与目录不一致 {chart['id']}")
    generated = datetime.fromisoformat(shard["generated_at_cst"])
    generated_by_cutoff = generated.utcoffset() is not None and generated <= cutoff
    return {
        "id": chart["id"], "file": f"equity/state/klines/{chart['shard']}.json",
        "provider": chart["provider"], "latest_date": chart["latest_date"],
        "generated_at": shard["generated_at_cst"], "bars": chart["bars_count"], "marked_stale": chart["stale"],
        "currency": chart["currency"], "unit": chart["unit"],
        "known_by_cutoff": None if generated_by_cutoff else False,
    }


def fund_exposure(root, fund, venue, cutoff):
    """Catalogue labels and source links do not establish point-in-time portfolio weights."""
    fields = {}
    for name in ("tracking_index", "top_holdings"):
        item = _catalogue_evidence(fund, cutoff, name)
        fields[name] = [{"url": item["source_url"], "as_of": item["as_of"]}] if item else []
    profile = _known_fund_profile(root, fund, cutoff)
    return {
        "listing_market": venue, "access_channel": fund.get("channel"),
        "economic_region": fund.get("region"), "asset_class": fund.get("asset_class"),
        "declared_benchmark": fund.get("tracking_index"), "declared_holdings": fund.get("top_holdings"),
        "catalogue_field_sources": fields, "disclosed_benchmark": profile.get("benchmark"),
        "disclosed_holdings": profile.get("holdings"), "weighted_holdings_verified": False,
        "underlying_trading_venues": [], "product_events": profile.get("events", []),
        "retail_subscription_reference": profile.get("subscription_reference"),
    }


def inventory(root, docs, cutoff):
    rows = {}
    for key, stock in docs["deep_dossiers"]["dossiers"].items():
        market, code = key.split(":", 1)
        add(rows, key, "stock", code, stock["name"], equity_topics(market, "companies"), venue=market)
    for fund in docs["etf_universe"]["etfs"]:
        code, venue = fund["code"], VENUES[fund["channel"]]
        kind = "lof" if "LOF" in f"{fund['name']} {fund.get('category', '')}".upper() else "listed_fund"
        topics = {"funds"}
        if fund["asset_class"] in ASSET_TOPICS:
            topics.add(ASSET_TOPICS[fund["asset_class"]])
        if fund["region"] not in {"cn", "hk", "us"}:
            topics.add("global_satellite")
        topics.add(MARKET_TOPICS.get(fund["market"], MARKET_TOPICS.get(venue, "global_satellite")))
        if venue in MARKET_TOPICS:
            topics.add(MARKET_TOPICS[venue])
        add(rows, row_id("fund", venue, code), kind, code, fund["name"], topics, venue=venue,
            portfolio_region=fund["region"], asset_class=fund["asset_class"], access_channel=fund["channel"],
            fund_exposure=fund_exposure(root, fund, venue, cutoff))
    shenwan = {label: code for code, label in docs["a_share_industries"]["industries"].items()}
    for sector in docs["sector_drivers"]["industries"]:
        venue, name = sector["market"], sector["industry"]
        code = shenwan[name] if venue == "a-share" else name
        extra = {"classification_url": docs["sector_drivers"]["classifications"][venue]["source_url"]}
        if sector.get("event_mechanism_links"):
            extra["event_mechanism_links"] = sector["event_mechanism_links"]
        add(rows, row_id("sector", venue, code), "sector", code, name, equity_topics(venue, "sectors"), venue=venue, **extra)
    csi_meta = docs["sector_drivers"]["classifications"].get("csi")
    for sector in docs["sector_drivers"].get("csi_industries", ()):
        name = sector["industry"]
        extra = {}
        if csi_meta and csi_meta.get("source_url"):
            extra["classification_url"] = csi_meta["source_url"]
        if sector.get("event_mechanism_links"):
            extra["event_mechanism_links"] = sector["event_mechanism_links"]
        add(rows, row_id("sector", "csi", name), "sector", name, name, equity_topics("a-share", "sectors"), venue="a-share", **extra)
    for channel in docs["multi_asset_channels"]["channels"]:
        code = channel["id"]
        add(rows, f"channel:{code}", "channel", code, channel["name"], CHANNEL_TOPICS[code], venue="a-share")

    charts = docs["klines/manifest"]
    for shard_key, shard_info in charts["shards"].items():
        shard = read(root, STATE / "klines" / shard_info["file"])
        indexed = {row["id"] for row in charts["catalog"] if row["shard"] == shard_key}
        if set(shard["series"]) != indexed or len(indexed) != shard_info["count"]:
            raise ValueError(f"K线分片标的集合与目录不一致 {shard_key}")
        for chart in (row for row in charts["catalog"] if row["shard"] == shard_key):
            original, code = chart["id"], chart["code"]
            if original.startswith("stk_"):
                identifier = stock_identifier(rows, chart["market"], code)
            elif original.startswith("etf_"):
                identifier = row_id("fund", VENUES[chart["group"]], code)
            else:
                kind, venue, topics = chart_kind(chart)
                identifier = original
                add(rows, identifier, kind, code, chart["name"], topics, venue=venue)
            row = rows[identifier]
            if original != identifier:
                row["aliases"].append(original)
            row["kline"] = chart_quality(chart, shard, cutoff)
    for market in docs["market_state"]["markets"].values():
        mark_snapshots(rows, market.get("index_matrix", ()))
    market_state = docs["market_state"]
    mark_snapshots(rows, market_state["rates_bonds_core"].get("key_etfs", ()))
    mark_snapshots(rows, market_state["cross_market_linkages"].get("macro_index_matrix", ()))
    mark_snapshots(rows, docs["gold"].get("index_matrix", ()))
    return rows


def aliases(rows):
    lookup = defaultdict(set)
    for identifier, row in rows.items():
        for alias in (identifier, *row["aliases"]):
            lookup[alias].add(identifier)
    return lookup


def mark_snapshots(rows, sources):
    map_id = aliases(rows)
    for source in sources:
        ids = map_id.get(source.get("id"))
        if not ids or len(ids) != 1:
            raise ValueError(f"市场快照标识无法唯一匹配 {source.get('id')}")
        row = rows[next(iter(ids))]
        if source.get("source_url"):
            row.setdefault("snapshot_sources", []).append({
                "url": source["source_url"], "observation_date": source.get("observation_date"),
                "as_of": source.get("as_of"), "status": source.get("quote_status"),
            })


def reference_method(key):
    if key == "live_dxy":
        return non_equity_rates.METHODS["dxy"]
    if key.startswith(("FR", "FDR")):
        return non_equity_rates.METHODS["fdr"]
    if key.startswith("DR"):
        return non_equity_rates.METHODS["dr"]
    return OBSERVATION_MODELS.get(key.split("_")[0])


def add_rate_receipts(rows, packet):
    for key, series in sorted(packet["series"].items()):
        if key in RATE_ALIASES and RATE_ALIASES[key] in rows:
            row = rows[RATE_ALIASES[key]]
        else:
            prefix = key.split("_")[0]
            fx = prefix in {"fx", "fix", "spot", "onshore"} or key.startswith("live_")
            is_liquidity = key == "closing_balance"
            kind = "fx_reference" if fx else "liquidity_reference" if is_liquidity else "rate"
            row = add(rows, f"series:rates:{key}", kind, key, key, ("fx",) if fx else ("rates",), venue="reference")
        day = max(series, default=None)
        receipt = packet.get("latest_observation_receipts", {}).get(key, {})
        row["aliases"].append(f"rates:{key}")
        row["rate_series_evidence"] = evidence = {
            "key": key, "observations": len(series), "last_observation": day, "last_value": series.get(day),
            "packet_captured_at": packet["captured_at"], "observation_receipt": receipt,
            "source_class": receipt.get("source_class", "unavailable"), "method_url": reference_method(key),
        }
        if evidence["source_class"] == "official_source":
            row["official_rate_series"] = {**evidence, "latest_row_receipt": receipt}


def add_credit_receipts(rows, root, cutoff):
    packet = non_equity_credit.read_packet(root / non_equity_credit.DIR, known_at=cutoff)
    if not packet:
        return
    report = non_equity_credit.evaluate(packet)
    for credit in report["rows"]:
        key = credit["id"]
        row = add(rows, f"series:credit:{key}", "credit", key, credit["name"], ("rates",), venue="reference")
        row["credit_observation"] = {field: credit.get(field) for field in ("observed_on", "value", "unit", "source_url", "history_n")}
        row["credit_observation"]["available"] = credit.get("value") is not None
        row["credit_observation"]["packet_captured_at"] = packet["captured_at"]


def add_products(rows, root, docs, cutoff):
    for route in docs["multi_asset_channels"]["qdii_channel_comparison"]:
        for code in re.findall(r"(?<!\d)\d{6}(?!\d)", route.get("on_exchange_code") or ""):
            identifier = row_id("fund", "a-share", code)
            if identifier not in rows:
                kind = "lof" if "LOF" in route["on_exchange_code"] else "listed_fund"
                add(rows, identifier, kind, code, route["track"], ("a_share", "funds", "fx"), venue="a-share")
            rows[identifier].setdefault("catalogue_route", []).append(route.get("source_url"))
        for code in re.findall(r"(?<!\d)\d{6}(?!\d)", route.get("otc_codes") or ""):
            identifier = row_id("fund", "cn-otc", code)
            if identifier not in rows:
                add(rows, identifier, "otc_fund", code, route["track"], ("funds", "fx", "channels"), venue="cn-otc")
            entry = rows[identifier]
            entry.setdefault("catalogue_route", []).append(route.get("source_url"))
    for code, name in non_equity_products.FUNDS.items():
        identifier = row_id("fund", "cn-otc", code)
        if identifier not in rows:
            add(rows, identifier, "otc_fund", code, name, ("funds", "channels"), venue="cn-otc")
        rows[identifier]["name"] = name
    examples = {
        "sh204001": ("repo:204001", "repo", "GC001 国债逆回购", ("rates", "channels")),
        "sh688300": ("a-share:688300", "stock", "联瑞新材", ("a_share", "companies")),
        "sh118064": ("bond:118064", "convertible_bond", "联瑞转债", ("rates", "a_share", "channels")),
        "sz180901": ("fund:a-share:180901", "reit", "南方润泽科技数据中心 REIT", ("funds", "rates", "channels")),
    }
    for symbol, (identifier, kind, name, topics) in examples.items():
        if identifier not in rows:
            add(rows, identifier, kind, symbol[2:], name, topics, venue="a-share")
        rows[identifier]["aliases"].append(symbol)
    folder = root / non_equity_products.DIR
    packet = fixed_income_factor_graph.load_non_equity_products_at(root, cutoff.isoformat())
    if not packet:
        return
    for symbol in non_equity_products.CODES:
        identifier = examples[symbol][0] if symbol in examples else row_id("fund", "a-share", symbol[2:])
        if identifier not in rows:
            add(rows, identifier, "listed_fund", symbol[2:], symbol[2:], ("funds", "channels"), venue="a-share")
        source = packet["feeds"].get(symbol)
        if source:
            _, _, observed_at = non_equity_products.read_quote(symbol, source["text"])
            rows[identifier]["product_quote"] = {"observed_at": observed_at.isoformat(),
                                                "received_at": source["received_at"], "url": source["url"]}
    terms = non_equity_products.read_basis(folder, packet, "disclosures")
    for key, identifier in {
        "convert": "bond:118064", "reit": "fund:a-share:180901",
        "reit_cash": "fund:a-share:508003", "silver": "fund:a-share:161226",
    }.items():
        evidence = terms.get(key)
        if not evidence:
            continue
        if identifier not in rows:
            add(rows, identifier, "reit", identifier.rsplit(":", 1)[1], evidence["name"],
                ("rates", "funds", "channels"), venue="a-share")
        rows[identifier]["product_document"] = {"url": evidence["url"], "publication_date": evidence["date"],
                                               "linked_packet_captured_at": packet["captured_at"],
                                               "sha256": evidence["document_sha256"]}
    for key in non_equity_products.FUNDS:
        source = packet["feeds"].get(f"f{key}")
        if source:
            latest = non_equity_products.fund_history(key, source["text"])[-1]
            rows[row_id("fund", "cn-otc", key)]["fund_nav_series"] = {
                "latest_observation": latest["day"], "received_at": source["received_at"], "url": source["url"],
            }


def link_channel_products(rows, catalog):
    for channel in catalog["channels"]:
        family = channel["id"]
        for offer in channel["products"]:
            name, code = offer["name"], offer["code"]
            identifier = row_id("channel_product", family, code)
            row = add(rows, identifier, "channel_product", code, name, CHANNEL_TOPICS[family], venue="a-share",
                      catalogue_only=True, channel_id=family, related_assets=[])
            codes = re.split(r"\s*[/、｜]\s*", code)
            if family == "qdii_mrf" and all(re.fullmatch(r"968\d{3}", item) for item in codes):
                for share in codes:
                    key = row_id("fund", "cn-otc", share)
                    if key not in rows:
                        add(rows, key, "otc_fund", share, f"{name} {share}", CHANNEL_TOPICS[family], venue="cn-otc",
                            access_channel="北向互认", identity_status="catalogue_only")
            related = {row["id"] for row in rows.values() if row["code"] in codes
                       and row["kind"] != "channel_product"}
            row["related_assets"] = sorted(related)


def add_specialized_fund_coverage(rows, root, cutoff):
    selected = non_equity_funds.read_as_of(root, cutoff)
    if selected is None:
        return
    digest, packet, evaluation = selected
    for result in evaluation["rows"]:
        code = result["code"]
        identifier = row_id("fund", result["venue"], code)
        if identifier not in rows:
            add(rows, identifier, "listed_fund", code, result["name"],
                ("funds", ASSET_TOPICS.get(result["asset_class"], "global_satellite")), venue=result["venue"],
                asset_class=result["asset_class"], access_channel=result["channel"])
        rows[identifier]["specialized_fund_study"] = {
            "catalogue_edition": packet["catalog_edition"], "captured_at": packet["captured_at"],
            "packet_sha256": digest,
            "last_price_day": result["last_price_day"], "nav_day": result["nav_day"],
            "same_day_premium_present": result["premium_pct"] is not None, "quality": result["quality"],
            "historical_test_observations": (result.get("test") or {}).get("n", 0),
        }


def apply_issuer_and_fund_receipts(root, rows, edition, cutoff, rules):
    filings_dir = root / edition_disclosures.DIR / edition
    if selected := edition_disclosures.read_as_of(filings_dir, cutoff):
        digest, packet = selected
        for result in packet["rows"]:
            row = rows.get(result["key"])
            if row is None:
                continue
            docs = result["documents"]
            row["issuer_index"] = {
                "status": result["status"], "window_start": packet["window_start"],
                "window_end": packet["window_end"], "received_at": result.get("received_at"),
                "candidate_documents": len(docs), "date_only_candidates": sum(doc["precision"] == "day" for doc in docs),
                "index_urls": result.get("index_urls", []), "issue": result.get("issue"), "packet_sha256": digest,
            }
            if result.get("index_receipts"):
                row["issuer_index"]["index_receipts"] = result["index_receipts"]
            if "index_leads" in result:
                row["issuer_index"]["third_party_candidate_count"] = len(result["index_leads"])
    catalog = edition_inventory.read_as_of(root / edition_inventory.DIR / edition, cutoff)
    for entry in (catalog or {}).get("rows", ()):
        key = row_id("fund", VENUES[entry["channel"]], entry["code"])
        row = rows[key]
        closes = fund_close_receipts(entry, cutoff, calendar_overrides=rules)
        navs = fund_nav_receipts(entry, cutoff, calendar_overrides=rules)
        eligible = validated_premium_observation(entry, cutoff, require_latest_session=True, calendar_overrides=rules)
        row["fund_receipts"] = {
            "target_observation": entry["day"], "close_receipts": closes,
            "latest_nav_observation": entry.get("last_nav_date"), "matching_nav_receipts": navs,
            "same_day_comparison_ready": bool(closes and navs), "packet_captured_at": catalog["captured_at"],
            "latest_completed_close_day": latest_fund_close_day(entry.get("channel"), cutoff, rules),
            "latest_session_comparison": eligible,
            "official_turnover": official_fund_turnover(entry, cutoff, calendar_overrides=rules),
            "official_nav_reference": latest_official_reference(entry, cutoff, calendar_overrides=rules),
        }
    for row in rows.values():
        if row["kind"] in {"listed_fund", "lof", "reit", "otc_fund"}:
            row["fund_execution"] = fund_execution_evidence(root, row["code"], row.get("access_channel"), cutoff)
            if terms := row.get("fund_exposure", {}).get("retail_subscription_reference"):
                row["fund_execution"]["retail_sales"] = {"status": "dated_terms_only", "reference": terms}


def market_leads(root, rows, edition, cutoff, calendar):
    collection = edition_research.read_sealed_news_collections(root, edition)
    details = []
    for batch in collection:
        known_at = datetime.fromisoformat(batch["finished_at"])
        result = {
            "received_at": batch["finished_at"], "known_by_edition": known_at <= cutoff,
            "attempted_sources": len(batch["sources"]), "source_results": dict(Counter(row["state"] for row in batch["sources"])),
            "total_leads": len(batch["candidates"]), "topic_results": {},
        }
        for name in sorted({t for source in batch["sources"] for t in _source_topics(source["name"])}):
            scope = [source for source in batch["sources"] if name in _source_topics(source["name"])]
            result["topic_results"][name] = {
                "attempted": len(scope), "failed": sum(source["state"] == "取数失败" for source in scope),
                "complete_queries": sum(source.get("window_complete") is True for source in scope),
            }
        details.append(result)
        if known_at > cutoff:
            continue
        for source in batch["sources"]:
            prefix, _, code = source["name"].partition(":")
            family, _, label = prefix.partition("_")
            venue = FOCUS_VENUES.get(family)
            code = code.split("@", 1)[0]
            identifier = stock_identifier(rows, venue, code) if label == "stock" else row_id("fund", venue, code)
            if venue and label in {"stock", "fund"} and identifier in rows:
                rows[identifier].setdefault("targeted_news_lookups", []).append({
                    "source": source["name"], "status": source["state"], "window_complete": source.get("window_complete"),
                    "candidate_count": sum(lead["feed"] == source["name"] for lead in batch["candidates"]),
                    "batch_received_at": batch["finished_at"], "since": batch.get("since"),
                    "error_kind": source.get("error_kind"), "http_status": source.get("http_status"),
                })

    lookup = aliases(rows)
    unmatched = []
    active = policy_news(calendar, cutoff.isoformat())
    direction_ready = {(event["event_id"], event["revision"]) for event in
                       policy_news(calendar, cutoff.isoformat(), purpose="direction", evidence_root=root)}
    for event in active:
        if ("revision" not in event or event_record_error(event, validate_materials=False)
                or news_status(event) not in ("confirmed", "effective")):
            continue
        for exposure in event.get("exposures", ()):
            matches = lookup.get(exposure["instrument_id"], set())
            if len(matches) != 1:
                unmatched.append({"event_id": event["event_id"], "instrument_id": exposure["instrument_id"]})
                continue
            row = rows[next(iter(matches))]
            material = event.get("material")
            proofs = material.get("documents", []) if isinstance(material, dict) else []
            primary = next((proof for proof in proofs if isinstance(proof, dict) and proof.get("role") == "primary"), {})
            precision = event.get("source_publication_precision", "timestamp")
            direction_eligible = (event["event_id"], event["revision"]) in direction_ready and exposure["direction"] != "uncertain"
            row.setdefault("structured_news_exposures", []).append({
                "event_id": event["event_id"], "revision": event["revision"], "direction": exposure["direction"],
                "horizon_sessions": exposure["horizon_sessions"], "source_url": event["source_url"],
                "mechanism": exposure.get("mechanism"), "invalidation": exposure.get("invalidation"),
                "headline": event["headline"], "published_at": event["published_at"], "received_at": event["received_at"],
                "publication_precision": precision, "direction_eligible": direction_eligible,
                "material_receipt_sha256": primary.get("receipt_sha256"), "effect": event.get("effect"),
            })
    return details, unmatched


def link_model(rows, model, table, identifier, data, *, native=None):
    row = rows.get(identifier)
    if row is None:
        raise ValueError(f"模型结果没有唯一登记标识 {model}/{table}/{identifier}")
    model_entry = row["models"].setdefault(model, [])
    model_entry.append({"result": table, **data})


def link_equity_model(rows, name, output, emit=link_model):
    venue = {"ashare": "a-share", "hk": "hk-stock", "us": "us-stock", "global_satellite": "global"}[name]
    tables = {
        "index": "indices_12" if name == "ashare" else "indices",
        "sector": "sectors_31" if name == "ashare" else "sectors",
        "fund": "onshore_etfs_116" if name == "ashare" else "etfs",
        "stock": "a_share_stocks_76" if name == "ashare" else "stocks",
    }
    for kind, table in tables.items():
        for result in output.get(table, ()):
            code = result["code"]
            if kind == "index":
                key = result["kline_id"]
            elif kind == "sector":
                key = row_id("sector", venue, code if name == "ashare" else result["sector_zh"])
                if code not in rows[key]["aliases"]:
                    rows[key]["aliases"].append(code)
            elif kind == "stock":
                key = stock_identifier(rows, venue, code)
                if key != f"{venue}:{code}":
                    rows[key]["aliases"].append(f"{venue}:{code}")
            else:
                key = row_id("fund", VENUES[result["channel"]], code)
            evidence = result.get("premium_input_evidence") or {}
            emit(rows, name, table, key, {
                "method": result.get("val_method_zh"), "status": result.get("action_status_zh"),
                "comparison_basis": evidence.get("basis"), "observation_date": result.get("as_of_date"),
                "price_present": result.get("close", result.get("spdr_close")) is not None,
                "evidence_assessment": result.get("evidence_assessment"),
            }, native=result)
    if output.get("saudi_benchmark"):
        item = output["saudi_benchmark"]
        key = item["kline_id"]
        emit(rows, name, "saudi_benchmark", key, {"basis": item["price_basis"],
                                                 "price_present": item["close"] is not None}, native=item)


def find_fund(rows, item):
    if item.get("channel") in VENUES:
        candidate = row_id("fund", VENUES[item["channel"]], item["code"])
        if candidate in rows:
            return candidate
    found = [row["id"] for row in rows.values() if row["id"].startswith("fund:") and row["code"] == item["code"]]
    if len(found) == 1:
        return found[0]
    exchange_listings = [key for key in found if ":cn-otc:" not in key]
    if len(exchange_listings) == 1:
        return exchange_listings[0]
    raise ValueError(f"基金模型结果没有唯一登记标识 {item['code']}")


def link_commodity_model(rows, output, emit=link_model):
    for item in output["benchmarks"]:
        key = item["id"]
        emit(rows, "commodity", "benchmarks", key, {
            "price_present": item["last_close"] is not None, "method": item.get("val_method_zh"),
            "selected_price": item.get("selected_price_input"),
        }, native=item)
    for table in ("etfs", "related_resource_equity_etfs"):
        for item in output[table]:
            key = find_fund(rows, item)
            emit(rows, "commodity", table, key, {"method": item.get("val_method_zh"), "status": item.get("action_status_zh")}, native=item)
    for item in output["commodity_stocks"]:
        emit(rows, "commodity", "commodity_stocks", item["dossier_key"], {"status": item.get("action_status_zh")}, native=item)


def link_fixed_model(rows, output, emit=link_model):
    funds = output["layer3_etf_universe"]["etfs"]
    if isinstance(funds, dict):
        funds = funds.values()
    for item in funds:
        emit(rows, "fixed_income", "layer3_etf_universe", find_fund(rows, item),
             {"method": item.get("val_method_zh"), "status": item.get("action_status_zh")}, native=item)
    curves = output["layer1_sovereign_curves"]
    rates = curves["nodes"]
    curve_evidence = curves.get("curve_input_evidence") or {}
    curve_series = {"CN2Y": "cn_2Y", "CN10Y": "cn_10Y", "CN30Y": "cn_30Y", "US2Y": "us_2Y",
                    "US10Y": "us_10Y", "US30Y": "us_30Y", "DFII10": "tips_10Y"}
    observed_curves = {entry["series"]: entry for entry in curve_evidence.get("rows", ())}
    factor_graph = output.get("factor_graph") or {}
    for code, result in rates.items():
        key = f"rate_{code}"
        if key not in rows and code == "T10YIE":
            key = "series:rates:breakeven"
        evidence = curve_evidence.get("derived") if code == "T10YIE" else observed_curves.get(curve_series.get(code))
        horizon_deltas = {f"{days}d": factor_graph.get(f"propagation_{days}d", {}).get("rate_deltas_bp", {}).get(code)
                          for days in (5, 20)}
        emit(rows, "fixed_income", "layer1_sovereign_curves", key, {"method": result.get("val_method_zh")},
             native={**result, "input_evidence": evidence, "aggregate_factor_deltas_bp": horizon_deltas})
    layer4 = output.get("layer4_cb_reit_repo") or {}
    selected = layer4.get("selected_cb_reit_inputs") or []
    c_reits = layer4.get("c_reits") or {}
    cb = layer4.get("cb_benchmark") or {}
    for key, code, outcome in (
        ("idx_sh000832", "000832", cb),
        ("idx_932047", "932047", {"close": c_reits.get("idx_932047_tr_close")}),
        ("idx_932006", "932006", {"close": c_reits.get("idx_932006_px_close")}),
        ("repo:204001", "204001", layer4.get("repo_calendar")),
        ("bond:118064", "118064", cb.get("live_118064_non_call_sample")),
        ("fund:a-share:180901", "180901", None),
    ):
        inputs = [entry for entry in selected if entry["code"] == code or (code == "118064" and entry["code"] == "688300")]
        emit(rows, "fixed_income", "layer4_cb_reit_repo", key, {}, native={"values": outcome, "identified_inputs": inputs})
    for key, item in output["layer2_credit_spreads"]["cn_credit_spreads"].items():
        label = "notes" if "_mtn_" in key else "bank"
        term = key.split("_")[-1].removesuffix("y")
        identifier = f"series:credit:{label}-{term}年"
        if identifier in rows:
            emit(rows, "fixed_income", "layer2_credit_spreads", identifier, {}, native=item)
    for code, item in output["layer2_credit_spreads"]["onshore_credit_etf_ols"].items():
        identifier = row_id("fund", "a-share", code)
        if identifier in rows:
            emit(rows, "fixed_income", "layer2_credit_spreads/onshore_credit_etf_ols", identifier, {}, native=item)


def add_registered_model_targets(rows):
    for item in commodity_factor_graph.COMMODITY_BENCHMARKS:
        key = item["id"]
        if key not in rows:
            add(rows, key, "commodity", item["symbol"], item["name_zh"], ("commodities",), venue="global")
    if "idx_TASI" not in rows:
        add(rows, "idx_TASI", "synthetic_reference", "TASI", "沙特全指参考（当前有基金代理）",
            ("global_satellite", "commodities"), venue="global")
    for index, (code, name) in US_CHART_PROXY.items():
        if index not in rows:
            continue
        key = row_id("fund", "us-stock", code)
        if key not in rows:
            add(rows, key, "listed_fund", code, name, ("us_stock", "funds"), venue="us-stock",
                asset_class="equity", access_channel="离岸美股")
        rows[key]["proxy_for"] = index
        rows[index]["quote_proxy"] = key


def attach_model_results(root, rows, realtime_eval, include_models, audit_models=None):
    models = {}
    def emit(rows, model, table, identifier, data, *, native):
        link_model(rows, model, table, identifier, data)
        if audit_models is not None:
            audit_models.setdefault("rows", {}).setdefault(identifier, []).append((model, table, native))

    calls = {
        "ashare": ashare_valuation.evaluate_ashare_panoramic,
        "hk": hk_valuation.evaluate_hk_panoramic,
        "us": us_valuation.evaluate_us_panoramic,
        "global_satellite": global_satellite_valuation.evaluate_global_satellites_panoramic,
        "commodity": commodity_valuation.evaluate_commodities_panoramic,
        "fixed_income": fixed_income_valuation.evaluate_fixed_income_panoramic,
        "channels": channel_scorer_v2.evaluate_all_12_channels,
    }
    tracks = {
        "ashare": "ashare_panoramic", "hk": "hk_panoramic", "us": "us_panoramic",
        "global_satellite": "global_satellites_panoramic", "commodity": "commodities_panoramic",
        "fixed_income": "fixed_income_panoramic", "channels": "channel_scores_12",
    }
    for name, call in calls.items():
        if realtime_eval is not None:
            source = realtime_eval if name == "ashare" else realtime_eval.get("global_all_assets") or {}
            result = source.get(tracks[name])
            if not result:
                models[name] = {"status": "unavailable"}
                continue
        elif include_models:
            try:
                result = call(root, **({} if name == "channels" else {"include_backtest": False}))
            except Exception as exc:
                models[name] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
                continue
        else:
            models[name] = {"status": "not_run"}
            continue
        models[name] = {"status": "ok", "entry": f"{call.__module__}.{call.__name__}"}
        if audit_models is not None:
            audit_models.setdefault("engines", {})[name] = result
        if name == "commodity":
            link_commodity_model(rows, result, emit)
        elif name == "fixed_income":
            link_fixed_model(rows, result, emit)
        elif name == "channels":
            for key, item in result["channels"].items():
                emit(rows, name, "channels", f"channel:{key}", {
                    "score_available": item["score_available"], "gold_locked": item["gold_lock_enforced"],
                }, native=item)
        else:
            link_equity_model(rows, name, result, emit)
        models[name]["mapped_assets"] = sum(name in row["models"] for row in rows.values())
    return models


def source_routes():
    routes = {
        name: {"url": spec[2], "topics": list(_source_topics(name)), "declared_official": spec[3]}
        for name, spec in FEEDS.items()
    }
    routes.update({
        name: {"url": spec.url, "topics": list(spec.topics), "declared_official": spec.official}
        for name, spec in PUBLIC_SEARCHES.items()
    })
    return routes


SECTOR_DRIVERS_V2_CUTOVER = "2026-12-17_0000"


def build_matrix(root, *, realtime_eval=None, include_models=True, audit_models=None):
    state = read(root, STATE / "market_state.json")
    edition = state["edition_id"]
    use_v2_drivers = (
        str(edition)[:15] >= SECTOR_DRIVERS_V2_CUTOVER
        and (root / STATE / "sector_drivers_v2.json").is_file()
    )
    sector_stem = "sector_drivers_v2" if use_v2_drivers else "sector_drivers"
    files = ("market_state", "klines/manifest", "deep_dossiers", "etf_universe", "a_share_industries",
             sector_stem, "multi_asset_channels", "policy_calendar")
    docs = {stem: (state if stem == "market_state" else read(root, STATE / (stem + ".json"))) for stem in files}
    docs["sector_drivers"] = docs[sector_stem]
    docs["gold"] = read(root, Path("gold/data_snapshot.json"))
    cutoff = datetime.fromisoformat(state["as_of_cst"])
    if cutoff.utcoffset() is None:
        raise ValueError("市场截点缺少时区")
    if realtime_eval is not None and (realtime_eval.get("edition_id") != edition
                                      or realtime_eval.get("snapshot_cutoff_cst") != state["as_of_cst"]):
        raise ValueError("实时评估与标的登记册期号或截点不一致")
    for stem in ("deep_dossiers", "etf_universe", "multi_asset_channels", "policy_calendar", "gold"):
        if docs[stem]["edition_id"] != edition:
            raise ValueError(f"标的登记册期号与市场状态不一致 {stem}")
    rows = inventory(root, docs, cutoff)
    add_products(rows, root, docs, cutoff)
    rates = non_equity_rates.settlement_observations(root, known_at=cutoff, include_observation_receipts=True)
    add_rate_receipts(rows, rates)
    add_credit_receipts(rows, root, cutoff)
    add_specialized_fund_coverage(rows, root, cutoff)
    link_channel_products(rows, docs["multi_asset_channels"])
    add_registered_model_targets(rows)
    apply_issuer_and_fund_receipts(root, rows, edition, cutoff, state.get("calendar_overrides"))
    models = attach_model_results(root, rows, realtime_eval, include_models, audit_models)
    news, unmatched = market_leads(root, rows, edition, cutoff, docs["policy_calendar"])
    routes = source_routes()
    for row in rows.values():
        row["aliases"] = sorted(set(row["aliases"]))
        row["news_discovery_routes"] = [name for name, route in routes.items() if set(route["topics"]) & set(row["topics"])]
    ambiguous = sorted(key for key, group in aliases(rows).items() if len(group) != 1)
    if ambiguous:
        raise ValueError(f"标的别名不能唯一解析 {', '.join(ambiguous)}")
    actual = {
        "kline_assets": sum("kline" in row for row in rows.values()),
        "stock_dossiers": len(docs["deep_dossiers"]["dossiers"]),
        "listed_fund_catalogue": len(docs["etf_universe"]["etfs"]),
        "sector_catalogue": len(docs["sector_drivers"]["industries"]) + len(docs["sector_drivers"].get("csi_industries", ())),
        "channel_catalogue": len(docs["multi_asset_channels"]["channels"]),
    }
    if actual["kline_assets"] != docs["klines/manifest"]["total_instruments"]:
        raise ValueError("K线目标没有完整对应到目录")
    counts = {
        "unique_assets": len(rows), **actual,
        "types": dict(Counter(row["kind"] for row in rows.values())),
        "registered_series_with_official_rate_archive": sum("official_rate_series" in row for row in rows.values()),
        "rate_observation_source_classes": dict(Counter(row["rate_series_evidence"]["source_class"]
                                                         for row in rows.values() if "rate_series_evidence" in row)),
        "model_outputs_present": sum(bool(row["models"]) for row in rows.values()),
        "issuer_index_results": dict(Counter(row["issuer_index"]["status"] for row in rows.values() if "issuer_index" in row)),
        "issuer_index_documents": sum(row["issuer_index"]["candidate_documents"] for row in rows.values() if "issuer_index" in row),
        "funds_with_two_close_sources": sum(bool(row.get("fund_receipts", {}).get("close_receipts")) for row in rows.values()),
        "funds_with_compatible_same_day_nav": sum(bool(row.get("fund_receipts", {}).get("same_day_comparison_ready")) for row in rows.values()),
        "funds_with_eligible_latest_session_nav": sum(bool(row.get("fund_receipts", {}).get("latest_session_comparison")) for row in rows.values()),
        "funds_with_second_market_open_verified": sum(row.get("fund_execution", {}).get("secondary_trading", {}).get("open_verified") is True for row in rows.values()),
        "assets_with_structured_news_exposure": sum(bool(row.get("structured_news_exposures")) for row in rows.values()),
        "assets_with_direction_eligible_news": sum(any(event["direction_eligible"] for event in
                                                   row.get("structured_news_exposures", ())) for row in rows.values()),
        "assets_with_an_edition_focus_lookup": sum(bool(row.get("targeted_news_lookups")) for row in rows.values()),
    }
    return {
        "edition_id": edition, "as_of_cst": cutoff.isoformat(),
        "inventory_inputs": [f"equity/state/{stem}.json" for stem in files] + ["gold/data_snapshot.json"],
        "statistics": counts, "models": models, "sealed_news_collections": news,
        "news_source_routes": routes, "unmatched_structured_exposures": unmatched,
        "assets": sorted(rows.values(), key=lambda row: row["id"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository or frozen-input view")
    parser.add_argument("--summary", action="store_true", help="Omit individual asset rows")
    parser.add_argument("--asset", action="append", default=[], help="Select a canonical ID or exact alias")
    parser.add_argument("--check", action="store_true", help="Fail if a model entry does not run or an exposure cannot be matched")
    args = parser.parse_args(argv)
    if args.summary and args.asset:
        parser.error("--summary and --asset cannot be used together")
    result = build_matrix(args.root.resolve())
    if args.summary:
        result.pop("assets")
    elif args.asset:
        requested = set(args.asset)
        result["assets"] = [row for row in result["assets"] if requested & {row["id"], *row["aliases"]}]
        matched = {key for row in result["assets"] for key in (row["id"], *row["aliases"])}
        if requested - matched:
            parser.error("Unknown asset IDs or aliases: " + ", ".join(sorted(requested - matched)))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    if args.check and (result["unmatched_structured_exposures"]
                       or any(model["status"] != "ok" for model in result["models"].values())):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
