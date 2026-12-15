"""Commodity Causal State Fusion & Gold Tier-0/Tier-1 4-Gate Verification Engine.

Strictly read-only fusion across all repository SSOT stores:
  - `gold/data_snapshot.json` & `gold/market_calendar.json` (Gold SSOT, 4-gate verification)
  - `equity/state/market_state.json` (gold_mirror_readonly & 6-hour freshness cross-check)
  - `equity/state/non_equity_commodities/` (520d daily closes, 260d SHFE curves, 230d SHFE
    warehouses, 137w CFTC COT, 180m World Bank CMO, 130w EIA gas storage, 580d US real yield,
    22m SAFE China reserves, 523-session GLD signals)
  - `equity/state/klines/{core,etfs_onshore,etfs_offshore}.json` (150d OHLCV)
  - `equity/state/etf_universe.json` & `equity/state/edition_inventory/<edition>/` (.json & .json.gz)
  - `equity/state/policy_calendar.json` (policy briefs + upcoming 14d `vol_only` calendar)
  - `equity/state/deep_dossiers.json` (commodity issuers cross-reference)

Non-Negotiable Compliance Invariants:
  1. Exact 4-Gate Gold Verification (`real_yield`, `rate_spread`, `vix`, `ny_close`) matching
     `gold/edition_validation.py` + `gold/lint_readability.py` (`gold.entry_rules.VIX_CAP_EDITION`,
     NY Fed EFFR release schedule + `effr_release_delayed` caveat, US holiday NY close session
     checks) + fail-closed `GoldExecutionPolicy` with `gold_mirror_readonly` & 6-hour freshness
     guard (ZERO phantom FV distortion, ZERO buy/accumulate verbs, ZERO Tier 0-3 jargon).
  2. Strict Same-Timestamp SGE Parity Rule: preserves `sge_same_ts_premium_rmb = None` + plain
     Chinese caveat when unsynchronized (`|t_SGE - t_XAU| > 120s`).
  3. BTC strictly read-only 0% allocation liquidity thermometer per `银发〔2026〕42号`.
  4. Strict `as_of_date` truncation of all time series when `as_of_override` is supplied, and
     zero falsy-zero `or` fallbacks (`0.0` is preserved faithfully everywhere).

Zero third-party runtime dependencies (Python 3.12 stdlib only).
"""

from __future__ import annotations

from base64 import b64decode
from contextlib import nullcontext
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Sequence
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

if not __package__ or "." not in __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gold.entry_rules import rules_for_edition

if __package__ and "." in __package__:
    from ..edition_inventory import select_as_of
    from ..fund_observations import fund_view, positive
    from ..non_equity_funds import VENUES
    from ..quote_sessions import closing_quote_available
    from ..providers.non_us_fundamentals import extract_last_known_nav_from_text
    from ..providers.eia_fallback import (
        build_stitched_commodity_universe,
        compute_seasonal_inventory_analytics,
    )
else:  # pragma: no cover - script-dir top-level import
    from edition_inventory import select_as_of
    from fund_observations import fund_view, positive
    from non_equity_funds import VENUES
    from quote_sessions import closing_quote_available
    from providers.non_us_fundamentals import extract_last_known_nav_from_text
    from providers.eia_fallback import (
        build_stitched_commodity_universe,
        compute_seasonal_inventory_analytics,
    )
if "." in __package__:
    from ..gir_core import news_materials
    from ..gir_core.events import (
        MAX_NEWS_AGE_DAYS, cutoff_time, event_record_error, news_status, policy_news, record_available_at,
        require_nonhistorical_override, source_document_url,
    )
    from ..gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from ..gir_core.observations import (
        _timestamp,
        filter_shard_document_at_cutoff,
        shard_available_for_cutoff,
    )
else:
    from gir_core import news_materials
    from gir_core.events import (
        MAX_NEWS_AGE_DAYS, cutoff_time, event_record_error, news_status, policy_news, record_available_at,
        require_nonhistorical_override, source_document_url,
    )
    from gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from gir_core.observations import (
        _timestamp,
        filter_shard_document_at_cutoff,
        shard_available_for_cutoff,
    )
from .commodity_factor_graph import (
    ALL_17_ETF_SPECS,
    BENCHMARK_BY_ID,
    COMMODITY_FACTOR_NODES,
    COMMODITY_RINGS,
    GOLD_ETF_SPECS,
    GOLD_RED_LIGHT_LOCK_NODE,
    get_target_betas,
    saturate_intensity,
    time_decay,
)
from .non_equity_calendar import upcoming_events as select_upcoming_events
from .non_equity_calendar import snapshot_observation_day
from .non_equity_macro_evidence import dated_macro_anchors, live_vix_anchor, treasury_snapshot_observation

try:
    if __package__ and "." in __package__:
        from ..state_transaction import state_read_lock
    else:
        from state_transaction import state_read_lock
except ImportError:  # pragma: no cover
    state_read_lock = None  # type: ignore[assignment]


BEIJING = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
ENTRY_GATE_IDS: tuple[str, str, str, str] = ("real_yield", "rate_spread", "vix", "ny_close")
REFERENCE_RATE_EVIDENCE_STARTS: str = "2026-11-29_1130"
EFFR_RELEASE_TIME = time(9, 0)
MAX_GOLD_MIRROR_FRESHNESS_HOURS: float = 6.0

GOLD_LOCKED_ACTION_ZH: str = "红灯禁买（黄金互斥锁）"
# Synced with equity/lint_equity.py (_GOLD_ETF_FORBIDDEN_ROLE_RE & _GOLD_ACTIVE_BUY_RE)
GOLD_FORBIDDEN_BUY_VERBS: tuple[str, ...] = (
    "买入", "买进", "加仓", "加配", "抄底", "逢低买", "低吸", "布局",
    "上车", "新买", "定投", "配置", "配仓", "建仓", "吸纳", "吸筹",
    "购入", "推荐", "底座", "做多", "增持", "分批买", "补齐", "补足",
)
_TIER_PLAIN_ZH: dict[str, str] = {
    "Tier 1": "第一档",
    "Tier 2": "第二档",
    "Tier 3": "第三档",
}


# ---------------------------------------------------------------------------
# 1. Primitive Parsing Helpers (Zero Falsy-Zero Fallbacks!)
# ---------------------------------------------------------------------------

def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").replace(",", "")
        if not s:
            return None
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def _float_or(val: Any, default: float) -> float:
    """Return parsed float if non-None & finite (preserving 0.0!), else `default`."""
    parsed = _safe_float(val)
    return default if parsed is None else parsed


def _first_float(*vals: Any, default: float | None) -> float | None:
    """Return the first non-None finite float among `vals` (preserving 0.0!), else `default`."""
    for v in vals:
        parsed = _safe_float(v)
        if parsed is not None:
            return parsed
    return default


def _parse_day(raw: Any) -> date | None:
    if isinstance(raw, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw.strip()):
        try:
            return date.fromisoformat(raw.strip())
        except ValueError:
            return None
    return None


def _parse_iso_date(raw: Any, fallback: date) -> date:
    if not raw:
        return fallback
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        return fallback


def _parse_bjt_datetime(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=BEIJING)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text)
        return dt.astimezone(BEIJING) if dt.tzinfo is not None else dt.replace(tzinfo=BEIJING)
    except ValueError:
        return None


def gold_price_clock(snapshot: dict, field: str, snapshot_at: datetime | None, *, earliest=None):
    """Recognize legacy same-edition references and verify any supplied quote clocks."""
    if snapshot_at is None:
        return None
    observed_key = f"{field}_observed_at"
    received_key = f"{field}_received_at"
    if observed_key not in snapshot and received_key not in snapshot:
        return (earliest or snapshot_at).isoformat()
    observed = _timestamp(snapshot.get(observed_key)) if observed_key in snapshot else earliest
    received = _timestamp(snapshot.get(received_key))
    if (observed is None or received is None or not observed <= received <= snapshot_at
            or (earliest is not None and observed < earliest)):
        return None
    return observed.isoformat()


def gold_ny_close_clock(snapshot: dict, snapshot_at: datetime | None, us_holidays):
    day = _parse_day(snapshot.get("spot_gold_ny_close_date"))
    if (day is None or snapshot_at is None or not _is_ny_session(day, us_holidays)
            or not 0 <= (snapshot_at.astimezone(NEW_YORK).date() - day).days <= 7):
        return None
    close_at = datetime.combine(day, time(17), NEW_YORK)
    if close_at > snapshot_at:
        return None
    observed = _timestamp(gold_price_clock(snapshot, "spot_gold_ny_close", snapshot_at, earliest=close_at))
    if observed is None or observed.astimezone(NEW_YORK).date() != day:
        return None
    return observed.isoformat()


def _bars_return_pct(bars: Sequence[Sequence[Any]] | None, lookback: int) -> float | None:
    if not bars:
        return None
    closes = [
        float(b[4]) for b in bars
        if isinstance(b, (list, tuple)) and len(b) >= 5 and _safe_float(b[4]) is not None and float(b[4]) > 0
    ]
    if len(closes) <= lookback:
        return None
    base, last = closes[-(lookback + 1)], closes[-1]
    return ((last / base) - 1.0) * 100.0 if base > 0 else None


def _bars_last_close(bars: Sequence[Sequence[Any]] | None) -> float | None:
    if not bars:
        return None
    for b in reversed(bars):
        if isinstance(b, (list, tuple)) and len(b) >= 5:
            v = _safe_float(b[4])
            if v is not None and v > 0:
                return v
    return None


_CASH_KLINE_MARKETS = {
    **{f"etf_{code}": VENUES[spec["channel"]][0] for code, spec in ALL_17_ETF_SPECS.items()},
    "idx_sh000300": "a-share",
    "idx_SPX": "us-stock",
}


def _truncate_kline_bundle(
    bundle: dict[str, Any], max_date: str, generated_at: str, calendar_overrides,
) -> dict[str, Any]:
    """Keep the observation day limit and require completed cash sessions in the shard."""
    series = bundle.get("series") or {}
    out_series: dict[str, Any] = {}
    for k, rec in series.items():
        if not isinstance(rec, dict):
            continue
        bars = rec.get("bars") or []
        venue = _CASH_KLINE_MARKETS.get(k)
        out_series[k] = {
            **rec,
            "bars": [bar for bar in bars if isinstance(bar, (list, tuple)) and len(bar) >= 5
                     and (day := str(bar[0])[:10]) <= max_date
                     and (venue is None or closing_quote_available(day, venue, generated_at, calendar_overrides))],
        }
    return {**bundle, "series": out_series}


def _compute_dynamic_tips_weight(
    xau_bars: Sequence[Sequence[Any]],
    real_yield_pts: Sequence[tuple[str, float]],
    *,
    window: int = 60,
) -> dict[str, Any]:
    """Compute regime-switching TIPS coupling weight w_TIPS(t) from 60d corr(dln XAU, -d DFII10)."""
    xau_by_date = {str(b[0])[:10]: float(b[4]) for b in xau_bars if len(b) >= 5 and float(b[4]) > 0}
    ry_by_date = {str(d)[:10]: float(v) for d, v in real_yield_pts}
    common = sorted(set(xau_by_date) & set(ry_by_date))
    if len(common) < 25:
        return {"w_tips": 0.70, "corr_60d": None, "sample_days": len(common), "regime": "default"}

    recent = common[-(window + 1) :]
    dx: list[float] = []
    dy: list[float] = []
    for i in range(1, len(recent)):
        d0, d1 = recent[i - 1], recent[i]
        p0, p1 = xau_by_date[d0], xau_by_date[d1]
        r0, r1 = ry_by_date[d0], ry_by_date[d1]
        if p0 > 0 and p1 > 0:
            dx.append(math.log(p1 / p0))
            dy.append(-(r1 - r0))
    n = len(dx)
    if n < 15:
        return {"w_tips": 0.70, "corr_60d": None, "sample_days": n, "regime": "short_window"}

    mx, my = sum(dx) / n, sum(dy) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(dx, dy))
    vx = math.sqrt(sum((a - mx) ** 2 for a in dx))
    vy = math.sqrt(sum((b - my) ** 2 for b in dy))
    corr = (cov / (vx * vy)) if (vx > 1e-12 and vy > 1e-12) else 0.0
    w_tips = max(0.25, min(1.00, 0.35 + 0.65 * (corr / 0.40)))
    regime = "recoupled_etf_marginal" if w_tips >= 0.65 else ("transitional" if w_tips >= 0.45 else "cb_decoupled")
    return {
        "w_tips": round(w_tips, 3),
        "corr_60d": round(corr, 3),
        "sample_days": n,
        "regime": regime,
    }


