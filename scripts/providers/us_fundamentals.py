"""Zero-key US Equities Fundamentals, SEC EDGAR XBRL & Form Priority Provider.

Provides:
  1. `classify_sec_form(title_or_form)`: Classifies SEC EDGAR filing forms into:
       - `noise_filtered` (`424B2`, `424B3`, `424B5`, `FWP`, `S-3ASR`, etc. — e.g. JPM routine
         structured bank notes filtered strictly as ZERO valuation/governance noise!)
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

import json
import math
from pathlib import Path
import re
from typing import Any

from . import http

if __package__ and "." in __package__:
    from .. import equity_annual_evidence
else:
    import equity_annual_evidence

_NOISE_SEC_FORMS: frozenset[str] = frozenset(
    {
        "424B1", "424B2", "424B3", "424B4", "424B5", "424B7", "424B8", "424A",
        "FWP", "S-3ASR", "S-3", "S-8", "EFFECT", "CERT", "CERTNYS", "497", "497K",
        "N-PX", "PX14A6G", "CORRESP", "UPLOAD",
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
      - `"8-K mstr-20261130.htm"` -> `form="8-K", tier="tier1_material", is_noise=False, priority=1`
      - `"6-K f6k_113026.htm"` -> `form="6-K", tier="tier1_material", is_noise=False, priority=1`
      - `"144 xsl144X01/primary_doc.xml"` -> `form="144", tier="tier2_insider", is_noise=False, priority=2`
    """
    raw = str(title_or_form or "").strip()
    upper = re.sub(r"^FORM\s+(?=8-K(?:/A)?(?:$|[\s:;()]))", "", raw.upper())
    if not upper:
        return {"form": "UNKNOWN", "tier": "tier3_other", "priority": 3, "is_noise": False}

    # Handle two-token forms first (SC 13D, SC 13G, SC TO-T, FORM 144, FORM 4)
    m2 = re.match(r"^(SC\s+13[DG](?:/A)?|SC\s+TO-[TC](?:/A)?|FORM\s+144(?:/A)?|FORM\s+4(?:/A)?)\b", upper)
    if m2:
        form = re.sub(r"\s+", " ", m2.group(1)).strip()
    else:
        tok = re.split(r"[\s:;()]+", upper, maxsplit=1)[0]
        form = tok.strip()

    if form in _NOISE_SEC_FORMS or form.startswith("424B"):
        return {"form": form, "tier": "noise_filtered", "priority": 0, "is_noise": True}
    if form in _TIER1_MATERIAL_FORMS:
        return {"form": form, "tier": "tier1_material", "priority": 1, "is_noise": False}
    if form in _TIER2_INSIDER_FORMS:
        return {"form": form, "tier": "tier2_insider", "priority": 2, "is_noise": False}
    return {"form": form, "tier": "tier3_other", "priority": 3, "is_noise": False}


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


def _fact_duration_days(fact: dict[str, Any]) -> int | None:
    """Return exact reporting-period span `(end - start).days` for an XBRL flow fact."""
    start_s = str(fact.get("start") or "")[:10]
    end_s = str(fact.get("end") or "")[:10]
    if len(start_s) != 10 or len(end_s) != 10:
        return None
    try:
        from datetime import date
        return (date.fromisoformat(end_s) - date.fromisoformat(start_s)).days
    except ValueError:
        return None


