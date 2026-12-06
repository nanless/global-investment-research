#!/usr/bin/env python3
"""Python-First compact institutional data bundle assembler for edition authoring & evaluation.

Reads verified repository SSOT snapshots (`gold/data_snapshot.json`, `equity/state/*.json`)
and optionally fetches zero-key primary institutional feeds (FRED, US Treasury Fiscal Data,
LBMA, Cboe Volatility Term Structure, CFFEX) in parallel, returning a compact machine-verifiable
JSON digest (~35-50 KB) with SHA-256 receipts and cross-source parity diagnostics.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys
from typing import Any
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

if __package__:
    from .gold_reader_review import snapshot_vix_status
    from .gir_core import canonical_dumps, now_cst_iso, read_json, safe_float
    from .models_v2 import ashare_valuation, global_all_assets
    from .providers import ashare_fundamentals, cboe, cffex, fiscal_data, fred, http as provider_http, lbma, regional_spillover
    from .state_transaction import state_read_lock
else:  # pragma: no cover
    from gold_reader_review import snapshot_vix_status
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from gir_core import canonical_dumps, now_cst_iso, read_json, safe_float
    from models_v2 import ashare_valuation, global_all_assets
    from providers import ashare_fundamentals, cboe, cffex, fiscal_data, fred, http as provider_http, lbma, regional_spillover
    from state_transaction import state_read_lock

if __package__:
    from .gir_core.calendars import target_open
else:
    from gir_core.calendars import target_open


REPO_ROOT = Path(__file__).resolve().parent.parent
ECB_HIST_90D_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
ECB_CALENDAR_URL = "https://www.ecb.europa.eu/ecb/contacts/working-hours/html/index.en.html"
ECB_XML_NS = {"g": "http://www.ecb.int/vocabulary/2002-08-01/eurofxref"}

LIVE_FRED_SERIES: tuple[str, ...] = (
    "DGS2", "DGS10", "DGS30", "DFII10", "T10Y2Y", "T10YIE",
    "BAMLC0A0CM", "BAMLH0A0HYM2", "BAMLH0A3HYC", "SOFR", "IORB", "EFFR", "DTWEXBGS",
)
LIVE_CBOE_SERIES: tuple[str, ...] = ("VIX", "VIX9D", "VIX3M", "VIX6M", "VVIX", "SKEW")


def parse_ecb_usdjpy_3d_evidence(xml_bytes: bytes, cutoff_iso: str, *, received_at: str | None = None) -> dict[str, Any]:
    """Build exact market_risk_cards-compatible ECB USD/JPY 3-trading-day proof from ECB 90d XML."""
    cutoff = datetime.fromisoformat(cutoff_iso.replace("Z", "+00:00"))
    if cutoff.tzinfo is None:
        raise ValueError("cutoff_iso must include timezone offset")
    berlin = ZoneInfo("Europe/Berlin")
    local_cutoff = cutoff.astimezone(berlin)
    max_day = local_cutoff.date()
    if local_cutoff.time() < time(16, 0):
        max_day -= timedelta(days=1)

    root = ET.fromstring(xml_bytes)
    by_day: dict[date, tuple[Decimal, Decimal]] = {}
    for cube in root.findall(".//g:Cube[@time]", ECB_XML_NS):
        day_str = cube.attrib.get("time", "")
        try:
            d = date.fromisoformat(day_str)
        except ValueError:
            continue
        if d > max_day:
            continue
        rates = {c.attrib.get("currency"): c.attrib.get("rate") for c in cube}
        if rates.get("USD") and rates.get("JPY"):
            by_day[d] = (Decimal(rates["USD"]), Decimal(rates["JPY"]))

    expected, closed_dates = [], []
    probe = max_day
    while len(expected) < 4:
        if target_open(probe):
            expected.append(probe)
        elif probe.weekday() < 5:
            closed_dates.append(probe.isoformat())
        probe -= timedelta(days=1)
    end_day, start_day = expected[0], expected[-1]
    if end_day not in by_day:
        raise ValueError(f"ECB latest expected observation unavailable: {end_day}")
    if missing_days := [d.isoformat() for d in expected if d not in by_day]:
        raise ValueError(f"ECB missing intervening observation: {', '.join(missing_days)}")
    if received_at is not None:
        receipt = datetime.fromisoformat(received_at.replace("Z", "+00:00"))
        if receipt.utcoffset() is None or not datetime.combine(end_day, time(16), berlin) <= receipt <= cutoff:
            raise ValueError("ECB acquisition time falls outside the cutoff")

    usd0, jpy0 = by_day[start_day]
    usd1, jpy1 = by_day[end_day]
    start_price = float(jpy0 / usd0)
    end_price = float(jpy1 / usd1)
    p0 = Decimal(str(start_price))
    p1 = Decimal(str(end_price))
    exact_change = float(100 * (p1 - p0) / p0)
    evidence: dict[str, Any] = {
        "source_url": ECB_HIST_90D_URL,
        "timezone": "Europe/Berlin",
        "local_time": "16:00",
        "price_type": "ECB official reference rate cross (EUR/JPY divided by EUR/USD)",
        "expected_release_at": datetime.combine(end_day, time(16), berlin).isoformat(),
        "received_at": received_at,
        "available_at": received_at,
        "usdjpy_3d_change_exact_pct": exact_change,
        "start": {"date": start_day.isoformat(), "price": start_price, "display_price": round(start_price, 2)},
        "end": {"date": end_day.isoformat(), "price": end_price, "display_price": round(end_price, 2)},
    }
    if closed_dates:
        evidence["closed_dates"] = sorted(closed_dates)
        evidence["calendar_url"] = ECB_CALENDAR_URL

    return {
        "usdjpy_level": round(end_price, 2),
        "usdjpy_3d_change_pct": exact_change,
        "usdjpy_3d_change_display_pct": round(exact_change, 2),
        "usdjpy_3d_evidence": evidence,
    }


def fetch_ecb_usdjpy_3d_evidence(
    cutoff_iso: str | None = None,
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch official ECB 90-day reference XML and build exact 3-day USD/JPY proof."""
    raw, receipt = provider_http.fetch_bytes(ECB_HIST_90D_URL, timeout=timeout)
    payload = parse_ecb_usdjpy_3d_evidence(raw, cutoff_iso or receipt.received_at, received_at=receipt.received_at)
    return payload, receipt.as_dict()


