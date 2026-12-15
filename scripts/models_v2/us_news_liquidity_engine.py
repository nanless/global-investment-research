"""US Equities & Cross-Border US ETFs Open-World News, SEC Filings & Liquidity Engine.

Converts ALL live structured & unstructured repository SSOT streams into auditable, deduplicated,
strictly causal 5-Ring US Factor Graph impulses (zero third-party dependencies):
  1. Quantitative US rates, real yields (`DFII10`), Fed net liquidity plumbing (`FedAssets - TGA - RRP`,
     Reserves < $3T, SRF, SOFR-IORB), 7Y UST auction tail, HY/CCC OAS & private-credit CDS (`CoreWeave`),
     Cboe vol-surface regime (`cboe.compute_vol_surface_regime` + UX1/UX2 backwardation + SKEW + MOVE),
     macro growth/PCE inflation, DXY/USDJPY BoJ carry unwind, WTI/Brent/TTF energy, Gold Red-Light
     Compliance Mutex (zero phantom FV hit), and BTC read-only liquidity thermometer (`银发〔2026〕42号`).
     Uses a midpoint range parser for Chinese probability/range strings like `'93%–94.5%（预测合约参考）'`.
  2. Bilingual policy briefs & upcoming 14-day US catalyst calendar (`policy_calendar.json`: 19 briefs +
     40 events). Upcoming un-released scheduled catalysts (FOMC 12/10, NFP 12/04, NVDA 12/03, BCRED 12/02,
     Shutdown 12/12, Part 850/851 12/07, Nov CPI 12/10) emit `vol_only=True` cone widening with ZERO
     directional hallucination; elapsed calendar placeholders (`age_days > 0`) are dropped.
  3. Live SEC EDGAR filings (`edition_disclosures/<edition>/latest.json`, keyed `us-stock:TICKER`):
     strictly filters routine bank structured notes (`424B2`/`FWP`, e.g., JPM 8x 424B2) as ZERO noise,
     keeps non-noise index entries for editorial verification; reviewed facts enter through policy events.
  4. US/UCITS/QDII/HKEX ETF inventory with comparable price/NAV or indicative-value evidence
     (`edition_inventory` + `etf_universe.json` + `klines/etfs_crossborder.json` + `klines/core.json`).
"""

from __future__ import annotations

from datetime import date, timedelta
import gzip
import json
import math
from pathlib import Path
import re
from typing import Any

if __package__ and "." in __package__:
    from ..market_risk_cards import _fx_three_day_change
    from ..gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from ..gir_core.json_io import sha256_json
    from ..gir_core.treasury_curve import treasury_curve_spreads
    from ..gir_core.observations import _timestamp
    from ..providers import cboe
    from ..providers.us_fundamentals import classify_sec_form
else:  # pragma: no cover - script-dir top-level import
    from market_risk_cards import _fx_three_day_change
    from gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from gir_core.json_io import sha256_json
    from gir_core.treasury_curve import treasury_curve_spreads
    from gir_core.observations import _timestamp
    from providers import cboe
    from providers.us_fundamentals import classify_sec_form
if "." in __package__:
    from ..gir_core.events import (
        INACTIVE_STATES, NON_DIRECTIONAL_STATES, news_status, policy_news,
        require_nonhistorical_override, source_document_url, visible_disclosures,
    )
else:
    from gir_core.events import (
        INACTIVE_STATES, NON_DIRECTIONAL_STATES, news_status, policy_news,
        require_nonhistorical_override, source_document_url, visible_disclosures,
    )
from .us_factor_graph import (
    US_ETF_PROFILES,
    US_FACTOR_NODES,
    US_RINGS,
    saturate_intensity,
    time_decay,
)
from .etf_inventory_helper import load_enriched_etf_inventory
from .equity_financial_evidence import FINANCIAL_RELEASES
from .non_equity_macro_evidence import dated_macro_anchors
from .news_liquidity_engine import (
    equity_news_document, equity_news_in_scope, load_equity_model_shard, one_equity_shock_per_document,
    upcoming_equity_events, verified_news_by_revision, visible_etf_premium,
)

# Map each onshore US QDII ETF code to its underlying index in klines/core.json for T-0 synthetic IOPV
_QDII_UNDERLYING_KID: dict[str, str] = {
    "513500": "idx_SPX",
    "513650": "idx_SPX",
    "513850": "idx_SPX",
    "513400": "idx_DJI",
    "159501": "idx_NDX",
    "159696": "idx_NDX",
    "513100": "idx_NDX",
    "513300": "idx_NDX",
    "159632": "idx_NDX",
    "159941": "idx_NDX",
    "159509": "idx_NDX",
}


