"""Shared zero-dependency loader for `equity/state/edition_inventory/` with same-date K-line enrichment.

Resolves two systematic model blind spots:
1. Transparent `.json.gz` / `.json` CAS reading via `scripts.gir_core.cas.read_cas_json`.
2. When `edition_inventory` carries a verified `nav` + `last_nav_date` (or `day`) while `close` or
   `deviation_pct` is `None`, matches the EXACT same valuation date (`last_nav_date`) in
   `equity/state/klines/etfs_*.json` to recover same-day close and `(close / nav - 1) * 100`.
   Never mixes mismatched close vs NAV dates (fail-closed when same-date bar is absent).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from scripts.gir_core.cas import read_cas_json


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).strip().replace(",", "").replace("%", ""))
    except ValueError:
        return None


def _load_etf_kline_bars_by_code(repo_root: Path) -> dict[str, dict[str, float]]:
    """Return `{code: {iso_date: close_price}}` across all `etfs_*.json` K-line shards."""
    kl_dir = repo_root / "equity" / "state" / "klines"
    if not kl_dir.is_dir():
        return {}
    out: dict[str, dict[str, float]] = {}
    for name in ("etfs_onshore.json", "etfs_crossborder.json"):
        p = kl_dir / name
        if not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        series = doc.get("series") if isinstance(doc, dict) else None
        if not isinstance(series, dict):
            continue
        for sid, entry in series.items():
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("code") or sid.replace("etf_", "")).strip()
            bars = entry.get("bars")
            if not code or not isinstance(bars, list):
                continue
            day_map = out.setdefault(code, {})
            for bar in bars:
                if isinstance(bar, (list, tuple)) and len(bar) >= 5:
                    d_str = str(bar[0])[:10]
                    c_px = _safe_float(bar[4])
                    if d_str and c_px is not None and c_px > 0:
                        day_map[d_str] = c_px
    return out


def enrich_etf_inventory_rows(
    rows: list[dict[str, Any]],
    repo_root: Path,
) -> dict[str, dict[str, Any]]:
    """Enrich raw `edition_inventory` rows with same-valuation-date K-line close & deviation_pct."""
    bars_by_code = _load_etf_kline_bars_by_code(repo_root)
    enriched: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not row.get("code"):
            continue
        code = str(row["code"]).strip()
        rec = dict(row)
        close_px = _safe_float(rec.get("close"))
        nav_px = _safe_float(rec.get("nav"))
        dev_pct = _safe_float(rec.get("deviation_pct"))
        val_date = str(rec.get("last_nav_date") or rec.get("day") or "").strip()[:10]

        if close_px is None and val_date:
            day_map = bars_by_code.get(code)
            if day_map and val_date in day_map:
                close_px = day_map[val_date]
                rec["close"] = close_px
                rec["close_source_fallback"] = "klines_same_nav_date"

        if dev_pct is None and close_px is not None and nav_px is not None and nav_px > 0:
            rec["deviation_pct"] = round((close_px / nav_px - 1.0) * 100.0, 2)

        enriched[code] = rec
    return enriched


def load_enriched_etf_inventory(repo_root: Path) -> dict[str, dict[str, Any]]:
    """Load the latest `equity/state/edition_inventory/` CAS document and enrich with same-date K-lines."""
    inv_root = repo_root / "equity" / "state" / "edition_inventory"
    if not inv_root.is_dir():
        return {}
    editions = sorted(p for p in inv_root.iterdir() if p.is_dir())
    if not editions:
        return {}
    latest_dir = editions[-1]
    ptr_path = latest_dir / "latest.json"
    if not ptr_path.is_file():
        return {}
    try:
        ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
        sha = str(ptr.get("sha256") or "").strip()
        if not sha:
            return {}
        doc = read_cas_json(latest_dir, sha)
    except (OSError, ValueError, KeyError):
        return {}
    rows = doc.get("rows") if isinstance(doc, dict) else []
    if not isinstance(rows, list):
        return {}
    return enrich_etf_inventory_rows(rows, repo_root)
