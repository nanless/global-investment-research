"""Zero-key US Equities Fundamentals, SEC EDGAR XBRL & Form Priority Provider.

Provides:
  1. `classify_sec_form(title_or_form)`: Classifies SEC EDGAR filing forms into:
       - `noise_filtered` (`424B2`, `424B3`, `FWP`, `S-3ASR`, etc. — e.g. JPM routine
         structured bank notes filtered strictly as ZERO valuation/governance noise)
       - `tier1_dilution_watch` (`424B5`, `424B5/A` — ATM equity offering / prospectus
         supplements retained with explicit dilution watch tag, never dropped as noise!)
       - `tier1_material` (`8-K`, `6-K`, `10-K`, `10-Q`, `20-F`, `40-F`, `S-4`, `SC 13D`, etc.)
       - `tier2_insider` (`144`, `4`, `SC 13G`)
       - `tier3_other`
  2. `parse_us_dossier_metrics(dossier, close_px)`: Audited regex parser over `deep_dossiers.json`
     extracting Forward PE, AFFO/Core FFO multiple (`EQIX`/`PLD`), P/B & ex-cash operating PE
     (`BRK.B`), EV/ARR (`ANT`), Dividend Yield, Safety Anchor range, YoY EPS/Rev growth, CDS bps,
     Combined Ratio, and GAAP one-off distortion flags while guarding against benchmark-text false
     matches (e.g. `20.6x 美债等效线` or `42–48x 伪防御超市`).
  3. `load_us_fundamentals_offline(root)`: Deterministic, zero-network fundamental database for
     ALL 80 US core stocks combining `stock_challenger.json`, `annual_valuation_evidence/latest.json`
     (digest-checked, edition-visible SEC annual diluted EPS), `deep_dossiers.json`,
     and `klines/stocks_us.json`.
  4. `fetch_sec_companyfacts_live(cik, timeout=20)`: Optional zero-key live SEC EDGAR XBRL
     (`data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json`) multi-metric extractor supporting both
     `us-gaap` and `ifrs-full` (FPIs `TSM`/`ASML`/`NVO`/`CCJ`) for TTM FCF, EBITDA, Net Debt,
     Equity/P-B, Buyback Yield, and TTM EPS.
"""

from __future__ import annotations

from collections import Counter
from datetime import date as _date, datetime as _datetime
import json
import math
from pathlib import Path
import re
from typing import Any

from . import http

if __package__ and "." in __package__:
    from .. import equity_annual_evidence
    from ..gir_core import http_transport
    from ..gir_core.time_cst import CST, parse_iso_aware
else:
    import equity_annual_evidence
    from gir_core import http_transport
    from gir_core.time_cst import CST, parse_iso_aware

DEFAULT_ACCESSION_CAS_DIR = Path(__file__).resolve().parents[2] / "equity/state/accession_cas"

# Multi-class US issuers where SEC CompanyFacts `dei:EntityCommonStockSharesOutstanding`
# commonly flattens to a single share class rather than total economic shares.
_MULTI_CLASS_US_TICKERS: frozenset[str] = frozenset(
    {"BRK.B", "BRK.A", "GOOGL", "GOOG", "META", "V", "PLTR", "CRWD", "DELL", "MSTR", "COIN"}
)

# ADR ordinary-share conversion ratios (number of underlying ordinary shares represented by 1 US ADR).
ADR_ORDINARY_SHARE_RATIOS: dict[str, float] = {
    "TSM": 5.0,
    "ASML": 1.0,
    "NVO": 1.0,
    "CCJ": 1.0,
}

# Routine non-dilutive structured-note / administrative SEC forms filtered as noise.
# NOTE: `424B5` / `424B5/A` (ATM equity offerings & dilutive prospectus supplements)
# are NEVER noise and are routed to `_DILUTION_OFFERING_FORMS`.
_NOISE_SEC_FORMS: frozenset[str] = frozenset(
    {
        "424B1", "424B2", "424B3", "424B4", "424B7", "424B8", "424A",
        "FWP", "S-3ASR", "S-3", "S-8", "EFFECT", "CERT", "CERTNYS", "497", "497K",
        "N-PX", "PX14A6G", "CORRESP", "UPLOAD",
    }
)
_DILUTION_OFFERING_FORMS: frozenset[str] = frozenset(
    {
        "424B5", "424B5/A",
    }
)
_TIER1_MATERIAL_FORMS: frozenset[str] = frozenset(
    {
        "8-K", "8-K/A", "6-K", "6-K/A", "10-K", "10-K/A", "10-Q", "10-Q/A",
        "20-F", "20-F/A", "40-F", "40-F/A", "S-4", "S-4/A", "SC 13D", "SC 13D/A",
        "SC TO-T", "SC TO-T/A", "PREM14A", "DEFM14A", "DEFA14A",
    }
)
_TIER2_INSIDER_FORMS: frozenset[str] = frozenset(
    {
        "144", "144/A", "FORM 144", "4", "4/A", "FORM 4", "SC 13G", "SC 13G/A",
    }
)


def _safe_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if math.isfinite(val) else None
    if isinstance(val, str):
        s = val.strip().rstrip("%").replace(",", "").replace("＋", "+").replace("－", "-")
        if not s or s in ("--", "None", "nan", "N/A"):
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def classify_sec_form(title_or_form: str) -> dict[str, Any]:
    """Classify an SEC EDGAR filing title or form string by materiality tier.

    Examples:
      - `"424B2 form424b2.htm"` -> `form="424B2", tier="noise_filtered", is_noise=True, priority=0`
      - `"424B5 mstr-atm.htm"` -> `form="424B5", tier="tier1_dilution_watch", is_noise=False, priority=1, dilution_watch=True`
      - `"8-K mstr-20261130.htm"` -> `form="8-K", tier="tier1_material", is_noise=False, priority=1`
      - `"6-K f6k_113026.htm"` -> `form="6-K", tier="tier1_material", is_noise=False, priority=1`
      - `"144 xsl144X01/primary_doc.xml"` -> `form="144", tier="tier2_insider", is_noise=False, priority=2`
    """
    raw = str(title_or_form or "").strip()
    upper = re.sub(r"^FORM\s+(?=(?:8-K|424B5)(?:/A)?(?:$|[\s:;()]))", "", raw.upper())
    if not upper:
        return {"form": "UNKNOWN", "tier": "tier3_other", "priority": 3, "is_noise": False, "dilution_watch": False}

    # Handle two-token forms first (SC 13D, SC 13G, SC TO-T, FORM 144, FORM 4)
    m2 = re.match(r"^(SC\s+13[DG](?:/A)?|SC\s+TO-[TC](?:/A)?|FORM\s+144(?:/A)?|FORM\s+4(?:/A)?)\b", upper)
    if m2:
        form = re.sub(r"\s+", " ", m2.group(1)).strip()
    else:
        tok = re.split(r"[\s:;()]+", upper, maxsplit=1)[0]
        form = tok.strip()

    if form in _DILUTION_OFFERING_FORMS:
        return {
            "form": form,
            "tier": "tier1_dilution_watch",
            "priority": 1,
            "is_noise": False,
            "dilution_watch": True,
            "watch_tag": "atm_equity_offering_dilution_watch",
        }
    if form in _NOISE_SEC_FORMS:
        return {"form": form, "tier": "noise_filtered", "priority": 0, "is_noise": True, "dilution_watch": False}
    if form in _TIER1_MATERIAL_FORMS:
        return {"form": form, "tier": "tier1_material", "priority": 1, "is_noise": False, "dilution_watch": False}
    if form in _TIER2_INSIDER_FORMS:
        return {"form": form, "tier": "tier2_insider", "priority": 2, "is_noise": False, "dilution_watch": False}
    return {"form": form, "tier": "tier3_other", "priority": 3, "is_noise": False, "dilution_watch": False}


def _strip_benchmark_comparisons(text: str) -> str:
    """Remove comparison clauses (`对比 ...`, `远超 ...`, `较其近 5 年 ...`, `美债等效线`) before PE regex."""
    cleaned = re.sub(r"20\.\d+\s*[xX倍]\s*美债(?:等效线|线)?", "", text)
    cleaned = re.sub(r"(?:对比|远胜|远超|碾压)[^。；;]*", "", cleaned)
    cleaned = re.sub(r"历史常年\s*\d+(?:\.\d+)?\s*[–\-~至]\s*\d+(?:\.\d+)?\s*[xX倍]?", "", cleaned)
    cleaned = re.sub(r"历史长期享有\s*\d+(?:\.\d+)?\s*[–\-~至]\s*\d+(?:\.\d+)?\s*[xX倍]?", "", cleaned)
    cleaned = re.sub(r"较(?:其|过往|此前)[^，,。；;]{0,20}\d+(?:\.\d+)?(?:\s*[–\-~至]\s*\d+(?:\.\d+)?)?\s*[xX倍]\+?", "", cleaned)
    return cleaned


