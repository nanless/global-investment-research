"""Zero-key Non-US Fundamentals, Sovereign Yields, Range-Prob Parser & Stitched History Provider.

Provides zero-third-party-dependency, offline-safe + optional live fetchers for primary non-US
global satellite sources (Japan, Europe, South Korea, Taiwan, India, Saudi Arabia):
  1. `parse_prob_midpoint(val)` parses manually specified probability scenarios. The archive has
     no time-qualified meeting-probability feed for BOJ, ECB, BOE or Fed market pricing.
  2. `load_challenger_history_cache(...)` & `stitch_challenger_and_core_bars(...)`:
     Deterministically stitches `equity/state/market_challenger_inputs/*.json` (2016-2026 daily
     closes) with `equity/state/klines/core.json` (150-bar full OHLCV) into 450+ bar series with
     strict zero look-ahead, preferring full OHLCV bars whenever a date exists in `core.json`.
  3. Primary Official Source Parsers & Optional Live Fetchers (zero API keys, paced via `http`):
     - Japan MOF daily JGB yield curve CSV (`jgbcme.csv` -> JP2Y / JP10Y / JP30Y + 20d change)
     - ECB Data Portal Euro Area AAA 10Y CSV + European sovereign OAT-Bund / BTP-Bund spread helper
     - India NSE official daily snapshot CSV (`ind_close_all_DDMMYYYY.csv` -> Nifty 50 Close, P/E,
       P/B, Div Yield AND `INDIA VIX` in a single CSV!)
     - Taiwan TWSE valuation parser (`MI_INDEX` / `BWIBBU_d`) + `TSM` ADR vs `2330.TW` premium helper
  4. `load_non_us_fundamentals_offline(repo_root, include_live_fetch=False)`:
     Deterministic offline snapshot reading SSOT files strictly read-only (`gold/data_snapshot.json`,
     `equity/state/market_state.json`, `equity/state/deep_dossiers.json`, `equity/state/klines/core.json`,
     `equity/state/etf_universe.json`, `equity/state/edition_inventory/<edition>/latest.json`),
     optionally overlaid with live official primary fetches when `include_live_fetch=True`.
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
from functools import cache
import gzip
import io
import json
import math
from pathlib import Path
import re
from typing import Any, Sequence
from zoneinfo import ZoneInfo

from . import hk_cash_calendar, http, satellite_fund_receipts, us_cash_calendar
if __package__ and "." in __package__:
    from ..equity_market_challenger import select_report
    from ..gir_core.cas import checked_object_bytes
    from ..edition_inventory import read_as_of, resolve_folder_as_of
    from ..fund_observations import dated_stamp
    from ..non_equity_funds import listing_metadata
    from ..gir_core.calendars import MAINLAND_CLOSURES_2026
    from ..gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from ..quote_sessions import CASH_QUOTE_SESSIONS, INDEX_QUOTE_MARKETS, closing_quote_available, valid_iso_date
else:
    from equity_market_challenger import select_report
    from gir_core.cas import checked_object_bytes
    from edition_inventory import read_as_of, resolve_folder_as_of
    from fund_observations import dated_stamp
    from non_equity_funds import listing_metadata
    from gir_core.calendars import MAINLAND_CLOSURES_2026
    from gir_core.gold_authorization import gold_buy_authorized, gold_snapshot_time
    from quote_sessions import CASH_QUOTE_SESSIONS, INDEX_QUOTE_MARKETS, closing_quote_available, valid_iso_date

JAPAN_MOF_JGB_CSV_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"
JAPAN_MOF_JGB_HISTORY_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv"
ECB_AAA_10Y_CSV_URL = (
    "https://data-api.ecb.europa.eu/service/data/YC/"
    "B.U2.EUR.4F.G_N_A.SV_C_YM.SR_10Y?format=csvdata&lastNObservations=45"
)
CNBC_EU_SOV_URL = (
    "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    "?symbols=DE10Y-DE|FR10Y-FR|UK10Y-GB|IT10Y-IT&requestMethod=itv&noform=1"
    "&partnerId=2&fund=1&exthrs=1&output=json"
)
INDIA_NSE_SNAPSHOT_URL_TMPL = "https://www.niftyindices.com/Daily_Snapshot/ind_close_all_{ddmmyyyy}.csv"
TWSE_BWIBBU_URL = "https://www.twse.com.tw/rwd/en/afterTrading/BWIBBU_d?response=json"

NON_US_INDEX_KLINE_IDS: tuple[str, ...] = (
    "idx_N225",
    "idx_TOPIX",
    "idx_GDAXI",
    "idx_FCHI",
    "idx_STOXX50E",
    "idx_FTSE",
    "idx_TWII",
    "idx_KS11",
    "idx_NSEI",
)

# Structural reference baselines used ONLY when offline (`include_live_fetch=False`) and absent
# from repository SSOT JSONs; every value is explicitly tagged `source="baseline_anchor_offline"`
# and overridden immediately by MOF / ECB / NSE / TWSE when `include_live_fetch=True`.
OFFLINE_SOVEREIGN_BASELINES: dict[str, dict[str, Any]] = {
    "jp": {
        "jp2y_pct": 0.95,
        "jp10y_pct": 1.82,
        "jp30y_pct": 2.95,
        "jp10y_20d_chg_bp": 14.0,
        "jp_core_cpi_pct": 2.40,
        "source": "baseline_anchor_offline",
    },
    "eu": {
        "de10y_pct": 2.68,
        "fr10y_pct": 3.44,
        "uk10y_pct": 4.55,
        "it10y_pct": 3.72,
        "ea_aaa_10y_pct": 2.74,
        "source": "baseline_anchor_offline",
    },
    "kr": {
        "kr10y_pct": 3.18,
        "bok_policy_pct": 2.75,
        "source": "baseline_anchor_offline",
    },
    "tw": {
        "tw10y_pct": 1.62,
        "cbc_policy_pct": 2.00,
        "source": "baseline_anchor_offline",
    },
    "in": {
        "in10y_gsec_pct": 6.82,
        "rbi_repo_pct": 6.00,
        "source": "baseline_anchor_offline",
    },
    "sa": {
        "sa_sov_spread_pct": 0.90,
        "sa_fiscal_breakeven_brent": 92.0,
        "source": "baseline_anchor_offline",
    },
}

# Structural reference index valuation baselines (overridden dynamically by live dossiers/NSE/TWSE)
OFFLINE_INDEX_VALUATION_BASELINES: dict[str, dict[str, Any]] = {
    "N225": {
        "fwd_pe": 19.6,
        "pb": 2.15,
        "div_yield_pct": 1.75,
        "buyback_yield_pct": 1.40,
        "source": "baseline_anchor_offline",
    },
    "TOPIX": {
        "fwd_pe": 14.9,
        "pb": 1.46,
        "roe_fwd_pct": 9.8,
        "div_yield_pct": 2.35,
        "buyback_yield_pct": 1.95,
        "source": "baseline_anchor_offline",
    },
    "GDAXI": {
        "fwd_pe": 13.8,
        "pb": 1.78,
        "div_yield_pct": 2.85,
        "source": "baseline_anchor_offline",
    },
    "FCHI": {
        "fwd_pe": 14.3,
        "pb": 1.88,
        "div_yield_pct": 3.15,
        "source": "baseline_anchor_offline",
    },
    "STOXX50E": {
        "fwd_pe": 14.5,
        "pb": 2.05,
        "div_yield_pct": 3.10,
        "source": "baseline_anchor_offline",
    },
    "FTSE": {
        "fwd_pe": 12.1,
        "pb": 1.85,
        "div_yield_pct": 3.75,
        "source": "baseline_anchor_offline",
    },
    "TWII": {
        "ex_tsmc_fwd_pe": 21.8,
        "div_yield_pct": 2.65,
        "source": "baseline_anchor_offline",
    },
    "KS11": {
        "pb": 1.02,
        "roe_norm_pct": 9.4,
        "shiller_5y_pe": 11.4,
        "valueup_payout_pct": 33.5,
        "div_yield_pct": 2.15,
        "source": "baseline_anchor_offline",
    },
    "NSEI": {
        "pe": 22.8,
        "pb": 3.52,
        "div_yield_pct": 1.24,
        "india_vix": 14.8,
        "source": "baseline_anchor_offline",
    },
    "TASI": {
        "fwd_pe": 15.8,
        "div_yield_pct": 3.65,
        "pb": 2.10,
        "source": "baseline_anchor_offline",
    },
}

_RANGE_PCT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*%?\s*(?:[–—\-~～]|至|到)\s*(\d+(?:\.\d+)?)\s*%"
)
_RANGE_NUM_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*%?\s*(?:[–—\-~～]|至|到)\s*(\d+(?:\.\d+)?)\s*%?"
)
_SINGLE_PCT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_SINGLE_NUM_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")
_DOSSIER_PE_RANGE_RE = re.compile(
    r"(?:(?:前瞻\s*)?PE(?:-TTM|\s*TTM)?|市盈率)?[^\d]{0,12}(\d+(?:\.\d+)?)\s*[–—\-~至]\s*(\d+(?:\.\d+)?)\s*[xX倍]"
)
_DOSSIER_PE_SINGLE_RE = re.compile(
    r"(?:(?:前瞻\s*)?PE(?:-TTM|\s*TTM)?|市盈率)[^\d]{0,12}[~约]?\s*(\d+(?:\.\d+)?)\s*[xX倍]"
)
_DOSSIER_DY_RE = re.compile(r"股息率[^\d]{0,10}(\d+(?:\.\d+)?)%")
_NAV_DATE_PAIR_RE = re.compile(r"(\d{1,2})/(\d{1,2})\s*(?:(?:每份|单位|官方|官)?净值|官净)\s*(?:为)?\s*(\d+(?:\.\d+)?)\s*元")
_NAV_PREFIX_DATE_RE = re.compile(r"(?:(?:最新)?(?:每份|单位|官方|官)?净值|最新官净|官净)\s*(\d{1,2})/(\d{1,2})\s*(?:为)?\s*(\d+(?:\.\d+)?)\s*元")
_NAV_CN_DATE_RE = re.compile(r"(\d{1,2})月(\d{1,2})日(?:(?:每份|单位|官方|官)?净值|官净)(?:为)?\s*(\d+(?:\.\d+)?)\s*元")


def safe_float(val: Any) -> float | None:
    """Strictly parse a finite float (rejecting booleans, NaN, and non-numeric strings)."""
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").replace(",", "")
        if not s or s in ("--", "-", "N/A", "NA", "None", "nan", "null"):
            return None
        try:
            f = float(s)
            return f if math.isfinite(f) else None
        except ValueError:
            return None
    return None


def regional_metric(source, key, cutoff, *, max_age_days=4):
    """Return a dated regional metric with an eligible scheme, publisher and actual receipt."""
    from urllib.parse import urlsplit

    allowed_hosts = {
        "jp10y_pct": {"www.mof.go.jp"}, "jp10y_20d_chg_bp": {"www.mof.go.jp"},
        "pe": {"www.niftyindices.com"}, "pb": {"www.niftyindices.com"},
        "div_yield_pct": {"www.niftyindices.com"}, "india_vix": {"www.niftyindices.com"},
        "oat_bund_spread_bp": {"data-api.ecb.europa.eu"}, "cbc_policy_pct": {"www.cbc.gov.tw"},
        "buyback_yield_pct": {"www.jpx.co.jp"},
    }
    metadata = (source.get("field_evidence") or {}).get(key)
    if not isinstance(metadata, dict):
        return None
    try:
        value = safe_float(source.get(key))
        seen = datetime.fromisoformat(metadata["received_at"])
        stamp = datetime.fromisoformat(str(cutoff))
        day = date.fromisoformat(metadata["as_of"])
        origin = urlsplit(metadata["source"])
        if not (value is not None and origin.scheme == "https" and origin.netloc in allowed_hosts[key]
                and re.fullmatch(r"(?!0{64})[a-f0-9]{64}", metadata["source_sha256"])
                and seen.utcoffset() is not None and stamp.utcoffset() is not None and seen <= stamp):
            return None
        if origin.netloc == "www.niftyindices.com" and (
            metadata["source"] != INDIA_NSE_SNAPSHOT_URL_TMPL.format(ddmmyyyy=day.strftime("%d%m%Y"))
            or not closing_quote_available(day.isoformat(), "in-stock", seen.isoformat())
        ):
            return None
        if origin.netloc == "www.mof.go.jp" and metadata["source"] not in {JAPAN_MOF_JGB_CSV_URL, JAPAN_MOF_JGB_HISTORY_URL}:
            return None
        if not day <= seen.astimezone(ZoneInfo("Asia/Shanghai")).date():
            return None
        age = (stamp.astimezone(ZoneInfo("Asia/Shanghai")).date() - day).days
        return value if 0 <= age <= max_age_days else None
    except (KeyError, TypeError, ValueError):
        return None


def _live_field_evidence(feed):
    receipt = feed.get("receipt") or {}
    return {"source": receipt.get("url"), "as_of": feed.get("as_of_date"),
            "received_at": receipt.get("received_at"), "source_sha256": receipt.get("source_sha256")}


def parse_prob_midpoint(val: Any) -> float | None:
    """Parse Chinese/English range probability strings or scalar percentages into a float in [0, 100].

    Precedence prevents false captures like `"12月加息概率约78%"` -> `12.0`:
      1. Explicit percentage range (`76%–80%`, `93%–94.5%`, `80至86%`), validated in `[0, 100]`.
      2. Explicit single percentage (`78%`, `12月加息概率约78%` -> `78.0`), validated in `[0, 100]`.
      3. Bare range or bare scalar number, validated strictly in `[0, 100]`.
    """
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        if not math.isfinite(f) or not (0.0 <= f <= 100.0):
            return None
        return round(f, 4)
    if not isinstance(val, str):
        return None

    text = val.strip().replace(",", "")
    if not text:
        return None

    # 1. Explicit percentage range first (e.g. "76%–80%（市场定价参考）", "80至86%")
    for m_rng in _RANGE_PCT_RE.finditer(text):
        lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
        if math.isfinite(lo) and math.isfinite(hi) and 0.0 <= lo <= 100.0 and 0.0 <= hi <= 100.0:
            return round(0.5 * (lo + hi), 4)

    # 2. Explicit single percentage BEFORE bare numbers (fixes "12月加息概率约78%" -> 78.0!)
    for m_pct in _SINGLE_PCT_RE.finditer(text):
        num = float(m_pct.group(1))
        if math.isfinite(num) and 0.0 <= num <= 100.0:
            return round(num, 4)

    # 3. Bare range without `%` (e.g. "76-80")
    for m_rng in _RANGE_NUM_RE.finditer(text):
        lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
        if math.isfinite(lo) and math.isfinite(hi) and 0.0 <= lo <= 100.0 and 0.0 <= hi <= 100.0:
            return round(0.5 * (lo + hi), 4)

    # 4. Bare scalar string (e.g. "78.5"), validated strictly in [0, 100]
    for m_one in _SINGLE_NUM_RE.finditer(text):
        num = float(m_one.group(1))
        if math.isfinite(num) and 0.0 <= num <= 100.0:
            return round(num, 4)
    return None


CENTRAL_BANK_HIKE_KEYS = (
    "boj_dec_hike_prob_pct", "ecb_dec_hike_prob_pct", "boe_dec_hike_prob_pct", "fed_dec_hike_prob_pct",
)


def _read_cas_latest(folder: Path) -> dict[str, Any] | None:
    latest = folder / "latest.json"
    if not latest.exists():
        return None
    try:
        ptr = json.loads(latest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(ptr, dict):
        return None
    sha = ptr.get("sha256")
    if not sha:
        return ptr
    for ext in (".json", ".json.gz"):
        cand = folder / f"{sha}{ext}"
        if cand.exists():
            try:
                if ext == ".json.gz":
                    return json.loads(gzip.decompress(cand.read_bytes()).decode("utf-8"))
                return json.loads(cand.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
    return None


SATELLITE_CASH_MARKETS = {
    **INDEX_QUOTE_MARKETS,
    "idx_SOX": "us-stock",
    "idx_SPX": "us-stock",
    "idx_hkHSI": "hk-stock",
    "idx_sh000300": "a-share",
    "idx_sh000688": "a-share",
    "etf_02830": "hk-stock",
}


def satellite_cash_filter(as_of, generated_at=None, calendar_overrides=None, *, london_delay=0, require_shard_clock=False):
    """Admit a dated cash bar only if both the model and shard clocks reach its close."""
    cutoff = dated_stamp(as_of)
    generated = dated_stamp(generated_at)
    if cutoff is None:
        day = valid_iso_date(str(as_of)[:10])
        if not day:
            return lambda _market, _day: False
        cutoff = datetime.fromisoformat(day).replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    if generated is not None:
        cutoff = min(cutoff, generated)
    stamp = cutoff.isoformat()
    delays = {"tw-stock": 3, "uk-stock": london_delay}

    @cache
    def allowed(market, day):
        if not valid_iso_date(day):
            return False
        if require_shard_clock and generated is None:
            zone = ZoneInfo(CASH_QUOTE_SESSIONS[market][0])
            if day >= cutoff.astimezone(zone).date().isoformat():
                return False
        year = int(day[:4])
        if market == "a-share" and day in MAINLAND_CLOSURES_2026:
            return False
        official_sessions = None
        if market == "us-stock" and year in us_cash_calendar.CLOSED_DATES:
            official_sessions, _ = us_cash_calendar.completed_sessions(day, day, stamp)
        elif market == "hk-stock" and year in hk_cash_calendar.CIRCULARS:
            official_sessions, _ = hk_cash_calendar.completed_sessions(day, day, stamp)
        if official_sessions is not None:
            # The official calendar checked the closing hour. Apply project venue closures too.
            return bool(official_sessions) and closing_quote_available(day, market, day, calendar_overrides)
        return closing_quote_available(day, market, stamp, calendar_overrides, close_delay_minutes=delays.get(market, 0))

    return allowed


def satellite_cash_shard(shard, as_of, calendar_overrides=None, *, markets=SATELLITE_CASH_MARKETS, london_delay=0):
    # A shard with no clock can only support past local sessions.
    allowed = satellite_cash_filter(as_of, shard.get("generated_at_cst"), calendar_overrides,
                                    london_delay=london_delay, require_shard_clock=True)
    series = {}
    for key, item in (shard.get("series") or {}).items():
        venue = markets.get(key)
        bars = item.get("bars")
        if venue and bars is not None:
            bars = [bar for bar in bars if bar and allowed(venue, str(bar[0])[:10])]
            series[key] = {**item, "bars": bars}
        else:
            series[key] = item
    return {**shard, "series": series}


def load_challenger_history_cache(
    repo_root: Path,
    kline_ids: Sequence[str] | None = None,
    *,
    min_year: int = 2024,
    known_at: str | None = None,
    calendar_overrides=None,
) -> dict[str, list[tuple[str, float]]]:
    """Load archived daily `[date, close]` series from `equity/state/market_challenger_inputs/`.

    Reads only yearly shards `>= min_year` by default (2024-2026 yields ~480-720 bars in ~20ms!).
    Strictly read-only and deterministic.
    """
    repo = repo_root.resolve()
    mc_path = repo / "equity/state/market_challenger.json"
    inp_dir = repo / "equity/state/market_challenger_inputs"
    if not inp_dir.exists():
        return {}
    try:
        if known_at is None:
            mc = json.loads(mc_path.read_text(encoding="utf-8"))
            allowed = None
        else:
            selected = select_report(repo, known_at, min_year=min_year)
            if selected is None:
                return {}
            _, mc = selected
            allowed = satellite_cash_filter(known_at, mc["captured_at"], calendar_overrides)
    except (OSError, ValueError):
        return {}

    parts = mc.get("input_parts") or {}
    wanted = set(kline_ids) if kline_ids is not None else None
    merged: dict[str, dict[str, float]] = {}

    year_keys = sorted(
        (yr for yr in parts.keys() if yr.isdigit() and int(yr) >= min_year),
        key=int,
    )
    for yr in year_keys:
        sha = str(parts.get(yr) or "").strip()
        if not sha:
            continue
        p = inp_dir / f"{sha}.json"
        if not p.exists():
            continue
        try:
            payload = json.loads(checked_object_bytes(p))
        except (OSError, ValueError):
            continue
        targets = payload.get("targets") or {}
        for kid, rows in targets.items():
            if wanted is not None and kid not in wanted:
                continue
            if not isinstance(rows, list):
                continue
            bucket = merged.setdefault(kid, {})
            for row in rows:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    dt = str(row[0]).strip()[:10]
                    val = safe_float(row[1])
                    venue = SATELLITE_CASH_MARKETS.get(kid)
                    if venue is None:
                        venue = "hk-stock" if kid.startswith("idx_hk") or kid in ("idx_HSAHP", "idx_HSCI") else "us-stock"
                    if valid_iso_date(dt) and val is not None and val > 0.0 and (allowed is None or allowed(venue, dt)):
                        bucket[dt] = val

    return {
        kid: sorted(dt_map.items(), key=lambda x: x[0])
        for kid, dt_map in merged.items()
    }


def stitch_challenger_and_core_bars(
    repo_root: Path,
    kline_id: str,
    *,
    target_bars: int = 450,
    core_klines: dict[str, Any] | None = None,
    challenger_cache: dict[str, list[tuple[str, float]]] | None = None,
    as_of_date: str | None = None,
) -> list[list[Any]]:
    """Stitch `market_challenger_inputs` daily closes + `klines/core.json` full OHLCV bars cleanly.

    Invariants:
      - Zero look-ahead: if `as_of_date` is supplied, bars strictly `> as_of_date` are dropped.
      - Whenever a date exists in `core.json`, the full OHLCV bar `[date, o, h, l, c, vol]` is
        ALWAYS preferred over close-only archive data (preserving Rogers-Satchell intraday range
        and fresh 11/30 closes such as `idx_TOPIX = 3878.66`).
      - Earlier archived dates are represented as close-only OHLCV `[date, c, c, c, c, 0.0]`,
        which `risk_cones.rogers_satchell_daily_var` handles cleanly via squared log returns.
      - Strictly sorted ascending by ISO date, deduplicated, positive finite prices only.
    """
    repo = repo_root.resolve()
    if core_klines is None:
        core_path = repo / "equity/state/klines/core.json"
        if core_path.exists():
            try:
                core_klines = json.loads(core_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                core_klines = {}
        else:
            core_klines = {}

    if challenger_cache is None:
        min_yr = 2024 if target_bars <= 480 else 2016
        challenger_cache = load_challenger_history_cache(repo, [kline_id], min_year=min_yr)

    core_bars = ((core_klines.get("series") or {}).get(kline_id) or {}).get("bars") or []
    by_date: dict[str, list[Any]] = {}

    # 1. Load archived close-only history first
    for dt, close_val in challenger_cache.get(kline_id) or []:
        if as_of_date and dt > as_of_date:
            continue
        if close_val > 0.0 and math.isfinite(close_val):
            by_date[dt] = [dt, close_val, close_val, close_val, close_val, 0.0]

    # 2. Overlay full OHLCV bars from `core.json` (always wins on overlapping dates!)
    for b in core_bars:
        if not isinstance(b, (list, tuple)) or len(b) < 5:
            continue
        dt = str(b[0]).strip()[:10]
        if len(dt) != 10 or (as_of_date and dt > as_of_date):
            continue
        o, h, l, c = (safe_float(b[1]), safe_float(b[2]), safe_float(b[3]), safe_float(b[4]))
        if c is None or c <= 0.0:
            continue
        o_eff = o if (o is not None and o > 0.0) else c
        h_eff = max(h if (h is not None and h > 0.0) else c, o_eff, c)
        l_eff = min(l if (l is not None and l > 0.0) else c, o_eff, c)
        vol = safe_float(b[5]) if len(b) >= 6 else 0.0
        by_date[dt] = [dt, o_eff, h_eff, l_eff, c, vol if vol is not None else 0.0]

    ordered = [by_date[dt] for dt in sorted(by_date.keys())]
    if target_bars > 0 and len(ordered) > target_bars:
        return ordered[-target_bars:]
    return ordered


def parse_japan_mof_jgb_csv(csv_text: str) -> dict[str, Any]:
    """Parse Japan Ministry of Finance daily JGB curve CSV (`jgbcme.csv`)."""
    lines = [ln for ln in csv_text.splitlines() if ln.strip()]
    header_idx = None
    for idx, ln in enumerate(lines[:10]):
        if "Date" in ln and "10Y" in ln:
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError("Unable to locate MOF JGB CSV header containing Date and 10Y")

    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])))
    rows: dict[str, dict[str, Any]] = {}
    for rec in reader:
        raw_dt = (rec.get("Date") or "").strip()
        jp10y = safe_float(rec.get("10Y"))
        if not raw_dt or jp10y is None:
            continue
        # MOF formats Date as YYYY/M/D
        parts = re.split(r"[/\-]", raw_dt)
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            iso_dt = f"{int(parts[0]):04d}-{int(parts[1]):02d}-{int(parts[2]):02d}"
        else:
            iso_dt = raw_dt
        if not valid_iso_date(iso_dt) or iso_dt in rows:
            continue
        rows[iso_dt] = {
            "date": iso_dt, "jp2y_pct": safe_float(rec.get("2Y")), "jp10y_pct": jp10y,
            "jp30y_pct": safe_float(rec.get("30Y")),
        }

    if not rows:
        raise ValueError("No valid JGB yield observations found in MOF CSV")

    days = sorted(rows)
    latest = rows[days[-1]]
    jp10_20d_bp = round((latest["jp10y_pct"] - rows[days[-21]]["jp10y_pct"]) * 100.0, 1) if len(days) >= 21 else None
    slope_bp = (
        round((latest["jp30y_pct"] - latest["jp2y_pct"]) * 100.0, 1)
        if (latest["jp30y_pct"] is not None and latest["jp2y_pct"] is not None)
        else None
    )
    return {
        "status": "ok",
        "source": "japan_mof_jgbcme_csv",
        "as_of_date": latest["date"],
        "jp2y_pct": latest["jp2y_pct"],
        "jp10y_pct": latest["jp10y_pct"],
        "jp30y_pct": latest["jp30y_pct"],
        "jp30y_2y_slope_bp": slope_bp,
        "jp10y_20d_chg_bp": jp10_20d_bp,
        "observations": len(rows),
    }


def fetch_japan_mof_jgb_live(*, timeout: int = 15) -> dict[str, Any]:
    """Fetch the dated JGB curve and compute its 20-observation move when the official history is available."""
    errors = []
    feeds = []
    for url in (JAPAN_MOF_JGB_CSV_URL, JAPAN_MOF_JGB_HISTORY_URL):
        try:
            raw, receipt = http.fetch_bytes(url, timeout=timeout, retries=1)
            text = raw.decode("utf-8-sig", errors="replace")
            parsed = parse_japan_mof_jgb_csv(text)
            parsed["receipt"] = receipt.as_dict()
            feeds.append(parsed)
        except (OSError, ValueError) as exc:
            errors.append(str(exc)[:180])
    if not feeds:
        return {"status": "error", "source": "japan_mof_jgbcme_csv", "url": JAPAN_MOF_JGB_CSV_URL, "errors": errors}
    latest = max(feeds, key=lambda row: row["as_of_date"])
    moves = [row for row in feeds if row["jp10y_20d_chg_bp"] is not None]
    move = max(moves, key=lambda row: row["as_of_date"], default=None)
    return {
        **latest,
        "jp10y_20d_chg_bp": move["jp10y_20d_chg_bp"] if move else None,
        "move_evidence": _live_field_evidence(move) if move else None,
        "receipts": [row["receipt"] for row in feeds],
        "errors": errors,
    }


def parse_ecb_aaa_10y_csv(csv_text: str) -> dict[str, Any]:
    """Parse ECB Data Portal Euro Area AAA 10-year zero-coupon sovereign yield CSV."""
    reader = csv.DictReader(io.StringIO(csv_text))
    obs: list[tuple[str, float]] = []
    for rec in reader:
        dt = (rec.get("TIME_PERIOD") or "").strip()
        val = safe_float(rec.get("OBS_VALUE"))
        if dt and val is not None:
            obs.append((dt, val))
    if not obs:
        raise ValueError("No valid OBS_VALUE rows in ECB AAA 10Y CSV")
    obs.sort(key=lambda x: x[0])
    latest_dt, latest_val = obs[-1]
    prev_val = obs[-21][1] if len(obs) >= 21 else obs[0][1]
    return {
        "status": "ok",
        "source": "ecb_data_portal_aaa_10y",
        "as_of_date": latest_dt,
        "ea_aaa_10y_pct": round(latest_val, 4),
        "ea_aaa_10y_20d_chg_bp": round((latest_val - prev_val) * 100.0, 1),
        "observations": len(obs),
    }


def compute_eu_sovereign_spreads(
    de10y_pct: float | None,
    fr10y_pct: float | None,
    uk10y_pct: float | None = None,
    it10y_pct: float | None = None,
) -> dict[str, Any]:
    """Compute OAT-Bund 10Y fiscal spread (FR10Y - DE10Y) & stress regime classification."""
    oat_bund_bp = (
        round((fr10y_pct - de10y_pct) * 100.0, 1)
        if (fr10y_pct is not None and de10y_pct is not None)
        else None
    )
    btp_bund_bp = (
        round((it10y_pct - de10y_pct) * 100.0, 1)
        if (it10y_pct is not None and de10y_pct is not None)
        else None
    )
    if oat_bund_bp is None:
        tier = "unknown"
    elif oat_bund_bp >= 95.0:
        tier = "severe_fiscal_stress"
    elif oat_bund_bp >= 70.0:
        tier = "stress"
    elif oat_bund_bp >= 55.0:
        tier = "elevated"
    else:
        tier = "normal"
    return {
        "de10y_pct": de10y_pct,
        "fr10y_pct": fr10y_pct,
        "uk10y_pct": uk10y_pct,
        "it10y_pct": it10y_pct,
        "oat_bund_spread_bp": oat_bund_bp,
        "btp_bund_spread_bp": btp_bund_bp,
        "oat_bund_stress_tier": tier,
    }


def fetch_ecb_and_eu_sovereigns_live(*, timeout: int = 15) -> dict[str, Any]:
    """Fetch zero-key ECB AAA 10Y CSV + DE10Y/FR10Y/UK10Y/IT10Y quotes for OAT-Bund spread."""
    out: dict[str, Any] = {"status": "ok", "receipts": [], "errors": []}
    try:
        raw, receipt = http.fetch_bytes(ECB_AAA_10Y_CSV_URL, timeout=timeout, retries=2)
        ecb = parse_ecb_aaa_10y_csv(raw.decode("utf-8-sig", errors="replace"))
        out.update(ecb)
        out["receipts"].append(receipt.as_dict())
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"ecb_csv: {str(exc)[:140]}")

    de10y = fr10y = uk10y = it10y = None
    try:
        payload, receipt = http.fetch_json(CNBC_EU_SOV_URL, timeout=timeout, retries=2)
        out["receipts"].append(receipt.as_dict())
        quotes = (payload.get("FormattedQuoteResult") or {}).get("FormattedQuote") or []
        if isinstance(quotes, dict):
            quotes = [quotes]
        for q in quotes:
            sym = str(q.get("symbol") or "").upper()
            val = safe_float(q.get("last"))
            if val is None:
                continue
            if sym.startswith("DE10Y"):
                de10y = val
            elif sym.startswith("FR10Y"):
                fr10y = val
            elif sym.startswith("UK10Y"):
                uk10y = val
            elif sym.startswith("IT10Y"):
                it10y = val
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"cnbc_eu_sov: {str(exc)[:140]}")

    out.update(compute_eu_sovereign_spreads(de10y, fr10y, uk10y, it10y))
    if de10y is None and out.get("ea_aaa_10y_pct") is None:
        out["status"] = "error"
    return out


def parse_india_nse_snapshot_csv(csv_text: str) -> dict[str, Any]:
    """Parse official India NSE daily index snapshot CSV (`ind_close_all_DDMMYYYY.csv`).

    Single CSV provides official `Nifty 50` Close, P/E, P/B, Div Yield AND `India VIX`.
    """
    reader = csv.DictReader(io.StringIO(csv_text))
    nifty: dict[str, Any] | None = None
    india_vix: float | None = None
    india_vix_chg: float | None = None
    vix_day: str | None = None
    as_of_raw: str | None = None

    for rec in reader:
        # Normalize stripped header keys
        norm = {str(k).strip().lower(): (v.strip() if isinstance(v, str) else v) for k, v in rec.items() if k}
        name = str(norm.get("index name") or "").strip()
        name_l = name.lower()
        if not name_l:
            continue
        if name_l == "nifty 50":
            if nifty is not None:
                raise ValueError("Nifty 50 日快照包含重复行")
            as_of_raw = str(norm.get("index date") or "")
            nifty = {
                "index_name": name,
                "index_date": as_of_raw,
                "close": safe_float(norm.get("closing index value")),
                "chg_pct": safe_float(norm.get("change(%)")),
                "pe": safe_float(norm.get("p/e")),
                "pb": safe_float(norm.get("p/b")),
                "div_yield_pct": safe_float(norm.get("div yield")),
            }
        elif name_l == "india vix":
            if vix_day is not None:
                raise ValueError("India VIX 日快照包含重复行")
            vix_day = str(norm.get("index date") or "")
            india_vix = safe_float(norm.get("closing index value"))
            india_vix_chg = safe_float(norm.get("change(%)"))

    if nifty is None:
        raise ValueError("Nifty 50 row not found in India NSE snapshot CSV")

    return {
        "status": "ok",
        "source": "india_nse_daily_snapshot_csv",
        "as_of_date": as_of_raw,
        "nifty50": nifty,
        "pe": nifty["pe"],
        "pb": nifty["pb"],
        "div_yield_pct": nifty["div_yield_pct"],
        "close": nifty["close"],
        "india_vix": india_vix if vix_day == as_of_raw else None,
        "india_vix_chg_pct": india_vix_chg if vix_day == as_of_raw else None,
    }


def fetch_india_nse_snapshot_live(
    as_of_date: date | None = None,
    *,
    max_lookback_days: int = 5,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch official NSE `ind_close_all_DDMMYYYY.csv`, walking back over weekends/holidays."""
    anchor = as_of_date or date.today()
    last_err = ""
    for offset in range(max_lookback_days + 1):
        dt = anchor - timedelta(days=offset)
        if dt.weekday() >= 5:
            continue
        ddmmyyyy = dt.strftime("%d%m%Y")
        url = INDIA_NSE_SNAPSHOT_URL_TMPL.format(ddmmyyyy=ddmmyyyy)
        try:
            raw, receipt = http.fetch_bytes(url, timeout=timeout, retries=1)
            text = raw.decode("utf-8-sig", errors="replace")
            parsed = parse_india_nse_snapshot_csv(text)
            observed = next((parsed["as_of_date"] for pattern in ("%d-%m-%Y", "%d-%b-%Y", "%d/%m/%Y", "%Y-%m-%d")
                             if dt.strftime(pattern).casefold() == str(parsed["as_of_date"]).casefold()), None)
            if observed is None:
                raise ValueError("NSE 日报内容的估值日期与请求日不符")
            parsed["as_of_date"] = dt.isoformat()
            parsed["url"] = url
            parsed["receipt"] = receipt.as_dict()
            return parsed
        except Exception as exc:  # noqa: BLE001
            last_err = str(exc)[:180]
    return {
        "status": "error",
        "source": "india_nse_daily_snapshot_csv",
        "error": last_err or "No NSE snapshot found within lookback window",
    }