def _compute_true_ttm_from_xbrl_facts(facts: list[dict[str, Any]]) -> tuple[float | None, str | None]:
    """Compute strict duration-guarded TTM = `FY(10-K) + YTD_curr(10-Q) - YTD_prior(10-Q)` (M1).

    Guards:
      - Annual facts MUST have `330 <= (end - start).days <= 385` (blocks 90-day Q4 facts inside
        10-Ks, such as ABBV `2025-10-01 -> 2025-12-31`, from impersonating full-year FY!).
      - Computes true TTM via `FY + YTD_curr - YTD_prior_year` when post-FY YTD 10-Q pairs exist,
        avoiding naive 4x 10-Q summation that drops Q4!
    """
    if not facts:
        return None, None

    # 1. Strictly full-year annual facts (330..385 days)
    annuals: list[dict[str, Any]] = []
    for f in facts:
        if str(f.get("form") or "").upper() not in ("10-K", "20-F", "40-F"):
            continue
        val = _safe_float(f.get("val"))
        span = _fact_duration_days(f)
        if val is not None and span is not None and 330 <= span <= 385:
            annuals.append(f)

    if not annuals:
        return None, None

    annuals.sort(key=lambda f: (str(f.get("end") or ""), str(f.get("filed") or "")))
    latest_fy = annuals[-1]
    fy_val = float(latest_fy["val"])
    fy_end_str = str(latest_fy.get("end") or "")[:10]

    # 2. Check for true YTD 10-Q facts ending strictly AFTER `fy_end_str` + matched prior-year YTD!
    ytd_facts: list[tuple[str, int, str, float]] = []
    for f in facts:
        if str(f.get("form") or "").upper() not in ("10-Q", "10-Q/A"):
            continue
        val = _safe_float(f.get("val"))
        span = _fact_duration_days(f)
        end_s = str(f.get("end") or "")[:10]
        filed_s = str(f.get("filed") or "")[:10]
        if val is None or span is None or len(end_s) != 10:
            continue
        # YTD spans: Q1 (~80-105d), 6M (~170-195d), 9M (~260-290d)
        if (75 <= span <= 105) or (165 <= span <= 195) or (255 <= span <= 290):
            ytd_facts.append((end_s, span, filed_s, val))

    post_fy = [y for y in ytd_facts if y[0] > fy_end_str]
    if post_fy:
        # Pick the latest post-FY YTD fact (longest span at latest end date, latest filed)
        post_fy.sort(key=lambda y: (y[0], y[1], y[2]))
        curr_end, curr_span, _, curr_val = post_fy[-1]
        try:
            from datetime import date
            curr_d = date.fromisoformat(curr_end)
            prior_matches = []
            for p_end, p_span, p_filed, p_val in ytd_facts:
                p_d = date.fromisoformat(p_end)
                day_gap = (curr_d - p_d).days
                if 350 <= day_gap <= 380 and abs(p_span - curr_span) <= 12:
                    prior_matches.append((p_end, p_filed, p_val))
            if prior_matches:
                prior_matches.sort(key=lambda x: (x[0], x[1]))
                prior_val = prior_matches[-1][2]
                ttm_val = fy_val + curr_val - prior_val
                return round(ttm_val, 4), f"sec_xbrl_fy_ytd_ttm:{curr_end}"
        except ValueError:
            pass

    return round(fy_val, 4), f"sec_xbrl_annual:{fy_end_str}"


def _parse_cik_from_urls(urls: list[str] | None) -> int | None:
    for u in urls or []:
        m = re.search(r"CIK0*(\d+)", str(u), re.IGNORECASE)
        if m:
            return int(m.group(1))
    return None


def load_us_fundamentals_offline(root: Path, *, known_at: str | None = None) -> dict[str, Any]:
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
            "xbrl_ttm_eps": None,
            "xbrl_ttm_pe": None,
            "xbrl_ttm_source": None,
            "filed_annual_eps": filed_eps,
            "filed_annual_pe": filed_pe,
            "filed_annual_source": filing_source,
            "filed_annual_period_end": annual_basis.get("period_end"),
            "filed_annual_received_at": annual_basis.get("captured_at"),
            "preferred_pe": preferred_pe,
            "pe_basis": pe_basis,
            "gaap_distortion": gaap_distortion,
            **dm,
        }

    return {
        "provider": "us_fundamentals_offline",
        "edition_id": sc.get("edition_id"),
        "count": len(records),
        "with_cik": sum(1 for r in records.values() if r["cik"] is not None),
        "with_fwd_pe": sum(1 for r in records.values() if r["fwd_pe_mid"] is not None),
        "with_preferred_pe": sum(1 for r in records.values() if r["preferred_pe"] is not None),
        "gaap_distorted_count": sum(1 for r in records.values() if r["gaap_distortion"]),
        "records": records,
    }


def _latest_xbrl_flow_ttm(facts_root: dict[str, Any], tag_candidates: tuple[tuple[str, str], ...]) -> float | None:
    """Extract duration-guarded FY or `FY + YTD_curr - YTD_prior` TTM for an income/cashflow XBRL tag (M1)."""
    for taxonomy, tag in tag_candidates:
        node = ((facts_root.get(taxonomy) or {}).get(tag) or {}).get("units") or {}
        if not node:
            continue
        unit_key = "USD" if "USD" in node else next(iter(node))
        rows = node.get(unit_key) or []
        ttm_val, _ = _compute_true_ttm_from_xbrl_facts(rows)
        if ttm_val is not None:
            return ttm_val
    return None


