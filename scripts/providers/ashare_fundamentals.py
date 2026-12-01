"""Zero-key A-Share Multi-Source TTM Fundamentals & Batch Valuation Provider.

Closes the annual PDF extraction gap with:
  1. `load_ashare_fundamentals_offline(root)`: Deterministic zero-network fundamentals table for
     all 76 A-share core stocks (combining `stock_challenger.json` verified CNINFO PDF EPS with
     sign-verified Q3 revenue/profit YoY & ROE extracted from audited `deep_dossiers.json`).
  2. `fetch_ashare_ttm_quotes_live(codes, timeout=15)`: Zero-key Tencent public batch quote parser
     (`https://qt.gtimg.cn/q=...`, paced via `http.HostRateLimiter`) returning verified live fields:
       - `close` (3), `prev_close` (4), `exchange_time` (30), `chg_pct` (32), `turnover_pct` (38)
       - `pe_ttm` (39), `pe_dynamic` (52), `pe_static` (53), `pb` (46; <=0 normalized to None)
       - `float_mktcap_100m` (44), `total_mktcap_100m` (45)
  3. `parse_tencent_quote_line(line)` & `_ashare_tencent_prefix(code)`: Cleanly supports SH (`6/5/900`),
     SZ (`0/3/1/2`), and BSE (`8/4/92` checked BEFORE `6/900`!).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any

from . import http


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    s = str(raw).strip().rstrip("%").replace(",", "")
    if not s or s in ("--", "None", "nan"):
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _ashare_tencent_prefix(code: str) -> str:
    """Normalize A-share / BSE / ETF ticker into Tencent `sh`/`sz`/`bj` prefix (BSE `920xxx` first!)."""
    c = code.strip().upper()
    if c.startswith(("SH", "SZ", "BJ")) and len(c) == 8 and c[2:].isdigit():
        return c.lower()
    for suf, pref in ((".SH", "sh"), (".SS", "sh"), (".SZ", "sz"), (".BJ", "bj")):
        if c.endswith(suf):
            return f"{pref}{c[:-len(suf)]}"
    # Check BSE 92/8/4 BEFORE Shanghai 6/5/900 so 920xxx never misroutes to sh!
    if c.startswith(("92", "8", "4")):
        return f"bj{c}"
    if c.startswith(("6", "5", "900")):
        return f"sh{c}"
    return f"sz{c}"


def parse_tencent_quote_line(line: str) -> dict[str, Any] | None:
    """Parse a single `v_sh601398="1~工商银行~601398~...";` line from `qt.gtimg.cn`."""
    m = re.search(r'v_([a-z]{2}\d{6})="([^"]+)"', line)
    if not m:
        return None
    symbol_prefixed = m.group(1)
    parts = m.group(2).split("~")
    if len(parts) < 47:
        return None
    code = parts[2].strip()
    if code and code != symbol_prefixed[2:]:
        return None
    code = code or symbol_prefixed[2:]
    close_val = _safe_float(parts[3])
    if close_val is None or close_val <= 0.0:
        return None
    raw_pb = _safe_float(parts[46])
    pb_val = raw_pb if (raw_pb is not None and raw_pb > 0.0) else None
    pe_dyn = _safe_float(parts[52]) if len(parts) > 52 else None
    pe_stat = _safe_float(parts[53]) if len(parts) > 53 else None
    return {
        "symbol": symbol_prefixed,
        "code": code,
        "name": parts[1].strip(),
        "exchange_time": parts[30].strip() if len(parts) > 30 else "",
        "close": close_val,
        "prev_close": _safe_float(parts[4]),
        "chg_pct": _safe_float(parts[32]),
        "turnover_pct": _safe_float(parts[38]),
        "pe_ttm": _safe_float(parts[39]),
        "pe_dynamic": pe_dyn,
        "pe_static": pe_stat,
        "float_mktcap_100m": _safe_float(parts[44]),
        "total_mktcap_100m": _safe_float(parts[45]),
        "pb": pb_val,
    }


def fetch_ashare_ttm_quotes_live(
    codes: list[str],
    *,
    batch_size: int = 40,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch live PE-TTM, PE-dynamic, PE-static, PB, turnover & mktcap via zero-key Tencent batch API."""
    records: dict[str, dict[str, Any]] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    receipts: list[dict[str, Any]] = []
    errors: list[str] = []

    clean_codes = [str(c).strip() for c in codes if str(c).strip()]
    for i in range(0, len(clean_codes), max(1, batch_size)):
        chunk = clean_codes[i : i + batch_size]
        query = ",".join(_ashare_tencent_prefix(c) for c in chunk)
        url = f"https://qt.gtimg.cn/q={query}"
        try:
            raw, receipt = http.fetch_bytes(url, timeout=timeout, retries=2)
            receipts.append(receipt.as_dict())
            text = raw.decode("gb18030", errors="replace")
            for line in text.splitlines():
                parsed = parse_tencent_quote_line(line)
                if parsed and parsed.get("code"):
                    by_symbol[parsed["symbol"]] = parsed
                    records[parsed["code"]] = parsed
        except Exception as exc:  # noqa: BLE001
            errors.append(f"batch_{i}: {str(exc)[:140]}")

    return {
        "provider": "tencent_ashare_ttm_live",
        "requested": len(clean_codes),
        "fetched": len(by_symbol),
        "errors": errors,
        "receipts": receipts,
        "records": records,
        "by_symbol": by_symbol,
    }