def parse_us_dossier_metrics(
    dossier: dict[str, Any],
    close_px: float | None = None,
) -> dict[str, Any]:
    """Parse structured valuation & financial metrics from `deep_dossiers.json` for a US stock."""
    va_raw = str(dossier.get("valuation_anchor") or "")
    fin_raw = str(dossier.get("financials") or "")
    moat_raw = str(dossier.get("moat") or "")
    cat_raw = str(dossier.get("catalysts") or "")
    va = _strip_benchmark_comparisons(va_raw)

    fwd_pe_lo: float | None = None
    fwd_pe_hi: float | None = None
    fwd_pe_mid: float | None = None
    fwd_pe_source: str | None = None

    # 1. Special non-PE asset metrics first (REIT AFFO/FFO, BRK.B PB, ANT ARR)
    affo_mult: float | None = None
    m_affo = re.search(r"[~约]?\s*(\d+(?:\.\d+)?)\s*[xX倍]\s*AFFO", va_raw, re.IGNORECASE)
    if m_affo:
        affo_mult = _safe_float(m_affo.group(1))

    core_ffo_mult: float | None = None
    m_ffo = re.search(r"Core\s*FFO[^\d]{0,12}(\d+(?:\.\d+)?)\s*[xX倍]", va_raw, re.IGNORECASE)
    if m_ffo:
        core_ffo_mult = _safe_float(m_ffo.group(1))

    pb_ratio: float | None = None
    m_pb = re.search(r"(?:市净率|P/B|PB)[^\d]{0,8}(\d+(?:\.\d+)?)\s*[xX倍]?", va_raw, re.IGNORECASE)
    if m_pb:
        pb_ratio = _safe_float(m_pb.group(1))

    ex_cash_op_pe: float | None = None
    m_oppe = re.search(r"实业经营市盈率[^\d]{0,8}(\d+(?:\.\d+)?)\s*[xX倍]", va_raw)
    if m_oppe:
        ex_cash_op_pe = _safe_float(m_oppe.group(1))

    arr_mult: float | None = None
    m_arr = re.search(r"(\d+(?:\.\d+)?)\s*[xX倍]\s*ARR", va_raw, re.IGNORECASE)
    if m_arr:
        arr_mult = _safe_float(m_arr.group(1))

    # 2. Forward / Adjusted PE ranges & point estimates (priority ordered!)
    fwd_range_pats = (
        r"(?:前瞻\s*(?:PE|市盈率)?|远期\s*(?:PE|市盈率)?|压缩至|表面)[^\d]{0,14}(\d+(?:\.\d+)?)\s*[–\-~至]\s*(\d+(?:\.\d+)?)\s*[xX倍]",
        r"^[^\d]{0,6}(\d+(?:\.\d+)?)\s*[–\-~至]\s*(\d+(?:\.\d+)?)\s*[xX倍]\s*(?:处|位于)",
    )
    for pat in fwd_range_pats:
        m = re.search(pat, va)
        if m:
            lo, hi = _safe_float(m.group(1)), _safe_float(m.group(2))
            if lo is not None and hi is not None and 2.0 <= lo <= hi <= 1500.0:
                fwd_pe_lo, fwd_pe_hi = lo, hi
                fwd_pe_mid = round(0.5 * (lo + hi), 2)
                fwd_pe_source = "dossier_fwd_pe_range"
                break

    if fwd_pe_mid is None:
        # H1.4: Prefer "至仅 11.8x" over "跌破 12 倍" so TMUS parses 11.8x (not 12.0x)!
        fwd_single_pats = (
            r"(?:前瞻\s*(?:PE|市盈率)?|远期\s*(?:PE|市盈率)?).{0,18}?至(?:仅)?\s*[~约]?\s*(\d+(?:\.\d+)?)\s*[xX倍]",
            r"(?:前瞻\s*(?:PE|市盈率)?|远期(?:仅)?\s*(?:PE|市盈率)?|按\s*202[67]\s*盈利|按调整口径|经调整后)[^\d]{0,12}[~约仅逾>]?\s*(\d+(?:\.\d+)?)\s*[xX倍]",
            r"^[~约]\s*(\d+(?:\.\d+)?)\s*[xX倍]\s*PE",
            r"前瞻\s*2027\s*约\s*(\d+(?:\.\d+)?)\s*[xX倍]",
        )
        for pat in fwd_single_pats:
            m = re.search(pat, va)
            if m:
                v = _safe_float(m.group(1))
                if v is not None and 2.0 <= v <= 1500.0:
                    fwd_pe_lo = fwd_pe_hi = fwd_pe_mid = round(v, 2)
                    fwd_pe_source = "dossier_fwd_pe_single"
                    break

    # 3. Trailing / GAAP PE mentioned in valuation_anchor (fallback only if no fwd PE)
    dossier_trailing_pe: float | None = None
    m_tr = re.search(r"(?:得到|滚动市盈率|按会计准则约)[^\d]{0,8}(\d+(?:\.\d+)?)\s*[xX倍]", va_raw)
    if m_tr:
        v = _safe_float(m_tr.group(1))
        if v is not None and 2.0 <= v <= 1500.0:
            dossier_trailing_pe = round(v, 2)

    # 4. Dividend yield (H1.3: explicitly include 现金股息 so MCD 2.8% parses cleanly!)
    div_yield_pct: float | None = None
    for pat in (
        r"(?:股息率|浮动股息|稳健股息|现金股息|稳增股息|高息)[^\d]{0,10}[~约]?\s*(\d+(?:\.\d+)?)%",
        r"[~约]?\s*(\d+(?:\.\d+)?)%\s*(?:稳健股息|浮动股息|股息率|高息|丰厚现金股息|现金股息|稳增股息|股息)",
    ):
        m_div = re.search(pat, va_raw)
        if m_div:
            dv = _safe_float(m_div.group(1))
            if dv is not None and 0.0 <= dv <= 15.0:
                div_yield_pct = round(dv, 2)
                break

    # 5. Safety anchor USD range (e.g., "安全锚 $52–$56" or "安全锚 $288–$302")
    sa_lo: float | None = None
    sa_hi: float | None = None
    sa_mid: float | None = None
    m_sa = re.search(r"安全锚[^\d$]{0,10}\$?(\d+(?:\.\d+)?)\s*[–\-~至]\s*\$?(\d+(?:\.\d+)?)", va_raw)
    if m_sa:
        lo, hi = _safe_float(m_sa.group(1)), _safe_float(m_sa.group(2))
        if lo is not None and hi is not None and lo > 0 and hi >= lo:
            sa_lo, sa_hi, sa_mid = lo, hi, round(0.5 * (lo + hi), 2)

    # 6. Financials / Moat / VA factual metrics (H1.1: STRICTLY EXCLUDE bear_case so stress scenarios never pollute facts!)
    factual_text = f"{va_raw} {fin_raw} {moat_raw}"
    cds_bp: float | None = None
    # H1.2: Match both CDS and Chinese 信用违约互换 so ORCL 356bp parses directly from financials!
    m_cds_rng = re.search(
        r"(?:CDS|信用违约互换)[^\d]{0,12}(\d[\d,]*(?:\.\d+)?)\s*[–\-~至]\s*(\d[\d,]*(?:\.\d+)?)\s*(?:bp|基点)",
        factual_text,
        re.IGNORECASE,
    )
    if m_cds_rng:
        c1, c2 = _safe_float(m_cds_rng.group(1)), _safe_float(m_cds_rng.group(2))
        if c1 and c2:
            cds_bp = round(0.5 * (c1 + c2), 1)
    else:
        m_cds = re.search(
            r"(?:CDS|信用违约互换)[^\d]{0,12}(\d[\d,]*(?:\.\d+)?)\s*(?:bp|基点)",
            factual_text,
            re.IGNORECASE,
        )
        if m_cds:
            cds_bp = _safe_float(m_cds.group(1))

    opm_pct: float | None = None
    m_opm = re.search(r"(?:营业利润率|OPM)[^\d]{0,8}(\d+(?:\.\d+)?)%", factual_text, re.IGNORECASE)
    if m_opm:
        opm_pct = _safe_float(m_opm.group(1))

    combined_ratio_pct: float | None = None
    m_cr = re.search(r"(?:综合成本率|Combined\s*Ratio|CR)[^\d]{0,8}(\d+(?:\.\d+)?)%", factual_text, re.IGNORECASE)
    if m_cr:
        combined_ratio_pct = _safe_float(m_cr.group(1))

    # Explicit GAAP distortion hints in dossier text (talc, FTC charge, M&A amort, derivatives; exclude special dividend!)
    gaap_oneoff_hint = bool(
        re.search(
            r"一次性(?:计提|减值|亏损|诉讼|费用|和解|冲击)|FTC\s*计提|滑石粉|无形资产摊销|并购摊销|衍生品(?:公允|账面)|按调整口径|经调整后",
            f"{va_raw} {fin_raw}",
        )
    )
    has_severe_oneoff_talc = "滑石粉" in f"{va_raw} {fin_raw}"

    # Safety anchor implied mispricing if close_px provided
    safety_anchor_mispricing_pct: float | None = None
    if sa_mid is not None and close_px is not None and close_px > 0:
        safety_anchor_mispricing_pct = round(max(-30.0, min(30.0, (sa_mid / close_px - 1.0) * 100.0)), 2)

    return {
        "fwd_pe_low": fwd_pe_lo,
        "fwd_pe_high": fwd_pe_hi,
        "fwd_pe_mid": fwd_pe_mid,
        "fwd_pe_source": fwd_pe_source,
        "dossier_trailing_pe": dossier_trailing_pe,
        "affo_multiple": affo_mult,
        "core_ffo_multiple": core_ffo_mult,
        "pb_ratio": pb_ratio,
        "ex_cash_op_pe": ex_cash_op_pe,
        "arr_multiple": arr_mult,
        "div_yield_pct": div_yield_pct,
        "safety_anchor_low": sa_lo,
        "safety_anchor_high": sa_hi,
        "safety_anchor_mid": sa_mid,
        "safety_anchor_mispricing_pct": safety_anchor_mispricing_pct,
        "cds_bp_dossier": cds_bp,
        "opm_pct": opm_pct,
        "combined_ratio_pct": combined_ratio_pct,
        "gaap_oneoff_hint": gaap_oneoff_hint,
        "has_severe_oneoff_talc": has_severe_oneoff_talc,
        "has_catalysts_text": bool(cat_raw.strip()),
    }


_ANNUAL_XBRL_FORMS: frozenset[str] = frozenset({"10-K", "10-K/A", "20-F", "20-F/A", "40-F", "40-F/A"})
_INTERIM_XBRL_FORMS: frozenset[str] = frozenset({"10-Q", "10-Q/A", "6-K", "6-K/A"})
_FLOW_XBRL_FORMS: frozenset[str] = _ANNUAL_XBRL_FORMS | _INTERIM_XBRL_FORMS


def _parse_iso_day(raw: Any) -> _date | None:
    s = str(raw or "").strip()[:10]
    if len(s) != 10:
        return None
    try:
        return _date.fromisoformat(s)
    except ValueError:
        return None


def _normalize_xbrl_currency(unit_key: Any) -> str | None:
    """Normalize XBRL unit key (`USD`, `USD/shares`, `EUR/shares`, `TWD`, `RMB`, ...) to ISO currency code."""
    raw = str(unit_key or "").strip()
    if not raw:
        return None
    base = raw.split("/", 1)[0].strip().upper()
    if not base or base in ("SHARES", "PURE", "RATIO"):
        return None
    if base == "RMB":
        return "CNY"
    if re.fullmatch(r"[A-Z]{3}", base):
        return base
    return None


# Non-overlapping XBRL duration buckets (edgartools iron law: zero overlap between Q/6M/9M/FY)
XBRL_DURATION_BUCKETS: dict[str, tuple[int, int]] = {
    "Q": (70, 120),
    "YTD6M": (140, 229),
    "YTD9M": (230, 329),
    "FY": (330, 420),
}


def classify_xbrl_duration_bucket(span_days: int) -> str | None:
    """Classify an XBRL fact duration in days into non-overlapping buckets (`Q`/`YTD6M`/`YTD9M`/`FY`).

    Ranges:
      - `70..120d`  -> `"Q"`     (standalone quarter, incl. 13/14-week 52/53-week fiscal quarters)
      - `140..229d` -> `"YTD6M"` (6-month / semi-annual cumulative YTD)
      - `230..329d` -> `"YTD9M"` (9-month cumulative YTD)
      - `330..420d` -> `"FY"`    (full fiscal year, incl. 52/53-week shifts)
    Any duration outside these disjoint bands returns `None`.
    """
    for bucket, (lo, hi) in XBRL_DURATION_BUCKETS.items():
        if lo <= span_days <= hi:
            return bucket
    return None


def _prefilter_xbrl_facts_by_pit(
    facts: list[dict[str, Any]],
    *,
    as_of_date: str | None = None,
    filed_by: str | None = None,
) -> list[dict[str, Any]]:
    """Strict PIT pre-filter executed BEFORE bucketing, split detection, or synonym ranking.

    Enforces:
      - `filed_by` (if provided): every fact MUST satisfy `filed <= filed_by` (and `end <= filed_by`
        if `filed` is blank/missing, failing closed on future periods).
      - `as_of_date` (if provided): `end <= as_of_date` and (if present) `filed <= as_of_date`.
    """
    if not facts:
        return []
    filed_cutoff = _parse_iso_day(filed_by) if filed_by else None
    as_of_cutoff = _parse_iso_day(as_of_date) if as_of_date else None
    if filed_cutoff is None and as_of_cutoff is None:
        return [f for f in facts if isinstance(f, dict)]

    out: list[dict[str, Any]] = []
    for f in facts:
        if not isinstance(f, dict):
            continue
        end_d = _parse_iso_day(f.get("end"))
        filed_s = str(f.get("filed") or "").strip()[:10]
        filed_d = _parse_iso_day(filed_s) if filed_s else None

        if filed_cutoff is not None:
            if filed_d is not None:
                if filed_d > filed_cutoff:
                    continue
            elif end_d is None or end_d > filed_cutoff:
                continue
            if end_d is not None and end_d > filed_cutoff:
                continue

        if as_of_cutoff is not None:
            if end_d is not None and end_d > as_of_cutoff:
                continue
            if filed_d is not None and filed_d > as_of_cutoff:
                continue

        out.append(f)
    return out


