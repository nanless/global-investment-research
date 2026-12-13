"""Offline-First + Zero-Key Live Hong Kong Fundamentals & Sector Valuation Provider.

Closes the `pe=None, dp=None` Hang Seng sector valuation gap in `sector_challenger.json` and
provides deterministic, zero-network fundamentals for all 75 HK core stocks + 12 Hang Seng
Composite Industries + 600d 1M HIBOR + 1,000d HKMA Aggregate Balance, plus optional zero-key
live adapters (Tencent HK batch quotes, HKMA Open API, HKAB HIBOR, Hang Seng public API,
HKEX daily quotations).

Strictly read-only on `gold/*` and `equity/state/*`; zero third-party dependencies.
"""

from __future__ import annotations

import gzip
from datetime import date, timedelta
import json
import math
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

from . import hk_cash_calendar, http
if __package__ and "." in __package__:
    from .. import ah_dividends, ah_quote_evidence, equity_valuation_check, hk_annual_evidence, market_observations
    from ..gir_core.observations import _timestamp
    from ..quote_sessions import closing_quote_available
else:  # pragma: no cover - script-dir top-level import
    import equity_valuation_check
    import hk_annual_evidence
    import market_observations
    import ah_dividends
    import ah_quote_evidence
    from gir_core.observations import _timestamp
    from quote_sessions import closing_quote_available


def _hk_factor_graph():
    """Lazy import of `models_v2.hk_factor_graph` to avoid circular import when
    `scripts.providers.hk_fundamentals` is imported before `scripts.models_v2`."""
    if __package__ and "." in __package__:
        from ..models_v2 import hk_factor_graph as hfg
    else:  # pragma: no cover - script-dir top-level import
        from models_v2 import hk_factor_graph as hfg
    return hfg


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(raw) else None
    s = str(raw).strip().rstrip("%").replace(",", "")
    if not s or s in ("--", "None", "nan", "N/A"):
        return None
    # L2: Support accounting negative parentheses e.g. "(3.92)" -> -3.92
    neg_paren = s.startswith("(") and s.endswith(")")
    if neg_paren:
        s = s[1:-1].strip().rstrip("%")
    try:
        v = float(s)
        if not math.isfinite(v):
            return None
        return -abs(v) if neg_paren else v
    except ValueError:
        return None


def read_cas_latest(folder: Path) -> dict[str, Any] | None:
    """Read CAS `latest.json` pointer resolving `.json` or `.json.gz` payload cleanly."""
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


def _convert_to_hkd(val: float, unit: str, *, hkd_cny_mid: float, usd_hkd: float) -> float | None:
    """Convert reported EPS or cash dividend in HKD/HKc/CNY/CNc/USD/USc into HKD."""
    u = str(unit or "").strip().upper()
    if u == "HKD":
        return val
    if u in ("HKC", "HK CENTS", "HKCENT"):
        return val / 100.0
    if u in ("CNY", "RMB"):
        return val / hkd_cny_mid if hkd_cny_mid > 0 else None
    if u in ("CNC", "RMB CENTS", "CNY CENTS"):
        return (val / 100.0) / hkd_cny_mid if hkd_cny_mid > 0 else None
    if u == "USD":
        return val * usd_hkd
    if u in ("USC", "US CENTS", "USCENT"):
        return (val / 100.0) * usd_hkd
    return None


def _extract_dossier_dy_pct(dossier: dict[str, Any]) -> float | None:
    """Extract gross dividend / distribution yield % from audited `deep_dossiers.json` text."""
    va = str(dossier.get("valuation_anchor") or "")
    # Range first: e.g. "表面股息率高达 8.0%–10.0%" -> midpoint
    m_rng = re.search(
        r"(?:常规股息率|表面股息率|股息[（(]分派[）)]率|年化分派率|股息率|分派率|息率)[^\d]{0,12}(\d+(?:\.\d+)?)%\s*[–\-~至]\s*(\d+(?:\.\d+)?)%",
        va,
    )
    if m_rng:
        lo, hi = _safe_float(m_rng.group(1)), _safe_float(m_rng.group(2))
        if lo is not None and hi is not None and 0.0 <= lo <= hi <= 25.0:
            return round(0.5 * (lo + hi), 2)
    m = re.search(
        r"(?:常规股息率|表面股息率|股息[（(]分派[）)]率|年化分派率|股息率|分派率|息率)[^\d]{0,12}(\d+(?:\.\d+)?)%",
        va,
    )
    if m:
        val = _safe_float(m.group(1))
        if val is not None and 0.0 <= val <= 25.0:
            return round(val, 2)
    return None


def _extract_dossier_ah_premium_pct(dossier: dict[str, Any]) -> float | None:
    """Extract A/H premium % from dossier text (used for the 3 non-radar A/H twins: 00728, 00939, 01138)."""
    va = str(dossier.get("valuation_anchor") or "")
    for pat in (
        r"(?:AH\s*溢价|A\s*股较\s*H\s*股溢价)[^\d+\-]{0,10}([+\-]?\d+(?:\.\d+)?)%",
        r"A\s*股高约\s*([+\-]?\d+(?:\.\d+)?)%",
    ):
        m = re.search(pat, va)
        if m:
            val = _safe_float(m.group(1))
            if val is not None and -50.0 <= val <= 400.0:
                return round(val, 2)
    return None


def _extract_dossier_pb(dossier: dict[str, Any]) -> float | None:
    # C2: Search ONLY `valuation_anchor` (NEVER `financials`!), enforce word boundaries,
    # require explicit multiple suffix (`x`/`X`/`倍`), and reject `%` (stops "PBT +29%" -> PB=29x!).
    va = str(dossier.get("valuation_anchor") or "")
    m = re.search(r"(?:\bP/?B\b|市净率)[^0-9%]{0,8}(\d+(?:\.\d+)?)\s*[xX倍](?!%)", va, re.IGNORECASE)
    if m:
        v = _safe_float(m.group(1))
        if v is not None and 0.15 <= v <= 30.0:
            return round(v, 2)
    return None