def _check_deep_bear_tail_trigger(
    oil_bars: Sequence[Sequence[Any]],
    real_yield_pts: Sequence[tuple[str, float]],
    *,
    brent_floor: float = 80.0,
    dfii10_ceil: float = 2.95,
    consecutive_sessions: int = 5,
) -> dict[str, Any]:
    """Deep-Bear Tail Trigger: Brent < $80 AND DFII10 > 2.95% for 5 consecutive US sessions."""
    oil_map = {str(b[0])[:10]: float(b[4]) for b in oil_bars if len(b) >= 5 and float(b[4]) > 0}
    ry_map = {str(d)[:10]: float(v) for d, v in real_yield_pts}
    common = sorted(set(oil_map) & set(ry_map))
    streak = 0
    for d in reversed(common[-15:]):
        if oil_map[d] < brent_floor and ry_map[d] > dfii10_ceil:
            streak += 1
        else:
            break
    triggered = streak >= consecutive_sessions
    return {
        "triggered": triggered,
        "consecutive_days": streak,
        "required_days": consecutive_sessions,
        "condition": f"Brent < ${brent_floor:.0f} AND DFII10 > {dfii10_ceil:.2f}% for {consecutive_sessions} US sessions",
        "latest_brent": round(oil_map[common[-1]], 2) if common else None,
        "latest_dfii10": round(ry_map[common[-1]], 2) if common else None,
        "deep_bear_weight_pct": 27.5 if triggered else 18.0,
    }


# ---------------------------------------------------------------------------
# 2. Exact Gold 4-Gate Parity (Mirrors gold/edition_validation.py & lint_readability.py)
# ---------------------------------------------------------------------------

def _is_ny_fed_business_day(day: date) -> bool:
    """New York Fed holiday calendar matching `gold/edition_validation.py:410-423`."""
    if day.weekday() >= 5:
        return False
    for month, number in ((1, 1), (6, 19), (7, 4), (11, 11), (12, 25)):
        holiday = date(day.year, month, number)
        if holiday.weekday() == 6:
            holiday += timedelta(days=1)
        if day == holiday:
            return False
    nth_weekday = (day.day - 1) // 7 + 1
    if (day.month, day.weekday(), nth_weekday) in ((1, 0, 3), (2, 0, 3), (9, 0, 1), (10, 0, 2), (11, 3, 4)):
        return False
    return not (day.month == 5 and day.weekday() == 0 and day.day >= 25)


def _previous_ny_fed_business_day(day: date) -> date:
    day -= timedelta(days=1)
    while not _is_ny_fed_business_day(day):
        day -= timedelta(days=1)
    return day