def _detect_xbrl_split_brackets(
    revisions_by_period: dict[tuple[_date, _date], list[tuple[str, str, float]]],
) -> list[tuple[str, str, float]]:
    """Detect stock-split restatement intervals `(max_pre_filed, latest_effective_post_filed, ratio)`.

    When a comparative period `(start, end)` is reported in an earlier filing (`fl1`, `v1`) and
    restated in a later filing (`fl2 > fl1`, `v2`) with `ratio = v2 / v1` outside `[0.85, 1.15]`
    (e.g., 10:1 NVDA/AVGO split -> `ratio = 0.10`), a split occurred in `(fl1, fl2]`.
    Consistent overlapping split restatements merge and track the latest observed effective
    restatement filing date (`max(fl2)`) so downstream anchors never under-date a split.
    """
    raw_events: list[tuple[str, str, float]] = []
    for revs in revisions_by_period.values():
        dated = sorted(
            ((fl, v) for fl, _, v in revs if fl),
            key=lambda x: x[0],
        )
        if len(dated) < 2:
            continue
        for idx in range(len(dated) - 1):
            fl1, v1 = dated[idx]
            fl2, v2 = dated[idx + 1]
            if fl2 <= fl1 or abs(v1) <= 1e-9 or abs(v2) <= 1e-9 or (v1 * v2) <= 0:
                continue
            ratio = v2 / v1
            if ratio < 0.85 or ratio > 1.15:
                raw_events.append((fl1, fl2, ratio))

    if not raw_events:
        return []

    raw_events.sort(key=lambda x: (x[1], x[0]))
    # Each bracket tracks: [max_pre, min_post, latest_post, ratio]
    brackets: list[list[Any]] = []
    for fl1, fl2, ratio in raw_events:
        merged = False
        for br in brackets:
            b_pre, b_min_post, b_latest_post, b_ratio = br
            rel = ratio / b_ratio if b_ratio else 0.0
            if 0.85 <= rel <= 1.15 and max(b_pre, fl1) < min(b_min_post, fl2):
                br[0] = max(b_pre, fl1)
                br[1] = min(b_min_post, fl2)
                br[2] = max(b_latest_post, fl2)
                merged = True
                break
        if not merged:
            brackets.append([fl1, fl2, fl2, ratio])
    return [(b[0], b[2], b[3]) for b in brackets]


def detect_latest_xbrl_split_event(
    facts: list[dict[str, Any]],
    *,
    as_of_date: str | None = None,
    filed_by: str | None = None,
) -> dict[str, Any] | None:
    """Return the latest effective stock-split event detected from XBRL comparative restatements."""
    pit_facts = _prefilter_xbrl_facts_by_pit(facts, as_of_date=as_of_date, filed_by=filed_by)
    revs: dict[tuple[_date, _date], list[tuple[str, str, float]]] = {}
    for f in pit_facts:
        val = _safe_float(f.get("val"))
        s = _parse_iso_day(f.get("start"))
        e = _parse_iso_day(f.get("end"))
        fl = str(f.get("filed") or "").strip()[:10]
        frm = str(f.get("form") or "").upper().strip()
        if val is not None and s is not None and e is not None and e > s and fl:
            revs.setdefault((s, e), []).append((fl, frm, val))
    brackets = _detect_xbrl_split_brackets(revs)
    if not brackets:
        return None
    # Pick the split event with the latest effective filing date
    brackets.sort(key=lambda item: (item[1], item[0]))
    pre_fl, latest_eff_fl, ratio = brackets[-1]
    return {
        "max_pre_split_filed": pre_fl,
        "latest_effective_date": latest_eff_fl,
        "restatement_ratio": round(ratio, 6),
        "split_factor": round(1.0 / ratio, 4) if abs(ratio) > 1e-9 else None,
        "total_split_events": len(brackets),
    }


def _period_already_reflects_ratio(
    revs: list[tuple[str, str, float]],
    latest_val: float,
    ratio: float,
) -> bool:
    """Return True if an earlier revision of this same period already transitioned by `ratio`."""
    if len(revs) < 2 or abs(ratio) <= 1e-9:
        return False
    for _, _, v_old in revs:
        if abs(v_old) <= 1e-9 or (v_old * latest_val) <= 0:
            continue
        obs_ratio = latest_val / v_old
        if 0.85 <= (obs_ratio / ratio) <= 1.15:
            return True
    return False


def _compute_true_ttm_from_xbrl_facts(
    facts: list[dict[str, Any]],
    *,
    allow_annual_fallback: bool = True,
    as_of_date: str | None = None,
    filed_by: str | None = None,
    per_share: bool = False,
    allow_4q_sum_for_per_share: bool = False,
) -> tuple[float | None, str | None]:
    """Compute strict start/end-aligned TTM from XBRL flow facts following edgartools iron laws.

    Hardened invariants:
      - Strict PIT pre-filter (`filed_by` / `as_of_date`) BEFORE any bucketing or split detection.
      - Non-overlapping duration buckets: `Q` (`70..120d`), `YTD6M` (`140..229d`),
        `YTD9M` (`230..329d`), `FY` (`330..420d`).
      - Method A: `FY + YTD_curr - YTD_prior` with strict start-date alignment & split rescaling.
      - Method B: Contiguous 4-quarter chain `Q1+Q2+Q3+Q4` (deriving `Q4 = FY - YTD9M` strictly
        validated to `70..120d`); **forbidden for `per_share=True` (EPS)** unless explicitly
        overridden (`allow_4q_sum_for_per_share=True`), because TTM EPS must be recomputed via
        `TTM_NI / Avg_WAS` rather than summing 4 standalone quarterly EPS figures.
      - Full-year annual fallback (`FY` bucket `330..420d`) only when `allow_annual_fallback=True`.
    """
    pit_facts = _prefilter_xbrl_facts_by_pit(facts, as_of_date=as_of_date, filed_by=filed_by)
    if not pit_facts:
        return None, None

    # Deduplicate by (start, end) while preserving full revision history for stock-split detection.
    dedup_all: dict[tuple[_date, _date], tuple[str, str, float]] = {}
    annual_map: dict[tuple[_date, _date], tuple[str, float]] = {}
    interim_map: dict[tuple[_date, _date], tuple[str, float]] = {}
    revisions_by_period: dict[tuple[_date, _date], list[tuple[str, str, float]]] = {}

    for f in pit_facts:
        form = str(f.get("form") or "").upper().strip()
        if form not in _FLOW_XBRL_FORMS:
            continue
        val = _safe_float(f.get("val"))
        start_d = _parse_iso_day(f.get("start"))
        end_d = _parse_iso_day(f.get("end"))
        if val is None or start_d is None or end_d is None or end_d <= start_d:
            continue
        span = (end_d - start_d).days
        bucket = classify_xbrl_duration_bucket(span)
        if bucket is None:
            continue
        filed_s = str(f.get("filed") or "")[:10]
        key = (start_d, end_d)
        revisions_by_period.setdefault(key, []).append((filed_s, form, val))
        prev = dedup_all.get(key)
        if prev is None or filed_s >= prev[0]:
            dedup_all[key] = (filed_s, form, val)
        if form in _ANNUAL_XBRL_FORMS and bucket == "FY":
            prev_a = annual_map.get(key)
            if prev_a is None or filed_s >= prev_a[0]:
                annual_map[key] = (filed_s, val)
        if form in _INTERIM_XBRL_FORMS and bucket in ("Q", "YTD6M", "YTD9M"):
            prev_i = interim_map.get(key)
            if prev_i is None or filed_s >= prev_i[0]:
                interim_map[key] = (filed_s, val)

    split_brackets = _detect_xbrl_split_brackets(revisions_by_period) if per_share else []

    # Latest full-year annual anchor (FY bucket: 330..420 days)
    latest_fy: tuple[_date, _date, str, float] | None = None
    if annual_map:
        fy_items = [(s, e, fl, v) for (s, e), (fl, v) in annual_map.items()]
        fy_items.sort(key=lambda x: (x[1], x[2], x[0]))
        latest_fy = fy_items[-1]

    # Method A: Strict start-date-aligned FY + YTD_curr - YTD_prior
    ytd_candidate: tuple[_date, float, str] | None = None
    if latest_fy is not None:
        fy_start, fy_end, fy_filed, fy_val = latest_fy
        post_fy_ytd: list[tuple[_date, _date, int, str, float]] = []
        for (s, e), (fl, v) in interim_map.items():
            span = (e - s).days
            if e <= fy_end:
                continue
            # Start-date alignment: current YTD must begin at the start of the post-FY fiscal year!
            if not (0 <= (s - fy_end).days <= 10):
                continue
            if classify_xbrl_duration_bucket(span) in ("Q", "YTD6M", "YTD9M"):
                post_fy_ytd.append((s, e, span, fl, v))
        if post_fy_ytd:
            post_fy_ytd.sort(key=lambda x: (x[1], x[2], x[3]))
            curr_s, curr_e, curr_span, curr_filed, curr_val = post_fy_ytd[-1]
            curr_bucket = classify_xbrl_duration_bucket(curr_span)
            prior_matches: list[tuple[_date, _date, str, float]] = []
            for (ps, pe), (pfl, pval) in interim_map.items():
                p_span = (pe - ps).days
                # Prior YTD must start with the SAME FY start, same duration bucket, and end ~1y before curr_e!
                if abs((ps - fy_start).days) > 10:
                    continue
                if (
                    classify_xbrl_duration_bucket(p_span) == curr_bucket
                    and 345 <= (curr_e - pe).days <= 385
                    and abs(p_span - curr_span) <= 18
                ):
                    prior_matches.append((ps, pe, pfl, pval))
            if prior_matches:
                prior_matches.sort(key=lambda x: (x[1], x[2], x[0]))
                prior_s, prior_e, prior_filed, prior_val = prior_matches[-1]
                fy_val_eff = fy_val
                prior_val_eff = prior_val
                if per_share and fy_filed and curr_filed and fy_filed < curr_filed:
                    prior_revs = revisions_by_period.get((prior_s, prior_e), [])
                    fy_revs = revisions_by_period.get((fy_start, fy_end), [])
                    orig_revs = sorted(
                        ((fl, v) for fl, _, v in prior_revs if fl and fl <= fy_filed),
                        key=lambda x: x[0],
                    )
                    restated_revs = sorted(
                        ((fl, v) for fl, _, v in prior_revs if fl and fy_filed < fl <= curr_filed),
                        key=lambda x: x[0],
                    )
                    if orig_revs and restated_revs:
                        v_orig = orig_revs[-1][1]
                        v_restated = restated_revs[-1][1]
                        prior_val_eff = v_restated
                        if abs(v_orig) > 1e-9 and abs(v_restated) > 1e-9 and (v_orig * v_restated) > 0:
                            ratio = v_restated / v_orig
                            if (ratio < 0.85 or ratio > 1.15) and not _period_already_reflects_ratio(
                                fy_revs, fy_val, ratio
                            ):
                                fy_val_eff = fy_val * ratio
                    elif split_brackets:
                        # Use latest effective split bracket falling in (fy_filed, curr_filed]
                        applicable = [b for b in split_brackets if fy_filed < b[1] <= curr_filed]
                        if applicable:
                            _, sp_post, sp_ratio = sorted(applicable, key=lambda b: b[1])[-1]
                            if not _period_already_reflects_ratio(fy_revs, fy_val, sp_ratio):
                                fy_val_eff = fy_val * sp_ratio
                            if prior_filed and prior_filed < sp_post:
                                prior_val_eff = prior_val * sp_ratio
                ytd_candidate = (
                    curr_e,
                    round(fy_val_eff + curr_val - prior_val_eff, 4),
                    f"sec_xbrl_fy_ytd_ttm:{curr_e.isoformat()}",
                )

    # Method B: Strict non-overlapping contiguous 4-quarter chain (Q1 + Q2 + Q3 + Q4)
    # Strictly disabled for per-share metrics (EPS) unless explicitly requested so EPS is
    # NEVER computed by summing 4 standalone quarterly EPS values across changing share counts.
    q4_candidate: tuple[_date, float, str] | None = None
    if (not per_share) or allow_4q_sum_for_per_share:
        quarters: dict[tuple[_date, _date], tuple[float, bool, str]] = {}
        for (s, e), (fl, frm, v) in dedup_all.items():
            if classify_xbrl_duration_bucket((e - s).days) == "Q":
                quarters[(s, e)] = (v, frm in _INTERIM_XBRL_FORMS, fl)

        # Derive missing standalone quarters from same-start YTD/FY differences:
        #   Q2 = YTD6M - Q1, Q3 = YTD9M - YTD6M, Q4 = FY - YTD9M (strictly validated 70..120 days!)
        all_periods = sorted(dedup_all.keys(), key=lambda x: (x[0], x[1]))
        for idx_a, (sa, ea) in enumerate(all_periods):
            fla, fa, va = dedup_all[(sa, ea)]
            bucket_a = classify_xbrl_duration_bucket((ea - sa).days)
            for sb, eb in all_periods[idx_a + 1 :]:
                if (sb - sa).days > 10:
                    break
                if eb <= ea:
                    continue
                bucket_b = classify_xbrl_duration_bucket((eb - sb).days)
                # Only allow canonical adjacent cumulative subtractions
                valid_pair = (
                    (bucket_a == "Q" and bucket_b == "YTD6M")
                    or (bucket_a == "YTD6M" and bucket_b == "YTD9M")
                    or (bucket_a == "YTD9M" and bucket_b == "FY")
                )
                if not valid_pair:
                    continue
                derived_span = (eb - ea).days
                # Strict 70..120d validation for derived Q2/Q3/Q4 (= FY - YTD9M)
                if not (70 <= derived_span <= 120):
                    continue
                flb, fb, vb = dedup_all[(sb, eb)]
                va_eff, fla_eff = va, fla
                if per_share and split_brackets and fla and flb:
                    straddles = any(min(fla, flb) < sp_post <= max(fla, flb) for _, sp_post, _ in split_brackets)
                    if straddles:
                        aligned_a = [
                            (fl_r, v_r)
                            for fl_r, _, v_r in revisions_by_period.get((sa, ea), [])
                            if fl_r and not any(
                                min(fl_r, flb) < sp_post <= max(fl_r, flb) for _, sp_post, _ in split_brackets
                            )
                        ]
                        if not aligned_a:
                            continue
                        aligned_a.sort(key=lambda x: x[0])
                        fla_eff, va_eff = aligned_a[-1]
                q_start = _date.fromordinal(ea.toordinal() + 1)
                q_key = (q_start, eb)
                if not any(abs((qs - q_start).days) <= 4 and abs((qe - eb).days) <= 4 for qs, qe in quarters):
                    quarters[q_key] = (
                        vb - va_eff,
                        (fa in _INTERIM_XBRL_FORMS) or (fb in _INTERIM_XBRL_FORMS),
                        flb or fla_eff,
                    )

        if len(quarters) >= 4:
            q_list = sorted(quarters.items(), key=lambda item: (item[0][1], item[0][0]), reverse=True)
            for (s4, e4), (v4, is_int4, fl4) in q_list:
                # Never replace a completed full-year 10-K/20-F with a 4Q sum of the same/older FY
                if latest_fy is not None and e4 <= latest_fy[1]:
                    continue
                chain = [((s4, e4), v4, is_int4, fl4)]
                cur_start = s4
                while len(chain) < 4:
                    prev_candidates = [
                        ((ps, pe), pv, pis_int, pfl)
                        for (ps, pe), (pv, pis_int, pfl) in quarters.items()
                        if 0 <= (cur_start - pe).days <= 10 and ps < pe < cur_start
                    ]
                    if not prev_candidates:
                        break
                    prev_candidates.sort(key=lambda item: (cur_start - item[0][1]).days)
                    chosen = prev_candidates[0]
                    chain.append(chosen)
                    cur_start = chosen[0][0]
                if len(chain) == 4:
                    first_start = chain[-1][0][0]
                    total_span = (e4 - first_start).days
                    has_interim = any(item[2] for item in chain)
                    if 330 <= total_span <= 420 and (has_interim or allow_annual_fallback):
                        if per_share and split_brackets:
                            chain_filed = [item[3] for item in chain if item[3]]
                            if chain_filed and any(
                                min(chain_filed) < sp_post <= max(chain_filed)
                                for _, sp_post, _ in split_brackets
                            ):
                                continue
                        ttm_4q = round(sum(item[1] for item in chain), 4)
                        q4_candidate = (e4, ttm_4q, f"sec_xbrl_4q_ttm:{e4.isoformat()}")
                        break

    # Select freshest true TTM (preferring FY+YTD_curr-YTD_prior on identical end date)
    if ytd_candidate is not None and q4_candidate is not None:
        if q4_candidate[0] > ytd_candidate[0]:
            return q4_candidate[1], q4_candidate[2]
        return ytd_candidate[1], ytd_candidate[2]
    if ytd_candidate is not None:
        return ytd_candidate[1], ytd_candidate[2]
    if q4_candidate is not None:
        return q4_candidate[1], q4_candidate[2]

    if allow_annual_fallback and latest_fy is not None:
        if per_share and split_brackets and latest_fy[2]:
            if any(latest_fy[2] < sp_post for _, sp_post, _ in split_brackets):
                return None, None
        return round(latest_fy[3], 4), f"sec_xbrl_annual:{latest_fy[1].isoformat()}"
    return None, None