def _resolve_sha_input_file(folder: Path, pointer_json: Path, sha_keys: tuple[str, ...]) -> Path | None:
    """M3: Resolve exact CAS SHA pointer from manifest JSON, falling back to latest mtime (never lexicographic)."""
    if not folder.exists():
        return None
    if pointer_json.exists():
        try:
            meta = json.loads(pointer_json.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                for key in sha_keys:
                    sha = str(meta.get(key) or "").strip()
                    if sha:
                        for ext in (".json", ".json.gz"):
                            cand = folder / f"{sha}{ext}"
                            if cand.exists():
                                return cand
        except Exception:
            pass
    files = list(folder.glob("*.json")) + list(folder.glob("*.json.gz"))
    if not files:
        return None
    return max(files, key=lambda p: p.stat().st_mtime)


def _read_json_or_gz(path: Path) -> dict[str, Any]:
    if path.name.endswith(".gz"):
        return json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    return json.loads(path.read_text(encoding="utf-8"))


def _load_sector_rate_series(state_dir: Path) -> dict[str, list[tuple[str, float]]]:
    """Load 600d `hibor_fixing_1m`, `cn_10Y`, `us_10Y` via exact SHA pointer in `sector_challenger.json`."""
    out: dict[str, list[tuple[str, float]]] = {}
    target = _resolve_sha_input_file(
        state_dir / "sector_challenger_inputs",
        state_dir / "sector_challenger.json",
        ("supplement_sha256", "input_sha256"),
    )
    if target is None:
        return out
    try:
        payload = _read_json_or_gz(target)
    except Exception:
        return out
    rs = payload.get("rate_series") or {}
    for k, series_map in rs.items():
        if isinstance(series_map, dict):
            pts = []
            for d_str, val in sorted(series_map.items()):
                fv = _safe_float(val)
                if fv is not None:
                    pts.append((str(d_str), fv))
            out[k] = pts
    return out


def _load_hkma_agg_balance_history(state_dir: Path) -> list[tuple[str, float]]:
    """Load 1,000d HKMA Aggregate Balance history (in 100M HKD / 亿港元) via exact SHA in `equity_funding_study.json`."""
    target = _resolve_sha_input_file(
        state_dir / "equity_funding_inputs",
        state_dir / "equity_funding_study.json",
        ("input_sha256",),
    )
    if target is None:
        return []
    try:
        payload = _read_json_or_gz(target)
    except Exception:
        return []
    hk_data = ((payload.get("markets") or {}).get("hk_stock") or {}).get("funding") or []
    pts: list[tuple[str, float]] = []
    for row in hk_data:
        if isinstance(row, list) and len(row) >= 2:
            fv = _safe_float(row[1])
            if fv is not None:
                # Raw HKMA monetary base unit is 百万港元 (millions HKD) -> / 100.0 = 亿港元
                pts.append((str(row[0]), round(fv / 100.0, 2)))
    pts.sort(key=lambda x: x[0])
    return pts


def _load_non_equity_hk_navs(state_dir: Path) -> dict[str, dict[str, Any]]:
    """Load offline HK non-equity ETF NAV snapshots (`02840`, `03081`, `03152`, `03053`, `03096`)."""
    nav_dir = state_dir / "non_equity_hk_nav"
    out: dict[str, dict[str, Any]] = {}
    if not nav_dir.exists():
        return out
    for p in sorted(nav_dir.glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        code = str(d.get("code") or "").strip()
        if not code:
            continue
        ser = d.get("series") or []
        latest_nav = _safe_float(ser[-1][1]) if (ser and isinstance(ser[-1], list) and len(ser[-1]) >= 2) else None
        latest_date = str(ser[-1][0]) if (ser and isinstance(ser[-1], list) and len(ser[-1]) >= 2) else d.get("observation_date")
        out[code] = {
            "code": code,
            "currency": d.get("currency") or "HKD",
            "nav": latest_nav,
            "nav_date": latest_date,
            "error": d.get("error"),
        }
    return out


_HK_CLOSED_DATES: frozenset[str] = frozenset(
    d
    for entry in hk_cash_calendar.CIRCULARS.values()
    for d in (entry.get("closed_dates") or ())
)


def _is_consecutive_hk_session(prev_day: str, next_day: str) -> bool:
    """Return True iff `next_day` is the immediate next HKEX trading session after `prev_day`."""
    try:
        d1 = date.fromisoformat(prev_day)
        d2 = date.fromisoformat(next_day)
    except ValueError:
        return False
    gap = (d2 - d1).days
    if gap < 1 or gap > 7:
        return False
    for offset in range(1, gap):
        mid = d1 + timedelta(days=offset)
        if mid.weekday() < 5 and mid.isoformat() not in _HK_CLOSED_DATES:
            return False
    return True


def _align_hk_close_and_returns(
    bars: list[Any],
    *,
    valuation_price: float | None = None,
    valuation_price_day: str | None = None,
    checked: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute HK close price and trailing 1d/5d/20d returns strictly aligned to one verified `bar_date`.

    Prevents cross-date mixing (e.g. pairing a 12-03 official close with 12-01 K-line returns!).
    When `valuation_price_day` is strictly after `bars[-1][0]`, trailing returns are computed ONLY
    when verified intervening session close(s) contiguously bridge actual HKEX trading sessions
    according to `_HK_CLOSED_DATES`; otherwise unaligned returns stay `None`.
    """
    pts: list[tuple[str, float]] = []
    for b in bars or []:
        if isinstance(b, list) and len(b) >= 5:
            d = str(b[0] or "").strip()[:10]
            c = _safe_float(b[4])
            if len(d) == 10 and c is not None and c > 0:
                pts.append((d, c))

    risk_close = pts[-1][1] if pts else None
    risk_close_day = pts[-1][0] if pts else None

    def _pct(curr: float, prev: float) -> float | None:
        return round((curr / prev - 1.0) * 100.0, 2) if (curr > 0 and prev > 0) else None

    def _pack(
        close_px: float | None,
        bar_date: str | None,
        aligned_pts: list[tuple[str, float]] | None = None,
        *,
        chg_1d_override: float | None = None,
        ret_bar_override: str | None = None,
    ) -> dict[str, Any]:
        if aligned_pts is not None and close_px is not None:
            return {
                "close": close_px,
                "bar_date": bar_date,
                "risk_close": risk_close,
                "risk_close_day": risk_close_day,
                "return_bar_date": bar_date if len(aligned_pts) >= 2 else None,
                "chg_1d_pct": _pct(close_px, aligned_pts[-2][1]) if len(aligned_pts) >= 2 else None,
                "ret_5d_pct": _pct(close_px, aligned_pts[-6][1]) if len(aligned_pts) >= 6 else None,
                "ret_20d_pct": _pct(close_px, aligned_pts[-21][1]) if len(aligned_pts) >= 21 else None,
            }
        return {
            "close": close_px,
            "bar_date": bar_date,
            "risk_close": risk_close,
            "risk_close_day": risk_close_day,
            "return_bar_date": ret_bar_override,
            "chg_1d_pct": chg_1d_override,
            "ret_5d_pct": None,
            "ret_20d_pct": None,
        }

    val_day = str(valuation_price_day).strip()[:10] if (valuation_price is not None and valuation_price_day) else None
    if valuation_price is not None and val_day and len(val_day) == 10:
        close_px = float(valuation_price)
        bar_date = val_day
        pts_le = [p for p in pts if p[0] <= val_day]

        if pts_le and pts_le[-1][0] == val_day:
            return _pack(close_px, bar_date, pts_le[:-1] + [(val_day, close_px)])

        # Valuation date is strictly newer than the latest K-line bar (e.g. 12-03 vs 12-01).
        # Only bridge via verified official prior-day archive close (`archive_status == "同日相符"`).
        chk = checked or {}
        arch_day = str(chk.get("archive_date") or "").strip()[:10]
        arch_close = _safe_float(chk.get("archive_close"))
        arch_ok = (
            chk.get("archive_status") == "同日相符"
            and len(arch_day) == 10
            and arch_close is not None
            and arch_close > 0
            and arch_day < val_day
        )

        # Check contiguous verified bridge from pts_le[-1] -> (optional arch_day) -> val_day
        if pts_le:
            last_bar_day = pts_le[-1][0]
            if _is_consecutive_hk_session(last_bar_day, val_day) and (not arch_ok or arch_day <= last_bar_day):
                return _pack(close_px, bar_date, pts_le + [(val_day, close_px)])

            if (
                arch_ok
                and last_bar_day < arch_day < val_day
                and _is_consecutive_hk_session(last_bar_day, arch_day)
                and _is_consecutive_hk_session(arch_day, val_day)
            ):
                return _pack(close_px, bar_date, pts_le + [(arch_day, arch_close), (val_day, close_px)])

        # Unbridged multi-day gap: compute ONLY 1D return if verified immediate prior session close exists,
        # never attach stale 12-01 returns to a 12-03 close!
        if arch_ok and _is_consecutive_hk_session(arch_day, val_day):
            return _pack(
                close_px,
                bar_date,
                chg_1d_override=_pct(close_px, arch_close),
                ret_bar_override=bar_date,
            )

        return _pack(close_px, bar_date)

    # No separate official valuation override: close and returns both anchored on bars[-1] (`risk_close_day`).
    return _pack(risk_close, risk_close_day, pts)


def aggregate_hang_seng_sector_valuations(
    stock_records: dict[str, dict[str, Any]],
    sector_observations: dict[str, dict[str, Any]],
    *,
    cgb10y_pct: float = 1.584,
    dividend_tax_cut_enacted: bool = False,
    legacy_fundamentals: bool = False,
) -> dict[str, dict[str, Any]]:
    """Construct bottom-up constituent-weighted PE/PB/DY for ALL 12 Hang Seng Composite Industries.

    Closes the `pe=None, dp=None` data gap in `sector_challenger.json`!
    Handles `00011.11 综合企业` (0 pool stocks) via its 406d Hang Seng price history + SOTP spec.
    """
    hfg = _hk_factor_graph()
    HANG_SENG_L1 = hfg.HANG_SENG_L1
    HK_SECTOR_VALUATION_SPEC = hfg.HK_SECTOR_VALUATION_SPEC
    HK_STOCK_OVERRIDES = hfg.HK_STOCK_OVERRIDES
    by_sector: dict[str, list[dict[str, Any]]] = {name: [] for name in HANG_SENG_L1.values()}
    for rec in stock_records.values():
        sec = str(rec.get("sector_zh") or "")
        if sec in by_sector:
            by_sector[sec].append(rec)

    out: dict[str, dict[str, Any]] = {}
    for code, sec_zh in HANG_SENG_L1.items():
        members = by_sector.get(sec_zh) or []
        obs = sector_observations.get(code) or {}
        spec = HK_SECTOR_VALUATION_SPEC[sec_zh]
        _, _, fair_pe, fair_pb, _, _ = spec

        # Harmonic PE from valid non-extreme positive-EPS stocks (excludes loss-making & >120x outliers)
        valid_eys: list[float] = []
        all_pes: list[float] = []
        valid_pbs: list[float] = []
        valid_dys: list[float] = []
        valid_net_dys: list[float] = []
        sb_weights: list[float] = []

        for m in members:
            pe_eff = m.get("pe_effective" if legacy_fundamentals else "pe_statutory")
            # H3: Exclude distorted-PE (unless recurring_eps_guard, i.e., 00006.HK) and transitional-PE
            # constituents so 01024/00981/01347/01801/06160/01929/09992/02015 do not pollute sector harmonic PE!
            ov_sp = (HK_STOCK_OVERRIDES.get(str(m.get("ticker") or "")) or {}).get("special") or {}
            is_distorted = bool(ov_sp.get("distorted_pe_guard")) and m.get("eps_source") != "recurring_eps_guard"
            is_transitional = bool(ov_sp.get("transitional_pe_guard"))
            if pe_eff is not None and not is_distorted and not is_transitional and 2.5 <= pe_eff <= 120.0:
                valid_eys.append(100.0 / pe_eff)
                all_pes.append(pe_eff)
            pb_v = m.get("pb_est")
            if pb_v is not None and 0.15 <= pb_v <= 20.0:
                valid_pbs.append(pb_v)
            dy_v = m.get("dy_gross_pct")
            if dy_v is not None and 0.0 <= dy_v <= 20.0:
                valid_dys.append(dy_v)
                if m.get("tau_sb") is not None:
                    valid_net_dys.append(dy_v * float(m["tau_sb"]))
            sb_weights.append(float(m["w_sb"]) if m.get("w_sb") is not None else 0.45)

        if valid_eys:
            mean_ey = sum(valid_eys) / len(valid_eys)
            sec_pe = round(100.0 / mean_ey, 2) if mean_ey > 0 else fair_pe
            pe_source = f"bottom_up_harmonic({len(valid_eys)}/{len(members)})"
        elif code == "00011.11":
            # 综合企业: 0 stocks in 75-stock pool -> infer cycle-adjusted PE from 406d price position vs SOTP fair anchor
            px_pct = obs.get("price_pctile_406d")
            adj = 1.0 + ((float(px_pct) - 50.0) / 100.0) * 0.25 if px_pct is not None else 1.0
            sec_pe = round(fair_pe * adj, 2)
            pe_source = "sotp_benchmark_0_pool"
        else:
            sec_pe = fair_pe
            pe_source = "sector_fair_fallback"

        if valid_pbs:
            spb = sorted(valid_pbs)
            # Trimmed/median blend to resist extreme biotech/internet PBs
            med_pb = spb[len(spb) // 2]
            sec_pb = round(0.65 * med_pb + 0.35 * (sum(spb) / len(spb)), 2)
        elif code == "00011.11":
            px_pct = obs.get("price_pctile_406d")
            adj = 1.0 + ((float(px_pct) - 50.0) / 100.0) * 0.22 if px_pct is not None else 1.0
            sec_pb = round(fair_pb * adj, 2)
        else:
            sec_pb = fair_pb

        if valid_dys:
            sec_dy_gross = round(sum(valid_dys) / len(valid_dys), 2)
            sec_dy_sb_net = (
                round(sum(valid_net_dys) / len(valid_net_dys), 2)
                if valid_net_dys
                else round(sec_dy_gross * 0.80, 2)
            )
        elif code == "00011.11":
            sec_dy_gross = 4.60
            sec_dy_sb_net = round(4.60 * (1.00 if dividend_tax_cut_enacted else 0.80), 2)
        else:
            sec_dy_gross = 2.50
            sec_dy_sb_net = round(2.50 * (0.90 if dividend_tax_cut_enacted else 0.80), 2)

        out[code] = {
            "code": code,
            "sector_zh": sec_zh,
            "pool_count": len(members),
            "pe": sec_pe,
            "pe_source": pe_source,
            "pb": sec_pb,
            "dy_gross_pct": sec_dy_gross,
            "dy_sb_aftertax_pct": sec_dy_sb_net,
            "div_cny_net_spread_pct": round(sec_dy_sb_net - cgb10y_pct, 2),
            "avg_w_sb": round(sum(sb_weights) / len(sb_weights), 2) if sb_weights else spec[5],
            "close": obs.get("close"),
            "chg_1d_pct": obs.get("chg_1d_pct"),
            "ret_5d_pct": obs.get("ret_5d_pct"),
            "ret_20d_pct": obs.get("ret_20d_pct"),
            "ret_60d_pct": obs.get("ret_60d_pct"),
            "price_pctile_406d": obs.get("price_pctile_406d"),
            "history_days": obs.get("history_days", 0),
            "constituent_tickers": [m["ticker"] for m in members],
        }
    return out


def hk_model_source_packets(repo, market_state):
    """Select the actual same-session quotes/earnings and the visible industry vintage."""
    cutoff = _timestamp(market_state.get("as_of_cst"))
    if cutoff is None:
        return {}, {}, {}, {}, ()
    today = cutoff.astimezone(ZoneInfo("Asia/Hong_Kong")).date()
    goal = next((day for offset in range(28) if closing_quote_available(
        day := (today - timedelta(days=offset)).isoformat(), "hk-stock", cutoff.isoformat(),
        market_state.get("calendar_overrides"),
    )), None)
    quote_path, quotes = equity_valuation_check.select_snapshot(repo, cutoff, market="hk-stock", goal=goal)
    if quote_path is None and goal is not None:
        quote_path, quotes = equity_valuation_check.select_latest_snapshot_as_of(
            repo, cutoff, market="hk-stock", max_goal=goal,
        )
    annual_path, annual, eps = hk_annual_evidence.select_verified_bundle(repo, goal, cutoff)
    sector_path, observations = market_observations.select_verified_vintage(repo, cutoff)
    document_path = hk_annual_evidence.reviewed_document_path(repo, annual, annual_path.stem) if annual_path else None
    return quotes or {}, annual, eps, observations, tuple(
        dict.fromkeys(path for path in (quote_path, annual_path, sector_path, document_path) if path is not None)
    )


def load_hk_fundamentals_offline(
    repo_root: Path,
    *,
    dividend_tax_cut_override: bool | None = None,
    legacy_fundamentals: bool = False,
) -> dict[str, Any]:
    """Build deterministic zero-network HK fundamentals, 12-sector aggregates, HIBOR & HKMA history."""
    hfg = _hk_factor_graph()
    HANG_SENG_L1 = hfg.HANG_SENG_L1
    HK_STOCK_OVERRIDES = hfg.HK_STOCK_OVERRIDES
    RED_CHIP_28_TICKERS = hfg.RED_CHIP_28_TICKERS
    is_delisted_blocked = hfg.is_delisted_blocked
    normalize_hk_ticker = hfg.normalize_hk_ticker

    repo = repo_root.resolve()
    state_dir = repo / "equity/state"

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    sc = json.loads((state_dir / "stock_challenger.json").read_text(encoding="utf-8"))
    dd = (json.loads((state_dir / "deep_dossiers.json").read_text(encoding="utf-8"))).get("dossiers") or {}
    if "." in __package__:
        from ..models_v2.news_liquidity_engine import load_equity_model_shard
    else:
        from models_v2.news_liquidity_engine import load_equity_model_shard
    stocks_hk_kl = load_equity_model_shard(
        repo, "stocks_hk.json", market_state.get("as_of_cst"), market_state.get("calendar_overrides"),
    )["series"]
    official, timed_quotes, exchange_quotes = {}, {}, {}
    if legacy_fundamentals:
        hk_annual = read_cas_latest(state_dir / "hk_annual_evidence") or {}
        mo = json.loads((state_dir / "market_observations.json").read_text(encoding="utf-8"))
    else:
        quotes, hk_annual, verified_eps, mo, _ = hk_model_source_packets(repo, market_state)
        if quotes:
            cutoff = market_state["as_of_cst"]
            day = quotes["goals"]["hk-stock"]
            rules = market_state.get("calendar_overrides")
            timed_quotes = ah_dividends.visible_cash_quotes(repo, market_state["edition_id"], cutoff, rules, "hk-stock", day=day)
            exchange_quotes = ah_quote_evidence.visible_quotes(quotes.get("ah_hk_closes"), day, cutoff, rules)
            official = {row["key"]: row for row in equity_valuation_check.evaluate({**quotes, "securities": [
                {**row, "annual_eps": verified_eps.get(row["key"])}
                for row in quotes["securities"] if row.get("market") == "hk-stock"
            ]}, as_of=_timestamp(market_state.get("as_of_cst")))}

    hk_mkt = (market_state.get("markets") or {}).get("hk_stock") or {}
    rates_fx = (market_state.get("cross_market_linkages") or {}).get("rates_fx_chain") or {}
    ah_radar = (market_state.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}
    policy_hk = (market_state.get("policy_radars") or {}).get("hk_stock") or {}

    hkd_cny_mid = _safe_float(rates_fx.get("hkd_cny_mid")) or 0.85656
    usd_hkd = _safe_float(rates_fx.get("usd_hkd")) or 7.8297
    cgb10y_pct = _safe_float(rates_fx.get("cgb10y_pct")) or 1.584
    dividend_tax_cut_enacted = (
        bool(dividend_tax_cut_override)
        if dividend_tax_cut_override is not None
        else bool(policy_hk.get("dividend_tax_cut_enacted"))
    )
    extra_blocked = hk_mkt.get("delisted_blocked_tickers") or []

    # Index `hk_annual_evidence` rows by normalized ticker
    annual_by_ticker: dict[str, dict[str, Any]] = {}
    for row in hk_annual.get("rows") or []:
        tk = normalize_hk_ticker(str(row.get("key") or ""))
        annual_by_ticker[tk] = row

    # Index A-share earnings yield from `stock_challenger.json` for H-IPO parity (`02475`, `03308`)
    ashare_ey: dict[str, float] = {}
    for st in sc.get("stocks") or []:
        if st.get("market") == "a-share":
            ac = str(st.get("key") or "").split(":")[-1].strip()
            ey = _safe_float((st.get("assessment") or {}).get("earnings_yield_pct"))
            if ac and ey is not None and ey > 0.01:
                ashare_ey[ac] = ey

    # Index 27 A/H benchmarks + `pe_physics_locks`
    ah_by_h: dict[str, dict[str, Any]] = {}
    for bm in ah_radar.get("benchmarks") or []:
        h_tk = normalize_hk_ticker(str(bm.get("h") or ""))
        ah_by_h[h_tk] = bm

    pe_locks_by_name: dict[str, dict[str, Any]] = {}
    for lk in ah_radar.get("pe_physics_locks") or []:
        nm = str(lk.get("name") or "").strip()
        if nm:
            pe_locks_by_name[nm] = lk

    # Build 75 HK stock fundamentals table (hard-blocking any delisted ticker like `00011.HK`!)
    stock_records: dict[str, dict[str, Any]] = {}
    blocked_detected: list[str] = []

    for st in sc.get("stocks") or []:
        if st.get("market") != "hk-stock":
            continue
        raw_key = str(st.get("key") or "")
        ticker = normalize_hk_ticker(raw_key)
        if is_delisted_blocked(ticker, extra_blocked):
            blocked_detected.append(ticker)
            continue

        name = str(st.get("name") or ticker)
        sector_zh = str(st.get("sector") or "")
        assess = st.get("assessment") or {}
        dossier = dd.get(raw_key) or dd.get(f"hk-stock:{ticker}") or {}
        ann = annual_by_ticker.get(ticker) or {}
        ov = HK_STOCK_OVERRIDES.get(ticker) or {}
        special = ov.get("special") or {}

        bars = (stocks_hk_kl.get(f"stk_{ticker}") or {}).get("bars") or []
        checked = official.get(raw_key) or {}
        price_sources = checked.get("confirmed_price_providers") or ()
        valuation_price = checked.get("current") if "hkex_daily_quotations" in price_sources else None
        valuation_price_kind = "exchange_paired_close" if valuation_price is not None else None
        timed = (timed_quotes.get(ticker) or {}).get("latest_close")
        exchange = (exchange_quotes.get(ticker) or {}).get("latest_close")
        if valuation_price is None and checked.get("price_status") == "双源相符" and timed is not None and (
            equity_valuation_check.agree(timed, checked["current"])
        ):
            if exchange is None:
                valuation_price, valuation_price_kind = timed, "dual_distribution_close"
            elif equity_valuation_check.agree(exchange, timed):
                valuation_price, valuation_price_kind = exchange, "exchange_paired_close"

        aligned_px = _align_hk_close_and_returns(
            bars,
            valuation_price=valuation_price,
            valuation_price_day=checked.get("goal") if valuation_price is not None else None,
            checked=checked,
        )
        close_px = aligned_px["close"]
        bar_date = aligned_px["bar_date"]
        risk_close = aligned_px["risk_close"]
        risk_close_day = aligned_px["risk_close_day"]
        return_bar_date = aligned_px["return_bar_date"]
        chg_1d = aligned_px["chg_1d_pct"]
        ret_5d = aligned_px["ret_5d_pct"]
        ret_20d = aligned_px["ret_20d_pct"]

        # EPS & Statutory PE extraction
        raw_eps, raw_unit, eps_hkd, ey_pct = None, None, None, None
        pe_statutory: float | None = None
        eps_source = "missing"
        if legacy_fundamentals:
            eps_status = str(assess.get("annual_eps_status") or "")
            ey_pct = _safe_float(assess.get("earnings_yield_pct"))
            ec = assess.get("earnings_change") or {}
            raw_eps = _safe_float(ec.get("current_eps"))
            raw_unit = str(ec.get("currency") or ann.get("unit") or "HKD")
            if raw_eps is None:
                raw_eps = _safe_float(ann.get("reported_number"))
                raw_unit = str(ann.get("unit") or "HKD")
            if raw_eps is not None:
                translated = _convert_to_hkd(raw_eps, raw_unit, hkd_cny_mid=hkd_cny_mid, usd_hkd=usd_hkd)
                eps_hkd = round(translated, 4) if translated is not None else None
            if eps_status == "年度盈利非正" or (ey_pct is not None and ey_pct <= 0.0) or special.get("loss_making"):
                eps_source = "loss_making"
            elif special.get("dpu_valuation"):
                eps_source = "reit_ss_dpu"
            elif ey_pct is not None and ey_pct > 0.005:
                pe_statutory, eps_source = round(100.0 / ey_pct, 2), "hk_annual_pdf"
            elif close_px and eps_hkd and eps_hkd > 0:
                pe_statutory, eps_source = round(close_px / eps_hkd, 2), "hk_annual_evidence"
                ey_pct = round(100.0 / pe_statutory, 3)
        else:
            financial = verified_eps.get(raw_key) or {}
            eps_status = ann.get("exclusion") or checked.get("pe_status") or "缺截点前同日正式凭证"
            raw_eps = _safe_float(ann.get("reported_number")) if financial else None
            raw_unit, eps_hkd = financial.get("reported_unit"), financial.get("value")
            if special.get("dpu_valuation"):
                eps_source = "reit_ss_dpu"
            elif valuation_price is not None and checked.get("fiscal_pe") is not None:
                pe_statutory = round(valuation_price / eps_hkd, 2)
                ey_pct = round(100.0 * eps_hkd / valuation_price, 4)
                eps_source = "hk_annual_evidence"
            elif valuation_price is not None and checked.get("pe_status") == "年度盈利非正":
                eps_source = "loss_making"
            elif valuation_price is None and financial:
                eps_status = "年报已核，缺同交易日相符挂牌收盘"

        # A/H twin & premium (all 30 A/H pairs = 27 radar + 3 non-radar)
        ah_bm = ah_by_h.get(ticker)
        ah_twin = str((ah_bm or {}).get("a") or ov.get("ah_twin") or "").strip() or None
        ah_premium_pct = _safe_float((ah_bm or {}).get("ah_premium_pct"))
        if ah_premium_pct is None and ah_twin:
            ah_premium_pct = _extract_dossier_ah_premium_pct(dossier)

        # Effective PE honoring special guards (00006 recurring EPS, 01038 fallback, 02475/03308 A-share parity, 00522/02313 fwd PE)
        pe_effective: float | None = pe_statutory
        if special.get("dpu_valuation") or eps_source == "loss_making":
            pe_effective = None
        elif special.get("recurring_eps_hkd") and close_px:
            pe_effective = round(close_px / float(special["recurring_eps_hkd"]), 2)
            eps_source = "recurring_eps_guard"
        elif special.get("fwd_pe_override"):
            pe_effective = float(special["fwd_pe_override"])
            eps_source = "fwd_cycle_override"
        elif pe_effective is None:
            # Check pe_physics_locks (e.g. 03308 中际旭创 = 24.04x)
            lk = pe_locks_by_name.get(name)
            if lk and _safe_float(lk.get("h_pe_ttm")):
                pe_effective = round(float(lk["h_pe_ttm"]), 2)
                eps_source = "ah_pe_physics_lock"
            elif ah_twin and ah_twin in ashare_ey:
                a_pe = 100.0 / ashare_ey[ah_twin]
                prem_mult = 1.0 + (ah_premium_pct / 100.0) if ah_premium_pct is not None else 1.0
                if prem_mult > 0.2:
                    pe_effective = round(a_pe / prem_mult, 2)
                    eps_source = "ah_parity_pe"
            elif special.get("fallback_pe"):
                pe_effective = float(special["fallback_pe"])
                eps_source = "dossier_baseline_pe"

        # Dividend yield (exact exchange cash_dividends > dossier > override fallback)
        dy_gross_pct: float | None = None
        dy_source = "fallback"
        dpu_hkd: float | None = None
        if special.get("dpu_valuation"):
            dpu_hkd = float(special["dpu_hkd"])
            if close_px and close_px > 0:
                dy_gross_pct = round((dpu_hkd / close_px) * 100.0, 2)
                dy_source = "reit_ss_dpu"
        if dy_gross_pct is None and ah_bm and close_px and close_px > 0:
            cd_h = (ah_bm.get("cash_dividends") or {}).get("h") or {}
            ord_div = _safe_float(cd_h.get("ordinary_cash_per_share"))
            div_curr = str(cd_h.get("currency") or "HKD")
            if ord_div is not None:
                if ord_div <= 0.0:
                    dy_gross_pct = 0.0
                    dy_source = "ah_radar_zero_div"
                else:
                    div_hkd = _convert_to_hkd(ord_div, div_curr, hkd_cny_mid=hkd_cny_mid, usd_hkd=usd_hkd)
                    if div_hkd is not None:
                        dy_gross_pct = round((div_hkd / close_px) * 100.0, 2)
                        dy_source = "ah_radar_cash_div"
        if dy_gross_pct is None:
            d_dy = _extract_dossier_dy_pct(dossier)
            if d_dy is not None:
                dy_gross_pct = d_dy
                dy_source = "dossier_text"
        if dy_gross_pct is None:
            dy_gross_pct = float(ov.get("fallback_dy_pct") or 0.0)
            dy_source = "spec_fallback"

        # PB estimate (dossier > spec fallback)
        pb_est = _extract_dossier_pb(dossier)
        if pb_est is None:
            pb_est = _safe_float(ov.get("fallback_pb"))

        # H4: Unified HK dividend tax SSOT (handles HK_0%, H_20%, RED_28%, CH_35%, and non-SB-eligible -> tau_sb=None)
        southbound_eligible = bool(ov.get("southbound_eligible", True))
        tax_domicile = str(ov.get("tax_domicile") or ("RED_28%" if ticker in RED_CHIP_28_TICKERS else "H_20%"))
        tau_sb, tau_offshore, requires_withholding_check = hfg.resolve_hk_dividend_tax(
            tax_domicile,
            southbound_eligible=southbound_eligible,
            div_tax_cut=dividend_tax_cut_enacted,
        )
        w_sb_val = (
            0.0
            if not southbound_eligible
            else (float(ov["w_sb"]) if ov.get("w_sb") is not None else 0.45)
        )

        stock_records[ticker] = {
            "ticker": ticker,
            "code": ticker.replace(".HK", ""),
            "name": name,
            "sector_zh": sector_zh,
            "close": round(close_px, 3) if close_px is not None else None,
            "bar_date": bar_date,
            "return_bar_date": return_bar_date,
            "valuation_price_day": checked.get("goal") if valuation_price is not None else None,
            "valuation_price_kind": valuation_price_kind,
            "risk_close": risk_close,
            "risk_close_day": risk_close_day,
            "chg_1d_pct": chg_1d,
            "ret_5d_pct": ret_5d,
            "ret_20d_pct": ret_20d,
            "annual_eps_raw": raw_eps,
            "annual_eps_unit": raw_unit,
            "annual_eps_hkd": eps_hkd,
            "annual_eps_status": eps_status,
            "eps_source": eps_source,
            "pe_statutory": pe_statutory,
            "pe_effective": pe_effective,
            "earnings_yield_pct": round(100.0 / pe_effective, 2) if (pe_effective and pe_effective > 0) else ey_pct,
            "pb_est": pb_est,
            "dpu_hkd": dpu_hkd,
            "dy_gross_pct": dy_gross_pct,
            "dy_source": dy_source,
            "southbound_eligible": southbound_eligible,
            "tax_domicile": tax_domicile,
            "tau_sb": tau_sb,
            "tau_offshore": tau_offshore,
            "dy_sb_aftertax_pct": round(dy_gross_pct * tau_sb, 2) if tau_sb is not None else None,
            "requires_withholding_check": requires_withholding_check,
            "w_sb": w_sb_val,
            "ah_twin": ah_twin,
            "ah_premium_pct": ah_premium_pct,
            "is_ah_inverted": bool(ah_premium_pct is not None and ah_premium_pct < 0.0),
        }

    # Parse 12 Hang Seng sector 406d histories from `market_observations.json`
    hk_mo = (mo.get("markets") or {}).get("hk_stock") or {}
    sector_observations: dict[str, dict[str, Any]] = {}
    for srow in hk_mo.get("sectors") or []:
        scode = str(srow.get("code") or "").strip()
        ser = srow.get("series") or []
        clean_pts = [
            (str(pt[0]), float(pt[1]))
            for pt in ser
            if isinstance(pt, list) and len(pt) >= 2 and _safe_float(pt[1]) is not None and float(pt[1]) > 0
        ]
        if not scode or not clean_pts:
            continue
        closes = [p[1] for p in clean_pts]
        last_c = closes[-1]
        pctile = round(100.0 * sum(1 for x in closes if x <= last_c) / len(closes), 1)
        chg_1d = round((closes[-1] / closes[-2] - 1.0) * 100.0, 2) if len(closes) >= 2 else None
        ret_5d = round((closes[-1] / closes[-6] - 1.0) * 100.0, 2) if len(closes) >= 6 else None
        ret_20d = round((closes[-1] / closes[-21] - 1.0) * 100.0, 2) if len(closes) >= 21 else None
        ret_60d = round((closes[-1] / closes[-61] - 1.0) * 100.0, 2) if len(closes) >= 61 else None
        sector_observations[scode] = {
            "code": scode,
            "name": srow.get("name") or HANG_SENG_L1.get(scode, scode),
            "close": round(last_c, 2),
            "chg_1d_pct": chg_1d,
            "ret_5d_pct": ret_5d,
            "ret_20d_pct": ret_20d,
            "ret_60d_pct": ret_60d,
            "price_pctile_406d": pctile,
            "history_days": len(clean_pts),
            "series": clean_pts,
        }

    sector_valuations = aggregate_hang_seng_sector_valuations(
        stock_records,
        sector_observations,
        cgb10y_pct=cgb10y_pct,
        dividend_tax_cut_enacted=dividend_tax_cut_enacted,
        legacy_fundamentals=legacy_fundamentals,
    )

    rate_series = _load_sector_rate_series(state_dir)
    hkma_history = _load_hkma_agg_balance_history(state_dir)
    non_equity_navs = _load_non_equity_hk_navs(state_dir)

    return {
        "provider": "hk_fundamentals_offline",
        "edition_id": market_state.get("edition_id"),
        "as_of_cst": market_state.get("as_of_cst"),
        "fx": {"hkd_cny_mid": hkd_cny_mid, "usd_hkd": usd_hkd},
        "dividend_tax_cut_enacted": dividend_tax_cut_enacted,
        "delisted_blocked_checked": sorted(set(extra_blocked) | {"00011.HK"}),
        "delisted_blocked_excluded": blocked_detected,
        "stock_count": len(stock_records),
        "sector_count": len(sector_valuations),
        "stocks": stock_records,
        "sectors": sector_valuations,
        "sector_series": {k: v["series"] for k, v in sector_observations.items()},
        "dispersion": hk_mo.get("dispersion") or {},
        "rate_series": rate_series,
        "hkma_agg_balance_history": hkma_history,
        "non_equity_hk_navs": non_equity_navs,
    }


# ---------------------------------------------------------------------------
# Optional Zero-Key Live Adapters (NEVER called when include_live_fetch=False)
# ---------------------------------------------------------------------------

def _hk_tencent_symbol(ticker: str) -> str:
    norm = _hk_factor_graph().normalize_hk_ticker(ticker)
    return f"r_hk{norm.replace('.HK', '')}"


def parse_hk_tencent_quote_line(line: str) -> dict[str, Any] | None:
    """Parse a single `v_r_hk00700="100~腾讯控股~00700~...";` line from `qt.gtimg.cn`."""
    m = re.search(r'v_(r_hk\d{5})="([^"]+)"', line)
    if not m:
        return None
    parts = m.group(2).split("~")
    if len(parts) < 48:
        return None
    code = parts[2].strip().zfill(5)
    close_val = _safe_float(parts[3])
    if close_val is None or close_val <= 0.0:
        return None
    return {
        "ticker": f"{code}.HK",
        "code": code,
        "name": parts[1].strip(),
        "close": close_val,
        "prev_close": _safe_float(parts[4]),
        "exchange_time": parts[30].strip() if len(parts) > 30 else "",
        "chg_pct": _safe_float(parts[32]),
        "pe_ttm": _safe_float(parts[39]),
        "mktcap_hkd_100m": _safe_float(parts[45]),
        "dy_pct": _safe_float(parts[47]) if len(parts) > 47 else None,
        "high_52w": _safe_float(parts[48]) if len(parts) > 48 else None,
        "low_52w": _safe_float(parts[49]) if len(parts) > 49 else None,
    }


def fetch_hk_tencent_quotes_live(
    tickers: list[str],
    *,
    batch_size: int = 40,
    timeout: int = 12,
) -> dict[str, Any]:
    """Optional zero-key Tencent HK batch quote fetcher (`https://qt.gtimg.cn/q=r_hk...`)."""
    records: dict[str, dict[str, Any]] = {}
    receipts: list[dict[str, Any]] = []
    errors: list[str] = []
    hfg = _hk_factor_graph()
    clean = [hfg.normalize_hk_ticker(t) for t in tickers if t and not hfg.is_delisted_blocked(t)]
    for i in range(0, len(clean), max(1, batch_size)):
        chunk = clean[i : i + batch_size]
        url = "https://qt.gtimg.cn/q=" + ",".join(_hk_tencent_symbol(t) for t in chunk)
        try:
            raw, rec = http.fetch_bytes(url, timeout=timeout, retries=2)
            receipts.append(rec.as_dict())
            for line in raw.decode("gb18030", errors="replace").splitlines():
                parsed = parse_hk_tencent_quote_line(line)
                if parsed:
                    records[parsed["ticker"]] = parsed
        except Exception as exc:  # noqa: BLE001
            errors.append(f"batch_{i}: {str(exc)[:120]}")
    return {
        "provider": "tencent_hk_live",
        "ok": len(records) > 0,
        "requested": len(clean),
        "fetched": len(records),
        "records": records,
        "receipts": receipts,
        "errors": errors,
    }


def fetch_hkma_interbank_live(*, timeout: int = 12) -> dict[str, Any]:
    """Optional zero-key HKMA Open API fetcher for Aggregate Balance, Forecasts, Base Rate & HIBOR."""
    url = (
        "https://api.hkma.gov.hk/public/market-data-and-statistics/"
        "daily-monetary-statistics/daily-figures-interbank-liquidity?pagesize=15"
    )
    try:
        payload, rec = http.fetch_json(url, timeout=timeout, retries=2)
        rows = ((payload.get("result") or {}).get("records") or []) if isinstance(payload, dict) else []
        latest = rows[0] if rows else {}
        return {
            "provider": "hkma_open_api",
            "ok": bool(latest),
            "data": {
                "end_of_date": latest.get("end_of_date"),
                "agg_bal_hkd_100m": round(_safe_float(latest.get("closing_balance")) / 100.0, 2)
                if _safe_float(latest.get("closing_balance")) is not None
                else None,
                "base_rate_pct": _safe_float(latest.get("disc_win_base_rate")),
                "hibor_1m_pct": _safe_float(latest.get("hibor_fixing_1m")),
                "hibor_3m_pct": _safe_float(latest.get("hibor_fixing_3m")),
                "forecast_t1_100m": round(_safe_float(latest.get("closing_balance_f1")) / 100.0, 2)
                if _safe_float(latest.get("closing_balance_f1")) is not None
                else None,
                "forecast_t2_100m": round(_safe_float(latest.get("closing_balance_f2")) / 100.0, 2)
                if _safe_float(latest.get("closing_balance_f2")) is not None
                else None,
            },
            "receipt": rec.as_dict(),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"provider": "hkma_open_api", "ok": False, "data": {}, "receipt": None, "error": str(exc)[:140]}


def fetch_hkab_hibor_live(*, timeout: int = 12) -> dict[str, Any]:
    """Optional zero-key HKAB official 11:15 HIBOR fixing fetcher."""
    url = "https://www.hkab.org.hk/en/rates/hibor"
    try:
        raw, rec = http.fetch_bytes(url, timeout=timeout, retries=2)
        html = raw.decode("utf-8", errors="replace")
        m_1m = re.search(r"1\s*Month[^0-9]{0,80}(\d+\.\d+)", html, re.IGNORECASE)
        m_3m = re.search(r"3\s*Months?[^0-9]{0,80}(\d+\.\d+)", html, re.IGNORECASE)
        return {
            "provider": "hkab_hibor",
            "ok": bool(m_1m or m_3m),
            "data": {
                "hibor_1m_pct": _safe_float(m_1m.group(1)) if m_1m else None,
                "hibor_3m_pct": _safe_float(m_3m.group(1)) if m_3m else None,
            },
            "receipt": rec.as_dict(),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"provider": "hkab_hibor", "ok": False, "data": {}, "receipt": None, "error": str(exc)[:140]}


def fetch_hsi_public_series_live(series_code: str = "hsi", *, timeout: int = 12) -> dict[str, Any]:
    """Optional zero-key Hang Seng Indexes public API fetcher."""
    url = (
        "https://www.hsi.com.hk/api/wsit-hsi-ddoc-ea-public-website-proxy/v1/product-data/"
        f"pub/series/metadata/v2?data=values&seriesCode={series_code}&language=zh-hk"
    )
    try:
        payload, rec = http.fetch_json(url, timeout=timeout, retries=2)
        return {"provider": "hsi_public_api", "series_code": series_code, "ok": bool(payload), "data": payload, "receipt": rec.as_dict(), "error": None}
    except Exception as exc:  # noqa: BLE001
        return {"provider": "hsi_public_api", "series_code": series_code, "ok": False, "data": {}, "receipt": None, "error": str(exc)[:140]}


def fetch_hkex_daily_stats_live(yymmdd: str, *, timeout: int = 12) -> dict[str, Any]:
    """Optional zero-key HKEX daily quotation parser for Main Board ADT & Short-Selling Ratio."""
    url = f"https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{yymmdd}e.htm"
    try:
        raw, rec = http.fetch_bytes(url, timeout=timeout, retries=2)
        txt = raw.decode("utf-8", errors="replace")
        m_turn = re.search(r"Main\s+Board\s+Turnover[^0-9]{0,40}HK\$\s*([\d,]+(?:\.\d+)?)", txt, re.IGNORECASE)
        m_short = re.search(r"Short\s+Selling\s+Turnover[^0-9]{0,40}HK\$\s*([\d,]+(?:\.\d+)?)", txt, re.IGNORECASE)
        turn = _safe_float(m_turn.group(1)) if m_turn else None
        short = _safe_float(m_short.group(1)) if m_short else None
        ratio = round((short / turn) * 100.0, 2) if (turn and short and turn > 0) else None
        return {
            "provider": "hkex_dayquot",
            "ok": turn is not None,
            "data": {"turnover_hkd": turn, "short_sell_hkd": short, "short_sell_ratio_pct": ratio},
            "receipt": rec.as_dict(),
            "error": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {"provider": "hkex_dayquot", "ok": False, "data": {}, "receipt": None, "error": str(exc)[:140]}


def fetch_hk_live_bundle(tickers: list[str], *, yymmdd: str | None = None, timeout: int = 10) -> dict[str, Any]:
    """Aggregate optional zero-key live HK data (strictly opt-in via `include_live_fetch=True`)."""
    out: dict[str, Any] = {
        "hkma": fetch_hkma_interbank_live(timeout=timeout),
        "hkab": fetch_hkab_hibor_live(timeout=timeout),
        "hsi": fetch_hsi_public_series_live("hsi", timeout=timeout),
        "tencent_quotes": fetch_hk_tencent_quotes_live(tickers, timeout=timeout),
    }
    if yymmdd:
        out["hkex_dayquot"] = fetch_hkex_daily_stats_live(yymmdd, timeout=timeout)
    return out


__all__ = [
    "aggregate_hang_seng_sector_valuations",
    "fetch_hk_live_bundle",
    "fetch_hk_tencent_quotes_live",
    "fetch_hkab_hibor_live",
    "fetch_hkex_daily_stats_live",
    "fetch_hkma_interbank_live",
    "fetch_hsi_public_series_live",
    "load_hk_fundamentals_offline",
    "parse_hk_tencent_quote_line",
    "read_cas_latest",
]