def fetch_cboe_vol_term_evidence(*, timeout: int = 15) -> dict[str, Any] | None:
    with ThreadPoolExecutor(max_workers=len(cboe.VOL_TERM_SYMBOLS)) as pool:
        captures = {symbol: pool.submit(cboe.fetch_cboe_series, symbol, timeout=timeout)
                    for symbol in cboe.VOL_TERM_SYMBOLS}
        series, receipts = {}, {}
        for symbol, work in captures.items():
            series[symbol], receipts[symbol] = work.result()
    return cboe.vol_term_evidence(series, receipts)


def _fetch_live_providers(
    *,
    trade_date: str | None = None,
    ashare_codes: list[str] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch zero-key primary institutional feeds concurrently with per-source error isolation."""
    tasks: dict[str, Any] = {}
    for sid in LIVE_FRED_SERIES:
        tasks[f"fred:{sid}"] = lambda s=sid: fred.fetch_series(s, timeout=timeout)
    for sym in LIVE_CBOE_SERIES:
        tasks[f"cboe:{sym}"] = lambda s=sym: cboe.fetch_cboe_series(s, timeout=timeout)
    tasks["lbma:gold_pm"] = lambda: lbma.fetch_lbma_series("gold_pm", timeout=timeout)
    tasks["lbma:silver"] = lambda: lbma.fetch_lbma_series("silver", timeout=timeout)
    tasks["fiscal:tga"] = lambda: fiscal_data.fetch_tga_balance(page_size=20, timeout=timeout)
    tasks["fiscal:auctions"] = lambda: fiscal_data.fetch_treasury_auctions(page_size=20, timeout=timeout)
    tasks["ecb:usdjpy_3d"] = lambda: fetch_ecb_usdjpy_3d_evidence(timeout=timeout)
    tasks["regional:spillovers"] = lambda: (regional_spillover.fetch_regional_spillovers_live(timeout=timeout), None)
    if ashare_codes:
        codes_copy = list(ashare_codes)
        tasks["ashare:ttm_quotes"] = lambda c=codes_copy: (
            ashare_fundamentals.fetch_ashare_ttm_quotes_live(c, timeout=timeout),
            None,
        )
    if trade_date:
        for prod in ("IF", "IH", "IC", "IM", "T", "TL"):
            tasks[f"cffex:{prod}"] = lambda p=prod, d=trade_date: cffex.fetch_cffex_positioning(p, d, timeout=timeout)

    results: dict[str, Any] = {
        "fred": {},
        "cboe_raw": {},
        "lbma": {},
        "fiscal": {},
        "cffex": {},
        "ecb_usdjpy_3d": {},
        "regional_spillovers": {},
        "ashare_ttm_quotes": {},
        "errors": {},
    }
    cboe_receipts = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(fn): key for key, fn in tasks.items()}
        for fut in as_completed(futs):
            key = futs[fut]
            group, name = key.split(":", 1)
            try:
                data, receipt = fut.result()
                if group == "fred":
                    results["fred"][name] = {
                        "latest": data[-1] if data else None,
                        "prev": data[-2] if len(data) >= 2 else None,
                        "count": len(data),
                        "receipt": receipt.as_dict(),
                    }
                elif group == "cboe":
                    results["cboe_raw"][name] = data
                    cboe_receipts[name] = receipt
                elif group == "lbma":
                    results["lbma"][name] = {
                        "latest": data[-1] if data else None,
                        "receipt": receipt.as_dict(),
                    }
                elif group == "fiscal":
                    results["fiscal"][name] = {
                        "latest": data[-1] if data else None,
                        "recent_count": len(data),
                        "receipt": receipt.as_dict(),
                    }
                elif group == "cffex":
                    results["cffex"][name] = {**data, "receipt": receipt.as_dict()}
                elif group == "ecb":
                    results["ecb_usdjpy_3d"] = {**data, "receipt": receipt}
                elif group == "regional":
                    results["regional_spillovers"] = data
                    for sid, srow in (data.get("series") or {}).items():
                        if srow.get("status") != "ok":
                            results["errors"][f"regional:{sid}"] = str(srow.get("error") or "failed")[:120]
                elif group == "ashare":
                    results["ashare_ttm_quotes"] = data
                    for err in data.get("errors") or []:
                        results["errors"][f"ashare:{err[:16]}"] = str(err)[:120]
            except Exception as exc:  # noqa: BLE001
                results["errors"][key] = f"{type(exc).__name__}: {str(exc)[:120]}"

    cboe_raw = results.pop("cboe_raw")
    results["vol_surface"] = cboe.compute_vol_surface_regime(cboe_raw)
    results[cboe.VIX_TERM_EVIDENCE] = cboe.vol_term_evidence(cboe_raw, cboe_receipts)
    return results


def build_bundle(
    root: Path = REPO_ROOT,
    *,
    include_live_providers: bool = False,
    timeout: int = 15,
) -> dict[str, Any]:
    """Assemble a compact, verified SSOT bundle for downstream analysis and models."""
    repo = root.resolve()
    with state_read_lock(repo):
        gold = read_json(repo / "gold/data_snapshot.json")
        state = read_json(repo / "equity/state/market_state.json")
        channels = read_json(repo / "equity/state/multi_asset_channels.json")
        etfs = read_json(repo / "equity/state/etf_universe.json")
        dossiers = read_json(repo / "equity/state/deep_dossiers.json")
        policy = read_json(repo / "equity/state/policy_calendar.json")

    # Run CPU-bound panoramic + offline summaries outside state_read_lock with error isolation
    try:
        panoramic = ashare_valuation.evaluate_ashare_panoramic(repo, include_backtest=False)
    except Exception:  # noqa: BLE001
        panoramic = {}
    try:
        all_assets = global_all_assets.evaluate_global_all_assets(
            repo,
            ashare_panoramic=panoramic or None,
            include_backtest=False,
            include_live_fetch=False,
            parallel=True,
        )
    except Exception as exc:  # noqa: BLE001
        all_assets = {"errors": {"orchestrator": f"{type(exc).__name__}: {exc}"}}
    regional_off = regional_spillover.load_regional_spillovers_offline(repo)
    ashare_fun_off = ashare_fundamentals.load_ashare_fundamentals_offline(repo)

    edition_id = state.get("edition_id")
    as_of_date = str(edition_id or "")[:10] if edition_id else None
    parity_checks = {
        "edition_id_sync": (
            gold.get("edition_id")
            == state.get("edition_id")
            == channels.get("edition_id")
            == etfs.get("edition_id")
            == dossiers.get("edition_id")
            == policy.get("edition_id")
        ),
        "gold_lock_sync": (
            gold.get("new_buy_allowed")
            is (state.get("markets", {}).get("gold_mirror_readonly", {}).get("new_buy_allowed"))
        ),
    }

    markets_summary: dict[str, Any] = {}
    for mkey in ("a_share", "hk_stock", "us_stock"):
        m = state.get("markets", {}).get(mkey, {})
        idx = m.get("index_matrix") or []
        markets_summary[mkey] = {
            "score": m.get("score"),
            "lamp": m.get("lamp") or m.get("status_label"),
            "cap_pct": m.get("position_cap_pct"),
            "lead_index": idx[0] if idx else None,
            "index_count": len(idx),
        }

    bundle: dict[str, Any] = {
        "schema_version": 1,
        "generated_at_cst": now_cst_iso(),
        "edition_id": edition_id,
        "as_of_cst": state.get("as_of_cst"),
        "parity_checks": parity_checks,
        "gold": {
            "as_of_short": gold.get("as_of_short"),
            "tier_code": gold.get("tier_code"),
            "new_buy_allowed": gold.get("new_buy_allowed"),
            "tier1_passed": gold.get("tier1_passed"),
            "tier1_total": gold.get("tier1_total"),
            "spot_gold_ny_close_usd": safe_float(gold.get("spot_gold_ny_close_usd")),
            "us10y_pct": safe_float(gold.get("us10y_pct")),
            "dfii10_live_pct": safe_float(gold.get("dfii10_live_pct")),
            "dxy": safe_float(gold.get("dxy")),
            "vix_close": safe_float(gold.get("vix_close")),
            "vix_quote_status": snapshot_vix_status(gold),
        },
        "markets": markets_summary,
        "cross_market_linkages": state.get("cross_market_linkages", {}),
        "inventory_counts": {
            "channels": len(channels.get("channels", [])),
            "etfs": len(etfs.get("etfs", [])),
            "stocks": len(dossiers.get("dossiers", dossiers.get("stocks", []))),
            "policy_briefs": len(policy.get("policy_briefs", [])),
            "upcoming_events": len(policy.get("events", policy.get("upcoming_events", []))),
        },
        "ashare_global_causal_summary": {
            "coverage": panoramic.get("coverage"),
            "active_top_factors": [
                {
                    "node_id": n["node_id"],
                    "ring_short_zh": n["ring_short_zh"],
                    "name_zh": n["name_zh"],
                    "saturated_intensity": n["saturated_intensity"],
                    "vol_only_intensity": n["vol_only_intensity"],
                }
                for n in (panoramic.get("active_factor_radar") or [])[:12]
            ],
            "indices_12_compact": [
                {
                    "code": x["code"],
                    "name": x["name"],
                    "base_mispricing_pct": x["base_mispricing_pct"],
                    "liquidity_val_adj_pct": x["liquidity_val_adj_pct"],
                    "news_spillover_val_adj_pct": x["news_spillover_val_adj_pct"],
                    "adjusted_mispricing_pct": x["adjusted_mispricing_pct"],
                    "adjusted_status_zh": x["adjusted_status_zh"],
                }
                for x in (panoramic.get("indices_12") or [])
            ],
            "regional_spillovers_offline_count": regional_off.get("ok_count"),
            "ashare_fundamentals_offline": {
                "count": ashare_fun_off.get("count"),
                "with_annual_pe": ashare_fun_off.get("with_annual_pe"),
                "with_q3_ni_yoy": ashare_fun_off.get("with_q3_ni_yoy"),
            },
        },
        "global_all_assets_causal_summary": {
            "universe_counts": all_assets.get("universe_counts"),
            "global_compliance_audit": all_assets.get("global_compliance_audit"),
            "cross_asset_scoreboard": all_assets.get("cross_asset_scoreboard"),
            "channels_12_compact": [
                {
                    "channel_id": cid,
                    "name_zh": row.get("name_zh"),
                    "score": row.get("score"),
                    "lamp": row.get("lamp"),
                    "eligible": row.get("eligible"),
                }
                for cid, row in ((all_assets.get("channel_scores_12") or {}).get("channels") or {}).items()
                if isinstance(row, dict)
            ],
            "errors": all_assets.get("errors"),
        },
    }

    if include_live_providers:
        a_codes = list((ashare_fun_off.get("records") or {}).keys())
        bundle["live_providers"] = _fetch_live_providers(
            trade_date=as_of_date, ashare_codes=a_codes, timeout=timeout
        )

    return bundle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--live", action="store_true", help="Fetch live zero-key FRED/FiscalData/LBMA/Cboe/CFFEX/ECB feeds.")
    focus = parser.add_mutually_exclusive_group()
    focus.add_argument("--ecb-usdjpy", action="store_true", help="Print only exact ECB 3-day USD/JPY proof JSON for market_state.json.")
    focus.add_argument("--cboe-vol-term", action="store_true", help="Print only the official VIX/VIX3M close pair and actual source receipts.")
    parser.add_argument("--cutoff", type=str, default=None, help="Optional ISO cutoff timestamp with offset for --ecb-usdjpy.")
    parser.add_argument("--timeout", type=int, default=15)
    parser.add_argument("--out", type=Path, default=None, help="Optional file path to write JSON bundle.")
    args = parser.parse_args(argv)
    if args.ecb_usdjpy:
        payload, receipt = fetch_ecb_usdjpy_3d_evidence(args.cutoff, timeout=args.timeout)
        bundle: dict[str, Any] = {**payload, "receipt": receipt}
    elif args.cboe_vol_term:
        bundle = {cboe.VIX_TERM_EVIDENCE: fetch_cboe_vol_term_evidence(timeout=args.timeout)}
    else:
        bundle = build_bundle(args.root, include_live_providers=args.live, timeout=args.timeout)
    text = canonical_dumps(bundle, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