def _parse_cik_from_urls(urls: list[str] | None) -> int | None:
    for u in urls or []:
        m = re.search(r"CIK0*(\d+)", str(u), re.IGNORECASE)
        if m:
            return int(m.group(1))
    return None


def load_us_fundamentals_offline(
    root: Path,
    *,
    known_at: str | None = None,
    companyfacts_by_ticker: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministic zero-network fundamental summary for ALL 80 US core stocks."""
    repo = root.resolve()
    state_dir = repo / "equity/state"

    sc = json.loads((state_dir / "stock_challenger.json").read_text(encoding="utf-8"))
    dd = (json.loads((state_dir / "deep_dossiers.json").read_text(encoding="utf-8"))).get("dossiers") or {}
    market_path = state_dir / "market_state.json"
    market_state = json.loads(market_path.read_bytes()) if market_path.is_file() else {}
    if "." in __package__:
        from ..models_v2.news_liquidity_engine import load_equity_model_shard
    else:
        from models_v2.news_liquidity_engine import load_equity_model_shard
    stk_kl = load_equity_model_shard(
        repo, "stocks_us.json", market_state.get("as_of_cst") or known_at, market_state.get("calendar_overrides"),
    )["series"]
    if known_at is None:
        known_at = market_state.get("as_of_cst")
    ave_payload = {}
    annual_eps = {}
    if known_at:
        try:
            snapshot = equity_annual_evidence.read_snapshot(repo, known_at)
            if snapshot:
                annual_eps = equity_annual_evidence.verified(snapshot, known_at)
                ave_payload = snapshot
        except (OSError, ValueError, KeyError, TypeError):
            # The frozen equity state remains usable when issuer evidence is unavailable.
            pass

    ave_by_key: dict[str, dict[str, Any]] = {}
    for row in ave_payload.get("rows") or []:
        k = str(row.get("key") or "")
        if k:
            ave_by_key[k] = row

    cas_dir = state_dir / "accession_cas"
    cas_has_companyfacts = False
    if companyfacts_by_ticker is None and cas_dir.is_dir():
        try:
            cas_has_companyfacts = any(
                ":cf-" in k for k in http_transport.AccessionCAS(cas_dir).keys()
            )
        except (OSError, ValueError):
            cas_has_companyfacts = False

    records: dict[str, dict[str, Any]] = {}
    for st in sc.get("stocks") or []:
        if st.get("market") != "us-stock":
            continue
        key = str(st.get("key") or "")
        ticker = key.split(":", 1)[1] if ":" in key else key
        assess = st.get("assessment") or {}
        ec = assess.get("earnings_change") or {}
        dossier = dd.get(key) or {}
        ave = ave_by_key.get(key) or {}

        bars = (stk_kl.get(f"stk_{ticker}") or {}).get("bars") or []
        close_px = float(bars[-1][4]) if (bars and len(bars[-1]) >= 5 and bars[-1][4] > 0) else None
        chg_1d = (
            round((bars[-1][4] / bars[-2][4] - 1.0) * 100.0, 2)
            if (len(bars) >= 2 and bars[-2][4] > 0)
            else None
        )

        # CIK resolution
        sec_info = ave.get("sec") or {}
        cik = sec_info.get("cik") or ave.get("cik_hint") or _parse_cik_from_urls(assess.get("disclosure_indexes"))
        cik_int = int(cik) if cik is not None else None

        # Annual EPS & YoY from stock_challenger
        ey_pct = _safe_float(assess.get("earnings_yield_pct"))
        cur_eps = _safe_float(ec.get("current_eps"))
        prior_eps = _safe_float(ec.get("prior_eps"))
        eps_yoy_pct: float | None = None
        if cur_eps is not None and prior_eps is not None and abs(prior_eps) > 1e-4:
            if prior_eps > 0:
                eps_yoy_pct = round((cur_eps / prior_eps - 1.0) * 100.0, 1)

        gaap_pe_annual: float | None = None
        is_loss_making_gaap = False
        annual_eps_status = str(assess.get("annual_eps_status") or "")
        if ey_pct is not None:
            if ey_pct <= 0.0:
                is_loss_making_gaap = True
            elif ey_pct > 0.005:
                gaap_pe_annual = round(100.0 / ey_pct, 2)
        elif "非正" in annual_eps_status:
            is_loss_making_gaap = True

        # The annual receipt verifies the listing class, filing, period, unit and cutoff.
        annual_basis = annual_eps.get(key) or {}
        filed_eps = _safe_float(annual_basis.get("value"))
        filed_pe = round(close_px / filed_eps, 2) if filed_eps is not None and filed_eps > 0.01 and close_px is not None else None
        filing_source = None
        if annual_basis:
            method = "sec_xbrl_annual" if annual_basis.get("method") == "sec_entity_fact" else annual_basis["method"]
            filing_source = f"{method}:{annual_basis['period_end']}"

        # Dossier structured metrics
        dm = parse_us_dossier_metrics(dossier, close_px=close_px)

        # GAAP Distortion Detection: |GAAP_PE - Fwd_PE| / Fwd_PE > 40%, OR severe one-off (with >15% diff or talc), OR REIT
        fwd_pe_mid = dm["fwd_pe_mid"]
        rel_pe_diff = (
            abs(gaap_pe_annual - fwd_pe_mid) / fwd_pe_mid
            if (gaap_pe_annual is not None and fwd_pe_mid is not None and fwd_pe_mid > 0)
            else None
        )
        gaap_distortion = False
        if rel_pe_diff is not None and rel_pe_diff > 0.40:
            gaap_distortion = True
        elif dm["affo_multiple"] is not None or dm["core_ffo_multiple"] is not None:
            gaap_distortion = True
        elif dm.get("has_severe_oneoff_talc"):
            gaap_distortion = True
        elif dm["gaap_oneoff_hint"] and (rel_pe_diff is None or rel_pe_diff > 0.15):
            # L1: Prevents 7% diff on ISRG from false-flagging GAAP distortion!
            gaap_distortion = True

        # Preferred clean operating PE for downstream valuation (H1.5: REITs strictly None!)
        preferred_pe: float | None = None
        pe_basis = "missing"
        if dm["affo_multiple"] is not None or dm["core_ffo_multiple"] is not None:
            preferred_pe = None
            pe_basis = "reit_affo_only"
        elif fwd_pe_mid is not None:
            preferred_pe = fwd_pe_mid
            pe_basis = dm["fwd_pe_source"] or "dossier_fwd_pe"
        elif dm["ex_cash_op_pe"] is not None:
            preferred_pe = dm["ex_cash_op_pe"]
            pe_basis = "dossier_ex_cash_op_pe"
        elif gaap_pe_annual is not None and not is_loss_making_gaap:
            preferred_pe = gaap_pe_annual
            pe_basis = "sec_annual_gaap_pe"
        elif filed_pe is not None and not is_loss_making_gaap:
            preferred_pe = filed_pe
            pe_basis = filing_source
        elif dm["dossier_trailing_pe"] is not None:
            preferred_pe = dm["dossier_trailing_pe"]
            pe_basis = "dossier_trailing_pe"
        elif is_loss_making_gaap:
            pe_basis = "loss_making"

        # Wire true XBRL TTM EPS (strictly non-overlapping 4Q or start-aligned FY+YTD_curr-YTD_prior)
        # with explicit FPI reporting currency guard (never divide USD close by TWD/EUR/DKK/CNY EPS!).
        cutoff_day_str = str(known_at)[:10] if known_at else None
        xbrl_ttm_eps: float | None = None
        xbrl_ttm_pe: float | None = None
        xbrl_ttm_source: str | None = None
        xbrl_ttm_currency: str | None = None
        reporting_currency: str | None = None
        xbrl_extra_metrics: dict[str, Any] | None = None

        concept_info = sec_info.get("concept") or {}
        avail_units = concept_info.get("available_units") or []
        if avail_units:
            for u in avail_units:
                c_norm = _normalize_xbrl_currency(u)
                if c_norm:
                    reporting_currency = c_norm
                    break
        elif concept_info.get("unit"):
            reporting_currency = _normalize_xbrl_currency(concept_info.get("unit"))

        cf_payload: dict[str, Any] | None = None
        if companyfacts_by_ticker and ticker in companyfacts_by_ticker:
            cf_payload = companyfacts_by_ticker[ticker]
        elif companyfacts_by_ticker is None and cas_has_companyfacts and cik_int is not None:
            try:
                loaded_cf, _ = load_sec_companyfacts_from_cas(
                    cik_int,
                    cas_root=cas_dir,
                    as_of=known_at,
                )
                if isinstance(loaded_cf, dict):
                    cf_payload = loaded_cf
            except (OSError, ValueError, KeyError, TypeError):
                cf_payload = None

        if cf_payload is not None:
            xbrl_extra_metrics = extract_xbrl_companyfacts_metrics(
                cf_payload,
                as_of_date=cutoff_day_str,
                close_px=close_px,
                ticker=ticker,
            )
            xbrl_ttm_eps = xbrl_extra_metrics.get("xbrl_ttm_eps")
            xbrl_ttm_source = xbrl_extra_metrics.get("xbrl_ttm_eps_source")
            xbrl_ttm_currency = xbrl_extra_metrics.get("xbrl_ttm_eps_currency")
            if xbrl_extra_metrics.get("reporting_currency"):
                reporting_currency = xbrl_extra_metrics["reporting_currency"]
        else:
            ave_facts = concept_info.get("facts") or []
            if ave_facts:
                ttm_val, ttm_src = _compute_true_ttm_from_xbrl_facts(
                    ave_facts,
                    allow_annual_fallback=False,
                    as_of_date=cutoff_day_str,
                    per_share=True,
                )
                if ttm_val is not None:
                    xbrl_ttm_eps = ttm_val
                    xbrl_ttm_source = ttm_src
                    xbrl_ttm_currency = _normalize_xbrl_currency(concept_info.get("unit")) or reporting_currency

        if (
            xbrl_ttm_eps is not None
            and xbrl_ttm_eps > 0.01
            and close_px is not None
            and xbrl_ttm_currency == "USD"
        ):
            xbrl_ttm_pe = round(close_px / xbrl_ttm_eps, 2)

        is_non_usd_reporter = bool(reporting_currency and reporting_currency != "USD")

        records[ticker] = {
            "ticker": ticker,
            "key": key,
            "name": str(st.get("name") or ticker),
            "sector_zh": str(st.get("sector") or ""),
            "cik": cik_int,
            "close": round(close_px, 2) if close_px is not None else None,
            "chg_1d_pct": chg_1d,
            "annual_eps_status": annual_eps_status,
            "annual_period_end": assess.get("annual_period_end"),
            "annual_filed": assess.get("annual_filed"),
            "annual_eps": cur_eps,
            "prior_eps": prior_eps,
            "eps_yoy_pct": eps_yoy_pct,
            "earnings_yield_pct": round(ey_pct, 3) if ey_pct is not None else None,
            "gaap_pe_annual": gaap_pe_annual,
            "is_loss_making_gaap": is_loss_making_gaap,
            "xbrl_ttm_eps": xbrl_ttm_eps,
            "xbrl_ttm_pe": xbrl_ttm_pe,
            "xbrl_ttm_source": xbrl_ttm_source,
            "xbrl_ttm_currency": xbrl_ttm_currency,
            "reporting_currency": reporting_currency,
            "is_non_usd_reporter": is_non_usd_reporter,
            "filed_annual_eps": filed_eps,
            "filed_annual_pe": filed_pe,
            "filed_annual_source": filing_source,
            "filed_annual_period_end": annual_basis.get("period_end"),
            "filed_annual_received_at": annual_basis.get("captured_at"),
            "preferred_pe": preferred_pe,
            "pe_basis": pe_basis,
            "gaap_distortion": gaap_distortion,
            **({"xbrl_companyfacts": xbrl_extra_metrics} if xbrl_extra_metrics is not None else {}),
            **dm,
        }

    return {
        "provider": "us_fundamentals_offline",
        "edition_id": sc.get("edition_id"),
        "count": len(records),
        "with_cik": sum(1 for r in records.values() if r["cik"] is not None),
        "with_fwd_pe": sum(1 for r in records.values() if r["fwd_pe_mid"] is not None),
        "with_preferred_pe": sum(1 for r in records.values() if r["preferred_pe"] is not None),
        "with_xbrl_ttm_eps": sum(1 for r in records.values() if r["xbrl_ttm_eps"] is not None),
        "gaap_distorted_count": sum(1 for r in records.values() if r["gaap_distortion"]),
        "records": records,
    }


def _select_xbrl_unit(
    units_node: dict[str, Any],
    *,
    per_share: bool = False,
    shares_only: bool = False,
    as_of_date: str | None = None,
    filed_by: str | None = None,
) -> tuple[str | None, list[dict[str, Any]]]:
    """Select the freshest valid XBRL unit bucket, preferring USD/USD-per-share only on tie.

    Preserves exact non-USD FPI reporting currencies (`TWD`, `EUR`, `DKK`, `CNY`, etc.) rather
    than assuming `USD` or picking an arbitrary dictionary key, and enforces `filed_by`/`as_of_date` PIT.
    """
    if not isinstance(units_node, dict) or not units_node:
        return None, []

    if shares_only:
        for k in ("shares", "SHARES"):
            if k in units_node and isinstance(units_node[k], list) and units_node[k]:
                filtered = _prefilter_xbrl_facts_by_pit(
                    units_node[k], as_of_date=as_of_date, filed_by=filed_by
                )
                return (k, filtered) if filtered else (None, [])
        return None, []

    has_pit = bool(as_of_date or filed_by)
    candidates: list[tuple[str, int, str, list[dict[str, Any]]]] = []
    for unit_key, raw_rows in units_node.items():
        if not isinstance(raw_rows, list) or not raw_rows:
            continue
        u_str = str(unit_key)
        is_per_share_unit = "/SHARES" in u_str.upper()
        if per_share and not is_per_share_unit:
            continue
        if not per_share and (is_per_share_unit or u_str.lower() in ("shares", "pure")):
            continue
        rows = _prefilter_xbrl_facts_by_pit(raw_rows, as_of_date=as_of_date, filed_by=filed_by)
        latest_end = ""
        for r in rows:
            if _safe_float(r.get("val")) is None:
                continue
            end_s = str(r.get("end") or "")[:10]
            if end_s > latest_end:
                latest_end = end_s
        if not latest_end:
            continue
        ccy = _normalize_xbrl_currency(u_str)
        usd_tie_break = 1 if ccy == "USD" else 0
        candidates.append((latest_end, usd_tie_break, u_str, rows))

    if not candidates:
        if has_pit:
            return None, []
        for unit_key, rows in units_node.items():
            if isinstance(rows, list) and rows:
                return str(unit_key), rows
        return None, []

    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, best_key, best_rows = candidates[-1]
    return best_key, best_rows


def _detect_primary_xbrl_taxonomy(
    facts_root: dict[str, Any],
    *,
    as_of_date: str | None = None,
    filed_by: str | None = None,
) -> str | None:
    """Detect the issuer's primary accounting taxonomy (`ifrs-full` vs `us-gaap`).

    Enforces strict taxonomy isolation (edgartools iron law): an `ifrs-full` FPI reporter
    MUST NEVER silently fall back to `us-gaap` synonyms (and vice-versa), while document
    metadata (`dei`) remains accessible to both.
    """
    if not isinstance(facts_root, dict):
        return None

    def _freshest_end(tax_key: str) -> tuple[str, int]:
        node = facts_root.get(tax_key)
        if not isinstance(node, dict) or not node:
            return "", 0
        best_end = ""
        valid_tags = 0
        for tag_body in node.values():
            units = (tag_body or {}).get("units") if isinstance(tag_body, dict) else None
            if not isinstance(units, dict):
                continue
            tag_has_fact = False
            for rows in units.values():
                if not isinstance(rows, list):
                    continue
                for r in _prefilter_xbrl_facts_by_pit(rows, as_of_date=as_of_date, filed_by=filed_by):
                    if _safe_float(r.get("val")) is None:
                        continue
                    tag_has_fact = True
                    ed = str(r.get("end") or "")[:10]
                    if ed > best_end:
                        best_end = ed
            if tag_has_fact:
                valid_tags += 1
        return best_end, valid_tags

    ifrs_end, ifrs_n = _freshest_end("ifrs-full")
    gaap_end, gaap_n = _freshest_end("us-gaap")
    if ifrs_n > 0 and gaap_n == 0:
        return "ifrs-full"
    if gaap_n > 0 and ifrs_n == 0:
        return "us-gaap"
    if ifrs_n > 0 and gaap_n > 0:
        # If both namespaces are populated, isolate to the fresher taxonomy (ties prefer ifrs-full
        # when explicitly present as FPI dual-namespace filing).
        return "ifrs-full" if ifrs_end >= gaap_end else "us-gaap"
    return None


def _filter_taxonomy_candidates(
    tag_candidates: tuple[tuple[str, str], ...],
    primary_taxonomy: str | None,
) -> tuple[tuple[str, str], ...]:
    """Isolate candidate tags to `primary_taxonomy` (plus universal `dei`), blocking cross-standard fallback."""
    if primary_taxonomy not in ("ifrs-full", "us-gaap"):
        return tag_candidates
    return tuple(
        (tax, tag)
        for tax, tag in tag_candidates
        if tax in (primary_taxonomy, "dei")
    )


def _extract_src_end_date(ttm_src: str | None) -> str:
    if not ttm_src or ":" not in ttm_src:
        return ""
    return ttm_src.rsplit(":", 1)[-1][:10]


def _latest_xbrl_flow_ttm_with_meta(
    facts_root: dict[str, Any],
    tag_candidates: tuple[tuple[str, str], ...],
    *,
    per_share: bool = False,
    allow_annual_fallback: bool = True,
    as_of_date: str | None = None,
    filed_by: str | None = None,
    primary_taxonomy: str | None = None,
) -> tuple[float | None, str | None, str | None]:
    """Evaluate ALL synonym candidates and pick the freshest `as_of_date` (anti-ASC 606 stale trap)."""
    scoped = _filter_taxonomy_candidates(tag_candidates, primary_taxonomy)
    best: tuple[str, str, int, float, str | None, str | None] | None = None
    for idx, (taxonomy, tag) in enumerate(scoped):
        node = ((facts_root.get(taxonomy) or {}).get(tag) or {}).get("units") or {}
        if not node:
            continue
        unit_key, rows = _select_xbrl_unit(
            node, per_share=per_share, as_of_date=as_of_date, filed_by=filed_by
        )
        if not rows:
            continue
        ttm_val, ttm_src = _compute_true_ttm_from_xbrl_facts(
            rows,
            allow_annual_fallback=allow_annual_fallback,
            as_of_date=as_of_date,
            filed_by=filed_by,
            per_share=per_share,
        )
        if ttm_val is None:
            continue
        end_s = _extract_src_end_date(ttm_src)
        max_filed = max((str(r.get("filed") or "")[:10] for r in rows), default="")
        # Rank strictly by (period_end DESC, latest_filed DESC, candidate_order ASC)
        cand = (end_s, max_filed, -idx, ttm_val, ttm_src, _normalize_xbrl_currency(unit_key))
        if best is None or cand[:3] > best[:3]:
            best = cand
    if best is None:
        return None, None, None
    return best[3], best[4], best[5]


def _latest_xbrl_instant_with_meta(
    facts_root: dict[str, Any],
    tag_candidates: tuple[tuple[str, str], ...],
    *,
    shares_only: bool = False,
    as_of_date: str | None = None,
    filed_by: str | None = None,
    primary_taxonomy: str | None = None,
) -> tuple[float | None, str | None, str | None, str | None]:
    """Evaluate ALL instant synonym candidates and pick the freshest period (tie-break by tag priority)."""
    scoped = _filter_taxonomy_candidates(tag_candidates, primary_taxonomy)
    best: tuple[str, str, int, float, str | None, str | None, str] | None = None
    for idx, (taxonomy, tag) in enumerate(scoped):
        node = ((facts_root.get(taxonomy) or {}).get(tag) or {}).get("units") or {}
        if not node:
            continue
        unit_key, raw_rows = _select_xbrl_unit(
            node, shares_only=shares_only, as_of_date=as_of_date, filed_by=filed_by
        )
        rows = [r for r in raw_rows if _safe_float(r.get("val")) is not None]
        if not rows:
            continue
        rows.sort(key=lambda r: (str(r.get("end") or ""), str(r.get("filed") or "")))
        latest = rows[-1]
        end_s = str(latest.get("end") or "")[:10]
        filed_s = str(latest.get("filed") or "")[:10]
        cand = (
            end_s,
            filed_s,
            -idx,
            float(latest["val"]),
            end_s or None,
            _normalize_xbrl_currency(unit_key),
            tag,
        )
        if best is None or cand[:3] > best[:3]:
            best = cand
    if best is None:
        return None, None, None, None
    return best[3], best[4], best[5], best[6]


def _latest_xbrl_period_shares_with_meta(
    facts_root: dict[str, Any],
    tag_candidates: tuple[tuple[str, str], ...],
    *,
    as_of_date: str | None = None,
    filed_by: str | None = None,
    primary_taxonomy: str | None = None,
) -> tuple[float | None, str | None, str | None]:
    """Evaluate ALL weighted-average share synonyms and pick the freshest valid window without summing."""
    scoped = _filter_taxonomy_candidates(tag_candidates, primary_taxonomy)
    best: tuple[str, str, int, int, float, str | None, str] | None = None
    for idx, (taxonomy, tag) in enumerate(scoped):
        node = ((facts_root.get(taxonomy) or {}).get(tag) or {}).get("units") or {}
        if not node:
            continue
        _, raw_rows = _select_xbrl_unit(
            node, shares_only=True, as_of_date=as_of_date, filed_by=filed_by
        )
        rows = []
        for r in raw_rows:
            val = _safe_float(r.get("val"))
            if val is None or val <= 0:
                continue
            form = str(r.get("form") or "").upper().strip()
            if form and form not in _FLOW_XBRL_FORMS:
                continue
            end_d = _parse_iso_day(r.get("end"))
            start_d = _parse_iso_day(r.get("start"))
            span = (end_d - start_d).days if (start_d and end_d and end_d > start_d) else 0
            rows.append((str(r.get("end") or "")[:10], str(r.get("filed") or "")[:10], span, val))
        if not rows:
            continue
        rows.sort(key=lambda item: (item[0], item[1], item[2]))
        latest_end, latest_filed, latest_span, latest_val = rows[-1]
        cand = (latest_end, latest_filed, latest_span, -idx, float(latest_val), latest_end or None, tag)
        if best is None or cand[:4] > best[:4]:
            best = cand
    if best is None:
        return None, None, None
    return best[4], best[5], best[6]


def extract_xbrl_companyfacts_metrics(
    payload: dict[str, Any] | None,
    *,
    as_of_date: str | None = None,
    filed_by: str | None = None,
    close_px: float | None = None,
    ticker: str | None = None,
) -> dict[str, Any]:
    """Pure offline/live extractor for SEC EDGAR XBRL CompanyFacts JSON (`us-gaap`/`dei` + `ifrs-full`).

    Hardened with edgartools iron laws:
      - Strict `filed_by` / `as_of_date` PIT pre-filtering prior to extraction.
      - Strict `ifrs-full` taxonomy isolation (never silently falling back to `us-gaap`).
      - Full-candidate synonym evaluation selecting freshest `as_of_date` (anti-ASC 606 stale trap).
      - Disjoint duration bucketing (`70-120d`/`140-229d`/`230-329d`/`330-420d`) & `Q4=FY-YTD9M` check.
      - TTM EPS recomputed as `TTM_NI / Avg_WAS` whenever both are available in matching currency
        (forbidding 4-quarter standalone EPS summation).
    """
    facts = (payload or {}).get("facts") or {}
    primary_taxonomy = _detect_primary_xbrl_taxonomy(
        facts, as_of_date=as_of_date, filed_by=filed_by
    )
    metric_currencies: dict[str, str] = {}

    def _flow(
        field_name: str,
        tags: tuple[tuple[str, str], ...],
        *,
        per_share: bool = False,
    ) -> tuple[float | None, str | None, str | None]:
        val, src, ccy = _latest_xbrl_flow_ttm_with_meta(
            facts,
            tags,
            per_share=per_share,
            allow_annual_fallback=True,
            as_of_date=as_of_date,
            filed_by=filed_by,
            primary_taxonomy=primary_taxonomy,
        )
        if val is not None and ccy:
            metric_currencies[field_name] = ccy
        return val, src, ccy

    def _inst(
        field_name: str,
        tags: tuple[tuple[str, str], ...],
        *,
        shares_only: bool = False,
    ) -> tuple[float | None, str | None, str | None, str | None]:
        val, end_s, ccy, tag = _latest_xbrl_instant_with_meta(
            facts,
            tags,
            shares_only=shares_only,
            as_of_date=as_of_date,
            filed_by=filed_by,
            primary_taxonomy=primary_taxonomy,
        )
        if val is not None and ccy:
            metric_currencies[field_name] = ccy
        return val, end_s, ccy, tag

    eps_reported, eps_reported_src, eps_reported_ccy = _flow(
        "xbrl_ttm_eps",
        (
            ("us-gaap", "EarningsPerShareDiluted"),
            ("ifrs-full", "DilutedEarningsLossPerShare"),
        ),
        per_share=True,
    )
    revenue, _, rev_ccy = _flow(
        "revenue",
        (
            ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
            ("us-gaap", "Revenues"),
            ("us-gaap", "SalesRevenueNet"),
            ("ifrs-full", "Revenue"),
        ),
    )
    op_inc, _, op_ccy = _flow(
        "operating_income",
        (
            ("us-gaap", "OperatingIncomeLoss"),
            ("ifrs-full", "ProfitLossFromOperatingActivities"),
        ),
    )
    net_inc, net_inc_src, ni_ccy = _flow(
        "net_income",
        (
            ("us-gaap", "NetIncomeLoss"),
            ("us-gaap", "ProfitLoss"),
            ("ifrs-full", "ProfitLossAttributableToOwnersOfParent"),
            ("ifrs-full", "ProfitLoss"),
        ),
    )
    sbc, _, sbc_ccy = _flow(
        "share_based_compensation",
        (
            ("us-gaap", "ShareBasedCompensation"),
            ("us-gaap", "AllocatedShareBasedCompensationExpense"),
            ("ifrs-full", "ExpenseFromSharebasedPaymentTransactionsWithEmployees"),
        ),
    )
    ocf, _, ocf_ccy = _flow(
        "ocf",
        (
            ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
            ("ifrs-full", "CashFlowsFromUsedInOperatingActivities"),
        ),
    )
    capex, _, capex_ccy = _flow(
        "capex",
        (
            ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
            ("us-gaap", "PaymentsToAcquireProductiveAssets"),
            ("ifrs-full", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
        ),
    )
    da, _, da_ccy = _flow(
        "da",
        (
            ("us-gaap", "DepreciationDepletionAndAmortization"),
            ("us-gaap", "DepreciationAndAmortization"),
            ("ifrs-full", "DepreciationAndAmortisationExpense"),
        ),
    )
    re_da, _, re_da_ccy = _flow(
        "real_estate_da",
        (
            ("us-gaap", "RealEstateDepreciationAndAmortization"),
            ("us-gaap", "DepreciationAndAmortization"),
            ("us-gaap", "DepreciationDepletionAndAmortization"),
            ("ifrs-full", "DepreciationAndAmortisationExpense"),
        ),
    )
    re_gain, _, re_gain_ccy = _flow(
        "gain_on_sale_of_real_estate",
        (
            ("us-gaap", "GainsLossesOnSalesOfInvestmentRealEstate"),
            ("us-gaap", "GainLossOnDispositionOfRealEstateDiscontinuedOperations"),
            ("us-gaap", "GainLossOnSaleOfProperties"),
            ("ifrs-full", "GainsLossesOnDisposalsOfInvestmentProperties"),
        ),
    )
    re_impair, _, re_impair_ccy = _flow(
        "real_estate_impairment",
        (
            ("us-gaap", "ImpairmentOfRealEstate"),
            ("us-gaap", "AssetImpairmentCharges"),
            ("ifrs-full", "ImpairmentLossRecognisedInProfitOrLoss"),
        ),
    )
    buybacks, _, _ = _flow(
        "buybacks",
        (
            ("us-gaap", "PaymentsForRepurchaseOfCommonStock"),
            ("ifrs-full", "PaymentsToAcquireOrRedeemEntitysShares"),
        ),
    )
    dps_ttm, _, dps_ccy = _flow(
        "dividends_per_share_ttm",
        (
            ("us-gaap", "CommonStockDividendsPerShareDeclared"),
            ("us-gaap", "CommonStockDividendsPerShareCashPaid"),
            ("ifrs-full", "DividendsRecognisedAsDistributionsToOwnersPerShare"),
        ),
        per_share=True,
    )
    dividends_paid, _, div_paid_ccy = _flow(
        "dividends_paid",
        (
            ("us-gaap", "PaymentsOfDividendsCommonStock"),
            ("us-gaap", "PaymentsOfDividends"),
            ("ifrs-full", "DividendsPaidClassifiedAsFinancingActivities"),
            ("ifrs-full", "DividendsPaid"),
        ),
    )
    equity, eq_end, eq_ccy, _ = _inst(
        "stockholders_equity",
        (
            ("us-gaap", "StockholdersEquity"),
            ("ifrs-full", "EquityAttributableToOwnersOfParent"),
            ("ifrs-full", "Equity"),
        ),
    )
    total_assets, total_assets_end, _, _ = _latest_xbrl_instant_with_meta(
        facts,
        (
            ("us-gaap", "Assets"),
            ("ifrs-full", "Assets"),
        ),
        as_of_date=as_of_date,
        filed_by=filed_by,
        primary_taxonomy=primary_taxonomy,
    )
    pref_equity, pref_end, pref_ccy, _ = _inst(
        "preferred_stock_equity",
        (
            ("us-gaap", "PreferredStockValue"),
            ("us-gaap", "PreferredStockValueOutstanding"),
            ("us-gaap", "PreferredStockLiquidationPreferenceValue"),
            ("ifrs-full", "PreferenceShares"),
        ),
    )
    goodwill, gw_end, gw_ccy, _ = _inst(
        "goodwill",
        (
            ("us-gaap", "Goodwill"),
            ("ifrs-full", "Goodwill"),
        ),
    )
    intangibles, int_end, int_ccy, _ = _inst(
        "intangible_assets",
        (
            ("us-gaap", "IntangibleAssetsNetExcludingGoodwill"),
            ("us-gaap", "FiniteLivedIntangibleAssetsNet"),
            ("us-gaap", "OtherIntangibleAssetsNet"),
            ("ifrs-full", "IntangibleAssetsOtherThanGoodwill"),
        ),
    )
    lt_debt, lt_end, lt_ccy, lt_tag = _inst(
        "long_term_debt",
        (
            ("us-gaap", "LongTermDebtNoncurrent"),
            ("us-gaap", "LongTermDebt"),
            ("us-gaap", "LongTermDebtAndCapitalLeaseObligations"),
            ("ifrs-full", "NoncurrentBorrowings"),
        ),
    )
    st_debt, st_end, st_ccy, st_tag = _inst(
        "short_term_debt",
        (
            ("us-gaap", "DebtCurrent"),
            ("us-gaap", "ShortTermBorrowings"),
            ("us-gaap", "LongTermDebtCurrent"),
            ("us-gaap", "LongTermDebtAndCapitalLeaseObligationsCurrent"),
            ("ifrs-full", "CurrentBorrowingsAndCurrentPortionOfNoncurrentBorrowings"),
            ("ifrs-full", "ShorttermBorrowings"),
        ),
    )
    cash, cash_end, cash_ccy, _ = _inst(
        "cash",
        (
            ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
            ("ifrs-full", "CashAndCashEquivalents"),
        ),
    )
    mkt_sec, mkt_end, mkt_ccy, _ = _inst(
        "marketable_securities",
        (
            ("us-gaap", "MarketableSecuritiesCurrent"),
            ("us-gaap", "ShortTermInvestments"),
            ("us-gaap", "AvailableForSaleSecuritiesDebtSecuritiesCurrent"),
            ("ifrs-full", "OtherCurrentFinancialAssets"),
        ),
    )
    accounts_rec, _, _, _ = _inst(
        "accounts_receivable",
        (
            ("us-gaap", "AccountsReceivableNetCurrent"),
            ("us-gaap", "ReceivablesNetCurrent"),
            ("us-gaap", "AccountsNotesAndLoansReceivableNetCurrent"),
            ("ifrs-full", "TradeAndOtherCurrentReceivables"),
        ),
    )
    inventory, _, _, _ = _inst(
        "inventory",
        (
            ("us-gaap", "InventoryNet"),
            ("ifrs-full", "Inventories"),
        ),
    )
    shares, shares_end, _, _ = _inst(
        "shares_outstanding",
        (
            ("dei", "EntityCommonStockSharesOutstanding"),
            ("us-gaap", "CommonStockSharesOutstanding"),
            ("ifrs-full", "NumberOfSharesIssued"),
        ),
        shares_only=True,
    )
    shares_diluted, shares_diluted_end, _ = _latest_xbrl_period_shares_with_meta(
        facts,
        (
            ("us-gaap", "WeightedAverageNumberOfDilutedSharesOutstanding"),
            ("ifrs-full", "AdjustedWeightedAverageShares"),
        ),
        as_of_date=as_of_date,
        filed_by=filed_by,
        primary_taxonomy=primary_taxonomy,
    )
    shares_basic, _, _ = _latest_xbrl_period_shares_with_meta(
        facts,
        (
            ("us-gaap", "WeightedAverageNumberOfSharesOutstandingBasic"),
            ("ifrs-full", "WeightedAverageShares"),
        ),
        as_of_date=as_of_date,
        filed_by=filed_by,
        primary_taxonomy=primary_taxonomy,
    )

    # Edgartools iron law: Recompute TTM Diluted EPS as `TTM_NI / Avg_WAS` (forbidding 4Q EPS sum).
    eps_recomputed: float | None = None
    eps_recomputed_src: str | None = None
    if net_inc is not None and shares_diluted is not None and shares_diluted > 0:
        eps_recomputed = round(net_inc / shares_diluted, 4)
        ni_end = _extract_src_end_date(net_inc_src) or shares_diluted_end or "unknown"
        eps_recomputed_src = f"sec_xbrl_recomputed_ni_over_was:{ni_end}"

    if eps_recomputed is not None:
        eps_ttm = eps_recomputed
        eps_src = eps_recomputed_src
        eps_ccy = ni_ccy or eps_reported_ccy
        if eps_ccy:
            metric_currencies["xbrl_ttm_eps"] = eps_ccy
    else:
        eps_ttm = eps_reported
        eps_src = eps_reported_src
        eps_ccy = eps_reported_ccy

    # Guard against retired historical auxiliary balance-sheet tags (>400d older than primary anchor)
    anchor_days = [
        d for d in (_parse_iso_day(eq_end), _parse_iso_day(total_assets_end)) if d is not None
    ]
    bs_anchor_day = max(anchor_days) if anchor_days else None

    def _is_stale_bs(end_s: str | None) -> bool:
        if bs_anchor_day is None or not end_s:
            return False
        d = _parse_iso_day(end_s)
        return d is not None and (bs_anchor_day - d).days > 400

    if pref_equity is not None and _is_stale_bs(pref_end):
        pref_equity, pref_ccy = None, None
        metric_currencies.pop("preferred_stock_equity", None)
    if goodwill is not None and _is_stale_bs(gw_end):
        goodwill, gw_ccy = None, None
        metric_currencies.pop("goodwill", None)
    if intangibles is not None and _is_stale_bs(int_end):
        intangibles, int_ccy = None, None
        metric_currencies.pop("intangible_assets", None)
    if lt_debt is not None and _is_stale_bs(lt_end):
        lt_debt, lt_ccy, lt_tag = None, None, None
        metric_currencies.pop("long_term_debt", None)
    if st_debt is not None and _is_stale_bs(st_end):
        st_debt, st_ccy, st_tag = None, None, None
        metric_currencies.pop("short_term_debt", None)
    if cash is not None and _is_stale_bs(cash_end):
        cash, cash_ccy = None, None
        metric_currencies.pop("cash", None)
    if mkt_sec is not None and _is_stale_bs(mkt_end):
        mkt_sec, mkt_ccy = None, None
        metric_currencies.pop("marketable_securities", None)
    if shares is not None and _is_stale_bs(shares_end):
        shares = None

    # Determine canonical reporting currency across extracted monetary concepts
    ccy_counts = Counter(metric_currencies.values())
    reporting_currency = ccy_counts.most_common(1)[0][0] if ccy_counts else None
    is_non_usd_reporter = bool(reporting_currency and reporting_currency != "USD")

    def _same_ccy(*ccys: str | None) -> bool:
        present = {c for c in ccys if c}
        return len(present) <= 1

    # Common Equity (minus Preferred) & Tangible Book Value (minus Goodwill & Intangibles)
    common_equity: float | None = None
    if equity is not None:
        if pref_equity is not None and _same_ccy(eq_ccy, pref_ccy):
            common_equity = equity - abs(pref_equity)
        else:
            common_equity = equity

    tangible_book_value: float | None = None
    if common_equity is not None:
        gw_deduct = abs(goodwill) if (goodwill is not None and _same_ccy(eq_ccy, gw_ccy)) else 0.0
        int_deduct = abs(intangibles) if (intangibles is not None and _same_ccy(eq_ccy, int_ccy)) else 0.0
        tangible_book_value = common_equity - gw_deduct - int_deduct

    # ADR conversion ratio & multi-class-safe effective share count:
    # SEC CompanyFacts often flattens multi-class `dei:EntityCommonStockSharesOutstanding`
    # into a single share class, so prefer `shares_diluted` for known multi-class issuers
    # or whenever `shares_diluted > 1.05 * shares`.
    norm_ticker = str(ticker or "").strip().upper()
    adr_ratio = ADR_ORDINARY_SHARE_RATIOS.get(norm_ticker, 1.0)
    if shares is not None and shares > 0 and shares_diluted is not None and shares_diluted > 0:
        if norm_ticker in _MULTI_CLASS_US_TICKERS or shares_diluted > 1.05 * shares:
            effective_shares: float | None = shares_diluted
        else:
            effective_shares = shares
    else:
        effective_shares = shares or shares_diluted or shares_basic
    adr_equivalent_shares = (
        round(effective_shares / adr_ratio, 2)
        if (effective_shares is not None and effective_shares > 0 and adr_ratio > 0)
        else None
    )

    bvps = (
        round(common_equity / adr_equivalent_shares, 4)
        if (common_equity is not None and adr_equivalent_shares and adr_equivalent_shares > 0)
        else None
    )
    tbv_per_share = (
        round(tangible_book_value / adr_equivalent_shares, 4)
        if (tangible_book_value is not None and adr_equivalent_shares and adr_equivalent_shares > 0)
        else None
    )

    roe_pct = (
        round((net_inc / common_equity) * 100.0, 2)
        if (net_inc is not None and common_equity is not None and common_equity > 0 and _same_ccy(ni_ccy, eq_ccy))
        else None
    )
    rotce_pct = (
        round((net_inc / tangible_book_value) * 100.0, 2)
        if (
            net_inc is not None
            and tangible_book_value is not None
            and tangible_book_value > 0
            and _same_ccy(ni_ccy, eq_ccy)
        )
        else None
    )

    fcf = (ocf - abs(capex)) if (ocf is not None and capex is not None and _same_ccy(ocf_ccy, capex_ccy)) else None
    sbc_adj_fcf = (fcf - abs(sbc)) if (fcf is not None and sbc is not None and _same_ccy(ocf_ccy, sbc_ccy)) else None
    ebitda = (op_inc + abs(da)) if (op_inc is not None and da is not None and _same_ccy(op_ccy, da_ccy)) else None

    total_debt: float | None = None
    if lt_debt is not None and st_debt is not None and _same_ccy(lt_ccy, st_ccy):
        if lt_tag in ("LongTermDebt", "LongTermDebtAndCapitalLeaseObligations"):
            # Combined debt tags already include current maturities; do not double-count st_debt.
            total_debt = lt_debt
        else:
            total_debt = lt_debt + st_debt
    elif lt_debt is not None:
        total_debt = lt_debt
    elif st_debt is not None:
        total_debt = st_debt

    total_cash_and_mkt: float | None = None
    if cash is not None and mkt_sec is not None and _same_ccy(cash_ccy, mkt_ccy):
        total_cash_and_mkt = cash + mkt_sec
    elif cash is not None:
        total_cash_and_mkt = cash
    elif mkt_sec is not None:
        total_cash_and_mkt = mkt_sec

    debt_ccy = lt_ccy or st_ccy
    liq_ccy = cash_ccy or mkt_ccy
    net_debt = (
        (total_debt - (total_cash_and_mkt or 0.0))
        if (total_debt is not None and _same_ccy(debt_ccy, liq_ccy))
        else None
    )

    # NAREIT FFO proxy = Net Income + Real Estate D&A - Gain (or + Loss) on Real Estate Sales + Impairment
    nareit_ffo_proxy: float | None = None
    if net_inc is not None and re_da is not None and _same_ccy(ni_ccy, re_da_ccy):
        gain_adj = re_gain if (re_gain is not None and _same_ccy(ni_ccy, re_gain_ccy)) else 0.0
        imp_adj = abs(re_impair) if (re_impair is not None and _same_ccy(ni_ccy, re_impair_ccy)) else 0.0
        nareit_ffo_proxy = round(net_inc + abs(re_da) - gain_adj + imp_adj, 2)
    nareit_ffo_per_share = (
        round(nareit_ffo_proxy / adr_equivalent_shares, 4)
        if (nareit_ffo_proxy is not None and adr_equivalent_shares and adr_equivalent_shares > 0)
        else None
    )

    # Price-dependent multiples (strictly guarded to USD reporters so USD close never divides non-USD per-share!)
    valid_close = _safe_float(close_px)
    if valid_close is not None and valid_close <= 0:
        valid_close = None

    market_cap_implied: float | None = None
    p_b: float | None = None
    p_tbv: float | None = None
    enterprise_value: float | None = None
    ev_ebitda: float | None = None
    dividend_yield_pct: float | None = None
    p_ffo: float | None = None
    fcf_yield_pct: float | None = None
    sbc_adj_fcf_yield_pct: float | None = None

    if valid_close is not None and reporting_currency == "USD":
        if adr_equivalent_shares and adr_equivalent_shares > 0:
            market_cap_implied = round(valid_close * adr_equivalent_shares, 2)
        if bvps is not None and bvps > 0 and _same_ccy("USD", eq_ccy):
            p_b = round(valid_close / bvps, 3)
        if tbv_per_share is not None and tbv_per_share > 0 and _same_ccy("USD", eq_ccy):
            p_tbv = round(valid_close / tbv_per_share, 3)
        if market_cap_implied is not None and net_debt is not None and _same_ccy("USD", debt_ccy, liq_ccy):
            pref_add = abs(pref_equity) if (pref_equity is not None and _same_ccy("USD", pref_ccy)) else 0.0
            enterprise_value = round(market_cap_implied + net_debt + pref_add, 2)
            if ebitda is not None and ebitda > 0 and _same_ccy("USD", op_ccy, da_ccy):
                ev_ebitda = round(enterprise_value / ebitda, 2)
        if dps_ttm is not None and dps_ttm >= 0 and _same_ccy("USD", dps_ccy):
            dividend_yield_pct = round(((dps_ttm * adr_ratio) / valid_close) * 100.0, 2)
        elif (
            dividends_paid is not None
            and market_cap_implied
            and market_cap_implied > 0
            and _same_ccy("USD", div_paid_ccy)
        ):
            dividend_yield_pct = round((abs(dividends_paid) / market_cap_implied) * 100.0, 2)
        if nareit_ffo_per_share is not None and nareit_ffo_per_share > 0 and _same_ccy("USD", ni_ccy):
            p_ffo = round(valid_close / nareit_ffo_per_share, 2)
        if market_cap_implied and market_cap_implied > 0:
            if fcf is not None and _same_ccy("USD", ocf_ccy):
                fcf_yield_pct = round((fcf / market_cap_implied) * 100.0, 2)
            if sbc_adj_fcf is not None and _same_ccy("USD", ocf_ccy, sbc_ccy):
                sbc_adj_fcf_yield_pct = round((sbc_adj_fcf / market_cap_implied) * 100.0, 2)

    fcf_margin_pct = (
        round(fcf / revenue * 100.0, 2)
        if (fcf is not None and revenue and revenue > 0 and _same_ccy(ocf_ccy, rev_ccy))
        else None
    )
    opm_pct = (
        round(op_inc / revenue * 100.0, 2)
        if (op_inc is not None and revenue and revenue > 0 and _same_ccy(op_ccy, rev_ccy))
        else None
    )
    net_margin_pct = (
        round(net_inc / revenue * 100.0, 2)
        if (net_inc is not None and revenue and revenue > 0 and _same_ccy(ni_ccy, rev_ccy))
        else None
    )

    return {
        "entity_name": (payload or {}).get("entityName"),
        "primary_taxonomy": primary_taxonomy,
        "reporting_currency": reporting_currency,
        "is_non_usd_reporter": is_non_usd_reporter,
        "metric_currencies": metric_currencies,
        "xbrl_ttm_eps": eps_ttm,
        "xbrl_ttm_eps_source": eps_src,
        "xbrl_ttm_eps_currency": eps_ccy,
        "xbrl_ttm_eps_recomputed": eps_recomputed,
        "xbrl_ttm_eps_reported": eps_reported,
        "revenue": revenue,
        "operating_income": op_inc,
        "net_income": net_inc,
        "share_based_compensation": sbc,
        "ocf": ocf,
        "capex": capex,
        "fcf": fcf,
        "sbc_adjusted_fcf": sbc_adj_fcf,
        "ebitda": ebitda,
        "buybacks": buybacks,
        "dividends_per_share_ttm": dps_ttm,
        "dividends_paid_ttm": dividends_paid,
        "dividend_yield_pct": dividend_yield_pct,
        "stockholders_equity": equity,
        "preferred_stock_equity": pref_equity,
        "common_equity": common_equity,
        "goodwill": goodwill,
        "intangible_assets": intangibles,
        "tangible_book_value": tangible_book_value,
        "bvps": bvps,
        "tbv_per_share": tbv_per_share,
        "p_b": p_b,
        "p_tbv": p_tbv,
        "roe_pct": roe_pct,
        "rotce_pct": rotce_pct,
        "long_term_debt": lt_debt,
        "long_term_debt_tag": lt_tag,
        "short_term_debt": st_debt,
        "short_term_debt_tag": st_tag,
        "total_debt": total_debt,
        "cash": cash,
        "marketable_securities": mkt_sec,
        "total_cash_and_marketable_securities": total_cash_and_mkt,
        "net_debt": net_debt,
        "market_cap_implied": market_cap_implied,
        "enterprise_value": enterprise_value,
        "ev_ebitda": ev_ebitda,
        "real_estate_da": re_da,
        "gain_on_sale_of_real_estate": re_gain,
        "real_estate_impairment": re_impair,
        "nareit_ffo_proxy": nareit_ffo_proxy,
        "nareit_ffo_per_share": nareit_ffo_per_share,
        "p_ffo": p_ffo,
        "accounts_receivable": accounts_rec,
        "inventory": inventory,
        "shares_outstanding": shares,
        "weighted_avg_shares_diluted": shares_diluted,
        "weighted_avg_shares_basic": shares_basic,
        "adr_ratio": adr_ratio,
        "adr_equivalent_shares": adr_equivalent_shares,
        "fcf_margin_pct": fcf_margin_pct,
        "fcf_yield_pct": fcf_yield_pct,
        "sbc_adjusted_fcf_yield_pct": sbc_adj_fcf_yield_pct,
        "opm_pct": opm_pct,
        "net_margin_pct": net_margin_pct,
    }


def _latest_xbrl_accession(payload: dict[str, Any] | None) -> str | None:
    """Find the freshest valid SEC accession number embedded in a CompanyFacts payload."""
    facts = (payload or {}).get("facts") or {}
    best_pair: tuple[str, str] | None = None
    for tax_body in facts.values():
        if not isinstance(tax_body, dict):
            continue
        for tag_body in tax_body.values():
            units = (tag_body or {}).get("units") if isinstance(tag_body, dict) else None
            if not isinstance(units, dict):
                continue
            for rows in units.values():
                if not isinstance(rows, list):
                    continue
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    accn = str(r.get("accn") or "").strip()
                    filed = str(r.get("filed") or "").strip()[:10]
                    if accn and re.fullmatch(r"[A-Za-z0-9._-]+", accn):
                        cand = (filed, accn)
                        if best_pair is None or cand > best_pair:
                            best_pair = cand
    return best_pair[1] if best_pair else None


def _companyfacts_cas_key(cik: int, accession_number: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", str(accession_number).strip()).strip("-")
    if not clean:
        raise ValueError("Invalid accession_number for companyfacts CAS key")
    suffix = clean if clean.startswith("cf-") else f"cf-{clean}"
    return http_transport.sec_accession_key(int(cik), suffix)


def _is_cas_overwrite_conflict(exc: ValueError) -> bool:
    msg = str(exc)
    return "Immutable accession" in msg or "refusing overwrite" in msg


def load_sec_companyfacts_from_cas(
    cik: int,
    *,
    accession_number: str | None = None,
    cas_root: Path | str | None = None,
    as_of: str | _datetime | None = None,
) -> tuple[dict[str, Any], http_transport.AccessionRecord] | tuple[None, None]:
    """Load a verified cached SEC CompanyFacts payload from `AccessionCAS` (offline, PIT-aware)."""
    cutoff: _datetime | None = None
    if as_of is not None:
        cutoff = parse_iso_aware(as_of) if isinstance(as_of, str) else as_of
        if cutoff.tzinfo is None:
            raise ValueError(f"as_of must include explicit timezone: {as_of!r}")

    cas = http_transport.AccessionCAS(cas_root if cas_root is not None else DEFAULT_ACCESSION_CAS_DIR)
    if accession_number:
        rec = cas.get(_companyfacts_cas_key(int(cik), accession_number))
        if rec is None:
            return None, None
        if cutoff is not None and parse_iso_aware(rec.received_at_cst) > cutoff:
            return None, None
        return rec.as_json(), rec
    prefix = f"sec:{int(cik):010d}:cf-"
    matching = [k for k in cas.keys() if k.startswith(prefix)]
    if not matching:
        return None, None
    # Load freshest by timezone-aware instant (`parse_iso_aware`), tie-breaking by accession key.
    best_rec: http_transport.AccessionRecord | None = None
    best_dt: _datetime | None = None
    for key in matching:
        rec = cas.get(key)
        if rec is None:
            continue
        rec_dt = parse_iso_aware(rec.received_at_cst)
        if cutoff is not None and rec_dt > cutoff:
            continue
        if best_rec is None or best_dt is None or (rec_dt, rec.accession_key) > (
            best_dt,
            best_rec.accession_key,
        ):
            best_rec = rec
            best_dt = rec_dt
    return (best_rec.as_json(), best_rec) if best_rec is not None else (None, None)


def fetch_sec_companyfacts_live(
    cik: int,
    *,
    timeout: int = 20,
    cas_root: Path | str | bool | None = None,
    accession_number: str | None = None,
    close_px: float | None = None,
    ticker: str | None = None,
) -> dict[str, Any]:
    """Zero-key SEC EDGAR XBRL multi-metric extractor (`us-gaap`/`dei` + `ifrs-full`) with `AccessionCAS`.

    When `accession_number` matches an immutable entry in `AccessionCAS` (`equity/state/accession_cas/`),
    reuses the verified on-disk payload without network I/O. Otherwise fetches via paced `http.fetch_json`
    and archives the payload immutably into `AccessionCAS` (pass `cas_root=False` to disable archival).
    """
    cik_int = int(cik)
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik_int:010d}.json"
    cas: http_transport.AccessionCAS | None = None
    if cas_root is not False:
        cas = http_transport.AccessionCAS(
            cas_root if isinstance(cas_root, (Path, str)) else DEFAULT_ACCESSION_CAS_DIR
        )

    if cas is not None and accession_number:
        cached_key = _companyfacts_cas_key(cik_int, accession_number)
        cached_rec = cas.get(cached_key)
        if cached_rec is not None:
            extracted = extract_xbrl_companyfacts_metrics(
                cached_rec.as_json(),
                close_px=close_px,
                ticker=ticker,
            )
            return {
                "provider": "sec_edgar_companyfacts_live",
                "cik": cik_int,
                "receipt": cached_rec.as_receipt().as_dict(),
                "accession_key": cached_rec.accession_key,
                "cached_from_cas": True,
                **extracted,
            }

    payload, receipt = http.fetch_json(url, timeout=timeout, retries=2)
    accession_key: str | None = None
    if cas is not None:
        resolved_accn = accession_number or _latest_xbrl_accession(payload) or receipt.source_sha256[:16]
        candidate_key = _companyfacts_cas_key(cik_int, resolved_accn)
        received_cst = parse_iso_aware(receipt.received_at).astimezone(CST).isoformat()
        try:
            rec = cas.put_json(
                candidate_key,
                payload,
                url=url,
                received_at_cst=received_cst,
                metadata={"kind": "companyfacts", "cik": cik_int, "latest_accession": resolved_accn},
            )
            accession_key = rec.accession_key
        except ValueError as exc:
            if not _is_cas_overwrite_conflict(exc):
                raise
            # If SEC refreshed rolling entity metadata under the same latest accession, suffix with digest
            disambiguated = _companyfacts_cas_key(cik_int, f"{resolved_accn}-{receipt.source_sha256[:12]}")
            rec = cas.put_json(
                disambiguated,
                payload,
                url=url,
                received_at_cst=received_cst,
                metadata={"kind": "companyfacts", "cik": cik_int, "latest_accession": resolved_accn},
            )
            accession_key = rec.accession_key

    extracted = extract_xbrl_companyfacts_metrics(payload, close_px=close_px, ticker=ticker)
    return {
        "provider": "sec_edgar_companyfacts_live",
        "cik": cik_int,
        "receipt": receipt.as_dict(),
        "accession_key": accession_key,
        "cached_from_cas": False,
        **extracted,
    }