def _load_us_full_holidays(repo_root: Path | None) -> set[date]:
    """Load US equity/NY full holidays from `gold/market_calendar.json`."""
    if repo_root is None:
        return set()
    cal_path = Path(repo_root) / "gold/market_calendar.json"
    if not cal_path.is_file():
        return set()
    try:
        raw = json.loads(cal_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    rows = raw.get("vix_session_exceptions") if isinstance(raw, dict) else None
    if not isinstance(rows, dict):
        return set()
    holidays: set[date] = set()
    for key, row in rows.items():
        d = _parse_day(key)
        if d is None or not isinstance(row, dict):
            continue
        if not row.get("windows_et") and row.get("official_close_et") is None:
            holidays.add(d)
    return holidays


def _is_ny_session(day: date, us_holidays: set[date]) -> bool:
    return day.weekday() < 5 and day not in us_holidays


def _previous_ny_session(day: date, us_holidays: set[date]) -> date:
    prev = day - timedelta(days=1)
    while not _is_ny_session(prev, us_holidays):
        prev -= timedelta(days=1)
    return prev


def _check_effr_current(
    gold_snap: dict[str, Any],
    as_of_bjt: datetime | None,
) -> tuple[bool, str | None]:
    """Mirror `gold/edition_validation.py::check_effr_evidence` (delayed/stale EFFR keeps Gate 2 closed!)."""
    if _safe_float(gold_snap.get("effr_pct")) is None:
        return False, "missing effr_pct"

    # Explicit caveat `effr_release_delayed` immediately closes Gate 2
    caveats = gold_snap.get("data_caveats")
    if isinstance(caveats, list) and any(
        isinstance(c, dict) and c.get("id") == "effr_release_delayed"
        for c in caveats
    ):
        return False, "effr_release_delayed caveat active"

    edition_id = str(gold_snap.get("edition_id") or "")
    edition_base = edition_id.split("_r", 1)[0]
    use_verification_time = edition_base >= REFERENCE_RATE_EVIDENCE_STARTS
    observation = _parse_day(gold_snap.get("effr_observation_date"))
    time_key = "effr_verified_at" if use_verification_time else "effr_published_at"
    evidence_time = _parse_bjt_datetime(gold_snap.get(time_key))
    source = gold_snap.get("effr_source")

    if not isinstance(source, str) or not source.startswith("https://"):
        return False, "invalid effr_source"
    url = urlsplit(source)
    official_series = (
        (url.hostname == "fred.stlouisfed.org" and url.path.rstrip("/") in ("/series/EFFR", "/data/EFFR"))
        or (url.hostname == "www.newyorkfed.org" and url.path.rstrip("/") == "/markets/reference-rates/effr")
        or (url.hostname == "markets.newyorkfed.org" and url.path.startswith("/api/rates/unsecured/effr/"))
    )
    if observation is None or evidence_time is None or not official_series:
        return False, "incomplete EFFR provenance"

    cutoff_bjt = as_of_bjt if as_of_bjt is not None else evidence_time
    if evidence_time > cutoff_bjt:
        return False, "EFFR evidence timestamp after snapshot cutoff"

    cutoff_et = cutoff_bjt.astimezone(NEW_YORK)
    if use_verification_time:
        if gold_snap.get("effr_published_at") is not None:
            return False, "deprecated effr_published_at present on new edition"
        if observation >= cutoff_et.date() or not _is_ny_fed_business_day(observation):
            return False, "EFFR observation date invalid for NY Fed calendar"
        if url.hostname == "markets.newyorkfed.org":
            params = parse_qs(url.query, keep_blank_values=True)
            s_list, e_list = params.get("startDate", []), params.get("endDate", [])
            first = _parse_day(s_list[0]) if len(s_list) == 1 else None
            last = _parse_day(e_list[0]) if len(e_list) == 1 else None
            if url.path != "/api/rates/unsecured/effr/search.json" or first is None or last is None or not first <= observation <= last:
                return False, "NY Fed search.json date range mismatch"
        release_day = observation + timedelta(days=1)
        while not _is_ny_fed_business_day(release_day):
            release_day += timedelta(days=1)
        if evidence_time < datetime.combine(release_day, EFFR_RELEASE_TIME, NEW_YORK):
            return False, "EFFR verified before 09:00 ET release"
    else:
        release_et = evidence_time.astimezone(NEW_YORK)
        release_day = release_et.date()
        if not _is_ny_fed_business_day(release_day) or observation != _previous_ny_fed_business_day(release_day):
            return False, "EFFR publish date does not match prior NY Fed business day"
        if release_et.time() < EFFR_RELEASE_TIME:
            return False, "EFFR published before 09:00 ET"

    if _is_ny_fed_business_day(cutoff_et.date()) and cutoff_et.time() >= EFFR_RELEASE_TIME:
        latest_completed_release_day = cutoff_et.date()
    else:
        latest_completed_release_day = _previous_ny_fed_business_day(cutoff_et.date())

    if release_day < latest_completed_release_day:
        return False, f"EFFR stale: release_day={release_day} < expected={latest_completed_release_day}"
    return True, None


def reconciled_gold_rate_spread(gold_snap: dict[str, Any]) -> float | None:
    """Reconcile the snapshot's paired Treasury and effective-rate observations."""
    us2y = _safe_float(gold_snap.get("us2y_pct"))
    effr = _safe_float(gold_snap.get("effr_pct"))
    reported = _safe_float(gold_snap.get("spread_2y_ff_bp"))
    if us2y is None or effr is None or reported is None:
        return None
    if ("us2y_effr_observation_date" in gold_snap
            and gold_snap["us2y_effr_observation_date"] != gold_snap.get("effr_observation_date")):
        return None
    current, _ = _check_effr_current(gold_snap, _parse_bjt_datetime(gold_snap.get("as_of_short")))
    calculated = (Decimal(str(us2y)) - Decimal(str(effr))) * Decimal("100")
    return float(calculated) if current and abs(calculated - Decimal(str(reported))) <= Decimal("0.5") else None


def verify_gold_four_gates(
    gold_snap: dict[str, Any],
    market_state: dict[str, Any] | None = None,
    *,
    repo_root: Path | None = None,
    oil_bars: Sequence[Sequence[Any]] | None = None,
    real_yield_pts: Sequence[tuple[str, float]] | None = None,
    enforce_freshness: bool = True,
    us_holidays: set[date] | None = None,
) -> dict[str, Any]:
    """Exact 4-Gate Gold Verification + Fail-Closed Layer-B `GoldExecutionPolicy`.

    Matches `gold/edition_validation.py:581-628`, `gold/lint_readability.py:452-458`
    (`gold.entry_rules.VIX_CAP_EDITION`), and `equity/lint_equity.py` Gate C1/C2 (mirror check &
    6-hour freshness tolerance).
    """
    edition_id = str(gold_snap.get("edition_id") or "")
    policy = rules_for_edition(edition_id)
    as_of_bjt = _parse_bjt_datetime(gold_snap.get("as_of_short"))
    if us_holidays is None:
        us_holidays = _load_us_full_holidays(repo_root)

    # --- Gate 1: Real Yield (primary matches edition_validation.py:625 FRED DFII10 <= 2.72) ---
    real_yield_fred = _safe_float(gold_snap.get("dfii10_fred_official_pct"))
    real_yield_live = _safe_float(gold_snap.get("dfii10_live_pct"))
    dfii10_20d_peak = _float_or(gold_snap.get("dfii10_20d_peak_pct"), 2.92)
    dfii10_60d_peak = _float_or(gold_snap.get("dfii10_60d_peak_pct"), 2.95)
    gate1_threshold = round(dfii10_20d_peak - 0.20, 2)
    gate1_passed = real_yield_fred is not None and Decimal(str(real_yield_fred)) <= policy.real_yield_limit
    gate1_live_advisory = bool(real_yield_live is not None and Decimal(str(real_yield_live)) > policy.real_yield_limit)

    # --- Gate 2: Rate Spread (exact EFFR currency + Decimal(us2y - effr)*100 <= 55bp) ---
    us2y = _safe_float(gold_snap.get("us2y_pct"))
    effr = _safe_float(gold_snap.get("effr_pct"))
    reported_spread_bp = _safe_float(gold_snap.get("spread_2y_ff_bp"))
    calc_spread_dec: Decimal | None = None
    if us2y is not None and effr is not None:
        calc_spread_dec = (Decimal(str(us2y)) - Decimal(str(effr))) * Decimal("100")
    calc_spread_bp = float(calc_spread_dec) if calc_spread_dec is not None else None
    effr_current, effr_issue = _check_effr_current(gold_snap, as_of_bjt)
    gate2_passed = bool(effr_current and calc_spread_dec is not None and calc_spread_dec <= policy.spread_limit_bp)

    # --- Gate 3: VIX (vix_live if present else vix_close + gold.entry_rules.VIX_CAP_EDITION Decimal cap) ---
    vix_live = _safe_float(gold_snap.get("vix_live"))
    vix_close = _safe_float(gold_snap.get("vix_close"))
    vix_quote_key = "vix_live" if vix_live is not None else "vix_close"
    vix_eff = vix_live if vix_live is not None else vix_close
    vix_10d_rows = gold_snap.get("vix_10d_session_closes") or []
    vix_10d_vals = [
        float(r["close"]) for r in vix_10d_rows
        if isinstance(r, dict) and _safe_float(r.get("close")) is not None
    ]
    vix_10d_peak = max(vix_10d_vals) if vix_10d_vals else _safe_float(gold_snap.get("vix_10d_peak_close"))
    strict_vix_cap = policy.vix_recovery_ceiling is not None
    gate3_passed = bool(vix_eff is not None and vix_eff > 0 and policy.vix_passes(vix_eff, vix_10d_peak))

    # --- Gate 4: NY Close Breakout (mirrors edition_validation.py:615-624 session/cutoff checks) ---
    ny_close = _safe_float(gold_snap.get("spot_gold_ny_close_usd"))
    observed_date = _parse_day(gold_snap.get("spot_gold_ny_close_date"))
    reference_date = _parse_day(gold_snap.get("tier1_gate4_threshold_date"))
    target_date = _parse_day(gold_snap.get("tier1_gate4_target_date"))
    gate4_threshold = _safe_float(gold_snap.get("tier1_gate4_threshold_usd"))
    gate4_next_threshold = _safe_float(gold_snap.get("tier1_gate4_next_threshold_usd"))

    gate4_session_ok = False
    gate4_passed = False
    gate4_session_issue: str | None = None
    if (
        ny_close is not None
        and gate4_threshold is not None
        and ny_close > 0
        and gate4_threshold > 0
        and observed_date is not None
        and reference_date is not None
        and target_date is not None
    ):
        cutoff_et = as_of_bjt.astimezone(NEW_YORK) if as_of_bjt is not None else datetime.combine(target_date, time(18), NEW_YORK)
        sessions_valid = (
            reference_date < target_date
            and reference_date <= observed_date <= target_date
            and (cutoff_et.date() - observed_date) <= timedelta(days=7)
            and (target_date - reference_date) <= timedelta(days=7)
            and all(_is_ny_session(d, us_holidays) for d in (observed_date, reference_date, target_date))
            and reference_date == _previous_ny_session(target_date, us_holidays)
            and datetime.combine(observed_date, time(17), NEW_YORK) <= cutoff_et
        )
        if sessions_valid:
            gate4_session_ok = True
            gate4_passed = bool(observed_date == target_date and ny_close > gate4_threshold)
        else:
            gate4_session_issue = "Gate 4 NY session/cutoff alignment failed"
    else:
        gate4_session_issue = "Gate 4 missing close/threshold/dates"

    recomputed_gates: list[dict[str, Any]] = [
        {
            "id": "real_yield",
            "passed": gate1_passed,
            "fred_official_pct": real_yield_fred,
            "treasury_live_pct": real_yield_live,
            "advisory_live_above_threshold": gate1_live_advisory,
            "threshold_pct": float(policy.real_yield_limit),
            "dynamic_threshold_pct": gate1_threshold,
            "gap_bp": round((real_yield_fred - float(policy.real_yield_limit)) * 100.0, 1) if real_yield_fred is not None else None,
        },
        {
            "id": "rate_spread",
            "passed": gate2_passed,
            "us2y_pct": us2y,
            "effr_pct": effr,
            "effr_observation_date": str(gold_snap.get("effr_observation_date") or ""),
            "effr_current": effr_current,
            "effr_issue": effr_issue,
            "calc_spread_bp": round(calc_spread_bp, 1) if calc_spread_bp is not None else None,
            "reported_spread_bp": reported_spread_bp,
            "threshold_bp": 55.0,
        },
        {
            "id": "vix",
            "passed": gate3_passed,
            "quote_source": vix_quote_key,
            "vix_effective": vix_eff,
            "vix_close": vix_close,
            "vix_live": vix_live,
            "vix_10d_peak_close": round(vix_10d_peak, 2) if vix_10d_peak is not None else None,
            "strict_vix_cap_active": strict_vix_cap,
            "drop_from_peak_pct": (
                round(((vix_eff / vix_10d_peak) - 1.0) * 100.0, 2)
                if (vix_eff is not None and vix_10d_peak and vix_10d_peak > 0)
                else None
            ),
        },
        {
            "id": "ny_close",
            "passed": gate4_passed,
            "session_valid": gate4_session_ok,
            "session_issue": gate4_session_issue,
            "ny_close_usd": ny_close,
            "ny_close_date": observed_date.isoformat() if observed_date else "",
            "target_date": target_date.isoformat() if target_date else "",
            "threshold_usd": gate4_threshold,
            "next_session_threshold_usd": gate4_next_threshold,
        },
    ]

    # --- Cross-Verify Snapshot, Mirror & 6-Hour Freshness (Gate C1/C2 Fail-Closed) ---
    consistency_issues: list[str] = []
    snap_gates = gold_snap.get("tier1_gates") or []
    if len(snap_gates) == 4:
        snap_ids = tuple(str(g.get("id") or "") for g in snap_gates)
        if snap_ids != ENTRY_GATE_IDS:
            consistency_issues.append(f"tier1_gates order mismatch: {snap_ids}")
        for rg, sg in zip(recomputed_gates, snap_gates):
            if rg["passed"] is not sg.get("passed"):
                consistency_issues.append(
                    f"Gate {rg['id']} recomputed={rg['passed']} vs snapshot={sg.get('passed')}"
                )
    if calc_spread_bp is not None and reported_spread_bp is not None and abs(calc_spread_bp - reported_spread_bp) > 0.5:
        consistency_issues.append(
            f"2Y-EFFR spread mismatch: calc={calc_spread_bp:.1f}bp vs reported={reported_spread_bp:.1f}bp"
        )
    if gate4_session_issue:
        consistency_issues.append(gate4_session_issue)

    mirror_forces_lock = False
    freshness_forces_lock = False
    freshness_delta_hours: float | None = None
    mirror = ((market_state or {}).get("markets") or {}).get("gold_mirror_readonly") or {}
    snap_new_buy = gold_snap.get("new_buy_allowed")
    if mirror:
        m_buy = mirror.get("new_buy_allowed")
        m_tier = str(mirror.get("tier_code") or "")
        if m_buy is not snap_new_buy:
            consistency_issues.append("gold_mirror_readonly.new_buy_allowed diverges from gold/data_snapshot.json")
            mirror_forces_lock = True
        if m_buy is not True or m_tier == "Tier 0":
            mirror_forces_lock = True
        if mirror.get("edition_id") and mirror.get("edition_id") != edition_id:
            consistency_issues.append("gold_mirror_readonly.edition_id diverges from gold/data_snapshot.json")

    if enforce_freshness and market_state is not None:
        eq_dt = _parse_bjt_datetime(market_state.get("as_of_cst"))
        if as_of_bjt is None or eq_dt is None:
            consistency_issues.append("Cross-project freshness timestamp malformed (gold vs market_state)")
            freshness_forces_lock = True
        else:
            freshness_delta_hours = round((eq_dt - as_of_bjt).total_seconds() / 3600.0, 2)
            if abs(freshness_delta_hours) > MAX_GOLD_MIRROR_FRESHNESS_HOURS:
                consistency_issues.append(
                    f"Cross-project freshness drift {freshness_delta_hours:+.2f}h exceeds {MAX_GOLD_MIRROR_FRESHNESS_HOURS:.1f}h limit"
                )
                freshness_forces_lock = True

    passed_count = sum(1 for g in recomputed_gates if g["passed"])
    tier_code = str(gold_snap.get("tier_code") or "Tier 0")

    # Fail-Closed Mutex: lock unless EVERY check explicitly confirms green light!
    gold_locked = (
        not gold_buy_authorized(gold_snap, root=repo_root, edition=(market_state or {}).get("edition_id"),
                                cutoff=(market_state or {}).get("as_of_cst"))
        or (passed_count < 4)
        or mirror_forces_lock
        or freshness_forces_lock
    )

    latest_ry = real_yield_live if real_yield_live is not None else real_yield_fred
    stop_loss_half_triggered = bool(latest_ry is not None and latest_ry > dfii10_60d_peak)
    deep_bear_trigger = _check_deep_bear_tail_trigger(oil_bars or [], real_yield_pts or [])

    if gold_locked:
        effective_tier = "Tier 0"
        target_new_tranche_pct = 0.0
        risk_parity_max_weight = 0.0
        action_status_zh = GOLD_LOCKED_ACTION_ZH
    else:
        effective_tier = tier_code if tier_code in ("Tier 1", "Tier 2", "Tier 3") else "Tier 1"
        base_tranche = {"Tier 1": 30.0, "Tier 2": 75.0, "Tier 3": 100.0}.get(effective_tier, 30.0)
        target_new_tranche_pct = round(base_tranche * (0.5 if stop_loss_half_triggered else 1.0), 1)
        risk_parity_max_weight = round(0.15 * (target_new_tranche_pct / 100.0), 4)
        tier_zh = _TIER_PLAIN_ZH.get(effective_tier, "第一档")
        action_status_zh = f"{tier_zh}绿灯放行（目标仓位 {target_new_tranche_pct:.0f}%）"

    if gold_locked:
        assert not any(v in action_status_zh for v in GOLD_FORBIDDEN_BUY_VERBS), (
            f"Forbidden buy verb leaked into locked status: {action_status_zh}"
        )
    assert not re.search(r"\bTier\s*[0-3]\b", action_status_zh, flags=re.IGNORECASE), (
        f"Internal Tier label leaked into reader-facing status: {action_status_zh}"
    )

    return {
        "edition_id": edition_id,
        "as_of_short": gold_snap.get("as_of_short"),
        "tier_code": effective_tier,
        "snapshot_tier_code": tier_code,
        "gates_passed": passed_count,
        "gates_total": 4,
        "gates": recomputed_gates,
        "gold_locked": gold_locked,
        "new_buy_allowed": not gold_locked,
        "target_new_tranche_pct": target_new_tranche_pct,
        "risk_parity_max_weight": risk_parity_max_weight,
        "action_status_zh": action_status_zh,
        "phantom_fv_penalty_pct": 0.0,
        "tranche_ladder_pct": {"Tier 0": 0.0, "Tier 1": 30.0, "Tier 2": 75.0, "Tier 3": 100.0},
        "household_gold_budget_pct_range": [10.0, 15.0],
        "idle_cash_parking": ["511360", "VBIL", "IB01"],
        "freshness_delta_hours": freshness_delta_hours,
        "freshness_within_6h": not freshness_forces_lock,
        "stop_loss_hook": {
            "dfii10_60d_peak_pct": dfii10_60d_peak,
            "current_dfii10_pct": latest_ry,
            "triggered_halve_tranche": stop_loss_half_triggered,
        },
        "deep_bear_tail_trigger": deep_bear_trigger,
        "consistency_checks_ok": len(consistency_issues) == 0,
        "consistency_issues": consistency_issues,
    }


def compute_systemic_liquidity_signal(
    *,
    vix_cur: float | None,
    spread_bp: float | None,
    hy_oas: float | None,
    ccc_oas: float | None,
    cw_cds: float | None,
    sofr_iorb: float | None,
    on_rrp_m: float | None,
    srf_b: float | None,
    btc_20d: float | None,
) -> tuple[str, float]:
    """Two-Stage ATM vs Fed-Pivot credit/liquidity regime classifier (preserves exact 0.0 inputs!)."""
    credit_stress = (
        (max(0.0, (hy_oas - 320.0) / 200.0) * 0.45 if hy_oas is not None else 0.0)
        + (max(0.0, (ccc_oas - 900.0) / 600.0) * 0.35 if ccc_oas is not None else 0.0)
        + (max(0.0, (cw_cds - 600.0) / 800.0) * 0.30 if cw_cds is not None else 0.0)
        + (max(0.0, (srf_b - 5.0) / 30.0) * 0.25 if srf_b is not None else 0.0)
        + (0.25 if on_rrp_m is not None and on_rrp_m < 2000.0 else 0.0)
        + (max(0.0, -btc_20d / 20.0) * 0.25 if btc_20d is not None else 0.0)
    )
    credit_shock = ((hy_oas is not None and hy_oas > 550.0)
                    or (sofr_iorb is not None and sofr_iorb > 20.0))
    if spread_bp is not None and credit_shock and spread_bp < 25.0:
        return "stage2_fed_pivot_bullish", min(1.8, 0.8 + credit_stress)
    if spread_bp is not None and vix_cur is not None and vix_cur > 30.0 and spread_bp > 55.0:
        return "stage1_atm_margin_liquidation", -min(1.5, 0.85 + 0.5 * credit_stress)
    if all(value is None for value in (hy_oas, ccc_oas, cw_cds, on_rrp_m, srf_b, btc_20d)):
        return "insufficient_data", 0.0
    return "elevated_credit_tight_rrp_watch", -min(0.85, 0.45 * credit_stress)


# ---------------------------------------------------------------------------
# 3. Edition Inventory (Supporting Both .json & .json.gz CAS) & Calendar Helpers
# ---------------------------------------------------------------------------

def load_commodity_edition_inventory(repo: Path, edition_id: str, cutoff: str) -> dict[str, dict[str, Any]]:
    """Read the verified inventory from this edition and respect its capture time."""
    folder = repo / "equity/state/edition_inventory" / edition_id
    selected = select_as_of(folder, cutoff_time(cutoff))
    if selected is None or selected[1].get("edition") != edition_id:
        return {}
    _, payload = selected
    return {row["code"]: row for row in payload.get("rows", []) if row.get("code")}


def commodity_etf_quote(
    inventory: dict[str, Any], catalogue: dict[str, Any], currency: str, cutoff: str,
    *, calendar_overrides=None,
) -> dict[str, Any]:
    """Identify the valuation basis before calculating a fund premium or a prior-NAV comparison."""
    end = cutoff_time(cutoff)
    day = end.date().isoformat()
    # Numeric amounts are usable only with their own currency. An independently
    # denominated IOPV observation can still support a comparison.
    if not currency or inventory.get("currency") != currency:
        inventory = {}
    inventory_day = inventory.get("day")
    close = inventory.get("close")
    close_date = inventory_day if positive(close) and inventory_day and inventory_day <= day else None
    close = close if close_date else None
    official_nav = inventory.get("nav")
    nav_source = inventory.get("nav_sources") or "当班基金核对记录"
    nav_date = inventory.get("last_nav_date")
    if not positive(official_nav) or not nav_date or nav_date > day:
        official_nav, nav_date = None, None

    # Old NAVs may be printed in the catalogue even when the current inventory lacks the day's NAV.
    catalogue_day = catalogue.get("updated_at")
    valid_catalogue = bool(catalogue_day and catalogue_day <= day)
    catalogue_currency = catalogue.get("currency")
    # Legacy mainland listings identify CNY through their onshore channel and explicit 元 quote.
    if (not catalogue_currency and catalogue.get("channel") == "境内场内"
            and re.search(r"\d\s*元", str(catalogue.get("premium_note") or ""))):
        catalogue_currency = "CNY"
    if official_nav is None and valid_catalogue and catalogue_currency == currency:
        nav_source = "当期基金目录"
        nav_date, official_nav = extract_last_known_nav_from_text(
            str(catalogue.get("premium_note") or "") + " " + str(catalogue.get("aum") or ""),
            as_of_date=end.date(),
        )
    from .etf_inventory_helper import validated_premium_observation

    observation = validated_premium_observation(
        {**catalogue, **inventory}, cutoff, require_latest_session=True, calendar_overrides=calendar_overrides,
    ) if inventory else None
    comparand = None
    if observation:
        close, close_date = observation["close"], observation["day"]
        comparand = {"kind": "same_time_iopv" if observation["basis"] == "same_time_iopv" else "same_date_official_nav",
                     "value": observation["nav"], "observed_at": observation["observed_at"],
                     "evidence": observation["evidence"], "source": nav_source}
    prior_change = None
    if close_date and nav_date and nav_date < close_date and positive(official_nav):
        prior_change = round((close / official_nav - 1.0) * 100.0, 2)
    return {
        "close": close, "close_date": close_date, "nav": official_nav, "nav_date": nav_date,
        "premium_pct": observation["premium_pct"] if observation else None,
        "premium_basis": comparand, "prior_nav_change_pct": prior_change,
    }


def _extract_calendar_vol_impulses(
    future_events: list[dict],
    as_of_date: date,
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """Map upcoming 14-day scheduled events to strictly `vol_only=True` causal node cones."""
    vol_only: dict[str, float] = {}
    upcoming_summary: list[dict[str, Any]] = []

    def _add_v(nid: str, w: float) -> None:
        vol_only[nid] = vol_only.get(nid, 0.0) + w

    for ev in future_events:
        ev_date = date.fromisoformat(ev["date_cst"])
        days_until = (ev_date - as_of_date).days

        title = str(ev.get("title") or "")
        cat = str(ev.get("category") or "")
        reg = str(ev.get("region") or "")
        tier = str(ev.get("impact_tier") or "P1")
        tier_mult = 1.0 if tier == "P0" else 0.65
        weight = tier_mult * time_decay(-float(days_until), 10.0)
        if weight < 0.05:
            continue

        mapped_nodes: list[str] = []
        if any(k in title for k in ("美联储", "FOMC", "议息", "央行", "日本银行", "欧央行", "英央行")) or cat == "central_bank":
            _add_v("G4_CB_RATE_PATH_DXY", weight)
            _add_v("GOLD_REAL_YIELD_REGIME", 0.75 * weight)
            mapped_nodes.extend(["G4_CB_RATE_PATH_DXY", "GOLD_REAL_YIELD_REGIME"])
        if any(k in title for k in ("非农", "就业", "失业救济", "CPI", "通胀", "物价", "PCE", "JOLTS", "GDP")):
            _add_v("GOLD_REAL_YIELD_REGIME", 0.85 * weight)
            _add_v("GOLD_BREAKEVEN_INFLATION", 0.65 * weight)
            mapped_nodes.extend(["GOLD_REAL_YIELD_REGIME", "GOLD_BREAKEVEN_INFLATION"])
        if any(k in title for k in ("产油国", "OPEC", "JMMC", "原油", "航运", "石油")) or cat == "geopolitics_energy":
            _add_v("OPEC_COMPLIANCE_QUOTA", weight)
            _add_v("HORMUZ_REDSEA_SHIPPING", 0.60 * weight)
            mapped_nodes.extend(["OPEC_COMPLIANCE_QUOTA", "HORMUZ_REDSEA_SHIPPING"])
        if any(k in title for k in ("外汇储备", "黄金储备", "官方储备资产", "外管局", "SAFE")):
            _add_v("GOLD_CB_STRUCTURAL_BID", 0.85 * weight)
            mapped_nodes.append("GOLD_CB_STRUCTURAL_BID")
        if any(k in title for k in ("持仓报告", "CFTC")):
            _add_v("GOLD_POSITIONING_CROWDING", 0.70 * weight)
            mapped_nodes.append("GOLD_POSITIONING_CROWDING")
        if any(k in title for k in ("PMI", "ISM", "采购经理", "制造业", "工业生产", "进出口", "贸易差额")):
            _add_v("CN_PMI_GLOBAL_MFG_CYCLE", 0.70 * weight)
            mapped_nodes.append("CN_PMI_GLOBAL_MFG_CYCLE")
        if any(k in title for k in ("国债", "交割", "拍卖", "流动性", "赎回", "BCRED")) or cat == "liquidity_treasury":
            _add_v("SYSTEMIC_CREDIT_ATM_LIQUIDITY", 0.80 * weight)
            mapped_nodes.append("SYSTEMIC_CREDIT_ATM_LIQUIDITY")

        if mapped_nodes:
            upcoming_summary.append(
                {
                    "event_id": ev.get("event_id"),
                    "date_cst": ev_date.isoformat(),
                    "days_until": days_until,
                    "region": reg,
                    "title": title,
                    "scheduled_time_cst": ev.get("time_cst"),
                    "source_url": ev.get("source_url"),
                    "mapped_vol_only_nodes": sorted(set(mapped_nodes)),
                    "weight": round(weight, 3),
                }
            )

    return vol_only, upcoming_summary


# ---------------------------------------------------------------------------
# 4. Main Commodity Causal State Builder
# ---------------------------------------------------------------------------

def _visible_manufacturing_pmi(calendar: dict, cutoff: str, *, material_reader=None) -> dict[str, Any] | None:
    """Read the official headline index from the bytes known at the model cutoff."""
    if material_reader is None:
        return None
    candidates = [row for row in calendar.get("event_records") or ()
                  if isinstance(row, dict) and row.get("indicator") == "cn_manufacturing_pmi"]
    documents = {}

    def read_once(path):
        if path not in documents:
            documents[path] = material_reader(path)
        return documents[path]

    records = policy_news({**calendar, "policy_briefs": [], "event_records": candidates}, cutoff,
                          material_reader=read_once)
    oldest_release = cutoff_time(cutoff).date() - timedelta(days=MAX_NEWS_AGE_DAYS)
    observations = []
    for row in records:
        if row.get("source_kind") != "authority" or news_status(row) not in {"confirmed", "effective"}:
            continue
        originals = [item for item in candidates if all(item.get(key) == row.get(key)
                     for key in ("event_id", "revision", "source_url", "received_at"))]
        if len(originals) != 1:
            continue
        published_at = cutoff_time(row["published_at"])
        received_at = cutoff_time(row["received_at"])
        source = urlsplit(row["source_url"])
        release = re.fullmatch(r"/(?:sj/(?:zxfb|zxfbhjd)|zwfwck/sjfb)/(\d{6})/t(\d{8})_\d+\.html", source.path)
        previous_month = published_at.date().replace(day=1) - timedelta(days=1)
        if (source.netloc.lower() not in {"www.stats.gov.cn", "stats.gov.cn"} or not release
                or release.groups() != (published_at.strftime("%Y%m"), published_at.strftime("%Y%m%d"))
                or published_at.date() < oldest_release):
            continue
        original, = originals
        if "primary" not in news_materials.checked_material_roles(original, read_once):
            continue
        proof = next(doc for doc in original["material"]["documents"] if doc["role"] == "primary")
        try:
            packet = json.loads(read_once(news_materials.material_path(proof["receipt_sha256"])))
            if packet["media"] != "html":
                continue
            raw = b64decode(packet["body_b64"], validate=True)
            title = re.search(r"<title>\s*((\d{4})年(\d{1,2})月份?中国采购经理指数运行情况)\s*-\s*国家统计局\s*</title>",
                              raw.decode("utf-8-sig"), flags=re.IGNORECASE)
        except (OSError, KeyError, TypeError, ValueError):
            continue
        if not title:
            continue
        original_title, year, month = title.groups()
        period = f"{year}-{int(month):02d}"
        if period not in {published_at.strftime("%Y-%m"), previous_month.strftime("%Y-%m")}:
            continue
        values = re.findall(rf"{int(month)}\s*月份[,，]\s*制造业采购经理指数\s*\(\s*PMI\s*\)\s*为\s*(\d+(?:\.\d+)?)\s*%",
                            news_materials._source_text(raw, "html"))
        if not values or len(set(values)) != 1 or not 0 <= (value := float(values[0])) <= 100:
            continue
        actual = row.get("actual")
        if actual is not None and (not isinstance(actual, dict) or actual.get("value") != value
                                   or actual.get("period") != period):
            continue
        observations.append((period, published_at, received_at, row["event_id"], {
            "basis": "authority_record", "value": value, "unit": "index_points", "period": period,
            "source_url": row["source_url"], "original_title": original_title,
            "original_sha256": packet["receipt"]["source_sha256"], "primary_receipt_sha256": proof["receipt_sha256"],
            "published_at": published_at.isoformat(), "received_at": received_at.isoformat(),
            "verified_at": original["material"]["verified_at"],
        }))
    return max(observations, key=lambda observation: observation[:4])[-1] if observations else None


def _weekdays_after(first: date, last: date) -> int:
    weeks, rest = divmod(max(0, (last - first).days), 7)
    return weeks * 5 + sum((first.weekday() + i) % 7 < 5 for i in range(1, rest + 1))


_TRANSPORT_SUBJECT = (
    r".+(?:航道|海峡|运河|航线|港口)|"
    r".+ (?:shipping lane|tanker route|canal|port|strait)|(?:the )?strait of .+"
)
_ENERGY_SUBJECT = (
    r".+(?:原油|石油|天然气|液化天然气|煤炭)(?:产量|供应|输送|出口|装运)|"
    r".+ (?:crude oil|oil|natural gas|lng|coal) (?:production|supply|deliveries|exports|shipments)"
)
_COMMODITY_ACTION_PROOFS = {
    "producer_quota_change": (
        r".+(?:原油|石油|天然气)产量配额|.+ (?:crude oil|oil|natural gas) production quotas?",
        r"已(?:上调|下调)|(?:has been|have been|was|were) (?:raised|cut)",
        r"raised|cut|已(?:上调|下调)",
    ),
    "transport_disruption": (
        _TRANSPORT_SUBJECT,
        r"已(?:关闭|中断|暂停通航)|(?:has been|was) (?:closed|suspended)",
        r"closed|suspended|已(?:关闭|中断|暂停)",
    ),
    "transport_restoration": (
        _TRANSPORT_SUBJECT,
        r"已(?:重新开放|恢复通航)|(?:has reopened|(?:has been|was) reopened)",
        r"reopened|已(?:重新开放|恢复)",
    ),
    "energy_supply_disruption": (
        _ENERGY_SUBJECT,
        r"已(?:暂停|中断|停止)|(?:has been|have been|was|were) (?:halted|interrupted|suspended)",
        r"halted|interrupted|suspended|已(?:暂停|中断|停止)",
    ),
    "energy_supply_restoration": (
        _ENERGY_SUBJECT,
        r"已(?:恢复|重启)|(?:(?:has|have) resumed|(?:has been|have been|was|were) restored)",
        r"resumed|restored|已(?:恢复|重启)",
    ),
    "sanction_takes_effect": (
        r"针对.+(?:原油|石油|天然气|煤炭|金属|铜|铝|镍|铁矿石).*(?:的)?制裁|"
        r"sanctions on .+(?:crude oil|oil|natural gas|coal|metal|copper|aluminium|aluminum|nickel|iron ore).*",
        r"已(?:生效|实施)|(?:entered into force|took effect)",
        r"implemented|brought into force|已实施",
    ),
}
_ACTION_MONTH = r"(?:Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)"
_ACTION_ZONE = r"(?:Z|\s*(?:UTC|GMT|[+-]\d{2}:?\d{2}))"
_ACTION_TIME = r"\d{2}:\d{2}(?::\d{2})?"
_COMMODITY_ACTION_CLOCK = re.compile(
    rf"(?<!\d)(?:\d{{4}}-\d{{2}}-\d{{2}}[T ]{_ACTION_TIME}{_ACTION_ZONE}|"
    rf"(?:{_ACTION_MONTH} \d{{1,2}},? \d{{4}}|\d{{1,2}} {_ACTION_MONTH} \d{{4}})"
    rf"(?: at |,? ){_ACTION_TIME}{_ACTION_ZONE}|"
    rf"北京时间\s*\d{{4}}年\d{{1,2}}月\d{{1,2}}日\s*{_ACTION_TIME})(?![\w:])",
    re.IGNORECASE,
)
_COMMODITY_NON_OPERATIVE = re.compile(
    r"草案|拟议|计划|可能|尚未|并未|從未|从未|没有暂停|沒有暫停|预计|如果|假设|演练|传闻|傳聞|"
    r"辟谣|闢謠|否认|否認|虚假|误报|未经证实|"
    r"\b(?:draft|proposal|proposed|plans?|planned|if|expected|will|would|could|might|scenario|simulation|"
    r"exercise|drill|not|never|requested|seeks?|considering|mock|example only|"
    r"rumou?rs?|denied|false|falsely|alleged|unconfirmed|incorrect)\b",
    re.IGNORECASE,
)
_TRANSPORT_OPEN = re.compile(r"航道正常|正常通航|\b(?:operating normally|remains open)\b", re.IGNORECASE)
_ACTION_EFFECTIVE = re.compile(
    r"该(?:措施|决定)(?:已于|生效时刻|生效时间)|\b(?:this|the) (?:measure|order|decision) "
    r"(?:took effect|entered into force)\b", re.IGNORECASE,
)
_ACTION_REFERENCE_CLOCK = re.compile(
    r"截至|截止至|发布于|报道于|昨日|前一日|早些时候|\b(?:as of|published|reported at|updated at|"
    r"yesterday|the previous day|earlier)\b", re.IGNORECASE,
)
_ACTION_END = re.compile(
    r"措施终止|停止生效|失效|有效期至|解除时间|\b(?:expired|expires|ended|ends|lifted|until|rescinded)\b", re.IGNORECASE,
)


def _commodity_proof_clock(value):
    value = re.sub(r"\s*(?:UTC|GMT)$", "+00:00", value, flags=re.IGNORECASE)
    if value.startswith("北京时间"):
        value = re.sub(
            r"北京时间\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*",
            lambda m: f"{m[1]}-{int(m[2]):02d}-{int(m[3]):02d}T", value,
        ) + "+08:00"
    try:
        return cutoff_time(value)
    except ValueError:
        pass
    value = " ".join(re.sub(r",|\bat\b", "", value, flags=re.IGNORECASE).split())
    value = re.sub(r"\s+(?=[+-]\d{2}:?\d{2}$)", "", value)
    for layout in ("%B %d %Y", "%b %d %Y", "%d %B %Y", "%d %b %Y"):
        for clock in ("%H:%M:%S", "%H:%M"):
            try:
                return datetime.strptime(value, f"{layout} {clock}%z").astimezone(BEIJING)
            except ValueError:
                continue
    return None


def _commodity_operation(subject, passive, active):
    named = re.escape(subject)
    connector = r"(?:\s|[,，:：(）()]|\bat\b|\bon\b|于|在)*"
    return rf"(?<![A-Za-z0-9])(?:{named}{connector}(?:{passive})|(?:{active}){connector}{named})(?![A-Za-z0-9])"


def _confirmed_commodity_action(event, primary, cutoff, *, source_statements=()):
    """Check the operative claim inside the already verified primary quote."""
    action = event.get("confirmed_action")
    if not isinstance(action, dict) or set(action) != {"type", "subject", "occurred_at"}:
        return None
    if not all(isinstance(action[field], str) and action[field].strip() for field in action):
        return None
    rule = _COMMODITY_ACTION_PROOFS.get(action["type"])
    quote = primary.get("quote")
    if rule is None or not isinstance(quote, str):
        return None
    subject = news_materials._normalize(action["subject"])
    if not 5 <= len(subject) <= 140 or _COMMODITY_NON_OPERATIVE.search(subject):
        return None
    subject_pattern, passive, active = rule
    if not re.fullmatch(subject_pattern, subject, re.IGNORECASE):
        return None
    operation = _commodity_operation(subject, passive, active)
    proof = news_materials._normalize(quote)
    context = (proof, event.get("headline", ""), event.get("summary", ""), *source_statements)
    if any(_COMMODITY_NON_OPERATIVE.search(value) for value in context):
        return None
    if action["type"] == "transport_disruption" and any(_TRANSPORT_OPEN.search(value) for value in context):
        return None
    action_clocks, effect_clocks, expiry_clocks = set(), set(), set()
    for sentence in re.split(r"[。！？!?；;]|(?<!\.[A-Za-z])\.(?=\s|$)", proof):
        stamps = {_commodity_proof_clock(match[0]) for match in _COMMODITY_ACTION_CLOCK.finditer(sentence)}
        if _ACTION_END.search(sentence):
            if len(stamps) != 1 or None in stamps or re.search(operation, sentence, re.IGNORECASE):
                return None
            expiry_clocks.update(stamps)
            continue
        if len(stamps) != 1 or None in stamps:
            continue
        statement = _COMMODITY_ACTION_CLOCK.sub(" ", sentence)
        if re.search(operation, statement, re.IGNORECASE) and not _ACTION_REFERENCE_CLOCK.search(statement):
            action_clocks.update(stamps)
        if _ACTION_EFFECTIVE.search(statement):
            effect_clocks.update(stamps)
    effect = event.get("effect") or {}
    try:
        occurred = cutoff_time(action["occurred_at"])
        start = cutoff_time(effect["effective_at"])
        expires = cutoff_time(effect["expires_at"]) if effect["expires_at"] else None
        published = cutoff_time(event["published_at"])
    except (KeyError, TypeError, ValueError):
        return None
    if (action_clocks != {occurred} or (effect_clocks or action_clocks) != {start}
            or not occurred <= start <= published <= cutoff):
        return None
    if expiry_clocks and expiry_clocks != {expires}:
        return None
    if expires is not None and expires <= cutoff:
        return None
    return occurred, start, expires


def _commodity_price_scope(action, quote):
    """Return the narrow benchmark set and the direct physical-supply direction."""
    subject = news_materials._normalize(action["subject"])
    named_targets = {target for target, pattern in (
        ("cmd_CL", r"\b(?:WTI|West Texas Intermediate)\b|西德克萨斯原油"),
        ("cmd_SC0", r"\b(?:Shanghai crude oil|INE crude oil)\b|上海(?:国际能源交易中心)?原油"),
        ("cmd_NG", r"\bHenry Hub\b|亨利港"),
        ("cmd_OIL", r"\bBrent\b|布伦特原油"),
    ) if re.search(pattern, subject, re.I)}
    non_crude = re.search(r"\b(?:natural gas|LNG|coal)\b|天然[气氣]|煤炭", subject, re.I)
    crude = re.search(r"\b(?:crude oil|oil)\b|原油|石油", subject, re.I)
    if len(named_targets) > 1 or re.search(r"\bindexed\b|挂[钩鈎]|掛[鉤鈎]", subject, re.I):
        return None
    if named_targets:
        target = named_targets.pop()
        if (target == "cmd_NG" and (crude or re.search(r"\b(?:LNG|coal)\b|液化天然[气氣]|煤炭", subject, re.I))
                or target != "cmd_NG" and non_crude):
            return None
    elif re.search(r"\bcrude oil\b|原油", subject, re.I) and not non_crude:
        target = "cmd_OIL"
    else:
        return None
    kind = action["type"]
    if kind in {"transport_disruption", "energy_supply_disruption"}:
        return target, "up"
    if kind in {"transport_restoration", "energy_supply_restoration"}:
        return target, "down"
    if kind == "producer_quota_change":
        statement = _COMMODITY_ACTION_CLOCK.sub(" ", news_materials._normalize(quote))
        movements = {direction for direction, passive, active in (
            ("up", r"已下调|已下調|(?:has been|have been|was|were) cut", r"cut|已下调|已下調"),
            ("down", r"已上调|已上調|(?:has been|have been|was|were) raised", r"raised|已上调|已上調"),
        ) if re.search(_commodity_operation(subject, passive, active), statement, re.I)}
        if len(movements) == 1:
            return target, movements.pop()
    return None


def select_commodity_news_context(calendar, cutoff, **material_source):
    """Open originals only for commodity-related event histories, including their later revisions."""
    records = [record for record in calendar.get("event_records") or ()
               if not event_record_error(record, validate_materials=False)]
    commodity_ids = {
        record["event_id"] for record in records
        if any(exposure["instrument_id"] in BENCHMARK_BY_ID or exposure["instrument_id"] in ALL_17_ETF_SPECS
               for exposure in record.get("exposures", ()))
    }
    selected = {**calendar, "policy_briefs": [],
                "event_records": [record for record in records if record["event_id"] in commodity_ids]}
    return policy_news(selected, cutoff, **material_source)


def _commodity_news_assessments(visible_news, directional_evidence, cutoff):
    """Keep verified, asset-specific mechanisms visible even without a fitted price adjustment."""
    used = {(row["event_id"], row["instrument_id"], row["horizon_sessions"], row["direction"], row["mechanism"]): row
            for row in directional_evidence}
    targets = {}
    for event in visible_news:
        if news_status(event) not in {"confirmed", "effective"} or event.get("material_status") != "verified":
            continue
        effect = event.get("effect")
        if effect and news_materials.effect_state(effect, cutoff) != "active":
            continue
        for exposure in event.get("exposures", ()):
            target = exposure["instrument_id"]
            if target not in BENCHMARK_BY_ID and target not in ALL_17_ETF_SPECS:
                continue
            horizon = exposure["horizon_sessions"]
            applied = used.get((event["event_id"], target, horizon, exposure["direction"], exposure["mechanism"]))
            horizons = [days for days in (5, 20, 60) if applied and applied["remaining_horizon_weekdays"] >= days]
            targets.setdefault(target, []).append({
                "event_id": event["event_id"], "revision": event["revision"], "headline": event["headline"],
                "source_url": event["source_url"], "known_at": record_available_at(event).isoformat(),
                "mechanism": exposure["mechanism"], "invalidation": exposure["invalidation"],
                "direction": exposure["direction"], "horizon_sessions": horizon,
                "candidate_nodes": sorted(applied["magnitudes"]) if applied else [],
                "forecast_horizons_applied": horizons,
            })
    return targets


def build_commodity_causal_state(
    repo_root: Path,
    *,
    include_live_fetch: bool = False,
    as_of_override: str | None = None,
) -> dict[str, Any]:
    """Fuse all SSOT stores into saturated 34-node commodity impulses, 4-gate Gold policy & ETF frictions."""
    repo = Path(repo_root).resolve()
    lock_ctx = state_read_lock(repo) if state_read_lock is not None else nullcontext()

    with lock_ctx:
        gold_snap = json.loads((repo / "gold/data_snapshot.json").read_text(encoding="utf-8"))
        market_state = json.loads((repo / "equity/state/market_state.json").read_text(encoding="utf-8"))
        core_klines = json.loads((repo / "equity/state/klines/core.json").read_text(encoding="utf-8"))
        etf_onshore_kl = json.loads((repo / "equity/state/klines/etfs_onshore.json").read_text(encoding="utf-8"))
        etf_offshore_kl = json.loads((repo / "equity/state/klines/etfs_offshore.json").read_text(encoding="utf-8"))
        etf_universe = json.loads((repo / "equity/state/etf_universe.json").read_text(encoding="utf-8"))
        policy_calendar = json.loads((repo / "equity/state/policy_calendar.json").read_text(encoding="utf-8"))
        deep_dossiers = json.loads((repo / "equity/state/deep_dossiers.json").read_text(encoding="utf-8"))

    edition_id = str(market_state.get("edition_id") or "")
    snap_date = _parse_iso_date(market_state.get("as_of_cst"), date(2026, 11, 30))
    as_of_date = _parse_iso_date(as_of_override, snap_date) if as_of_override else snap_date
    news_cutoff = market_state.get("as_of_cst")
    if not news_cutoff:
        raise ValueError("商品刊期截点缺失")
    gold_time = gold_snapshot_time(gold_snap, edition=edition_id, cutoff=news_cutoff)
    legacy_gold_time = _parse_bjt_datetime(gold_snap.get("as_of_short"))
    if legacy_gold_time is not None and legacy_gold_time > cutoff_time(news_cutoff):
        raise ValueError("黄金快照晚于商品刊期截点")
    if gold_time is None:
        gold_snap = {}
    require_nonhistorical_override(as_of_override, news_cutoff)
    if as_of_date != snap_date:
        raise ValueError("指定日期缺少完整封存的商品输入")
    visible_news = policy_news(policy_calendar, news_cutoff)
    max_date_iso = as_of_date.isoformat()

    def visible_klines(doc):
        generated_at = doc.get("generated_at_cst")
        if not shard_available_for_cutoff(
            news_cutoff,
            edition_id=doc.get("edition_id"),
            generated_at=generated_at,
        ):
            return {}
        bounded = filter_shard_document_at_cutoff(doc, news_cutoff)
        stop_dt = _timestamp(news_cutoff)
        gen_dt = _timestamp(generated_at)
        effective_dt = (
            min(stop_dt, gen_dt)
            if (stop_dt is not None and gen_dt is not None)
            else (stop_dt or gen_dt)
        )
        effective_iso = effective_dt.isoformat() if effective_dt is not None else news_cutoff
        return _truncate_kline_bundle(bounded, max_date_iso, effective_iso, market_state.get("calendar_overrides"))

    core_klines = visible_klines(core_klines)
    etf_onshore_kl = visible_klines(etf_onshore_kl)
    etf_offshore_kl = visible_klines(etf_offshore_kl)

    inventory_by_code = load_commodity_edition_inventory(repo, edition_id, news_cutoff)
    stitched = build_stitched_commodity_universe(
        repo, core_klines=core_klines, include_live_fetch=include_live_fetch, max_date=max_date_iso, cutoff=news_cutoff
    )
    archive = stitched["archive"]
    stitched_bm = stitched["stitched_benchmarks"]
    core_series = core_klines.get("series") or {}

    # 1. Exact 4-Gate Gold Tier-0/Tier-1 Verification & Fail-Closed Execution Policy
    ry_pts = archive.get("real_yield_series") or []
    treasury_real = treasury_snapshot_observation(
        gold_snap, "dfii10_live_pct", gold_time, archive_day=ry_pts[-1][0] if ry_pts else None,
    )
    us_holidays = _load_us_full_holidays(repo)
    gold_price_clocks = {
        "spot_gold_live": gold_price_clock(gold_snap, "spot_gold_live", gold_time),
        "spot_gold_ny_close": gold_ny_close_clock(gold_snap, gold_time, us_holidays),
        "sge_au9999_day": gold_price_clock(gold_snap, "sge_au9999_day", gold_time),
    }
    gate_snapshot = {**gold_snap, "dfii10_live_pct": treasury_real["yield_pct"] if treasury_real else None}
    if gold_price_clocks["spot_gold_ny_close"] is None:
        gate_snapshot["spot_gold_ny_close_usd"] = None
    gold_policy = verify_gold_four_gates(
        gate_snapshot,
        market_state,
        repo_root=repo,
        oil_bars=stitched_bm.get("cmd_OIL"),
        real_yield_pts=archive.get("real_yield_series"),
        us_holidays=us_holidays,
    )

    # 2. Same-Timestamp SGE Parity Guard (plain Chinese caveat — zero raw JSON field leaks!)
    # The scalar in the edition contains no three-leg quote clocks or authenticated pair.
    sge_same_ts_prem = None
    caveats: list[dict[str, str]] = []
    if sge_same_ts_prem is None:
        caveats.append(
            {
                "id": "sge_same_ts_parity_unsynchronized",
                "severity": "info",
                "detail_zh": "境内外同刻黄金溢价待核：缺少120秒内同刻（上金所Au99.99、伦敦现货金与人民币汇率）快照，严禁跨时点拼凑境内外溢价。",
            }
        )
    if stitched["eia_fallback"].get("archive_api_429_issues"):
        caveats.append(
            {
                "id": "eia_demo_key_429_fallback_ready",
                "severity": "info",
                "detail_zh": "美国能源信息署公开演示接口历史返回限流错误，已启用免密钥FRED与WPSR静态报表兜底通道。",
            }
        )

    # The legacy scenario strings lack a dated quote or model-ready probability source.
    g4_probs = {
        "fed_dec_hike_pct": None, "ecb_dec_hike_pct": None,
        "boe_dec_hike_pct": None, "boj_dec_hike_pct": None,
    }

    # 4. Regime-Switching TIPS Weight w_TIPS(t)
    tips_coupling = _compute_dynamic_tips_weight(
        stitched_bm.get("cmd_XAU") or [],
        archive.get("real_yield_series") or [],
    )
    w_tips = float(tips_coupling["w_tips"])

    # 5. Compute Raw Intensities across ALL 34 Commodity Factor Nodes (ZERO falsy-zero fallbacks!)
    raw_nodes: dict[str, float] = {}
    node_evidence: dict[str, str] = {}

    def _set_node(nid: str, val: float, ev_zh: str) -> None:
        if nid in COMMODITY_FACTOR_NODES and math.isfinite(val):
            raw_nodes[nid] = raw_nodes.get(nid, 0.0) + val
            prev = node_evidence.get(nid)
            node_evidence[nid] = f"{prev}；{ev_zh}" if prev else ev_zh

    macro_anchors = dated_macro_anchors(gold_snap, news_cutoff)

    # --- Ring C1: Gold & Monetary Macro (9 nodes) ---
    ry_cur = _first_float(
        treasury_real["yield_pct"] if treasury_real else None,
        ry_pts[-1][1] if ry_pts else None,
        default=None,
    )
    ry_20d_chg = (ry_pts[-1][1] - ry_pts[-21][1]) if len(ry_pts) >= 21 else None
    ry_raw = w_tips * (((ry_cur - 2.20) / 0.50 if ry_cur is not None else 0.0)
                      + (0.85 * (ry_20d_chg / 0.25) if ry_20d_chg is not None else 0.0))
    ry_note = "实际利率观察待核"
    if ry_cur is not None:
        day = treasury_real["observed_on"] if treasury_real else ry_pts[-1][0]
        ry_note = f"{day} 10年实际利率 {ry_cur:.2f}%"
    if ry_20d_chg is not None:
        ry_note += f"，公开档20点变化 {ry_20d_chg:+.2f} 个百分点"
    _set_node(
        "GOLD_REAL_YIELD_REGIME",
        ry_raw,
        f"{ry_note}，模型耦合权重 {w_tips:.2f}",
    )

    t10yie = macro_anchors.get("t10yie_fred_pct", {}).get("value")
    oil_bars = stitched_bm.get("cmd_OIL")
    brent_cur = _bars_last_close(oil_bars)
    oil_20d_ret = _bars_return_pct(oil_bars, 20)
    be_raw = (t10yie - 2.25) / 0.35 if t10yie is not None else 0.0
    inflation_note = []
    if t10yie is not None:
        t10yie_day = macro_anchors["t10yie_fred_pct"]["observation_date"]
        inflation_note.append(f"{t10yie_day} FRED十年盈亏平衡通胀 {t10yie:.2f}%")
    if oil_20d_ret is not None:
        be_raw += 0.35 * max(-1.0, min(1.0, oil_20d_ret / 15.0))
        inflation_note.append(f"布油日线20日收益 {oil_20d_ret:+.1f}%")
    _set_node("GOLD_BREAKEVEN_INFLATION", be_raw, "；".join(inflation_note))

    safe_row = archive.get("safe_reserves") or {}
    safe_chg = _float_or(safe_row.get("change"), 0.0)
    safe_yoy = _float_or(safe_row.get("yoy_pct"), 0.0)
    auction_day = snapshot_observation_day(gold_snap, "us_7y_auction_observation_date", as_of_date)
    tail_bp = _safe_float(gold_snap.get("us_7y_auction_tail_bp")) if auction_day else None
    indirects = _safe_float(gold_snap.get("us_7y_auction_indirects_pct")) if auction_day else None
    cb_raw = (
        max(0.0, min(1.2, safe_chg / 60.0)) * 0.65
        + max(0.0, min(1.0, safe_yoy / 5.0)) * 0.45
    )
    reserve_evidence = [f"SAFE月增{safe_chg:+.0f}万oz(YoY {safe_yoy:+.2f}%)"]
    if tail_bp is not None:
        cb_raw += max(0.0, tail_bp / 1.5) * 0.35
        reserve_evidence.append(f"{auction_day} 美债7年期尾差 {tail_bp:+.1f} 个基点")
    if indirects is not None:
        cb_raw += max(0.0, (64.0 - indirects) / 10.0) * 0.30
        reserve_evidence.append(f"{auction_day} 间接认购 {indirects:.1f}%")
    if tail_bp is None and indirects is None:
        reserve_evidence.append("美债7年期拍卖观察日待核")
    _set_node(
        "GOLD_CB_STRUCTURAL_BID",
        cb_raw,
        "；".join(reserve_evidence),
    )

    spread_bp = reconciled_gold_rate_spread(gold_snap)
    curve_pressure = max(-1.0, min(1.5, (spread_bp - 25.0) / 55.0)) if spread_bp is not None else 0.0
    spread_note = f"{spread_bp:+.0f}bp" if spread_bp is not None else "同日值待核"
    dxy_bars = (core_series.get("fx_DXY") or {}).get("bars") or []
    dxy_20d = _bars_return_pct(dxy_bars, 20)
    dxy_cur = _bars_last_close(dxy_bars)
    dxy_note = f"美元指数最后一条日线 {dxy_bars[-1][0]} {dxy_cur:.2f}" if dxy_cur is not None else "美元指数日线待核"
    if dxy_20d is not None:
        dxy_note += f"，20日收益 {dxy_20d:+.2f}%"
    g4_raw = curve_pressure * 0.65
    if dxy_20d is not None:
        g4_raw += max(-1.0, min(1.0, dxy_20d / 3.0)) * 0.55
    _set_node(
        "G4_CB_RATE_PATH_DXY",
        g4_raw,
        f"2Y-FF={spread_note}，央行议息概率缺可核盘口，{dxy_note}",
    )

    vix_anchor = live_vix_anchor(gold_snap, news_cutoff)
    vix_cur = (vix_anchor or {}).get("value")
    hy_oas = macro_anchors.get("hy_oas_bp", {}).get("value")
    ccc_oas = macro_anchors.get("ccc_oas_bp", {}).get("value")
    rrp_day = snapshot_observation_day(gold_snap, "on_rrp_observation_date", as_of_date)
    on_rrp_m = _safe_float(gold_snap.get("on_rrp_usd_m")) if rrp_day else None
    btc_bars = (core_series.get("crypto_BTC") or {}).get("bars")
    btc_usd = _safe_float(gold_snap.get("btc_usd"))
    if btc_usd is None:
        btc_usd = _bars_last_close(btc_bars)
    btc_20d = _bars_return_pct(btc_bars, 20)

    liq_stage, sys_liq_raw = compute_systemic_liquidity_signal(
        vix_cur=vix_cur,
        spread_bp=spread_bp,
        hy_oas=hy_oas,
        ccc_oas=ccc_oas,
        cw_cds=None,
        sofr_iorb=None,
        on_rrp_m=on_rrp_m,
        srf_b=None,
        btc_20d=btc_20d,
    )
    credit_notes = [f"阶段={liq_stage}"]
    for label, value in (("盘中VIX", vix_cur), ("高收益债利差（基点）", hy_oas), ("CCC利差（基点）", ccc_oas)):
        credit_notes.append(f"{label} {value:.2f}" if value is not None else f"{label}待核")
    credit_notes.append("常备回购实收待核")
    credit_notes.append(f"{rrp_day} 隔夜逆回购 {on_rrp_m:.0f} 百万美元" if on_rrp_m is not None else "隔夜逆回购观察日待核")
    credit_notes.append(f"比特币只读温度计 {btc_usd:,.0f} 美元（配置0%）" if btc_usd is not None else "比特币只读温度计报价待核（配置0%）")
    _set_node(
        "SYSTEMIC_CREDIT_ATM_LIQUIDITY",
        sys_liq_raw,
        "；".join(credit_notes),
    )

    # The shared gate verifies the primary publication, the edit, and the effective window.
    news_by_target: dict[str, dict[str, float]] = {}
    news_by_horizon: dict[int, dict[str, dict[str, float]]] = {5: {}, 20: {}, 60: {}}
    directional_evidence: list[dict[str, Any]] = []
    by_document: dict[tuple[str, str], list[dict[str, Any]]] = {}
    stop = cutoff_time(news_cutoff)
    originals = {(row["event_id"], row["revision"]): row for row in policy_calendar.get("event_records") or ()
                 if isinstance(row, dict) and isinstance(row.get("event_id"), str) and type(row.get("revision")) is int}
    for br in policy_news(policy_calendar, news_cutoff, purpose="direction", evidence_root=repo):
        material = br.get("material") or {}
        primary = next((row for row in material.get("documents") or ()
                        if row["role"] == "primary"), None)
        original = originals.get((br["event_id"], br["revision"]))
        statements = (news_materials.checked_primary_statements(original, lambda path: news_materials.read_material(repo, path))
                      if primary is not None and br.get("confirmed_action") and original and original.get("material") == material
                      else ())
        clocks = _confirmed_commodity_action(br, primary, stop, source_statements=statements) if statements else None
        if clocks is None:
            continue
        occurred, start, expiration = clocks
        action = br["confirmed_action"]
        scope = _commodity_price_scope(action, primary["quote"])
        if scope is None:
            continue
        qualified_target, qualified_direction = scope
        day_age = (as_of_date - start.date()).days
        if day_age < 0:
            continue
        elapsed_weekdays = _weekdays_after(start.date(), as_of_date)
        action_type = action.get("type")
        if action_type == "producer_quota_change":
            node, magnitude = "OPEC_COMPLIANCE_QUOTA", 0.40 * time_decay(float(day_age), 21.0)
        elif action_type in ("transport_disruption", "transport_restoration"):
            node, magnitude = "HORMUZ_REDSEA_SHIPPING", 0.90 * time_decay(float(day_age), 14.0)
        elif action_type in ("energy_supply_disruption", "energy_supply_restoration"):
            node, magnitude = "GEOPOLITICAL_WAR_TAIL", 0.65 * time_decay(float(day_age), 12.0)
        else:
            continue
        for exposure in br.get("exposures") or ():
            target = exposure["instrument_id"]
            horizon = exposure["horizon_sessions"]
            if target != qualified_target:
                continue
            betas = get_target_betas("benchmark", target)
            remaining = horizon - elapsed_weekdays
            if remaining <= 0 or not betas.get(node):
                continue
            if expiration is not None:
                # Count only full intervening weekdays when the notice ends at a known instant.
                remaining = min(remaining, _weekdays_after(stop.date(), expiration.date() - timedelta(days=1)))
            by_document.setdefault((source_document_url(br["source_url"]), target), []).append({
                "instrument_id": target, "direction": exposure["direction"], "horizon_sessions": horizon,
                "qualified_direction": qualified_direction,
                "remaining_horizon_weekdays": remaining,
                "action_type": action_type, "occurred_at": occurred.isoformat(),
                "action_subject": action["subject"], "action_quote": primary["quote"],
                "effective_from": start.isoformat(), "effective_until": expiration.isoformat() if expiration else None,
                "mechanism": exposure["mechanism"], "invalidation": exposure["invalidation"],
                "event_id": br["event_id"], "source_url": br["source_url"],
                "primary_receipt_sha256": primary["receipt_sha256"],
                "published_at": br["published_at"], "received_at": br["received_at"], "magnitudes": {node: magnitude},
            })
    for (_, target), rows in by_document.items():
        directions = {row["direction"] for row in rows}
        if directions not in ({"up"}, {"down"}) or any(row["direction"] != row["qualified_direction"] for row in rows):
            continue
        selected = max(rows, key=lambda row: (cutoff_time(row["received_at"]), row["event_id"]))
        signed = 1.0 if directions == {"up"} else -1.0
        signals = news_by_target.setdefault(target, {})
        for node, magnitude in selected["magnitudes"].items():
            signals[node] = signals.get(node, 0.0) + signed * magnitude
            for horizon, eligible in news_by_horizon.items():
                if selected["remaining_horizon_weekdays"] >= horizon:
                    scoped = eligible.setdefault(target, {})
                    scoped[node] = scoped.get(node, 0.0) + signed * magnitude
        directional_evidence.append(selected)

    # Gold Positioning & Crowding
    cot_au = (archive.get("cot") or {}).get("cot_088691") or {}
    cot_au_pct = _safe_float(cot_au.get("pctile_oi"))
    cn_6etf_flow = _safe_float((gold_snap.get("etf_cn") or {}).get("cn_6_gold_etf_net_flow_100m"))
    xau_bars = stitched_bm.get("cmd_XAU") or []
    xau_closes = [float(b[4]) for b in xau_bars if len(b) >= 5 and float(b[4]) > 0]
    dist_ma200_pct = ((xau_closes[-1] / (sum(xau_closes[-200:]) / 200.0)) - 1.0) * 100.0 if len(xau_closes) >= 200 else None
    crowd_cot = max(-1.0, min(1.0, (45.0 - cot_au_pct) / 35.0)) if cot_au_pct is not None else 0.0
    crowd_ma = max(-1.0, min(1.0, -dist_ma200_pct / 22.0)) if dist_ma200_pct is not None else 0.0
    etf_flow_drag = max(-0.8, min(0.8, cn_6etf_flow / 10.0)) if cn_6etf_flow is not None else 0.0
    crowd_raw = 0.45 * crowd_cot + 0.35 * crowd_ma + 0.45 * etf_flow_drag
    _set_node(
        "GOLD_POSITIONING_CROWDING",
        crowd_raw,
        "按已知 CFTC 黄金持仓分位、可得的200日日线和境内基金流量分项计算",
    )

    # Warehouse positioning remains available while the synchronized parity and forward legs await evidence.
    usdcny = _first_float(
        gold_snap.get("usd_cny_1630"),
        _bars_last_close((core_series.get("fx_USDCNY") or {}).get("bars")),
        default=None,
    )
    usdcny = usdcny if usdcny is not None and usdcny > 0 else None
    shfe_au_wh = ((archive.get("shfe_warehouses") or {}).get("latest") or {}).get("au") or {}
    shfe_au_wh_pct = _safe_float(shfe_au_wh.get("percentile"))
    cn_wedge_raw = max(0.0, (shfe_au_wh_pct - 60.0) / 40.0) * 0.35 if shfe_au_wh_pct is not None else 0.0
    _set_node(
        "CN_GOLD_PARITY_FX_WEDGE",
        cn_wedge_raw,
        "按可核上期所仓单分位计算，境内外同刻溢价与一年汇率远期待核",
    )

    # --- Ring C2: Gold Miners & Equity-Embedded Spread (4 nodes) ---
    gdx_bars = (etf_offshore_kl.get("series") or {}).get("etf_GDX", {}).get("bars") or []
    gld_bars = (etf_offshore_kl.get("series") or {}).get("etf_GLD", {}).get("bars") or []
    gdx_20d = _bars_return_pct(gdx_bars, 20)
    gld_20d = _bars_return_pct(gld_bars, 20)
    if gdx_20d is not None and gld_20d is not None and gdx_bars[-1][0] == gld_bars[-1][0]:
        rel_miner_mom = gdx_20d - 1.5 * gld_20d
        _set_node("MINER_OPERATING_LEVERAGE", max(-1.2, min(1.2, rel_miner_mom / 12.0)),
                  f"截至 {gdx_bars[-1][0]}，金矿基金相对黄金基金20日模型超额动量 {rel_miner_mom:+.1f}%")

    if brent_cur is not None:
        aisc_raw = max(-0.6, min(1.4, (brent_cur - 75.0) / 22.0))
        _set_node("MINER_AISC_ENERGY_INFLATION", aisc_raw, f"{oil_bars[-1][0]} 布油日线 {brent_cur:.2f} 美元，作为矿山能源成本参照")

    spx_20d = _float_or(_bars_return_pct((core_series.get("idx_SPX") or {}).get("bars"), 20), 0.0)
    csi300_20d = _float_or(_bars_return_pct((core_series.get("idx_sh000300") or {}).get("bars"), 20), 0.0)
    eq_beta_raw = 0.55 * max(-1.2, min(1.2, spx_20d / 6.0)) + 0.45 * max(-1.2, min(1.2, csi300_20d / 6.0))
    _set_node("MINER_EQUITY_MARKET_BETA", eq_beta_raw, f"SPX 20d={spx_20d:+.1f}%, 沪深300 20d={csi300_20d:+.1f}%")

    # --- Ring C3: Silver & PGMs (5 nodes) ---
    xag_bars = stitched_bm.get("cmd_XAG") or []
    xau_cur, xag_cur = _bars_last_close(xau_bars), _bars_last_close(xag_bars)
    gsr = xau_cur / xag_cur if xau_cur and xag_cur and xau_bars[-1][0] == xag_bars[-1][0] else None
    cot_ag = (archive.get("cot") or {}).get("cot_084691") or {}
    cot_ag_pct = _safe_float(cot_ag.get("pctile_oi"))
    gsr_ratio_leg = (gsr - 75.0) / 10.0 if gsr is not None else 0.0
    gsr_position_leg = (20.0 - cot_ag_pct) / 25.0 * 0.5 if cot_ag_pct is not None else 0.0
    gsr_raw = max(-1.2, min(1.4, gsr_ratio_leg + gsr_position_leg))
    _set_node("SILVER_GSR_REVERSION", gsr_raw, "按同日日线金银比与白银持仓分项计算")

    pmi_input = _visible_manufacturing_pmi(
        policy_calendar, news_cutoff, material_reader=lambda relative: news_materials.read_material(repo, relative),
    )
    cn_pmi = pmi_input["value"] if pmi_input else None
    pmi_label = (f'{pmi_input["period"]} 国家统计局制造业总指数 {cn_pmi:.1f} 点'
                 if pmi_input else "截点前缺少有收件记录的制造业总指数")
    if cn_pmi is not None:
        _set_node("SILVER_PV_INDUSTRIAL_DEMAND", max(-0.8, min(0.8, (cn_pmi - 50.0) / 2.0)),
                  f"{pmi_label}，用于估计白银工业需求")

    shfe_curves_latest = (archive.get("shfe_curves") or {}).get("latest") or {}
    shfe_wh_latest = (archive.get("shfe_warehouses") or {}).get("latest") or {}
    shfe_ag_roll = _safe_float((shfe_curves_latest.get("ag") or {}).get("roll_yield_ann_pct"))
    shfe_ag_wh_pct = _safe_float((shfe_wh_latest.get("ag") or {}).get("percentile"))
    ag_roll_leg = shfe_ag_roll / 8.0 if shfe_ag_roll is not None else 0.0
    ag_warehouse_leg = (50.0 - shfe_ag_wh_pct) / 50.0 * 0.5 if shfe_ag_wh_pct is not None else 0.0
    ag_vault_raw = max(-1.0, min(1.0, ag_roll_leg + ag_warehouse_leg))
    _set_node("SILVER_VAULT_SQUEEZE_CARRY", ag_vault_raw, "按有记录的沪银展期与仓单分项计算")

    xpt_bars = stitched_bm.get("cmd_XPT") or []
    xpt_cur = _bars_last_close(xpt_bars)
    gold_pt_ratio = xau_cur / xpt_cur if xau_cur and xpt_cur and xau_bars[-1][0] == xpt_bars[-1][0] else None
    cot_pt = (archive.get("cot") or {}).get("cot_076651") or {}
    cot_pt_pct = _safe_float(cot_pt.get("pctile_oi"))
    pgm_ratio_leg = (gold_pt_ratio - 1.8) * 0.6 if gold_pt_ratio is not None else 0.0
    pgm_position_leg = (30.0 - cot_pt_pct) / 30.0 * 0.5 if cot_pt_pct is not None else 0.0
    pgm_raw = max(-1.0, min(1.4, pgm_ratio_leg + pgm_position_leg))
    _set_node("PGM_AUTO_SA_SUPPLY", pgm_raw, "按同日日线金铂比与铂金持仓分项计算")

    # --- Ring C4: Crude Oil, Shipping & ZCE Energy/Chem (6 nodes) ---

    # Wire EIA_OIL_INVENTORY_SHALE directly to live/cached WPSR oil inventory when available!
    wpsr_crude = ((stitched["eia_fallback"].get("wpsr") or {}).get("crude_commercial") or {}).get("points") or []
    oil_inv_stats = (
        compute_seasonal_inventory_analytics(wpsr_crude, max_date=max_date_iso)
        if wpsr_crude
        else archive.get("oil_inventory")
    )
    weekly_inventory_releases = archive["weekly_inventory_releases"]
    oil_release = weekly_inventory_releases.get("oil_inventory")
    if oil_inv_stats and _safe_float(oil_inv_stats.get("seasonal_z")) is not None:
        oil_z = float(oil_inv_stats["seasonal_z"])
        eia_oil_raw = max(-1.2, min(1.4, -oil_z * 0.65))
        _set_node(
            "EIA_OIL_INVENTORY_SHALE",
            eia_oil_raw,
            f"EIA商业原油库存季节偏离z={oil_z:+.2f}（{oil_inv_stats['diff_vs_seasonal']:+.0f}千桶）",
        )
    elif oil_release:
        commercial = oil_release["observations"]["commercial"]
        strategic = oil_release["observations"]["strategic"]
        _set_node("EIA_OIL_INVENTORY_SHALE", 0.0,
                  f"{oil_release['observation_date']} 商业原油库存{commercial['level']:,.0f}千桶，"
                  f"周变动{commercial['weekly_change']:+,.0f}千桶，战略储备周变动"
                  f"{strategic['weekly_change']:+,.0f}千桶。季节序列待核。")
    else:
        _set_node("EIA_OIL_INVENTORY_SHALE", 0.0, "EIA商业原油库存和战略储备待核")

    sc_roll = _float_or((shfe_curves_latest.get("sc") or {}).get("roll_yield_ann_pct"), 0.0)
    fu_roll = _float_or((shfe_curves_latest.get("fu") or {}).get("roll_yield_ann_pct"), 0.0)
    bu_roll = _float_or((shfe_curves_latest.get("bu") or {}).get("roll_yield_ann_pct"), 0.0)
    cot_wti = (archive.get("cot") or {}).get("cot_067651") or {}
    cot_wti_pct = _float_or(cot_wti.get("pctile_oi"), 50.0)
    oil_carry_raw = max(-1.2, min(1.6, sc_roll / 14.0 * 0.70 + (35.0 - cot_wti_pct) / 35.0 * 0.45))
    _set_node(
        "OIL_CURVE_ROLL_YIELD",
        oil_carry_raw,
        f"SC展期={sc_roll:+.2f}%, 燃料油={fu_roll:+.2f}%, 沥青={bu_roll:+.2f}%, COT原油={cot_wti_pct:.1f}%分位",
    )

    if brent_cur is not None:
        ev_cap_raw = max(0.0, min(1.2, (brent_cur - 82.0) / 18.0))
        _set_node("CN_REFINERY_EV_PEAK_OIL", ev_cap_raw, f"{oil_bars[-1][0]} 布油日线 {brent_cur:.2f} 美元，作为油品替代情景参照")

    etf_159981_bars = (etf_onshore_kl.get("series") or {}).get("etf_159981", {}).get("bars") or []
    zce_20d = _float_or(_bars_return_pct(etf_159981_bars, 20), 0.0)
    sc0_20d = _float_or(_bars_return_pct(stitched_bm.get("cmd_SC0"), 20), 0.0)
    zce_vs_crude_div = zce_20d - 0.55 * sc0_20d
    zce_raw = (
        max(-1.2, min(1.2, zce_20d / 8.0)) * 0.65
        + max(-0.8, min(0.8, zce_vs_crude_div / 10.0)) * 0.45
        + (max(-0.6, min(0.6, (cn_pmi - 50.0) / 1.8)) * 0.40 if cn_pmi is not None else 0.0)
    )
    _set_node(
        "ZCE_CHEM_COAL_GLASS_CYCLE",
        zce_raw,
        f"159981(郑商所PTA/甲醇/玻璃/动力煤)20d={zce_20d:+.1f}% vs SC0 20d={sc0_20d:+.1f}%(非油分化={zce_vs_crude_div:+.1f}%)，{pmi_label}",
    )

    # --- Ring C5: Copper & Non-Ferrous Metals (5 nodes) ---
    cu_roll = _float_or((shfe_curves_latest.get("cu") or {}).get("roll_yield_ann_pct"), 0.0)
    al_roll = _float_or((shfe_curves_latest.get("al") or {}).get("roll_yield_ann_pct"), 0.0)
    zn_roll = _float_or((shfe_curves_latest.get("zn") or {}).get("roll_yield_ann_pct"), 0.0)
    pb_roll = _float_or((shfe_curves_latest.get("pb") or {}).get("roll_yield_ann_pct"), 0.0)
    ni_roll = _float_or((shfe_curves_latest.get("ni") or {}).get("roll_yield_ann_pct"), 0.0)
    sn_roll = _float_or((shfe_curves_latest.get("sn") or {}).get("roll_yield_ann_pct"), 0.0)

    cu_wh_pct = _float_or((shfe_wh_latest.get("cu") or {}).get("percentile"), 50.0)
    al_wh_pct = _float_or((shfe_wh_latest.get("al") or {}).get("percentile"), 50.0)
    sn_wh_pct = _float_or((shfe_wh_latest.get("sn") or {}).get("percentile"), 50.0)
    ni_wh_pct = _float_or((shfe_wh_latest.get("ni") or {}).get("percentile"), 50.0)
    cot_cu = (archive.get("cot") or {}).get("cot_085692") or {}
    cot_cu_pct = _float_or(cot_cu.get("pctile_oi"), 50.0)

    # Rev2 P1 #6: Banned hardcoded fake structural constant (`CU_MINE_SUPPLY_TCRC = 0.85`)
    # disabled (0.0 / omitted) until verified L1 TC/RC & mine-supply evidence is ingested.
    inv_squeeze_raw = (
        max(0.0, (25.0 - cu_wh_pct) / 25.0) * 0.70
        + max(0.0, (25.0 - al_wh_pct) / 25.0) * 0.40
        + max(-0.8, min(1.0, cu_roll / 8.0)) * 0.50
        + max(-0.5, min(0.5, (40.0 - cot_cu_pct) / 40.0)) * 0.30
    )
    _set_node(
        "METALS_VISIBLE_INV_ARB",
        inv_squeeze_raw,
        f"上期所仓单分位(铜{cu_wh_pct:.1f}%/铝{al_wh_pct:.1f}%/锡{sn_wh_pct:.1f}%), 沪铜展期{cu_roll:+.2f}%, COT铜{cot_cu_pct:.1f}%",
    )
    # Rev2 P1 #6: Banned hardcoded fake structural constant (`CU_GRID_AI_POWER_DEMAND = 0.75`)
    # disabled (0.0 / omitted) until verified L1 grid/AI-power copper demand evidence is ingested.
    ni_al_div = max(-1.0, min(1.4, (al_roll / 25.0) * 0.75 - max(0.0, (ni_wh_pct - 50.0) / 50.0) * 0.35))
    _set_node(
        "INDO_NI_AL_SUPPLY_CAP",
        ni_al_div,
        f"国内4500万吨电解铝红线(沪铝展期{al_roll:+.1f}%/仓单{al_wh_pct:.1f}%) vs 印尼镍过剩(展期{ni_roll:+.2f}%/仓单{ni_wh_pct:.1f}%)",
    )
    if cn_pmi is not None:
        pmi_mfg_raw = max(-1.0, min(1.0, (cn_pmi - 50.0) / 2.0 * 0.55 + 0.35))
        _set_node("CN_PMI_GLOBAL_MFG_CYCLE", pmi_mfg_raw, f"{pmi_label}，按模型系数换算")

    # --- Ring C6: Natural Gas & Agriculture / Soymeal (5 nodes) ---
    gas_inv = archive.get("gas_inventory") or {}
    gas_z = _safe_float(gas_inv.get("seasonal_z"))
    gas_diff = _safe_float(gas_inv.get("diff_vs_seasonal"))
    gas_release = weekly_inventory_releases.get("gas_inventory")
    cot_ng = (archive.get("cot") or {}).get("cot_023651") or {}
    cot_ng_pct = _safe_float(cot_ng.get("pctile_oi"))
    gas_note = "EIA储气待核"
    if gas_z is not None and gas_diff is not None:
        gas_note = f"EIA储气相对季节均值{gas_diff:+.1f} Bcf（z={gas_z:+.2f}）"
    elif gas_release:
        work_gas = gas_release["observations"]["working_gas"]
        gas_note = (f"{gas_release['observation_date']} EIA工作库存{work_gas['level']:,.0f} Bcf，"
                    f"周变动{work_gas['weekly_change']:+,.0f} Bcf")
        if "five_year_average_diff" in work_gas:
            gas_note += f"，比同周五年平均{work_gas['five_year_average_diff']:+,.0f} Bcf"
        gas_note += "。模型季节序列待核"
    inventory_effect = -gas_z * 0.65 if gas_z is not None else 0.0
    position_effect = max(0.0, (25.0 - cot_ng_pct) / 25.0) * 0.75 if cot_ng_pct is not None else 0.0
    position_note = f"COT美气{cot_ng_pct:.1f}%分位" if cot_ng_pct is not None else "COT美气持仓待核"
    if gas_z is None and cot_ng_pct is not None:
        position_note += "（库存分项待核，信号仅来自持仓分项）"
    ng_raw = max(-1.2, min(1.6, inventory_effect + position_effect))
    _set_node(
        "NG_STORAGE_WEATHER_HDD",
        ng_raw,
        f"{gas_note}。{position_note}",
    )

    caveats.append({"id": "lng_spread_unavailable", "severity": "info",
                    "detail_zh": "同期同单位的 TTF 与亨利港报价待核。世行欧洲月均价仅用于月度研究。"})

    cot_sm = (archive.get("cot") or {}).get("cot_026603") or {}
    cot_sm_pct = _float_or(cot_sm.get("pctile_oi"), 50.0)
    meal_20d = _float_or(_bars_return_pct(stitched_bm.get("dce_meal"), 20), 0.0)
    soy_raw = max(-1.0, min(1.2, meal_20d / 8.0 * 0.55 + (55.0 - cot_sm_pct) / 55.0 * 0.35 + 0.25))
    _set_node("SOY_TARIFF_WEATHER_WASDE", soy_raw, f"DCE豆粕20d={meal_20d:+.1f}%, COT豆粕={cot_sm_pct:.1f}%分位")

    # Rev2 P1 #6: Banned hardcoded fake structural constant (`CN_HOG_FEED_DEMAND_CRUSH = 0.25`)
    # disabled (0.0 / omitted) until verified L1 sow-inventory/crush evidence is ingested.

    # 6. Upcoming Calendar `vol_only` Cones
    vol_only_intensities, upcoming_events = _extract_calendar_vol_impulses(
        select_upcoming_events(policy_calendar, news_cutoff, horizon_days=14, evidence_root=repo), as_of_date
    )

    # 7. Per-ETF Live Friction Shocks (from `edition_inventory` exact deviation_pct)
    etf_direct_shocks: dict[str, list[dict[str, Any]]] = {}
    etf_live_quotes: dict[str, dict[str, Any]] = {}
    etf_u_by_code = {str(e.get("code")): e for e in (etf_universe.get("etfs") or []) if isinstance(e, dict)}

    for code, spec in ALL_17_ETF_SPECS.items():
        inv_row = inventory_by_code.get(code) or {}
        eu_row = etf_u_by_code.get(code) or {}
        quote = commodity_etf_quote(inv_row, eu_row, spec["currency"], news_cutoff,
                                    calendar_overrides=market_state.get("calendar_overrides"))
        dev_pct = quote["premium_pct"]
        basis = quote["premium_basis"] or {}
        basis_label = "同刻参考净值" if basis.get("kind") == "same_time_iopv" else "同日正式净值"
        view = fund_view(eu_row, as_of_date.isoformat(), news_cutoff)
        etf_live_quotes[code] = {
            **quote,
            "aum": eu_row.get("aum"),
            "premium_status": view.get("premium_status"),
            "premium_note": view.get("premium_note"),
            "fee_pct": _float_or(eu_row.get("fee_num"), float(spec["fee_pct"])),
        }

        shocks: list[dict[str, Any]] = []
        if code == "161226":
            if dev_pct is not None and dev_pct > 0:
                shocks.append({
                    "node_id": "LOF_161226_PREMIUM_DELIST_RISK",
                    "intensity": min(2.2, dev_pct / 8.0),
                    "haircut_pct": round(dev_pct, 2),
                    "label_zh": f"白银 LOF 较{basis_label}溢价 {dev_pct:+.2f}%",
                    "reason_zh": "用本次可核正溢价评估二级市场价差收窄风险。",
                })
        elif dev_pct is not None and dev_pct > 0.30:
            haircut_exact = round(max(0.0, dev_pct - 0.30), 2)
            if dev_pct >= 1.50:
                shocks.append(
                    {
                        "node_id": "COMMODITY_ETF_IOPV_FRICTION",
                        "intensity": min(2.2, dev_pct / 4.0),
                        "haircut_pct": haircut_exact,
                        "label_zh": f"二级市场高溢价+{dev_pct:.2f}%（扣减{haircut_exact:.2f}%）",
                        "reason_zh": f"收盘价高于{basis_label}，需关注价差收窄的影响",
                    }
                )
            elif haircut_exact > 0:
                shocks.append(
                    {
                        "node_id": "COMMODITY_ETF_IOPV_FRICTION",
                        "intensity": 0.0,
                        "haircut_pct": haircut_exact,
                        "label_zh": f"较{basis_label}溢价 +{dev_pct:.2f}%",
                        "reason_zh": "超出0.30%交易摩擦带部分按实扣减",
                    }
                )

        if code in GOLD_ETF_SPECS and gold_policy["gold_locked"]:
            shocks.append(
                {
                    "node_id": GOLD_RED_LIGHT_LOCK_NODE.node_id,
                    "intensity": 1.0,
                    "haircut_pct": 0.0,
                    "label_zh": GOLD_LOCKED_ACTION_ZH,
                    "reason_zh": f"黄金四关仅过{gold_policy['gates_passed']}/4关，执行层锁定零新增仓位且不扭曲公允估值",
                }
            )
        etf_direct_shocks[code] = shocks

    active_nodes: list[dict[str, Any]] = []
    for nid, node in COMMODITY_FACTOR_NODES.items():
        r = raw_nodes.get(nid, 0.0)
        sat = saturate_intensity(r, node.saturation_cap)
        vo = vol_only_intensities.get(nid, 0.0)
        if abs(sat) >= 0.05 or vo >= 0.05:
            active_nodes.append(
                {
                    "node_id": nid,
                    "ring": node.ring,
                    "ring_short_zh": COMMODITY_RINGS[node.ring]["short_zh"],
                    "leg": node.leg,
                    "name_zh": node.name_zh,
                    "raw_intensity": round(r, 3),
                    "saturated_intensity": round(sat, 3),
                    "vol_only_intensity": round(vo, 3),
                    "evidence_zh": node_evidence.get(nid, ""),
                }
            )
    active_nodes.sort(key=lambda x: abs(x["saturated_intensity"]) + 0.5 * x["vol_only_intensity"], reverse=True)

    return {
        "edition_id": edition_id,
        "as_of_date": as_of_date.isoformat(),
        "input_mode": "edition",
        "as_of_short": gold_snap.get("as_of_short"),
        "gold_policy": gold_policy,
        "gold_locked": gold_policy["gold_locked"],
        "sge_same_ts_premium_rmb": sge_same_ts_prem,
        "weekly_inventory_releases": weekly_inventory_releases,
        "g4_hike_probs": g4_probs,
        "g4_avg_hike_prob_pct": None,
        "same_date_us2y_effr_spread_bp": spread_bp,
        "macro_input_evidence": {**macro_anchors, "vix_live": vix_anchor},
        "tips_coupling": tips_coupling,
        "btc_liquidity_canary": {
            "btc_usd": btc_usd,
            "btc_20d_ret_pct": round(btc_20d, 2) if btc_20d is not None else None,
            "read_only": True,
            "allocation_pct": 0.0,
            "compliance_rule": "银发〔2026〕42号（境内虚拟货币业务禁令，本项目严格为零敞口，仅作只读全球流动性温度计）",
        },
        "shfe_nonferrous_rolls": {
            "cu": cu_roll, "al": al_roll, "zn": zn_roll, "pb": pb_roll, "ni": ni_roll, "sn": sn_roll,
        },
        "shfe_energy_rolls": {"sc": sc_roll, "fu": fu_roll, "bu": bu_roll},
        "fx_outlook": {
            "usd_cny_spot": usdcny,
            "bank_2027_fx_median": None,
            "expected_fx_drag_1y_pct": None,
        },
        "node_raw_intensities": {k: round(v, 4) for k, v in raw_nodes.items()},
        "news_intensities_by_target": news_by_target,
        "news_intensities_by_horizon": news_by_horizon,
        "news_assessments_by_target": _commodity_news_assessments(
            select_commodity_news_context(policy_calendar, news_cutoff, evidence_root=repo),
            directional_evidence, cutoff_time(news_cutoff),
        ),
        "directional_news_evidence": {
            "visible_items": len(visible_news),
            "accepted_exposures": directional_evidence,
        },
        "vol_only_intensities": {k: round(v, 4) for k, v in vol_only_intensities.items()},
        "active_nodes": active_nodes,
        "upcoming_calendar_events": upcoming_events,
        "etf_direct_shocks": etf_direct_shocks,
        "etf_live_quotes": etf_live_quotes,
        "manufacturing_pmi_input": pmi_input or {"basis": "missing", "detail_zh": pmi_label},
        "caveats": caveats,
        "_gold_snap": gold_snap,
        "_gold_price_clocks": gold_price_clocks,
        "_market_state": market_state,
        "_stitched": stitched,
        "_core_klines": core_klines,
        "_etf_onshore_kl": etf_onshore_kl,
        "_etf_offshore_kl": etf_offshore_kl,
        "_etf_universe": etf_universe,
        "_deep_dossiers": deep_dossiers,
    }