def compute_tsm_adr_premium(
    tsm_usd: float,
    tw2330_twd: float,
    usd_twd: float,
    *,
    adr_ratio: float = 5.0,
) -> dict[str, Any]:
    """Compute real-time `TSM` ADR vs `2330.TW` local share premium/discount gauge.

    Formula: `TSM_ADR_Premium = (TSM_USD * USD_TWD / 5) / 2330_TW - 1`.
    Wide ADR premium (>18%) signals offshore AI scarcity; collapsing premium (<5%) signals
    foreign exit or Strait geopolitical de-risking.
    """
    if tsm_usd <= 0 or tw2330_twd <= 0 or usd_twd <= 0 or adr_ratio <= 0:
        raise ValueError("All price/FX/ratio inputs for TSM ADR premium must be positive")
    implied_twd = (tsm_usd * usd_twd) / adr_ratio
    prem_pct = (implied_twd / tw2330_twd - 1.0) * 100.0
    if prem_pct >= 18.0:
        regime = "offshore_ai_scarcity_crowded"
    elif prem_pct <= 5.0:
        regime = "foreign_exit_or_strait_risk_compression"
    else:
        regime = "normal_arbitrage_band"
    return {
        "tsm_usd": round(tsm_usd, 3),
        "tw2330_twd": round(tw2330_twd, 2),
        "usd_twd": round(usd_twd, 4),
        "adr_ratio": adr_ratio,
        "adr_implied_twd": round(implied_twd, 2),
        "adr_premium_pct": round(prem_pct, 2),
        "regime": regime,
    }