def parse_cn_range_midpoint(val: Any) -> float | None:
    """Parse plain numbers OR Chinese range/annotated strings into a clean float midpoint.

    Examples:
      - `93.75` -> `93.75`
      - `'93%–94.5%（预测合约参考）'` -> `93.75`
      - `'76%–80%（市场定价参考）'` -> `78.0`
      - `'+81 基点（11/27 两年美债 4.69%...）'` -> `81.0`
      - `'1,314–1,534bp'` -> `1424.0`
    """
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    if not isinstance(val, str):
        return None

    text = val.strip().replace(",", "").replace("＋", "+").replace("－", "-")
    if not text or text in ("--", "None", "nan", "N/A"):
        return None

    # L1: Strip ISO dates (YYYY-MM-DD) & Chinese dates before parsing ranges/numbers!
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", text)
    text = re.sub(r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日?", " ", text)

    # First strip parenthetical annotations (Chinese or ASCII) so dates inside parens don't confuse parser
    head = re.split(r"[（(]", text, maxsplit=1)[0].strip() or text

    # Range pattern: "93%–94.5%" / "80-86%" / "1314~1534bp" / "76至80"
    m_rng = re.search(
        r"([+-]?\d+(?:\.\d+)?)\s*%?\s*(?:[–—~至]|-(?=\d))\s*([+-]?\d+(?:\.\d+)?)\s*%?",
        head,
    )
    if m_rng:
        try:
            lo = float(m_rng.group(1))
            hi = float(m_rng.group(2))
            if math.isfinite(lo) and math.isfinite(hi):
                return round(0.5 * (lo + hi), 4)
        except ValueError:
            pass

    # Single leading/embedded number
    m_one = re.search(r"([+-]?\d+(?:\.\d+)?)", head)
    if m_one:
        try:
            v = float(m_one.group(1))
            return v if math.isfinite(v) else None
        except ValueError:
            pass
    return None


def _safe_float(val: Any) -> float | None:
    return parse_cn_range_midpoint(val)


def _first_valid(*vals: float | None) -> float | None:
    for v in vals:
        if v is not None:
            return v
    return None


def _parse_iso_date(raw: Any, fallback: date) -> date:
    if not raw:
        return fallback
    text = str(raw).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return fallback


def _series_closes(series: dict[str, Any], kid: str) -> list[tuple[str, float]]:
    bars = (series.get(kid) or {}).get("bars") or []
    out: list[tuple[str, float]] = []
    for b in bars:
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and math.isfinite(b[4]):
            out.append((str(b[0]), float(b[4])))
    return out


def _series_return_pct(series: dict[str, Any], kid: str, lookback: int) -> float | None:
    pts = [v for _, v in _series_closes(series, kid) if v > 0]
    if len(pts) <= lookback:
        return None
    base = pts[-(lookback + 1)]
    return (pts[-1] / base - 1.0) * 100.0 if base > 0 else None


def _series_diff(series: dict[str, Any], kid: str, lookback: int) -> float | None:
    pts = [v for _, v in _series_closes(series, kid)]
    if len(pts) <= lookback:
        return None
    return pts[-1] - pts[-(lookback + 1)]


def _series_last(series: dict[str, Any], kid: str) -> float | None:
    pts = _series_closes(series, kid)
    return pts[-1][1] if pts else None


def _series_close_on_or_before(series: dict[str, Any], kid: str, target_date: str) -> tuple[str | None, float | None]:
    """Return `(date, close)` for the latest session `<= target_date`."""
    pts = _series_closes(series, kid)
    best_d: str | None = None
    best_v: float | None = None
    for d, v in pts:
        if d <= target_date and v > 0:
            best_d, best_v = d, v
        elif d > target_date:
            break
    return best_d, best_v


_VOL_REGIME_ZH: dict[str, str] = {
    "acute_backwardation_stress": "急性倒挂恐慌压力",
    "elevated_backwardation_caution": "期限倒挂偏高警戒",
    "elevated_caution": "偏高波动警戒",
    "calm_contango": "温和正挂常态",
    "unknown": "波动状态待核",
}


def _read_cas_latest(folder: Path) -> dict[str, Any] | None:
    latest = folder / "latest.json"
    if not latest.exists():
        return None
    try:
        ptr = json.loads(latest.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(ptr, dict):
        return None
    sha = ptr.get("sha256")
    if not sha:
        return ptr
    for ext in (".json", ".json.gz"):
        cand = folder / f"{sha}{ext}"
        if cand.exists():
            if ext == ".json.gz":
                return json.loads(gzip.decompress(cand.read_bytes()).decode("utf-8"))
            return json.loads(cand.read_text(encoding="utf-8"))
    return None


def compute_us_vol_surface_state(
    gold_snapshot: dict[str, Any],
    core_klines: dict[str, Any],
    *,
    cutoff_cst: str | None = None,
    calendar_overrides: list[dict] | None = None,
) -> dict[str, Any]:
    """Compute Cboe volatility surface regime via `providers.cboe.compute_vol_surface_regime` + futures curve."""
    series = core_klines.get("series") or {}
    vix_pts = _series_closes(series, "idx_VIX")
    as_of_vix = vix_pts[-1][0] if vix_pts else str(gold_snapshot.get("vix_10d_window_end") or "")
    vix_spot = _first_valid(_safe_float(gold_snapshot.get("vix_close")), vix_pts[-1][1] if vix_pts else None)

    ux1 = _safe_float(gold_snapshot.get("vix_ux1_settle"))
    ux2 = _safe_float(gold_snapshot.get("vix_ux2_settle"))
    skew = _safe_float(gold_snapshot.get("vix_skew_close"))
    move = _safe_float(gold_snapshot.get("move_index_close"))
    vix_10d_peak = _safe_float(gold_snapshot.get("vix_10d_peak_close"))
    vix_10d_peak_intraday = _safe_float(gold_snapshot.get("vix_10d_peak_intraday"))

    # The cash-index term structure and futures curve retain separate instruments.
    series_map: dict[str, list[tuple[str, float]]] = {}
    term_evidence = cboe.snapshot_vol_term_evidence(
        gold_snapshot, cutoff_cst=cutoff_cst, calendar_overrides=calendar_overrides,
    )
    if term_evidence:
        as_of_vix = term_evidence["observation_date"]
        series_map = {symbol: [(as_of_vix, term_evidence[symbol.lower()]["close"])]
                      for symbol in cboe.VOL_TERM_SYMBOLS}
    elif vix_pts:
        series_map["VIX"] = vix_pts
    elif vix_spot is not None:
        series_map["VIX"] = [(as_of_vix or "latest", vix_spot)]
    if skew is not None:
        series_map["SKEW"] = [(as_of_vix or "latest", skew)]
    base_regime = cboe.compute_vol_surface_regime(series_map)
    ux1_minus_ux2 = round(ux1 - ux2, 4) if (ux1 is not None and ux2 is not None) else None
    futures_backwardation = bool(ux1 is not None and ux2 is not None and ux1 > ux2)
    spot_over_ux1 = round(vix_spot / ux1, 4) if (vix_spot is not None and ux1 and ux1 > 0) else None
    backwardation = bool(base_regime.get("backwardation") or futures_backwardation or (spot_over_ux1 is not None and spot_over_ux1 > 1.02))

    # Refine regime label with futures backwardation & SKEW > 145
    regime = str(base_regime.get("regime") or "unknown")
    if vix_spot is not None:
        if vix_spot >= 30.0 or (futures_backwardation and vix_spot >= 26.0):
            regime = "acute_backwardation_stress"
        elif vix_spot >= 22.0 or futures_backwardation or (skew is not None and skew >= 145.0):
            regime = "elevated_backwardation_caution" if futures_backwardation else "elevated_caution"
        else:
            regime = "calm_contango"

    return {
        **base_regime,
        "vix": vix_spot,
        "ux1_settle": ux1,
        "ux2_settle": ux2,
        "ux1_minus_ux2": ux1_minus_ux2,
        "spot_to_ux1": spot_over_ux1,
        "futures_backwardation": futures_backwardation,
        "backwardation": backwardation,
        "skew": skew,
        "move_index": move,
        "vix_10d_peak_close": vix_10d_peak,
        "vix_10d_peak_intraday": vix_10d_peak_intraday,
        "crisis_brake_threshold": 30.0,
        "regime": regime,
        "regime_zh": _VOL_REGIME_ZH.get(regime, "偏高波动警戒"),
    }


BEA_EVIDENCE_PATH = Path("equity/state/us_bea_release_evidence.json")
# Canonical digest of the reviewed facts transcribed from the two authenticated
# BEA responses identified by their independent byte digests in the packet.
_BEA_REVIEWED_SHA256 = "d54b6e2e5634ef37875dd114c381d470534444871209ff09b6c449fc11d6cca1"


def _reviewed_bea_values(evidence, cutoff):
    stop = _timestamp(cutoff)
    if stop is None or not isinstance(evidence, dict):
        return {}
    try:
        if sha256_json(evidence, newline=False) != _BEA_REVIEWED_SHA256:
            return {}
    except (TypeError, ValueError):
        return {}
    values = {}
    for record in evidence["records"]:
        age_limit = 140 if "us_q3_gdp_2nd_pct" in record["values"] else 75
        if (
            _timestamp(record["published_at"]) <= _timestamp(record["received_at"]) <= stop
            and stop.date() - date.fromisoformat(record["observation_date"]) <= timedelta(days=age_limit)
        ):
            values.update(record["values"])
    return values


def extract_us_quant_signals(
    market_state: dict[str, Any],
    gold_snapshot: dict[str, Any],
    core_klines: dict[str, Any],
    as_of_date: date,
    *,
    legacy_valuation_inputs: bool = False,
    bea_evidence: dict[str, Any] | None = None,
    root: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Deterministically extract quantitative US rates, liquidity, credit, vol & spillover shocks."""
    shocks: list[dict[str, Any]] = []
    markets = market_state.get("markets") or {}
    us_mkt = markets.get("us_stock") or {}
    linkages = market_state.get("cross_market_linkages") or {}
    rates_fx = linkages.get("rates_fx_chain") or {}
    rates_core = (market_state.get("rates_bonds_core") or {}).get("us_rates") or {}
    series = core_klines.get("series") or {}

    def _emit(
        node_id: str,
        intensity: float,
        source_id: str,
        title_zh: str,
        detail_zh: str,
        dedup_bucket: str,
    ) -> None:
        if abs(intensity) < 0.05:
            return
        shocks.append(
            {
                "node_id": node_id,
                "intensity": round(intensity, 3),
                "source_type": "quant_us_market",
                "source_id": source_id,
                "title_zh": title_zh,
                "detail_zh": detail_zh,
                "dedup_bucket": dedup_bucket,
                "age_days": 0.0,
                "vol_only": False,
            }
        )

    # 1. Ring 1: Fed Policy & Real Rate Path (DFII10, US2Y-EFFR, Dec FOMC hike probability midpoint!)
    us2y = _first_valid(_safe_float(rates_fx.get("us2y_pct")), _safe_float(gold_snapshot.get("us2y_pct")), _series_last(series, "rate_US2Y"))
    us10y = _first_valid(_safe_float(rates_fx.get("us10y_pct")), _safe_float(gold_snapshot.get("us10y_pct")), _series_last(series, "rate_US10Y"))
    us30y = _first_valid(_safe_float(rates_fx.get("us30y_pct")), _safe_float(gold_snapshot.get("us30y_pct")), _series_last(series, "rate_US30Y"))
    dfii10 = _first_valid(
        _safe_float(rates_fx.get("dfii10_pct")),
        _safe_float(gold_snapshot.get("dfii10_live_pct")),
        _safe_float(gold_snapshot.get("dfii10_fred_official_pct")),
        _series_last(series, "rate_DFII10"),
    )
    t10yie = _first_valid(_safe_float(rates_fx.get("t10yie_fred_pct")), _safe_float(gold_snapshot.get("t10yie_live_pct")))
    effr = _first_valid(_safe_float(rates_fx.get("effr_pct")), _safe_float(gold_snapshot.get("effr_pct")))
    sofr = _first_valid(_safe_float(rates_fx.get("sofr_pct")), _safe_float(gold_snapshot.get("sofr_pct")))
    sofr_iorb_bp = _safe_float(gold_snapshot.get("sofr_iorb_bp"))

    curve = treasury_curve_spreads(market_state, gold_snapshot)
    spread_2y_effr_bp = curve["spread_2y_effr_bp"]
    dfii10_20d_chg = _series_diff(series, "rate_DFII10", 20)
    us10y_20d_chg = _series_diff(series, "rate_US10Y", 20)

    # Use observed rate changes. The legacy odds lack a contract, observation and receipt time per value.
    rate_stress = 0.0
    rate_notes: list[str] = []
    if dfii10_20d_chg is not None and abs(dfii10_20d_chg) >= 0.03:
        rate_stress += max(-0.45, min(0.50, dfii10_20d_chg / 0.35))
        rate_notes.append(f"DFII10近20日 {dfii10_20d_chg:+.2f}pct")
    if us10y_20d_chg is not None and abs(us10y_20d_chg) >= 0.04:
        rate_stress += max(-0.35, min(0.35, us10y_20d_chg / 0.45))
        rate_notes.append(f"10Y美债近20日 {us10y_20d_chg:+.2f}pct")
    if spread_2y_effr_bp is not None:
        # Marginal hawkish hike pricing vs neutral flat curve
        rate_stress += max(-0.40, min(0.45, (spread_2y_effr_bp - 25.0) / 140.0))
        rate_notes.append(f"2Y-EFFR利差 {spread_2y_effr_bp:+.0f}bp")
    if dfii10 is not None and dfii10 > 2.55:
        # Modest extreme-tail regime surcharge only when DFII10 exceeds 20Y stress threshold (2.55%)
        rate_stress += min(0.25, (dfii10 - 2.55) / 1.00)
        rate_notes.append(f"DFII10高位尾险 {dfii10:.2f}%")
    _emit(
        "US_FED_REAL_RATE_PATH",
        max(-0.90, min(0.95, rate_stress * 0.72)),
        "quant:us_fed_real_rate",
        "美国国债及实际利率变化",
        "，".join(rate_notes),
        "us_fed_rates",
    )

    # 2. Ring 1: Curve Term Premium (30Y-2Y steepening + MOVE)
    # Compute changes on common sessions too. One missing observation must not shift one leg.
    long_rates = dict(_series_closes(series, "rate_US30Y"))
    short_rates = dict(_series_closes(series, "rate_US2Y"))
    common = sorted(long_rates.keys() & short_rates.keys())
    steepen_20d = None
    if len(common) >= 21:
        first, last = common[-21], common[-1]
        steepen_20d = (long_rates[last] - short_rates[last]) - (long_rates[first] - short_rates[first])
    move_idx = _safe_float(gold_snapshot.get("move_index_close"))

    tp_stress = 0.0
    tp_notes: list[str] = []
    if steepen_20d is not None and abs(steepen_20d) >= 0.03:
        tp_stress += max(-0.35, min(0.45, steepen_20d / 0.30))
        tp_notes.append(f"30Y-2Y近20日 {steepen_20d * 100.0:+.0f}bp")
    if us30y is not None and us30y >= 5.00:
        tp_stress += min(0.25, (us30y - 5.00) / 1.20)
        tp_notes.append(f"30Y美债 {us30y:.2f}%")
    if move_idx is not None and move_idx >= 90.0:
        tp_stress += min(0.30, (move_idx - 88.0) / 45.0)
        tp_notes.append(f"债市波动MOVE {move_idx:.1f}")
    _emit(
        "US_CURVE_TERM_PREMIUM",
        max(-0.65, min(0.75, tp_stress)),
        "quant:us_term_premium",
        f"长端期限溢价与曲线陡峭（30Y {us30y or 0.0:.2f}% / MOVE {move_idx or 0.0:.1f}）",
        "，".join(tp_notes),
        "us_term_premium",
    )

    # 3. Ring 1: USD Net Liquidity Plumbing (Reserves < $3T, TGA, ON RRP exhausted, SRF, SOFR-IORB)
    fed_assets_b = _safe_float(gold_snapshot.get("fed_total_assets_usd_b"))
    reserves_b = _safe_float(gold_snapshot.get("fed_reserves_wed_usd_b"))
    tga_b = _safe_float(gold_snapshot.get("tga_usd_b"))
    on_rrp_m = _safe_float(gold_snapshot.get("on_rrp_usd_m"))
    on_rrp_b = (on_rrp_m / 1000.0) if on_rrp_m is not None else None
    srf_b = _first_valid(_safe_float(gold_snapshot.get("srf_usd_b")), _safe_float(rates_core.get("srf_usd_b")))
    net_liq_b = (
        round(fed_assets_b - (tga_b or 0.0) - (on_rrp_b or 0.0), 2)
        if fed_assets_b is not None
        else None
    )

    plumb_stress = 0.0
    plumb_notes: list[str] = []
    if reserves_b is not None and reserves_b < 3050.0:
        plumb_stress += min(0.35, (3050.0 - reserves_b) / 380.0)
        plumb_notes.append(f"准备金 ${reserves_b:.1f}B(<$3T底线)")
    if on_rrp_b is not None and on_rrp_b < 50.0:
        plumb_stress += min(0.20, (50.0 - on_rrp_b) / 250.0)
        plumb_notes.append(f"ON RRP耗尽 ${on_rrp_b:.2f}B")
    if srf_b is not None and srf_b >= 10.0:
        plumb_stress += min(0.30, srf_b / 80.0)
        plumb_notes.append(f"SRF放量 ${srf_b:.2f}B")
    if tga_b is not None and tga_b >= 800.0:
        plumb_stress += min(0.20, (tga_b - 750.0) / 850.0)
        plumb_notes.append(f"TGA高位 ${tga_b:.1f}B")
    if sofr_iorb_bp is not None and sofr_iorb_bp >= 5.0:
        plumb_stress += min(0.20, (sofr_iorb_bp - 3.0) / 25.0)
        plumb_notes.append(f"SOFR-IORB +{sofr_iorb_bp:.0f}bp")
    elif sofr is not None and effr is not None and (sofr - effr) * 100.0 >= 5.0:
        gap = (sofr - effr) * 100.0
        plumb_stress += min(0.20, gap / 40.0)
        plumb_notes.append(f"SOFR-EFFR +{gap:.0f}bp")
    _emit(
        "US_NET_LIQUIDITY_PLUMBING",
        max(-0.55, min(0.85, plumb_stress)),
        "quant:us_net_liquidity",
        "美元银行准备金与货币市场管道吃紧",
        "，".join(plumb_notes),
        "us_net_liq",
    )

    # 4. Ring 1: Fiscal & UST Auction Stress (7Y tail >= 1bp, Indirects < 60%, BTC < 2.5)
    auct_tail = _safe_float(gold_snapshot.get("us_7y_auction_tail_bp"))
    auct_btc = _safe_float(gold_snapshot.get("us_7y_auction_btc"))
    auct_ind = _safe_float(gold_snapshot.get("us_7y_auction_indirects_pct"))
    fisc_stress = 0.0
    fisc_notes: list[str] = []
    if auct_tail is not None and auct_tail >= 0.8:
        fisc_stress += min(0.35, auct_tail / 3.0)
        fisc_notes.append(f"7Y美债拍卖尾部 +{auct_tail:.1f}bp")
    if auct_ind is not None and auct_ind < 62.0:
        fisc_stress += min(0.20, (65.0 - auct_ind) / 35.0)
        fisc_notes.append(f"海外间接买盘 {auct_ind:.1f}%")
    if auct_btc is not None and auct_btc < 2.50:
        fisc_stress += min(0.15, (2.55 - auct_btc) / 0.80)
        fisc_notes.append(f"认购倍数 {auct_btc:.2f}")
    _emit(
        "US_FISCAL_AUCTION_SHUTDOWN",
        max(-0.40, min(0.60, fisc_stress)),
        "quant:us_ust_auction",
        "长端美债拍卖承接偏弱",
        "，".join(fisc_notes),
        "us_fiscal_auction",
    )

    # 5. Ring 2: HY / CCC / Private Credit & AI Debt CDS (SOLE live carrier — zero duplicate base haircut!)
    hy_oas = _safe_float(gold_snapshot.get("hy_oas_bp"))
    ccc_oas = _safe_float(gold_snapshot.get("ccc_oas_bp"))
    cw_cds = _safe_float(gold_snapshot.get("coreweave_cds_bp"))
    pc_stress = 0.0
    pc_notes: list[str] = []
    if hy_oas is not None:
        pc_stress += max(-0.25, min(0.35, (hy_oas - 330.0) / 300.0))
        pc_notes.append(f"HY OAS {hy_oas:.0f}bp")
    if ccc_oas is not None and ccc_oas >= 900.0:
        pc_stress += min(0.55, (ccc_oas - 850.0) / 1000.0)
        pc_notes.append(f"CCC OAS {ccc_oas:.0f}bp(尾部信用分化)")
    if cw_cds is not None and cw_cds >= 500.0:
        pc_stress += min(0.45, (cw_cds - 400.0) / 1800.0)
        pc_notes.append(f"CoreWeave CDS {cw_cds:.0f}bp")
    _emit(
        "US_HY_CCC_PRIVATE_CREDIT",
        max(-0.40, min(1.05, pc_stress)),
        "quant:us_private_credit",
        "美高收益CCC利差飙升与私募AI算力信用承压",
        "，".join(pc_notes),
        "us_private_credit",
    )

    # 6. Ring 2: Cboe Vol Surface & Gamma Structure
    vol_surface = compute_us_vol_surface_state(
        gold_snapshot, core_klines, cutoff_cst=market_state.get("as_of_cst"),
        calendar_overrides=market_state.get("calendar_overrides"),
    )
    vix = vol_surface.get("vix")
    vol_stress = 0.0
    vol_notes: list[str] = []
    if vix is not None:
        if vix >= 20.0:
            vol_stress += min(0.55, (vix - 18.0) / 18.0)
        elif vix <= 14.5:
            vol_stress -= 0.25
        vol_notes.append(f"VIX {vix:.2f}")
    if vol_surface.get("futures_backwardation"):
        vol_stress += 0.30
        vol_notes.append(f"期限结构倒挂 UX1 {vol_surface['ux1_settle']:.2f} > UX2 {vol_surface['ux2_settle']:.2f}")
    if vol_surface.get("skew") is not None and float(vol_surface["skew"]) >= 143.0:
        vol_stress += min(0.25, (float(vol_surface["skew"]) - 138.0) / 30.0)
        vol_notes.append(f"SKEW {vol_surface['skew']:.1f}")
    _emit(
        "US_VOL_GAMMA_STRUCTURE",
        max(-0.45, min(0.95, vol_stress)),
        "quant:cboe_vol_surface",
        f"Cboe波动率曲面状态（{vol_surface['regime_zh']}）",
        "，".join(vol_notes),
        "us_vol_surface",
    )

    # 7. Ring 2: Corporate Buyback Window (calendar-aware: open Nov 1..Dec 12; Q4 blackout Dec 13..Jan 18)
    mmdd = (as_of_date.month, as_of_date.day)
    in_blackout = (
        (12, 13) <= mmdd <= (12, 31)
        or (1, 1) <= mmdd <= (1, 18)
        or (3, 18) <= mmdd <= (4, 18)
        or (6, 18) <= mmdd <= (7, 18)
        or (9, 18) <= mmdd <= (10, 18)
    )
    _emit(
        "US_BUYBACK_FLOW_WINDOW",
        -0.30 if in_blackout else 0.30,
        "quant:us_buyback_calendar",
        "美股企业回购静默期" if in_blackout else "美股企业回购开放窗（12月中旬进入Q4静默期前）",
        "财报前静默期暂停企业回购被动买盘" if in_blackout else "开放窗内大盘权重具回购缓冲，但受AI资本开支挤占",
        "us_buyback",
    )

    # 8. Ring 2: Breadth & Concentration (RSP/SPX 20d relative return & SOX/SPX overshoot)
    spx_20d = _series_return_pct(series, "idx_SPX", 20)
    rsp_20d = _series_return_pct(series, "idx_SPXEW", 20)
    ndx_20d = _series_return_pct(series, "idx_NDX", 20)
    sox_20d = _series_return_pct(series, "idx_SOX", 20)
    rsp_rel_20d = round(rsp_20d - spx_20d, 2) if (rsp_20d is not None and spx_20d is not None) else None
    if rsp_rel_20d is not None and abs(rsp_rel_20d) >= 1.0:
        conc_i = max(-0.65, min(0.75, -rsp_rel_20d / 4.5))
        _emit(
            "US_BREADTH_CONCENTRATION",
            conc_i,
            "quant:rsp_spx_breadth",
            f"标普等权相对标普500近20日偏离 {rsp_rel_20d:+.2f}%",
            f"RSP 20日 {rsp_20d:+.2f}% vs SPX {spx_20d:+.2f}%（负值代表头部集中拥挤）",
            "us_breadth",
        )

    # 9. Ring 3: Macro Growth & Labor (Q3 GDP + Initial Claims)
    cutoff = market_state.get("as_of_cst")
    snapshot_at = gold_snapshot_time(gold_snapshot, edition=market_state.get("edition_id"), cutoff=cutoff)
    macro_anchors = dated_macro_anchors(gold_snapshot, cutoff) if snapshot_at is not None else {}
    claims_k = macro_anchors.get("us_initial_claims_k", {}).get("value")
    bea_values = gold_snapshot if legacy_valuation_inputs else _reviewed_bea_values(bea_evidence, cutoff)
    gdp_q3 = _safe_float(bea_values.get("us_q3_gdp_2nd_pct"))
    growth_i = 0.0
    g_notes: list[str] = []
    if gdp_q3 is not None:
        growth_i += max(-0.65, min(0.65, (gdp_q3 - 2.0) / 3.8))
        g_notes.append(f"Q3 GDP二修 +{gdp_q3:.1f}%")
    if claims_k is not None:
        growth_i += max(-0.55, min(0.50, (235.0 - claims_k) / 100.0))
        g_notes.append(f"初请失业金 {claims_k:.0f}k")
    _emit(
        "US_MACRO_GROWTH_LABOR",
        max(-0.85, min(0.85, growth_i * 0.70)),
        "quant:us_growth_labor",
        "美国实体增长与就业数据维持韧性" if legacy_valuation_inputs else "美国实体增长与就业",
        "，".join(g_notes),
        "us_growth",
    )

    # 10. Ring 3: Inflation Stickiness (Oct Core PCE YoY / MoM + T10YIE)
    core_pce_yoy = _safe_float(bea_values.get("us_core_pce_oct_yoy_pct"))
    core_pce_mom = _safe_float(bea_values.get("us_core_pce_oct_mom_pct"))
    inf_i = 0.0
    inf_notes: list[str] = []
    if core_pce_yoy is not None:
        inf_i += max(-0.45, min(0.55, (core_pce_yoy - 2.4) / 1.7))
        inf_notes.append(f"10月核心PCE同比 +{core_pce_yoy:.1f}%")
    if core_pce_mom is not None and core_pce_mom >= 0.25:
        inf_i += min(0.20, (core_pce_mom - 0.20) / 0.45)
        inf_notes.append(f"环比 +{core_pce_mom:.1f}%")
    if t10yie is not None and t10yie >= 2.30:
        inf_i += min(0.20, (t10yie - 2.25) / 0.60)
        inf_notes.append(f"10Y盈亏平衡通胀 {t10yie:.2f}%")
    _emit(
        "US_INFLATION_STICKINESS",
        max(-0.55, min(0.75, inf_i)),
        "quant:us_core_pce",
        (f"美国核心PCE粘性偏高（同比 +{core_pce_yoy or 0.0:.1f}%）" if legacy_valuation_inputs
         else f"美国核心PCE同比 {core_pce_yoy:+.1f}%" if core_pce_yoy is not None else "美国通胀预期观察"),
        "，".join(inf_notes),
        "us_inflation",
    )

    # 11. Ring 3: Housing / CRE Credit Stress (C4: marginal 20d tightening + modest >7% lock-in tail, no level double-count!)
    est_mortgage_30y = round(us10y + 2.15, 2) if us10y is not None else None
    h_i = 0.0
    if us10y_20d_chg is not None and us10y_20d_chg > 0.05:
        h_i += min(0.30, us10y_20d_chg / 0.45)
    if est_mortgage_30y is not None and est_mortgage_30y >= 6.90:
        h_i += min(0.25, (est_mortgage_30y - 6.85) / 1.00)
    if h_i >= 0.05:
        _emit(
            "US_HOUSING_CRE_CREDIT",
            min(0.45, h_i),
            "quant:us_mortgage_cre",
            f"估算30Y按揭利率 ~{est_mortgage_30y or 0.0:.2f}%（高位锁死地产与CRE）",
            f"按揭利率边际趋紧与高位锁死压制家装与商业地产再融资",
            "us_housing_cre",
        )

    # 12. Ring 4: AI Capex / CoWoS Cycle (realized SOX + TWII 20d momentum)
    twii_20d = _series_return_pct(series, "idx_TWII", 20)
    if sox_20d is not None or twii_20d is not None:
        ai_i = 0.0
        ai_notes: list[str] = []
        if sox_20d is not None:
            ai_i += 0.60 * max(-0.75, min(0.75, sox_20d / 14.0))
            ai_notes.append(f"SOX 20日 {sox_20d:+.1f}%")
        if twii_20d is not None:
            ai_i += 0.40 * max(-0.75, min(0.75, twii_20d / 10.0))
            ai_notes.append(f"台股加权 20日 {twii_20d:+.1f}%")
        _emit(
            "US_AI_CAPEX_COWOS_CYCLE",
            ai_i,
            "quant:sox_twii_ai",
            "半导体SOX与台积电产业链景气动量",
            "，".join(ai_notes),
            "us_ai_capex",
        )

    # 13. Ring 5: Strong USD / DXY FX Translation Drag (primarily 20d marginal DXY move + mild level drag)
    dxy = _first_valid(_safe_float(rates_fx.get("dxy")), _safe_float(gold_snapshot.get("dxy")), _series_last(series, "fx_DXY"))
    dxy_20d = _series_return_pct(series, "fx_DXY", 20)
    if dxy is not None:
        dxy_i = max(-0.35, min(0.35, (dxy - 102.0) / 8.0))
        if dxy_20d is not None:
            dxy_i += max(-0.45, min(0.45, dxy_20d / 3.5))
        _emit(
            "GLOBAL_USD_DXY_FX_DRAG",
            max(-0.65, min(0.70, dxy_i)),
            "quant:dxy_fx",
            f"美元指数DXY {dxy:.2f}（20日 {dxy_20d or 0.0:+.2f}%）",
            "强势美元折算压制标普约40%海外营收（科技/材料/跨国消费最敏感）",
            "global_dxy",
        )

    # 14. Ring 5: BoJ Carry Unwind & TIC Selling
    usdjpy = _first_valid(_safe_float(rates_fx.get("usd_jpy")), _safe_float(gold_snapshot.get("usd_jpy")), _series_last(series, "fx_USDJPY"))
    usdjpy_3d, _ = _fx_three_day_change(linkages.get("crisis_correlation_brake") or {}, market_state.get("as_of_cst"))
    boj_i = 0.0
    boj_notes: list[str] = []
    if usdjpy_3d is not None and usdjpy_3d <= -1.5:
        boj_i += min(0.95, abs(usdjpy_3d) / 3.0)
        boj_notes.append(f"USD/JPY 3日急跌 {usdjpy_3d:.2f}%（套息平仓警报）")
    elif usdjpy is not None:
        boj_notes.append(f"USD/JPY {usdjpy:.2f}")
    _emit(
        "GLOBAL_BOJ_CARRY_TIC_SELL",
        max(-0.35, min(1.10, boj_i)),
        "quant:boj_carry",
        "日元急升与套息平仓风险监测",
        "，".join(boj_notes),
        "global_boj_carry",
    )

    # 15. Ring 5: Energy OPEC+ / WTI / Brent / TTF Gas
    wti = _first_valid(_safe_float(gold_snapshot.get("wti_settle_usd")), _series_last(series, "cmd_CL"))
    brent = _first_valid(_safe_float(gold_snapshot.get("brent_settle_usd")), _series_last(series, "cmd_OIL"))
    ttf_eur = _safe_float(gold_snapshot.get("ttf_gas_eur"))
    oil_20d = _series_return_pct(series, "cmd_OIL", 20)
    en_i = 0.0
    en_notes: list[str] = []
    if brent is not None:
        en_i += max(-0.55, min(0.65, (brent - 78.0) / 28.0))
        en_notes.append(f"布伦特 ${brent:.2f}")
    if wti is not None:
        en_notes.append(f"WTI ${wti:.2f}")
    if oil_20d is not None:
        en_i += max(-0.40, min(0.45, oil_20d / 16.0))
        en_notes.append(f"原油20日 {oil_20d:+.1f}%")
    if ttf_eur is not None and ttf_eur >= 55.0:
        en_i += min(0.25, (ttf_eur - 50.0) / 140.0)
        en_notes.append(f"欧洲TTF气价 €{ttf_eur:.1f}")
    _emit(
        "GLOBAL_ENERGY_OPEC_WTI",
        max(-0.80, min(0.95, en_i * 0.75)),
        "quant:energy_wti_brent",
        f"国际油气高位（布伦特 ${brent or 0.0:.2f} / WTI ${wti or 0.0:.2f}）",
        "，".join(en_notes),
        "global_energy",
    )

    # 16. Ring 5: Cross-Project Gold Red-Light Compliance Mutex (C1: clean Chinese copy, ZERO phantom FV hit!)
    gold_locked = not gold_buy_authorized(
        gold_snapshot, root=root, edition=market_state.get("edition_id"), cutoff=market_state.get("as_of_cst"),
    )
    if gold_locked:
        t1_pass = gold_snapshot.get("tier1_passed")
        t1_tot = gold_snapshot.get("tier1_total")
        gate_txt = f"{t1_pass}/{t1_tot}" if (t1_pass is not None and t1_tot is not None) else "未达标"
        _emit(
            "GLOBAL_GOLD_COPPER_MUTEX",
            1.0,
            "quant:gold_red_light_mutex",
            "黄金红灯合规互斥锁生效（GLD/GLDM/IAUM/GDX/IGLN/NEM/FCX禁开新仓）",
            f"黄金系统红灯防守期（核心门控 {gate_txt}，严格不虚扣公允估值）",
            "gold_mutex",
        )

    # 17. Ring 5: Crypto Read-Only Liquidity Thermometer (银发〔2026〕42号: 0% allocation; SOLE live BTC carrier!)
    btc = _first_valid(_safe_float(gold_snapshot.get("btc_usd")), _series_last(series, "crypto_BTC"))
    btc_20d = _series_return_pct(series, "crypto_BTC", 20)
    if btc is not None or btc_20d is not None:
        cr_i = 0.0
        if btc_20d is not None:
            cr_i += max(-0.65, min(0.95, -btc_20d / 18.0))
        if btc is not None and btc < 65000.0:
            cr_i += min(0.35, (65000.0 - btc) / 22000.0)
        _emit(
            "GLOBAL_CRYPTO_LIQ_THERMO",
            max(-0.70, min(1.10, cr_i)),
            "quant:btc_liq_thermo",
            f"BTC只读流动性温度计 ${btc or 0.0:,.0f}（20日 {btc_20d or 0.0:+.1f}%）",
            "依银发〔2026〕42号境内业务禁令本项目配置为0%，仅作美元投机流动性观测（映射MSTR/COIN）",
            "crypto_thermo",
        )

    usdcny = _first_valid(_safe_float(rates_fx.get("usd_cny_1630")), _safe_float(gold_snapshot.get("usd_cny_1630")), _series_last(series, "fx_USDCNY"))
    usdcny_20d = _series_return_pct(series, "fx_USDCNY", 20)

    quant_metrics = {
        "us_lamp": us_mkt.get("lamp"),
        "us_lamp_label": us_mkt.get("lamp_label"),
        "us_score": us_mkt.get("score_num"),
        "us_equity_cap_pct": us_mkt.get("equity_cap_pct"),
        "us_cash_tbill_pct": us_mkt.get("cash_tbill_pct"),
        "us_tech_new_cap_pct": us_mkt.get("tech_new_cap_pct"),
        "us2y_pct": us2y,
        "us10y_pct": us10y,
        "us30y_pct": us30y,
        **curve,
        "effr_pct": effr,
        "sofr_pct": sofr,
        "sofr_iorb_bp": sofr_iorb_bp,
        "dfii10_pct": dfii10,
        "t10yie_pct": t10yie,
        "fed_dec_hike_prob_pct": None,
        "ecb_dec_hike_prob_pct": None,
        "boe_dec_hike_prob_pct": None,
        "boj_dec_hike_prob_pct": None,
        "fed_total_assets_usd_b": fed_assets_b,
        "fed_reserves_usd_b": reserves_b,
        "tga_usd_b": tga_b,
        "on_rrp_usd_b": round(on_rrp_b, 3) if on_rrp_b is not None else None,
        "srf_usd_b": srf_b,
        "usd_net_liquidity_b": net_liq_b,
        "us_7y_auction_tail_bp": auct_tail,
        "us_7y_auction_btc": auct_btc,
        "us_7y_auction_indirects_pct": auct_ind,
        "move_index": move_idx,
        "hy_oas_bp": hy_oas,
        "ccc_oas_bp": ccc_oas,
        "coreweave_cds_bp": cw_cds,
        "vix_close": vix,
        "vix_regime": vol_surface["regime"],
        "vix_backwardation": vol_surface["backwardation"],
        "vix_skew": vol_surface.get("skew"),
        "rsp_minus_spx_20d_pct": rsp_rel_20d,
        "spx_20d_pct": round(spx_20d, 2) if spx_20d is not None else None,
        "ndx_20d_pct": round(ndx_20d, 2) if ndx_20d is not None else None,
        "sox_20d_pct": round(sox_20d, 2) if sox_20d is not None else None,
        "twii_20d_pct": round(twii_20d, 2) if twii_20d is not None else None,
        "us_q3_gdp_2nd_pct": gdp_q3,
        "us_initial_claims_k": claims_k,
        "us_core_pce_oct_yoy_pct": core_pce_yoy,
        "us_core_pce_oct_mom_pct": core_pce_mom,
        "est_mortgage_30y_pct": est_mortgage_30y,
        "dxy": dxy,
        "dxy_20d_pct": round(dxy_20d, 2) if dxy_20d is not None else None,
        "usd_jpy": usdjpy,
        "usd_jpy_3d_pct": round(usdjpy_3d, 2) if usdjpy_3d is not None else None,
        "usd_cny": usdcny,
        "usd_cny_20d_pct": round(usdcny_20d, 2) if usdcny_20d is not None else None,
        "wti_usd": wti,
        "brent_usd": brent,
        "ttf_gas_eur": ttf_eur,
        "btc_usd_readonly": btc,
        "btc_20d_pct_readonly": round(btc_20d, 2) if btc_20d is not None else None,
        "btc_compliance_note": "银发〔2026〕42号：境内虚拟货币业务禁止，本项目配置严格为0%，仅作只读流动性温度计",
        "gold_locked": gold_locked,
    }
    return shocks, quant_metrics, vol_surface


def classify_us_news_item(
    item: dict[str, Any],
    as_of_date: date,
    *,
    is_scheduled_event: bool = False,
    from_policy_calendar: bool = False,
    verified_surprise: float | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Map US & Global news briefs and scheduled calendar catalysts to 5-Ring US Factor Graph impulses.

    Strict causal rules:
      - Elapsed scheduled calendar placeholders (`is_scheduled_event and age_days > 0`) are DROPPED.
      - Upcoming scheduled events (`age_days <= 0`) default to `vol_only=True` (widens cones without
        fabricating directional drift!).
      - Captures direct ticker/ETF catalysts (NVDA hearings, BX BCRED gate, MSTR MSCI removal,
        513300/513100 QDII halts, Dacheng Nasdaq feeder quota).
    """
    title = str(item.get("headline") or item.get("title") or "").strip()
    if is_scheduled_event:
        # H3.1: Match scheduled event primary topic & direct tickers STRICTLY on `title` (NEVER cross-referenced consensus!)
        match_text = title
    else:
        summary = str(item.get("summary") or item.get("notes") or item.get("detail") or "").strip()
        match_text = f"{title} {summary}"
    region = str(item.get("region") or "").upper()
    tier = str(item.get("impact_tier") or "P2").upper()
    src_id = str(item.get("id") or item.get("event_id") or title[:32])
    text = match_text
    text_l = text.lower()

    ev_date = _parse_iso_date(item.get("date_cst"), as_of_date)
    age_days = float((as_of_date - ev_date).days)

    if is_scheduled_event and age_days > 0.0:
        return [], {}, {}
    status = news_status(item)
    uncertainty_only = status in NON_DIRECTIONAL_STATES
    if status in INACTIVE_STATES or (not is_scheduled_event and age_days < 0):
        return [], {}, {}
    # H3.4: 28d upcoming window covers FOMC 12/10, Shutdown 12/12, PPI 12/15, Retail 12/16, ECB/BoE 12/17, BoJ 12/18, Core PCE 12/23!
    if age_days > 35.0 or age_days < -28.0:
        return [], {}, {}

    # H3.3: Drop benign already-released "干预额为零" notices from firing BoJ carry shock!
    if re.search(r"干预额为零|零干预", text_l):
        return [], {}, {}

    tier_w = 1.15 if tier == "P0" else (1.0 if tier == "P1" else 0.72)

    global_shocks: list[dict[str, Any]] = []
    stock_shocks: dict[str, list[dict[str, Any]]] = {}
    etf_shocks: dict[str, list[dict[str, Any]]] = {}

    def _add_global(
        node_id: str,
        raw_intensity: float,
        reason_zh: str,
        dedup_bucket: str = "",
        *,
        vol_only: bool = False,
        verified_sign: bool = False,
    ) -> None:
        node = US_FACTOR_NODES.get(node_id)
        if not node or abs(raw_intensity) < 0.05:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        eff_vol_only = bool(vol_only or is_scheduled_event or uncertainty_only
                            or (from_policy_calendar and not verified_sign))
        eff = (abs(raw_intensity) if eff_vol_only else raw_intensity) * tier_w * decay
        global_shocks.append(
            {
                "node_id": node_id,
                "intensity": round(eff, 3),
                "source_type": "scheduled_event" if is_scheduled_event else "news_brief",
                "source_id": src_id,
                "date_cst": ev_date.isoformat(),
                "age_days": age_days,
                "title_zh": title,
                "detail_zh": (
                    "当班新闻仅用于波动观察，方向或强度未经同口径验证"
                    if from_policy_calendar and not verified_sign and not is_scheduled_event and not vol_only
                    else reason_zh
                ),
                "dedup_bucket": dedup_bucket or f"us_news:{src_id}:{node_id}",
                "vol_only": eff_vol_only,
                **(equity_news_document(item, ev_date) if from_policy_calendar else {}),
            }
        )

    def _add_stock(
        ticker: str,
        node_id: str,
        raw_intensity: float,
        reason_zh: str,
        haircut_pct: float = 0.0,
        *,
        vol_only: bool = False,
    ) -> None:
        node = US_FACTOR_NODES.get(node_id)
        if not node:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        eff_vo = bool(vol_only or is_scheduled_event or uncertainty_only or from_policy_calendar)
        stock_shocks.setdefault(ticker, []).append(
            {
                "node_id": node_id,
                "intensity": round((abs(raw_intensity) if eff_vo else raw_intensity) * tier_w * decay, 3),
                "label_zh": title[:38],
                "reason_zh": reason_zh,
                "haircut_pct": 0.0 if eff_vo else round(haircut_pct * decay, 2),
                "vol_only": eff_vo,
                "source_id": src_id,
                **({
                    **equity_news_document(item, ev_date),
                    "source_type": "scheduled_event" if is_scheduled_event else "news_brief",
                    "date_cst": ev_date.isoformat(),
                } if from_policy_calendar else {}),
            }
        )

    def _add_etf(code: str, node_id: str, raw_intensity: float, reason_zh: str, haircut_pct: float = 0.0) -> None:
        if is_scheduled_event or uncertainty_only or from_policy_calendar:
            return
        node = US_FACTOR_NODES.get(node_id)
        if not node:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        etf_shocks.setdefault(code, []).append(
            {
                "node_id": node_id,
                "intensity": round(raw_intensity * tier_w * decay, 3),
                "label_zh": title[:38],
                "reason_zh": reason_zh,
                "haircut_pct": round(haircut_pct * decay, 2),
                "vol_only": False,
                "source_id": src_id,
            }
        )

    is_us_or_global = region in ("US", "GLOBAL", "")
    is_non_us_cb = bool(re.search(r"中国cpi|中国ppi|欧洲央行|英央行|日本银行|印度央行|印度储备银行", text_l))

    # --- RING 1: FOMC / Rates / UST Settlement / Shutdown ---
    if is_us_or_global and not is_non_us_cb and re.search(r"fomc|美联储|鲍威尔|点阵图|联邦基金利率|美债|十年美债|实际利率|tips|treasury|fed", text_l):
        if is_scheduled_event:
            _add_global("US_FED_REAL_RATE_PATH", 0.90, "FOMC利率决议/点阵图等重磅利率窗口临近，显著放大美股久期波动", "us_fomc_cal", vol_only=True)
        elif re.search(r"降息|鸽派|回落|dovish|cut", text_l):
            _add_global("US_FED_REAL_RATE_PATH", -0.80, "美债利率回落或联储鸽派信号缓和估值分母压力", "us_fed_rates")
        else:
            _add_global("US_FED_REAL_RATE_PATH", 0.70, "美债名义与实际利率高位确认，压制美股成长估值安全垫", "us_fed_rates")

    if is_us_or_global and re.search(r"sofr|effr|隔夜融资|附息国债.*交割|月末.*交割|tga|rrp|srf|国债结算", text_l):
        if is_scheduled_event:
            _add_global("US_NET_LIQUIDITY_PLUMBING", 0.75, "美债月末集中交割/货币市场结算窗口临近，抽紧美元流动性", "us_net_liq_cal", vol_only=True)
        else:
            _add_global("US_NET_LIQUIDITY_PLUMBING", 0.65, "SOFR高于EFFR与月末国债交割证实美元隔夜融资偏紧", "us_net_liq")

    if is_us_or_global and re.search(r"停摆|拨款|临时拨款|债务上限|shutdown|continuing resolution|国债拍卖", text_l):
        _add_global("US_FISCAL_AUCTION_SHUTDOWN", 0.85, "美国联邦临时拨款到期/停摆风险窗口临近，放大美债与联邦承包商波动", "us_shutdown_cal", vol_only=is_scheduled_event)

    # --- RING 2: Private Credit (BCRED 12/02), Vol, MSCI MSTR ---
    if re.search(r"bcred|黑石私募|私募信贷|赎回闸门|赎回门|高收益债|coreweave|ccc.*利差|private credit", text_l):
        _add_global("US_HY_CCC_PRIVATE_CREDIT", 0.85, "黑石BCRED季度5%赎回闸门检验牵动美股私募信贷与AI算力债风偏", "us_bcred_cal", vol_only=is_scheduled_event)
        if re.search(r"\bbcred\b|黑石.*私募", text_l):
            _add_stock("BX", "US_HY_CCC_PRIVATE_CREDIT", 1.00, "黑石私募信贷基金回购安排，关注披露的实际申请与执行", vol_only=is_scheduled_event)

    if re.search(r"msci.*剔除.*strategy|strategy\s*a|mstr.*剔除|剔除.*mstr", text_l):
        _add_global("GLOBAL_CRYPTO_LIQ_THERMO", 0.55, "MSCI指数剔除Strategy(MSTR)引发被动资金流出与加密主题去杠杆", "msci_mstr_cal", vol_only=is_scheduled_event)
        _add_stock("MSTR", "US_MICRO_FILING_QDII_FRIC", 1.00, "MSCI全球可投资指数剔除触发被动卖压与波动放大", vol_only=is_scheduled_event)

    # --- RING 3: US Macro (NFP 12/04, ISM 12/01 & 12/03, JOLTS, CPI 12/10, PCE 12/23, PPI 12/15, Retail 12/16) ---
    # H3.2: Match both "制造业采购经理指数（ISM）" and "ISM制造业/服务业"!
    is_jobless_claims = bool(re.search(r"初请失业金|续请失业金|失业金申领|jobless\s*claims|initial\s*claims", text_l))
    has_other_procyclical_macro = bool(
        re.search(
            r"非农|nonfarm|\bnfp\b|(?:ism|采购经理指数).{0,8}(?:制造业|服务业)|(?:制造业|服务业).{0,12}(?:ism|采购经理指数)|jolts|职位空缺|零售销售",
            text_l,
        )
    )
    if is_us_or_global and not is_non_us_cb and (has_other_procyclical_macro or is_jobless_claims):
        if is_scheduled_event:
            _add_global("US_MACRO_GROWTH_LABOR", 0.80, "美国非农/ISM/JOLTS/零售等关键增长窗口临近，双向放大美股波动", "us_labor_cal", vol_only=True)
            if re.search(r"非农|nonfarm|\bnfp\b", text_l):
                _add_global("US_FED_REAL_RATE_PATH", 0.75, "非农就业为12月FOMC议息前核心定价锚，显著放大利率与股市波动", "us_nfp_rates_cal", vol_only=True)
        elif is_jobless_claims and not has_other_procyclical_macro:
            # Initial/continuing jobless claims are INVERSE labor indicators:
            # falling / below-expectation claims => stronger/tighter labor (+);
            # rising / above-expectation claims => weaker labor (-).
            if re.search(r"高于预期|超预期|多于预期|above\s*expect|higher\s*than\s*expect|worse\s*than\s*expect", text_l):
                _add_global("US_MACRO_GROWTH_LABOR", -0.75, "美国初请失业金高于预期，反映劳动力市场边际走弱", "us_growth")
            elif re.search(r"低于预期|少于预期|不及预期|below\s*expect|lower\s*than\s*expect|better\s*than\s*expect", text_l):
                _add_global("US_MACRO_GROWTH_LABOR", 0.70, "美国初请失业金低于预期，验证劳动力市场偏紧具韧性", "us_growth")
            elif re.search(r"上升|增长|增加|攀升|飙升|走高|升至|反弹|创.{0,6}新高|rise|rose|surge|jump|increase|higher", text_l):
                _add_global("US_MACRO_GROWTH_LABOR", -0.75, "美国初请失业金人数上升，反映劳动力市场边际走弱", "us_growth")
            elif re.search(r"下降|回落|减少|降至|跌至|走低|创.{0,6}新低|fall|fell|drop|decline|lower", text_l):
                _add_global("US_MACRO_GROWTH_LABOR", 0.70, "美国初请失业金人数下降，验证劳动力市场偏紧具韧性", "us_growth")
            else:
                _add_global("US_MACRO_GROWTH_LABOR", 0.45, "美国初请失业金数据公布，方向待核预期差", "us_growth", vol_only=True)
        elif re.search(r"萎缩|走弱|不及预期|下降|衰退|miss", text_l):
            _add_global("US_MACRO_GROWTH_LABOR", -0.75, "美国实体/就业数据走弱压制顺周期盈利预期", "us_growth")
        else:
            _add_global("US_MACRO_GROWTH_LABOR", 0.70, "美国实体/就业数据具韧性支撑盈利分子", "us_growth")

    if is_us_or_global and not is_non_us_cb and re.search(r"美国.*cpi|美国.*pce|美国.*ppi|个人消费支出.*物价|消费者物价|生产者物价|核心通胀|core pce|core cpi", text_l):
        if is_scheduled_event:
            _add_global("US_INFLATION_STICKINESS", 0.85, "美国CPI/PCE/PPI通胀窗口临近，直接影响联储路径与长久期估值波动", "us_cpi_cal", vol_only=True)
        elif item.get("indicator") in {"us_cpi", "us_core_cpi", "us_core_pce"} and isinstance(item.get("actual"), dict) and item["actual"].get("unit") == "pct":
            if verified_surprise is not None:
                _add_global(
                    "US_INFLATION_STICKINESS", max(-1.0, min(1.0, verified_surprise / 0.4)),
                    f"通胀公布值较事前预期偏离 {verified_surprise:+.2f} 个百分点", "us_inflation",
                    verified_sign=True,
                )
            else:
                _add_global("US_INFLATION_STICKINESS", 0.45, "通胀公布后的预期差待核", "us_inflation", vol_only=True)
        elif re.search(r"回落|降温|低于预期|cool", text_l):
            _add_global("US_INFLATION_STICKINESS", -0.80, "美国通胀回落缓解联储紧缩压力", "us_inflation")
        else:
            _add_global("US_INFLATION_STICKINESS", 0.80, "美国通胀粘性强化高利率维持更久预期", "us_inflation")

    # H3.4: ECB / BoE December rate decisions (12/17) -> global long-end term-premium spillover (vol_only)
    if region in ("EU", "UK") and is_scheduled_event and re.search(r"欧洲央行|英国央行|英央行|利率决议", text_l):
        _add_global("US_CURVE_TERM_PREMIUM", 0.55, "欧/英央行利率决议窗口临近，联动放大全球长端债市期限溢价波动", "eu_uk_cb_cal", vol_only=True)

    # --- RING 4: NVDA Hearings, Part 850/851 Export Controls, Tariffs 301/232, Healthcare, Defense ---
    if re.search(r"出口管制|31\s*cfr|part\s*85[01]|对外投资限制|实体清单|export control", text_l) or (
        re.search(r"英伟达|黄仁勋|tim teter|nvidia", text_l)
        and re.search(r"听证|质询|出口|制裁|hearing|export|sanction", text_l)
    ):
        _add_global("US_TECH_EXPORT_ANTITRUST", 0.90, "美国国会英伟达出口管制听证与财政部对外投资规则临近，放大算力与半导体波动", "us_export_cal", vol_only=is_scheduled_event)
        if re.search(r"英伟达|黄仁勋|tim teter|nvidia", text_l):
            _add_stock("NVDA", "US_TECH_EXPORT_ANTITRUST", 1.15, "美国众议院/参议院听证直接涉及英伟达AI芯片出口政策", vol_only=is_scheduled_event)

    if is_us_or_global and re.search(r"301关税|232关税|ustr|对等关税|芯片关税|钢铝关税|tariff", text_l):
        sign = -0.75 if re.search(r"豁免|取消|缓和|推迟|waive|ease", text_l) else 0.85
        _add_global("US_TARIFF_301_232_MARGINS", sign, "美国301/232关税规则重定价跨境硬件与进口零售毛利", "us_tariff_cal", vol_only=is_scheduled_event)

    if re.search(r"cms|medicare|药价谈判|fda|医保审计", text_l):
        _add_global("US_HEALTHCARE_CMS_FDA", 0.70, "美国医保药价与FDA监管催化分化医药与管理医疗板块", "us_hc_cal", vol_only=is_scheduled_event)

    if re.search(r"ndaa|国防预算|防空补库|霍尔木兹|红海.*航运|航运与能源设施安全", text_l):
        _add_global("US_DEFENSE_GEOPOL_BUDGET", 0.65, "地缘安全与防务预算催化军工板块并扰动能源航线", "us_defense_cal", vol_only=is_scheduled_event)

    # --- RING 5: BoJ Carry, OPEC+ Energy, QDII Halts/Feeder Quotas ---
    if re.search(r"日本银行|日本央行|植田和男|\bboj\b|日元.{0,8}套息|套息.{0,8}(?:日元|平仓)", text_l):
        if is_scheduled_event:
            _add_global("GLOBAL_BOJ_CARRY_TIC_SELL", 0.75, "日本央行政策窗口临近，放大日元套息与美债美股联动波动", "global_boj_cal", vol_only=True)
        elif re.search(r"加息|鹰派|收紧|hawkish|hike", text_l):
            _add_global("GLOBAL_BOJ_CARRY_TIC_SELL", 0.85, "日本央行偏鹰表态推升日元套息平仓与美债抛压担忧", "global_boj_carry")
        else:
            _add_global("GLOBAL_BOJ_CARRY_TIC_SELL", 0.50, "日本央行或日元套息事件的双向波动观察", "global_boj_cal", vol_only=True)

    if re.search(r"产油国|opec|欧佩克|能源设施安全|原油(?:生产|供应|出口|限产)|油气设施|油轮运输", text_l):
        if is_scheduled_event:
            _add_global("GLOBAL_ENERGY_OPEC_WTI", 0.65, "OPEC+产油国会议窗口临近，放大油气能源与通胀预期波动", "global_opec_cal", vol_only=True)
        elif re.search(r"增产|复产|增供", text_l):
            _add_global("GLOBAL_ENERGY_OPEC_WTI", -0.75, "产油国增产缓和能源通胀压力", "global_energy")
        else:
            _add_global("GLOBAL_ENERGY_OPEC_WTI", 0.45, "产油国讨论航运与能源设施安全，维持油价地缘溢价支撑", "global_energy")

    # Onshore US QDII ETF halt / feeder quota alerts
    qdii_codes = [c for c in re.findall(r"\b((?:51|15)\d{4})\b", text) if c in _QDII_UNDERLYING_KID]
    if re.search(r"临停|停牌|溢价|限额|限购", text_l):
        for ec in set(qdii_codes):
            _add_etf(
                ec,
                "US_MICRO_FILING_QDII_FRIC",
                1.10,
                f"交易所/管理人公告：{title}（高溢价临停警示）",
                haircut_pct=3.5,
            )
        if re.search(r"大成纳指|纳指场外联接|纳斯达克.*限额", text_l) and not qdii_codes:
            for ec in ("513100", "513300", "159941", "159632", "159501", "159696", "159509"):
                _add_etf(
                    ec,
                    "US_MICRO_FILING_QDII_FRIC",
                    0.45,
                    "场外纳指联接限购收紧抬升场内QDII溢价与回归风险",
                    haircut_pct=1.5,
                )

    return global_shocks, stock_shocks, etf_shocks


def audit_us_sec_filing_index(
    disclosures_payload: dict[str, Any] | None,
    as_of_date: date,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Keep SEC index entries for review. Scored events come through policy news."""
    pending = []
    filtered_noise = []
    for row in (disclosures_payload or {}).get("rows") or ():
        key = str(row.get("key") or "")
        if not key.startswith("us-stock:"):
            continue
        ticker = key.split(":", 1)[1].strip()

        for doc in row.get("documents") or ():
            title = str(doc.get("title") or doc.get("headline") or "").strip()
            if not title:
                continue
            form_info = classify_sec_form(title)
            entry = {"ticker": ticker, "form": form_info["form"], "title": title, "at": doc.get("at")}
            if form_info["is_noise"]:
                filtered_noise.append({**entry, "reason": "routine_bank_note_or_prospectus_filtered_zero_noise"})
                continue

            doc_date = _parse_iso_date(doc.get("at") or doc.get("filed") or doc.get("date"), as_of_date)
            if 0 <= (as_of_date - doc_date).days <= 30:
                pending.append({
                    **entry,
                    "url": str(doc.get("url") or ""),
                    "reason": "awaiting_filing_text_review",
                })
    return pending, filtered_noise


def us_etf_in_scope(code, channel, region):
    return (code in US_ETF_PROFILES or channel == "离岸美股" or region == "us"
            or (channel == "爱尔兰UCITS" and region == "global"))


def extract_us_etf_inventory_shocks(
    inventory_payload: dict[str, Any] | None,
    etf_universe: list[dict[str, Any]],
    core_klines: dict[str, Any],
    cb_klines: dict[str, Any],
    gold_locked: bool,
    *, cutoff: str | None = None,
    calendar_overrides=None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Extract live NAV/premium, synthetic T-0 QDII IOPV premium, active halt flags & Gold mutex for all 61 US ETFs."""
    inv_by_code: dict[str, dict[str, Any]] = {}
    for row in (inventory_payload or {}).get("rows") or []:
        c = str(row.get("code") or "").strip()
        if c:
            inv_by_code[c] = row

    etf_shocks: dict[str, list[dict[str, Any]]] = {}
    etf_meta: dict[str, dict[str, Any]] = {}

    for e in etf_universe:
        code = str(e.get("code") or e.get("ticker") or "").strip()
        if not code:
            continue
        ch = str(e.get("channel") or "")
        reg = str(e.get("region") or "")
        if not us_etf_in_scope(code, ch, reg):
            continue

        inv = inv_by_code.get(code) or {}
        name = str(e.get("name") or inv.get("name") or code)
        ac = str(e.get("asset_class") or inv.get("asset_class") or "")
        prem_status = str(e.get("premium_status") or "").lower()
        fee_pct = _first_valid(_safe_float(e.get("fee_num")), _safe_float(inv.get("fee")), _safe_float(e.get("fee_total_pct")))
        close_px = _safe_float(inv.get("close"))
        nav_px = _safe_float(inv.get("nav"))
        premium = visible_etf_premium(inv, e, cutoff, calendar_overrides)
        dev_pct = premium["premium_pct"] if premium else None
        if premium:
            close_px, nav_px = premium["close"], premium["nav"]

        is_gold_locked = bool(gold_locked and (ac == "gold" or bool(e.get("gold_locked")) or bool((US_ETF_PROFILES.get(code) or {}).get("gold_locked_asset"))))
        is_qdii = ch == "境内QDII"

        last_nav_date = str(inv.get("last_nav_date") or "").strip()[:10]
        observed = premium if premium and premium["basis"] == "same_time_iopv" else None
        effective_prem_pct = dev_pct
        iopv_source = "same_time_observed_iopv" if observed else ("verified_nav" if premium else "nav_unavailable")
        synthetic_iopv_prem_pct = None

        etf_meta[code] = {
            "code": code,
            "name": name,
            "channel": ch,
            "asset_class": ac,
            "region": reg,
            "close": close_px,
            "nav": nav_px,
            "nav_verified": bool(premium and premium["basis"] == "same_day_nav"),
            "deviation_pct": round(dev_pct, 2) if dev_pct is not None else None,
            "synthetic_iopv_premium_pct": synthetic_iopv_prem_pct,
            "effective_premium_pct": round(effective_prem_pct, 2) if effective_prem_pct is not None else None,
            "iopv_source": iopv_source,
            "iopv_observation": observed,
            "nav_date": last_nav_date,
            "premium_status": prem_status or None,
            "halt_active": None,
            "fee_pct": fee_pct,
            "quality": inv.get("quality"),
            "gold_locked": is_gold_locked,
            "new_buy_allowed": not (is_gold_locked or (is_qdii and (dev_pct is None or dev_pct >= 3.0))),
        }

        if premium or is_qdii:
            etf_meta[code]["premium_input_evidence"] = premium["evidence"] if premium else {
                "basis": "missing", "close_receipts": [], "comparison_receipts": [],
            }

        if is_qdii and effective_prem_pct is not None:
            excess_prem = max(0.0, effective_prem_pct - 1.5)
            total_haircut = round(min(15.0, excess_prem), 2)
            if total_haircut > 0.0:
                prem_intensity = min(1.85, excess_prem / 4.0)
                if observed:
                    src_zh = f"成交价与同刻参考净值复算溢价 {effective_prem_pct:+.2f}%"
                    lbl_pref = "QDII同刻参考净值溢价"
                else:
                    src_zh = f"成交价与同日正式净值复算溢价 {effective_prem_pct:+.2f}%"
                    lbl_pref = "QDII同日净值溢价"
                lbl = f"{lbl_pref} ~+{effective_prem_pct:.1f}%"
                rsn = src_zh + "；超过1.5%安全线部分计入折价"
                etf_shocks.setdefault(code, []).append(
                    {
                        "node_id": "US_MICRO_FILING_QDII_FRIC",
                        "intensity": round(prem_intensity, 3),
                        "label_zh": lbl,
                        "reason_zh": rsn,
                        "haircut_pct": total_haircut,
                        "vol_only": False,
                    }
                )
        elif dev_pct is not None and dev_pct >= 2.0:
            etf_shocks.setdefault(code, []).append(
                {
                    "node_id": "US_MICRO_FILING_QDII_FRIC",
                    "intensity": round(min(1.5, (dev_pct - 1.5) / 4.0), 3),
                    "label_zh": f"场内实测溢价 +{dev_pct:.2f}%",
                    "reason_zh": f"收盘价较官方净值溢价 +{dev_pct:.2f}%",
                    "haircut_pct": round(min(12.0, dev_pct - 1.5), 2),
                    "vol_only": False,
                }
            )

    return etf_shocks, etf_meta


def build_us_active_causal_state(
    root: Path,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    _legacy_direction_replay: bool = False,
    _legacy_valuation_inputs: bool = False,
) -> dict[str, Any]:
    """Assemble the complete, deduplicated, strictly causal 5-Ring US shock state."""
    repo = root.resolve()
    state_dir = repo / "equity/state"

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    gold_snapshot = json.loads((repo / "gold/data_snapshot.json").read_text(encoding="utf-8"))
    policy_cal = json.loads((state_dir / "policy_calendar.json").read_text(encoding="utf-8"))
    etf_raw = json.loads((state_dir / "etf_universe.json").read_text(encoding="utf-8"))
    etf_list = etf_raw.get("etfs", etf_raw) if isinstance(etf_raw, dict) else etf_raw

    edition_id = str(market_state.get("edition_id") or "")
    require_nonhistorical_override(as_of_override, policy_cal.get("as_of_cst"))
    as_of_str = as_of_override or str(market_state.get("as_of_cst") or policy_cal.get("as_of_cst") or "")
    as_of_date = _parse_iso_date(as_of_str, date(2026, 11, 30))
    core_klines, cb_klines = (
        load_equity_model_shard(repo, filename, market_state.get("as_of_cst"), market_state.get("calendar_overrides"))
        for filename in ("core.json", "etfs_crossborder.json")
    )

    disc_payload = _read_cas_latest(state_dir / "edition_disclosures" / edition_id)
    inv_payload = {"rows": list(load_enriched_etf_inventory(repo, cutoff=as_of_str).values())}

    # 1. Quantitative US rates, liquidity, credit, vol surface & global spillovers
    bea_evidence = None
    if not _legacy_valuation_inputs:
        try:
            bea_evidence = json.loads((repo / BEA_EVIDENCE_PATH).read_bytes())
        except (OSError, ValueError):
            pass
    quant_shocks, quant_metrics, vol_surface = extract_us_quant_signals(
        market_state, gold_snapshot, core_klines, as_of_date, legacy_valuation_inputs=_legacy_valuation_inputs,
        bea_evidence=bea_evidence, root=repo,
    )
    quant_buckets = {(s["node_id"], s["dedup_bucket"]) for s in quant_shocks}

    # 2. Policy briefs + Upcoming scheduled events + Optional counterfactual news
    news_shocks: list[dict[str, Any]] = []
    stock_direct: dict[str, list[dict[str, Any]]] = {}
    etf_direct: dict[str, list[dict[str, Any]]] = {}

    def _merge_direct(dst: dict[str, list[dict[str, Any]]], src: dict[str, list[dict[str, Any]]]) -> None:
        for k, arr in src.items():
            dst.setdefault(k, []).extend(arr)

    cutoff = as_of_str or as_of_date.isoformat()
    verified = verified_news_by_revision(
        policy_cal, cutoff, evidence_root=repo,
        legacy_replay=_legacy_direction_replay and not (repo / FINANCIAL_RELEASES).is_file(),
    )
    briefs = [(brief, True) for brief in policy_news(policy_cal, cutoff)]
    briefs.extend((brief, False) for brief in policy_news({}, cutoff, extra_news))
    for brief, from_policy_calendar in briefs:
        if not equity_news_in_scope(brief, "us_stock"):
            continue
        if from_policy_calendar and not source_document_url(brief.get("source_url")):
            continue
        confirmed = verified.get((brief.get("event_id"), brief.get("revision")), {}) if from_policy_calendar else {}
        g, st, et = classify_us_news_item(
            brief, as_of_date, from_policy_calendar=from_policy_calendar, verified_surprise=confirmed.get("surprise"),
        )
        news_shocks.extend(g)
        _merge_direct(stock_direct, st)
        _merge_direct(etf_direct, et)

    for ev in upcoming_equity_events(policy_cal, cutoff, evidence_root=repo):
        if not equity_news_in_scope(ev, "us_stock"):
            continue
        g, st, et = classify_us_news_item(ev, as_of_date, is_scheduled_event=True, from_policy_calendar=True)
        news_shocks.extend(g)
        _merge_direct(stock_direct, st)
        _merge_direct(etf_direct, et)

    stock_direct = {ticker: one_equity_shock_per_document(shocks) for ticker, shocks in stock_direct.items()}

    # 3. SEC filing index. Editorially reviewed facts are handled as policy events above.
    pending_filings, disc_noise_log = audit_us_sec_filing_index(
        visible_disclosures(disc_payload, as_of_str or as_of_date.isoformat()), as_of_date,
    )

    # 4. US/UCITS/QDII/HKEX ETF inventory + synthetic T-0 QDII IOPV + active halts
    inv_etf_shocks, etf_meta = extract_us_etf_inventory_shocks(
        inv_payload, etf_list, core_klines, cb_klines, bool(quant_metrics.get("gold_locked")),
        cutoff=as_of_str, calendar_overrides=market_state.get("calendar_overrides"),
    )
    # Prefer inventory synthetic IOPV + halt shock cleanly without double-haircutting the same ETF
    for ec, inv_arr in inv_etf_shocks.items():
        if ec in etf_direct:
            # Keep news halt label for audit trail, but cap combined haircut to max (handled by propagate_us_node_impulses!)
            etf_direct[ec].extend(inv_arr)
        else:
            etf_direct[ec] = list(inv_arr)

    # 5. Deterministic sorted geometric deduplication
    all_global_events: list[dict[str, Any]] = []
    raw_node_sums: dict[str, float] = {}
    vol_only_sums: dict[str, float] = {}
    node_event_traces: dict[str, list[dict[str, Any]]] = {}

    for s in quant_shocks:
        all_global_events.append(s)
        nid = s["node_id"]
        raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + float(s["intensity"])
        node_event_traces.setdefault(nid, []).append(s)

    grouped_news: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in one_equity_shock_per_document(news_shocks):
        key = (s["node_id"], s["dedup_bucket"])
        grouped_news.setdefault(key, []).append(s)

    for (nid, bucket), items in sorted(grouped_news.items()):
        items.sort(
            key=lambda x: (0 if x["source_type"] == "news_brief" else 1, -abs(x["intensity"]), x["source_id"])
        )
        in_quant = (nid, bucket) in quant_buckets
        weights = (0.35, 0.15) if in_quant else (1.0, 0.30, 0.12)

        for idx, s in enumerate(items):
            if idx >= len(weights):
                break
            w = weights[idx]
            adj_i = round(float(s["intensity"]) * w, 3)
            if abs(adj_i) < 0.03:
                continue
            s_adj = {**s, "intensity": adj_i, "dedup_weight": w}
            all_global_events.append(s_adj)
            if s_adj.get("vol_only"):
                vol_only_sums[nid] = vol_only_sums.get(nid, 0.0) + abs(adj_i)
            else:
                raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + adj_i
            node_event_traces.setdefault(nid, []).append(s_adj)

    # 6. Build active US factor radar with explicit `us_impact` polarity
    active_nodes: list[dict[str, Any]] = []
    all_nids = sorted(set(raw_node_sums.keys()) | set(vol_only_sums.keys()))
    for nid in all_nids:
        node = US_FACTOR_NODES.get(nid)
        if not node:
            continue
        raw_sum = raw_node_sums.get(nid, 0.0)
        vol_sum = vol_only_sums.get(nid, 0.0)
        sat = saturate_intensity(raw_sum, node.saturation_cap)
        sat_vol = saturate_intensity(vol_sum, node.saturation_cap)
        if abs(sat) < 0.05 and sat_vol < 0.08:
            continue

        if nid == "GLOBAL_GOLD_COPPER_MUTEX":
            us_impact = "compliance_lock"
        elif abs(sat) < 0.05:
            us_impact = "vol_only"
        else:
            unit_eff = node.unit_val_pct - (node.unit_erp_bp / 10.0) * 1.1
            if abs(unit_eff) < 1e-6:
                us_impact = "bearish" if (node.is_stress_node and sat > 0) else "neutral"
            else:
                us_impact = "bullish" if (sat * unit_eff) > 0 else "bearish"

        active_nodes.append(
            {
                "node_id": nid,
                "ring": node.ring,
                "ring_short_zh": US_RINGS[node.ring]["short_zh"],
                "name_zh": node.name_zh,
                "mechanism_zh": node.mechanism_zh,
                "is_stress_node": bool(node.is_stress_node),
                "us_impact": us_impact,
                "raw_intensity": round(raw_sum, 3),
                "saturated_intensity": round(sat, 3),
                "vol_only_intensity": round(sat_vol, 3),
                "source_count": len(node_event_traces.get(nid, [])),
                "sources": [
                    {
                        "source_type": ev["source_type"],
                        "title_zh": ev["title_zh"],
                        "detail_zh": ev["detail_zh"],
                        "intensity": ev["intensity"],
                        "vol_only": bool(ev.get("vol_only")),
                        **({"source_url": ev["source_document"]} if ev.get("source_document") else {}),
                    }
                    for ev in sorted(
                        node_event_traces.get(nid, []),
                        key=lambda x: abs(x["intensity"]),
                        reverse=True,
                    )[:4]
                ],
            }
        )
    active_nodes.sort(key=lambda x: max(abs(x["saturated_intensity"]), x["vol_only_intensity"] * 0.6), reverse=True)

    return {
        "edition_id": edition_id,
        "as_of_date": as_of_date.isoformat(),
        "as_of_cst": as_of_str,
        "gold_locked": bool(quant_metrics.get("gold_locked")),
        "vol_surface_regime": vol_surface,
        "quant_metrics": quant_metrics,
        "node_raw_intensities": {k: round(v, 4) for k, v in raw_node_sums.items()},
        "vol_only_intensities": {k: round(v, 4) for k, v in vol_only_sums.items()},
        "active_nodes": active_nodes,
        "global_event_count": len(all_global_events),
        "stock_direct_shocks": stock_direct,
        "disclosure_parsed_count": 0,
        "disclosure_filtered_noise_count": len(disc_noise_log),
        "disclosure_parsed_log": [],
        "disclosure_filtered_noise_log": disc_noise_log,
        **({"disclosure_pending_review": pending_filings} if pending_filings else {}),
        "etf_direct_shocks": etf_direct,
        "etf_meta": etf_meta,
    }