def _latest_xbrl_instant(facts_root: dict[str, Any], tag_candidates: tuple[tuple[str, str], ...]) -> float | None:
    """Extract latest balance-sheet instant value for an XBRL tag (us-gaap or ifrs-full)."""
    for taxonomy, tag in tag_candidates:
        node = ((facts_root.get(taxonomy) or {}).get(tag) or {}).get("units") or {}
        if not node:
            continue
        unit_key = "USD" if "USD" in node else ("shares" if "shares" in node else next(iter(node)))
        rows = [r for r in (node.get(unit_key) or []) if isinstance(r.get("val"), (int, float))]
        if rows:
            rows.sort(key=lambda r: (str(r.get("end") or ""), str(r.get("filed") or "")))
            return float(rows[-1]["val"])
    return None


def fetch_sec_companyfacts_live(cik: int, *, timeout: int = 20) -> dict[str, Any]:
    """Optional zero-key live SEC EDGAR XBRL multi-metric extractor (us-gaap + ifrs-full).

    Paced automatically by `providers.http.HostRateLimiter` (`0.25s` on `data.sec.gov`) with
    compliant SEC User-Agent header. NEVER called when `include_live_fetch=False`.
    """
    url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{int(cik):010d}.json"
    payload, receipt = http.fetch_json(url, timeout=timeout, retries=2)
    facts = (payload or {}).get("facts") or {}

    revenue = _latest_xbrl_flow_ttm(
        facts,
        (
            ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax"),
            ("us-gaap", "Revenues"),
            ("us-gaap", "SalesRevenueNet"),
            ("ifrs-full", "Revenue"),
        ),
    )
    op_inc = _latest_xbrl_flow_ttm(
        facts,
        (
            ("us-gaap", "OperatingIncomeLoss"),
            ("ifrs-full", "ProfitLossFromOperatingActivities"),
        ),
    )
    ocf = _latest_xbrl_flow_ttm(
        facts,
        (
            ("us-gaap", "NetCashProvidedByUsedInOperatingActivities"),
            ("ifrs-full", "CashFlowsFromUsedInOperatingActivities"),
        ),
    )
    capex = _latest_xbrl_flow_ttm(
        facts,
        (
            ("us-gaap", "PaymentsToAcquirePropertyPlantAndEquipment"),
            ("ifrs-full", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"),
        ),
    )
    da = _latest_xbrl_flow_ttm(
        facts,
        (
            ("us-gaap", "DepreciationDepletionAndAmortization"),
            ("us-gaap", "DepreciationAndAmortization"),
            ("ifrs-full", "DepreciationAndAmortisationExpense"),
        ),
    )
    buybacks = _latest_xbrl_flow_ttm(
        facts,
        (
            ("us-gaap", "PaymentsForRepurchaseOfCommonStock"),
            ("ifrs-full", "PaymentsToAcquireOrRedeemEntitysShares"),
        ),
    )
    equity = _latest_xbrl_instant(
        facts,
        (
            ("us-gaap", "StockholdersEquity"),
            ("ifrs-full", "Equity"),
        ),
    )
    lt_debt = _latest_xbrl_instant(
        facts,
        (
            ("us-gaap", "LongTermDebtNoncurrent"),
            ("us-gaap", "LongTermDebt"),
            ("ifrs-full", "NoncurrentBorrowings"),
        ),
    )
    cash = _latest_xbrl_instant(
        facts,
        (
            ("us-gaap", "CashAndCashEquivalentsAtCarryingValue"),
            ("ifrs-full", "CashAndCashEquivalents"),
        ),
    )
    shares = _latest_xbrl_instant(
        facts,
        (
            ("dei", "EntityCommonStockSharesOutstanding"),
            ("us-gaap", "CommonStockSharesOutstanding"),
        ),
    )

    fcf = (ocf - abs(capex)) if (ocf is not None and capex is not None) else None
    ebitda = (op_inc + abs(da)) if (op_inc is not None and da is not None) else None
    net_debt = (lt_debt - (cash or 0.0)) if lt_debt is not None else None
    fcf_margin_pct = round(fcf / revenue * 100.0, 2) if (fcf is not None and revenue and revenue > 0) else None
    opm_pct = round(op_inc / revenue * 100.0, 2) if (op_inc is not None and revenue and revenue > 0) else None

    return {
        "provider": "sec_edgar_companyfacts_live",
        "cik": int(cik),
        "entity_name": (payload or {}).get("entityName"),
        "receipt": receipt.as_dict(),
        "revenue": revenue,
        "operating_income": op_inc,
        "ocf": ocf,
        "capex": capex,
        "fcf": fcf,
        "ebitda": ebitda,
        "buybacks": buybacks,
        "stockholders_equity": equity,
        "long_term_debt": lt_debt,
        "cash": cash,
        "net_debt": net_debt,
        "shares_outstanding": shares,
        "fcf_margin_pct": fcf_margin_pct,
        "opm_pct": opm_pct,
    }