_DECLINE_VERB_RE = re.compile(r"(?:降|下降|下滑|减少|跌|收缩|回落)$")
_NON_YOY_BRIDGE_RE = re.compile(r"毛利率|净利率|占比|减亏|增亏|扭亏")


def _extract_metric_yoy(text: str, metric_pattern: str) -> float | None:
    """Extract YoY % growth cleanly with explicit sign & decline-verb guards (fixes R3 #3!)."""
    # Pattern A: metric ... (signed +/-X.X%)  e.g. "前三季营业收入 6,959.47 亿元（+8.74%）" or "9M 营收 100 亿（-5.23%）"
    # Pattern B: metric ... 同比(verb) [+/-]X.X%  e.g. "归母净利润 644.67 亿元，同比降0.25%"
    full_pat = re.compile(
        rf"(?:{metric_pattern})(?!率|占比)(?P<bridge>[^。；;：:]{{0,32}}?)"
        rf"(?:"
        rf"[（(]\s*(?:同比\s*(?P<pverb>增(?:长)?|降|下降|下滑|减少|跌|收缩|微增|微降|略降|大增|暴增|飙升)?)?\s*(?P<psign>[+\-＋－])(?P<pval>\d+(?:\.\d+)?)%"
        rf"|"
        rf"同比\s*(?P<tverb>增(?:长)?|降|下降|下滑|减少|跌|收缩|回落|升|大增|微增|微降|略降|暴增|飙升|骤降至(?:仅)?)?\s*(?P<tsign>[+\-＋－])?(?P<tval>\d+(?:\.\d+)?)%"
        rf")"
    )
    for m in full_pat.finditer(text):
        bridge = m.group("bridge") or ""
        if _NON_YOY_BRIDGE_RE.search(bridge):
            continue
        if m.group("pval") is not None:
            sign = m.group("psign") or ""
            val = _safe_float(m.group("pval"))
            if val is None:
                continue
            return -abs(val) if sign in ("-", "－") else abs(val)
        val = _safe_float(m.group("tval"))
        if val is None:
            continue
        sign = m.group("tsign") or ""
        verb = (m.group("tverb") or "").strip()
        # Explicit +/- sign ALWAYS wins over verb (fixes "骤降至仅+1.31%" -> +1.31, not -1.31!)
        if sign in ("+", "＋"):
            return abs(val)
        if sign in ("-", "－"):
            return -abs(val)
        if verb and _DECLINE_VERB_RE.search(verb):
            return -abs(val)
        return abs(val)
    return None


def _extract_q3_growth_from_dossier(financials_text: str) -> dict[str, float | None]:
    rev_yoy = _extract_metric_yoy(financials_text, r"营业(?:总)?收入|营收")
    ni_yoy = _extract_metric_yoy(financials_text, r"(?:归母)?净利(?:润)?")
    roe = None
    m_roe = re.search(r"(?:净资产收益率|ROE)[^\d+\-＋－]{0,12}([+\-＋－]?\d+(?:\.\d+)?)%", financials_text, re.IGNORECASE)
    if m_roe:
        roe = _safe_float(m_roe.group(1).replace("＋", "+").replace("－", "-"))
    return {"rev_yoy_pct": rev_yoy, "ni_yoy_pct": ni_yoy, "roe_pct": roe}


def load_ashare_fundamentals_offline(root: Path) -> dict[str, Any]:
    """Build deterministic zero-network fundamental summary for all 76 A-share core stocks."""
    repo = root.resolve()
    state_dir = repo / "equity/state"
    sc = json.loads((state_dir / "stock_challenger.json").read_text(encoding="utf-8"))
    dd = json.loads((state_dir / "deep_dossiers.json").read_text(encoding="utf-8")).get("dossiers") or {}

    records: dict[str, dict[str, Any]] = {}
    for st in sc.get("stocks") or []:
        if st.get("market") != "a-share":
            continue
        key = str(st.get("key") or "")
        code = key.split(":", 1)[1] if ":" in key else key
        assess = st.get("assessment") or {}
        dossier = dd.get(key) or {}
        ey = _safe_float(assess.get("earnings_yield_pct"))
        pe = round(100.0 / ey, 2) if (ey is not None and ey > 0.005) else None
        q3 = _extract_q3_growth_from_dossier(str(dossier.get("financials") or ""))
        records[code] = {
            "code": code,
            "name": st.get("name"),
            "sector_zh": st.get("sector"),
            "annual_eps": _safe_float((assess.get("earnings_change") or {}).get("current_eps")),
            "annual_period_end": assess.get("annual_period_end"),
            "annual_filed": assess.get("annual_filed"),
            "earnings_yield_pct": round(ey, 3) if ey is not None else None,
            "pe_from_annual_eps": pe,
            **q3,
        }

    return {
        "provider": "ashare_fundamentals_offline",
        "edition_id": sc.get("edition_id"),
        "count": len(records),
        "with_annual_pe": sum(1 for r in records.values() if r["pe_from_annual_eps"] is not None),
        "with_q3_rev_yoy": sum(1 for r in records.values() if r["rev_yoy_pct"] is not None),
        "with_q3_ni_yoy": sum(1 for r in records.values() if r["ni_yoy_pct"] is not None),
        "records": records,
    }