def parse_twse_valuation_json(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse TWSE `BWIBBU_d` JSON into market median PE / PB / Dividend Yield & TSMC (`2330`) row."""
    rows = payload.get("data") or []
    pes: list[float] = []
    pbs: list[float] = []
    dys: list[float] = []
    tsmc_row: dict[str, Any] | None = None
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            continue
        code = str(row[0]).strip()
        dy = safe_float(row[2])
        pe = safe_float(row[4])
        pb = safe_float(row[5])
        if pe is not None and 2.0 <= pe <= 120.0:
            pes.append(pe)
        if pb is not None and 0.2 <= pb <= 30.0:
            pbs.append(pb)
        if dy is not None and 0.0 <= dy <= 25.0:
            dys.append(dy)
        if code == "2330":
            tsmc_row = {"code": "2330", "pe": pe, "pb": pb, "div_yield_pct": dy}

    def _med(arr: list[float]) -> float | None:
        if not arr:
            return None
        s = sorted(arr)
        mid = len(s) // 2
        if len(s) % 2 == 1:
            return round(s[mid], 2)
        return round(0.5 * (s[mid - 1] + s[mid]), 2)

    return {
        "status": "ok" if (pes or tsmc_row) else "error",
        "source": "twse_bwibbu_json",
        "as_of_date": payload.get("date"),
        "market_median_pe": _med(pes),
        "market_median_pb": _med(pbs),
        "market_median_dy_pct": _med(dys),
        "tsmc_2330": tsmc_row,
        "sample_count": len(rows),
    }


def fetch_taiwan_twse_valuation_live(*, timeout: int = 15) -> dict[str, Any]:
    """Fetch zero-key TWSE daily market PE/PB/DY + `TSM`/`2330.TW`/`TWD=X` ADR premium."""
    out: dict[str, Any] = {"status": "ok", "receipts": [], "errors": []}
    try:
        payload, receipt = http.fetch_json(TWSE_BWIBBU_URL, timeout=timeout, retries=2)
        out.update(parse_twse_valuation_json(payload))
        out["receipts"].append(receipt.as_dict())
    except Exception as exc:  # noqa: BLE001
        out["errors"].append(f"twse_bwibbu: {str(exc)[:140]}")

    # Optional TSM ADR vs 2330.TW via public Yahoo chart quotes
    quotes: dict[str, float] = {}
    for key, sym in (("tsm_usd", "TSM"), ("tw2330_twd", "2330.TW"), ("usd_twd", "TWD=X")):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d"
        try:
            yp, rec = http.fetch_json(url, timeout=timeout, retries=1)
            res = ((yp.get("chart") or {}).get("result") or [{}])[0]
            closes = (((res.get("indicators") or {}).get("quote") or [{}])[0]).get("close") or []
            valid = [safe_float(v) for v in closes if safe_float(v) is not None and safe_float(v) > 0]
            if valid:
                quotes[key] = float(valid[-1])
                out["receipts"].append(rec.as_dict())
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"yahoo_{sym}: {str(exc)[:120]}")

    if all(k in quotes for k in ("tsm_usd", "tw2330_twd", "usd_twd")):
        out["tsm_adr_premium"] = compute_tsm_adr_premium(
            quotes["tsm_usd"], quotes["tw2330_twd"], quotes["usd_twd"]
        )
    if out.get("market_median_pe") is None and "tsm_adr_premium" not in out:
        out["status"] = "error"
    return out


def _parse_dossier_bellwether(dossier: dict[str, Any]) -> dict[str, Any]:
    """Extract midpoint forward PE, earnings yield, and dividend yield from `deep_dossiers.json`."""
    va = str(dossier.get("valuation_anchor") or "")
    fwd_pe: float | None = None
    m_rng = _DOSSIER_PE_RANGE_RE.search(va)
    if m_rng:
        lo, hi = float(m_rng.group(1)), float(m_rng.group(2))
        if 2.0 <= lo <= 300.0 and 2.0 <= hi <= 300.0:
            fwd_pe = round(0.5 * (lo + hi), 2)
    if fwd_pe is None:
        m_one = _DOSSIER_PE_SINGLE_RE.search(va)
        if m_one:
            v = float(m_one.group(1))
            if 2.0 <= v <= 300.0:
                fwd_pe = round(v, 2)
    dy: float | None = None
    m_dy = _DOSSIER_DY_RE.search(va)
    if m_dy:
        dy = safe_float(m_dy.group(1))
    ey = round(100.0 / fwd_pe, 2) if (fwd_pe is not None and fwd_pe > 0) else None
    return {
        "fwd_pe": fwd_pe,
        "earnings_yield_pct": ey,
        "div_yield_pct": dy,
        "valuation_anchor_excerpt": va[:180],
    }


def extract_last_known_nav_from_text(
    text: str,
    *,
    as_of_date: date | None = None,
    year: int | None = None,
) -> tuple[str | None, float | None]:
    """Extract most recent `(YYYY-MM-DD, nav)` pair from `etf_universe.json` `aum`/`premium_note`.

    Handles year-boundary rollovers cleanly (e.g., January `as_of_date` parsing `"12/29 每份净值"`
    resolves to `as_of_date.year - 1` whenever `date(year, mm, dd) > as_of_date`).
    """
    ref_dt = as_of_date or (date(year, 12, 31) if year is not None else date(2026, 11, 30))
    base_yr = ref_dt.year
    best: tuple[str, float] | None = None
    for pat in (_NAV_DATE_PAIR_RE, _NAV_PREFIX_DATE_RE, _NAV_CN_DATE_RE):
        for m in pat.finditer(text or ""):
            mm, dd = int(m.group(1)), int(m.group(2))
            nav = safe_float(m.group(3))
            if not (1 <= mm <= 12 and 1 <= dd <= 31) or nav is None or nav <= 0.0:
                continue
            cand_yr = base_yr
            try:
                cand_dt = date(cand_yr, mm, dd)
            except ValueError:
                continue
            if cand_dt > ref_dt:
                cand_yr -= 1
                try:
                    cand_dt = date(cand_yr, mm, dd)
                except ValueError:
                    continue
            iso = cand_dt.isoformat()
            if best is None or iso >= best[0]:
                best = (iso, nav)
    return best if best is not None else (None, None)


def _series_last(series: dict[str, Any], kid: str) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    for b in reversed(bars):
        if isinstance(b, list) and len(b) >= 5:
            v = safe_float(b[4])
            if v is not None:
                return v
    return None


def _satellite_macro_inputs(gold, market_state, shard, *, root=None):
    """Select observed levels with both a clock and a source-specific basis."""
    cutoff = market_state.get("as_of_cst")
    stop = dated_stamp(cutoff)
    edition = market_state.get("edition_id")
    gold_time = gold_snapshot_time(gold, edition=edition, cutoff=cutoff)
    shard_evidence = shard.get("input_evidence") or {}
    evidence = {}
    macro = dict.fromkeys(("ttf_gas_eur", "brent_settle_usd", "effr_pct", "sofr_pct", "move_index_close"))
    daily_series = {
        "brent_usd": "cmd_OIL", "brent_kline_usd": "cmd_OIL", "wti_usd": "cmd_CL", "copper_usd": "cmd_HG",
        "us10y_pct": "rate_US10Y", "dfii10_pct": "rate_DFII10", "cgb10y_pct": "rate_CN10Y", "vix_close": "idx_VIX",
        "dxy": "fx_DXY", "usd_jpy": "fx_USDJPY", "eur_usd": "fx_EURUSD", "gbp_usd": "fx_GBPUSD",
        "usd_cny": "fx_USDCNY", "usd_cnh": "fx_USDCNH",
    }
    received = dated_stamp(shard_evidence.get("known_at"))
    series = shard.get("series") or {}
    for field, key in daily_series.items():
        macro[field] = None
        row = series.get(key) or {}
        bars = row.get("bars") or []
        if not bars or not stop or not received or received > stop:
            continue
        day = valid_iso_date(bars[-1][0])
        value = safe_float(bars[-1][4])
        if (not day or not stop.date() - timedelta(days=7) <= date.fromisoformat(day) <= stop.date()
                or value is None or (not key.startswith("rate_") and value <= 0)):
            continue
        macro[field] = value
        evidence[field] = {"source": key, "as_of": day, "received_at": received.isoformat(),
                           "source_sha256": shard_evidence.get("sha256"), "basis": "retained_daily_series"}

    def checked_gold_level(field, day, checked, source):
        if (gold_time and day and checked and date.fromisoformat(day) <= checked.date()
                and stop.date() - timedelta(days=7) <= date.fromisoformat(day) <= stop.date()
                and checked <= gold_time and (value := safe_float(gold.get(field))) is not None):
            macro[field] = value
            evidence[field] = {"source": source, "as_of": day, "received_at": None,
                               "verified_at": checked.isoformat(), "basis": "same_edition_source_check"}

    def checked_minute(value):
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        except (TypeError, ValueError):
            return None

    vix_source = "https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
    vix_day = valid_iso_date(gold.get("vix_10d_window_end"))
    vix_check = (gold.get("vix_daily_row_checks") or {}).get(vix_day) or {}
    if (vix_check.get("source") == vix_source and vix_check.get("status") == "published"
            and any(isinstance(row, dict) and row.get("date") == vix_day and row.get("close") == gold.get("vix_close")
                    for row in gold.get("vix_10d_session_closes") or [])):
        checked_gold_level("vix_close", vix_day, checked_minute(vix_check.get("checked_at")), vix_source)
    effr_source = gold.get("effr_source")
    if isinstance(effr_source, str) and effr_source.startswith("https://markets.newyorkfed.org/api/rates/unsecured/effr/search.json?"):
        checked_gold_level("effr_pct", valid_iso_date(gold.get("effr_observation_date")),
                           checked_minute(gold.get("effr_verified_at")), effr_source)

    macro["gold_locked"] = not gold_buy_authorized(gold, root=root, edition=edition, cutoff=cutoff)
    macro["field_evidence"] = evidence
    return macro


def load_non_us_fundamentals_offline(
    repo_root: Path,
    *,
    include_live_fetch: bool = False,
    timeout: int = 12,
) -> dict[str, Any]:
    """Assemble deterministic non-US macro, sovereign, dossier & ETF NAV inputs (read-only SSOT).

    When `include_live_fetch=False`, performs ZERO network calls and returns 100% deterministic
    output grounded in repository SSOT JSONs (`gold/data_snapshot.json`, `market_state.json`,
    `deep_dossiers.json`, `klines/core.json`, `etf_universe.json`, `edition_inventory`).
    When `include_live_fetch=True`, overlays live official MOF / ECB / NSE / TWSE primary feeds.
    """
    repo = repo_root.resolve()
    state_dir = repo / "equity/state"

    gold = json.loads((repo / "gold/data_snapshot.json").read_text(encoding="utf-8"))
    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    if "." in __package__:
        from ..models_v2.news_liquidity_engine import load_equity_model_shard
    else:
        from models_v2.news_liquidity_engine import load_equity_model_shard
    core_klines = load_equity_model_shard(
        repo, "core.json", market_state.get("as_of_cst"), market_state.get("calendar_overrides"),
    )
    dossiers_raw = json.loads((state_dir / "deep_dossiers.json").read_text(encoding="utf-8")).get("dossiers") or {}
    etf_raw = json.loads((state_dir / "etf_universe.json").read_text(encoding="utf-8"))
    etf_list = etf_raw.get("etfs", etf_raw) if isinstance(etf_raw, dict) else etf_raw

    edition_id = str(market_state.get("edition_id") or gold.get("edition_id") or "")
    as_of_cst = str(market_state.get("as_of_cst") or "")
    as_of_date_str = as_of_cst[:10] if len(as_of_cst) >= 10 else "2026-11-30"
    try:
        as_of_dt = date.fromisoformat(as_of_date_str)
    except ValueError:
        as_of_dt = date(2026, 11, 30)

    series = core_klines.get("series") or {}
    macro = _satellite_macro_inputs(gold, market_state, core_klines, root=repo)

    # Non-US bellwether dossiers already audited inside `deep_dossiers.json`
    bellwethers: dict[str, dict[str, Any]] = {}
    for sym in ("TSM", "ASML", "NVO", "ETN", "LIN"):
        d = dossiers_raw.get(f"us-stock:{sym}")
        if isinstance(d, dict):
            bellwethers[sym] = _parse_dossier_bellwether(d)

    # Deep copy offline structural baselines, then overlay optional cached snapshot if present (M5)
    sovereigns = {k: dict(v) for k, v in OFFLINE_SOVEREIGN_BASELINES.items()}
    index_vals = {k: dict(v) for k, v in OFFLINE_INDEX_VALUATION_BASELINES.items()}

    cache_path = state_dir / "non_us_fundamentals_cache.json"
    cache_loaded = False
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict):
                for reg_k, reg_v in (cached.get("sovereigns") or {}).items():
                    if reg_k not in sovereigns or not isinstance(reg_v, dict):
                        continue
                    for field in reg_v.get("field_evidence") or {}:
                        window = 45 if field == "cbc_policy_pct" else 4
                        if (observed := regional_metric(reg_v, field, as_of_cst, max_age_days=window)) is None:
                            continue
                        sovereigns[reg_k][field] = observed
                        sovereigns[reg_k].setdefault("field_evidence", {})[field] = reg_v["field_evidence"][field]
                        cache_loaded = True
                for idx_k, idx_v in (cached.get("index_valuations") or {}).items():
                    if idx_k not in index_vals or not isinstance(idx_v, dict):
                        continue
                    for field in idx_v.get("field_evidence") or {}:
                        window = 120 if field == "buyback_yield_pct" else 4
                        if (observed := regional_metric(idx_v, field, as_of_cst, max_age_days=window)) is None:
                            continue
                        index_vals[idx_k][field] = observed
                        index_vals[idx_k].setdefault("field_evidence", {})[field] = idx_v["field_evidence"][field]
                        cache_loaded = True
        except (OSError, ValueError):
            cache_loaded = False

    # Tie STOXX50E & TWII dynamically to live audited dossiers
    if "TSM" in bellwethers and bellwethers["TSM"].get("fwd_pe"):
        index_vals["TWII"]["tsm_fwd_pe"] = bellwethers["TSM"]["fwd_pe"]
        index_vals["TWII"]["tsm_ey_pct"] = bellwethers["TSM"]["earnings_yield_pct"]
    if "ASML" in bellwethers and bellwethers["ASML"].get("fwd_pe"):
        index_vals["STOXX50E"]["asml_fwd_pe"] = bellwethers["ASML"]["fwd_pe"]

    live_fetch_receipts: dict[str, Any] = {}
    if include_live_fetch:
        mof = fetch_japan_mof_jgb_live(timeout=timeout)
        live_fetch_receipts["japan_mof"] = mof
        if mof.get("status") == "ok":
            for fld in ("jp2y_pct", "jp10y_pct", "jp30y_pct", "jp10y_20d_chg_bp"):
                if mof.get(fld) is not None:
                    sovereigns["jp"][fld] = mof[fld]
                    evidence = mof.get("move_evidence") if fld == "jp10y_20d_chg_bp" else _live_field_evidence(mof)
                    if evidence:
                        sovereigns["jp"].setdefault("field_evidence", {})[fld] = evidence
            sovereigns["jp"]["source"] = "japan_mof_jgbcme_csv"
            sovereigns["jp"]["as_of_date"] = mof.get("as_of_date")

        ecb_eu = fetch_ecb_and_eu_sovereigns_live(timeout=timeout)
        live_fetch_receipts["ecb_eu"] = ecb_eu
        ecbrate = ecb_eu.get("ea_aaa_10y_pct")
        ecb_receipt = next((item for item in ecb_eu.get("receipts", ()) if item["url"] == ECB_AAA_10Y_CSV_URL), None)
        if ecbrate is not None and ecb_receipt:
            sovereigns["eu"]["ea_aaa_10y_pct"] = ecbrate
            sovereigns["eu"].setdefault("field_evidence", {})["ea_aaa_10y_pct"] = _live_field_evidence({
                **ecb_eu, "receipt": ecb_receipt,
            })

        nse = fetch_india_nse_snapshot_live(as_of_date=as_of_dt, timeout=timeout)
        live_fetch_receipts["india_nse"] = nse
        if nse.get("status") == "ok":
            for fld in ("pe", "pb", "div_yield_pct", "india_vix"):
                if nse.get(fld) is not None:
                    index_vals["NSEI"][fld] = nse[fld]
                    index_vals["NSEI"].setdefault("field_evidence", {})[fld] = _live_field_evidence(nse)
            index_vals["NSEI"]["source"] = "india_nse_daily_snapshot_csv"
            index_vals["NSEI"]["as_of_date"] = nse.get("as_of_date")

        twse = fetch_taiwan_twse_valuation_live(timeout=timeout)
        live_fetch_receipts["taiwan_twse"] = twse
        if twse.get("status") == "ok":
            if twse.get("market_median_pe") is not None:
                index_vals["TWII"]["listed_market_median_trailing_pe_reference"] = twse["market_median_pe"]
            if twse.get("market_median_dy_pct") is not None:
                index_vals["TWII"]["listed_market_median_dividend_yield_reference"] = twse["market_median_dy_pct"]
            if twse.get("tsm_adr_premium") is not None:
                index_vals["TWII"]["unsynchronised_tsm_adr_reference"] = twse["tsm_adr_premium"]

    # Compute derived EU sovereign spreads (OAT-Bund & BTP-Bund)
    eu_spreads = compute_eu_sovereign_spreads(
        sovereigns["eu"].get("de10y_pct"),
        sovereigns["eu"].get("fr10y_pct"),
        sovereigns["eu"].get("uk10y_pct"),
        sovereigns["eu"].get("it10y_pct"),
    )
    for field, value in eu_spreads.items():
        if field not in (sovereigns["eu"].get("field_evidence") or {}):
            sovereigns["eu"][field] = value

    uses_offline_baseline = any(
        str(v.get("source") or "") == "baseline_anchor_offline"
        for v in (*sovereigns.values(), *index_vals.values())
    )

    # Extract ETF NAVs & inventory metadata for the 17 non-US & global equity ETFs
    fund_cutoff = dated_stamp(as_of_cst)
    inventory_folder = (
        resolve_folder_as_of(repo, fund_cutoff, preferred_edition=edition_id)
        if fund_cutoff
        else None
    ) or (state_dir / "edition_inventory" / edition_id)
    inv_payload = (read_as_of(inventory_folder, fund_cutoff) if fund_cutoff else None) or {}

    @cache
    def closed_by(day, venue, received):
        if received is None:
            return False
        return satellite_cash_filter(received.isoformat(), calendar_overrides=market_state.get("calendar_overrides"),
                                     london_delay=14)(venue, day)

    inv_by_code = {
        str(r.get("code") or "").strip(): r
        for r in (inv_payload.get("rows") or [])
        if str(r.get("code") or "").strip()
    }
    etf_nav_snapshot: dict[str, dict[str, Any]] = {}
    for e in etf_list:
        code = str(e.get("code") or e.get("ticker") or "").strip()
        if not code:
            continue
        inv = inv_by_code.get(code) or {}
        evidence = satellite_fund_receipts.verified_snapshot(
            e, inv, as_of_cst, closed_by,
            inventory_captured_at=inv_payload.get("captured_at"),
        )
        if evidence.get("nav_fallback") is None:
            fallback_dt, fallback_nav = extract_last_known_nav_from_text(
                f"{e.get('premium_note') or ''} {e.get('aum') or ''}", as_of_date=as_of_dt,
            )
            if fallback_nav is not None:
                evidence.update(nav_fallback=fallback_nav, nav_date=fallback_dt, nav_anchor_source="catalogue_date_only")
        etf_nav_snapshot[code] = {
            **listing_metadata(e),
            "code": code,
            "name": str(e.get("name") or inv.get("name") or code),
            "channel": str(e.get("channel") or inv.get("channel") or ""),
            "region": str(e.get("region") or ""),
            "asset_class": str(e.get("asset_class") or ""),
            **evidence,
            "premium_status": str(e.get("premium_status") or "").lower() or None,
            "fee_raw": inv.get("fee") or e.get("fee_total_pct"),
            "nominal_ter_pct": e.get("fee_num"),
            "lookthrough_ter_pct": e.get("lookthrough_ter_pct"),
            "fee_basis_disputed": "fee_basis_disputed" in (e.get("risk_flags") or ()),
            "tracking_index": str(e.get("tracking_index") or ""),
            "aum": str(e.get("aum") or ""),
            "premium_note": str(e.get("premium_note") or ""),
        }

    return {
        "provider": "non_us_fundamentals",
        "edition_id": edition_id,
        "as_of_cst": as_of_cst,
        "as_of_date": as_of_date_str,
        "calendar_overrides": market_state.get("calendar_overrides"),
        "crisis_correlation_brake": (market_state.get("cross_market_linkages") or {}).get("crisis_correlation_brake"),
        "include_live_fetch": include_live_fetch,
        "cache_snapshot_loaded": cache_loaded,
        "uses_offline_baseline_anchor": uses_offline_baseline,
        # The historical snapshot strings have no meeting-specific source and receipt times.
        "central_bank_hike_probs": dict.fromkeys(CENTRAL_BANK_HIKE_KEYS),
        "macro": macro,
        "sovereigns": sovereigns,
        "index_valuations": index_vals,
        "bellwether_dossiers": bellwethers,
        "etf_nav_snapshot": etf_nav_snapshot,
        "live_fetch_receipts": live_fetch_receipts,
    }
