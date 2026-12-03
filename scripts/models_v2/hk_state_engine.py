"""Hong Kong Live Causal State, Liquidity, Policy Calendar & HKEX Disclosure Engine.

Ingests live read-only repository SSOT streams for Hong Kong Equities & Cross-Border HK ETFs:
  1. `market_state.json` (`markets.hk_stock`, `rates_fx_chain`, `ah_premium_radar`, `policy_radars.hk_stock`)
  2. `gold/data_snapshot.json` (Gold Tier-0 Red-Light Lock + US credit/SRF/TGA/MOVE/VIX)
  3. `klines/core.json` (5 HK indices + FX/Rates/Regional EM proxies)
  4. `sector_challenger_inputs/` (600d 1M HIBOR) + `market_observations.json` (12 Hang Seng sectors)
  5. `equity_funding_study.json` & `equity_funding_inputs/` (1,000d HKMA Aggregate Balance)
  6. `policy_calendar.json` (12/04 HSTECH 30->50, 12/11 Biotech, 12/07 Part 851, 11/30 MSCI, etc.)
  7. `edition_inventory/<edition>/` + `non_equity_hk_nav/` + `etf_universe.json` (all 35 HK ETFs,
     capturing all 19 onshore live discounts -0.62%..-1.94% + 03152/02840/03081 NAVs)
  8. Hong Kong Exchange disclosures (`key.startswith("hk-stock:")`) in
     `edition_disclosures/<edition>/`, including pending dividend decisions, share-capital notices,
     and explicitly identified buybacks.
  9. Hard-block delisted ticker guard for `00011.HK`

Strictly read-only on `gold/*` and `equity/state/*`; zero third-party dependencies.
"""

from __future__ import annotations

from datetime import date
import json
import math
from pathlib import Path
import re
from typing import Any

if "." in __package__:
    from ..gir_core.gold_authorization import gold_buy_authorized
    from ..gir_core.events import (
        NON_DIRECTIONAL_STATES, event_record_error, news_status, policy_news, scheduled_events, require_nonhistorical_override,
        visible_disclosures,
    )
else:
    from gir_core.gold_authorization import gold_buy_authorized
    from gir_core.events import (
        NON_DIRECTIONAL_STATES, event_record_error, news_status, policy_news, scheduled_events, require_nonhistorical_override,
        visible_disclosures,
    )
from .hk_factor_graph import (
    DELISTED_BLOCKED_TICKERS,
    GOLD_HARD_LOCK_ETFS,
    HK_ALL_NODES,
    HK_ETF_PROFILES,
    HK_EXCLUDED_SHARED_NODES,
    HK_RINGS,
    HK_STOCK_OVERRIDES,
    is_delisted_blocked,
    normalize_hk_ticker,
    saturate_intensity,
    time_decay,
)
from .news_liquidity_engine import (
    classify_single_news_item as _classify_shared_news_item,
    extract_liquidity_and_spillover_signals as _extract_shared_liquidity_signals,
    load_equity_model_shard,
    visible_etf_premium,
)
from .etf_inventory_helper import load_enriched_etf_inventory
if __package__ and "." in __package__:
    from ..providers.non_us_fundamentals import load_challenger_history_cache
    from ..providers.hk_fundamentals import (
        load_hk_fundamentals_offline,
        read_cas_latest,
    )
else:  # pragma: no cover - script-dir top-level import
    from providers.non_us_fundamentals import load_challenger_history_cache
    from providers.hk_fundamentals import (
        load_hk_fundamentals_offline,
        read_cas_latest,
    )

_EARNINGS_CLIFF_DAMPENED_BUYBACK: frozenset[str] = frozenset({"09992.HK"})


def _safe_float(raw: Any) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        return float(raw) if math.isfinite(raw) else None
    s = str(raw).strip()
    if not s:
        return None
    # L2: Support accounting negative parentheses e.g. "(3.92)" -> -3.92
    neg_paren = bool(re.match(r"^\(\s*\d+(?:,\d+)*(?:\.\d+)?\s*%?\s*\)$", s))
    m = re.search(r"([+\-]?\d+(?:\.\d+)?)", s.replace(",", ""))
    if not m:
        return None
    try:
        v = float(m.group(1))
        if not math.isfinite(v):
            return None
        return -abs(v) if neg_paren else v
    except ValueError:
        return None


def _sanitize_reader_text(text: str) -> str:
    """H5: Scrub internal jargon (`Tier 0`, `vol_only`, raw radar slugs) from reader-facing strings."""
    if not text:
        return ""
    out = re.sub(r"\bTier\s*0\b", "红灯防守期", text, flags=re.IGNORECASE)
    out = re.sub(r"\bTier\s*[1-3]\b", "常规观察档", out, flags=re.IGNORECASE)
    out = re.sub(r"\(\s*vol_only(?:=True)?\s*\)", "（仅放大双向波动，不预设涨跌方向）", out, flags=re.IGNORECASE)
    out = re.sub(r"\bvol_only(?:=True)?\b", "仅放大双向波动（不预设涨跌方向）", out, flags=re.IGNORECASE)
    return out


def _format_geo_radar_zh(raw_flag: str) -> str:
    """H5: Translate raw `cross_border_geopolitics` radar slug into plain investor Chinese."""
    low = str(raw_flag or "").lower()
    parts: list[str] = []
    if "301" in low or "ustr" in low:
        parts.append("美方涉港301关税与贸易审查")
    if "part851" in low or "851" in low:
        parts.append("美财政部对外投资限制规则(12/07公众意见截止)")
    if "bis" in low or "apex" in low or "entity" in low:
        parts.append("美商务部实体清单与出口管制审查")
    if not parts:
        return "跨境地缘与监管政策处于红灯高压警示状态"
    return "红灯高压警戒：" + "、".join(parts)


def _parse_iso_date(raw: Any, fallback: date) -> date:
    if not raw:
        return fallback
    txt = str(raw).strip()[:10]
    try:
        return date.fromisoformat(txt)
    except ValueError:
        return fallback


def _series_return_pct(series: dict[str, Any], kid: str, lookback: int) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    closes = [
        float(b[4])
        for b in bars
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 0
    ]
    if len(closes) <= lookback:
        return None
    base, last = closes[-(lookback + 1)], closes[-1]
    return (last / base - 1.0) * 100.0 if base > 0 else None


def _series_last(series: dict[str, Any], kid: str) -> float | None:
    bars = (series.get(kid) or {}).get("bars") or []
    for b in reversed(bars):
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)):
            return float(b[4])
    return None


def check_delisted_guard(
    ticker: str,
    market_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Hard-block check enforcing delisted ticker prohibition (`00011.HK`)."""
    norm = normalize_hk_ticker(ticker)
    extra = ((market_state or {}).get("markets") or {}).get("hk_stock", {}).get("delisted_blocked_tickers") or []
    blocked = is_delisted_blocked(norm, extra)
    return {
        "ticker": norm,
        "blocked": blocked,
        "reason_zh": f"{norm} 处于港股退市硬拦截清单，禁止估值输出与任何买入操作" if blocked else "",
    }


def load_hsahp_503d_stats(state_dir: Path, core_klines: dict[str, Any], cutoff: str | None = None,
                        calendar_overrides=None) -> dict[str, Any]:
    """Compute exact 503-day HSAHP parity mean, std, z-score & percentile from stitched history."""
    history = load_challenger_history_cache(
        state_dir.parent.parent, ("idx_HSAHP",), min_year=2016, known_at=cutoff, calendar_overrides=calendar_overrides,
    )
    pts = {day: value for day, value in history.get("idx_HSAHP", ()) if value > 50}
    for b in ((core_klines.get("series") or {}).get("idx_HSAHP") or {}).get("bars") or []:
        if isinstance(b, list) and len(b) >= 5 and isinstance(b[4], (int, float)) and b[4] > 50:
            pts[str(b[0])] = float(b[4])
    ordered = [v for _, v in sorted(pts.items())]
    if len(ordered) < 20:
        return {"n_days": len(ordered), "last": ordered[-1] if ordered else None, "mean": None, "std": None, "z_score": None, "pctile": None}
    n = len(ordered)
    last_v = ordered[-1]
    mean_v = sum(ordered) / n
    var_v = sum((x - mean_v) ** 2 for x in ordered) / max(1, n - 1)
    std_v = math.sqrt(max(1e-6, var_v))
    z = (last_v - mean_v) / std_v
    pctile = 100.0 * sum(1 for x in ordered if x <= last_v) / n
    return {
        "n_days": n,
        "last": round(last_v, 2),
        "mean": round(mean_v, 2),
        "std": round(std_v, 2),
        "min": round(min(ordered), 2),
        "max": round(max(ordered), 2),
        "z_score": round(z, 3),
        "pctile": round(pctile, 1),
    }


def _hk_dividend_title_status(title: str) -> str | None:
    for clause in re.split(r"[。；;]", title):
        if not re.search(r"股息|股利|派息|分[紅红]", clause):
            continue
        if re.search(
            r"董事[會会](?:(?:[決决][議议]案|[會会][議议])(?:[的之])?)?(?:召[開开])?(?:日期|通告)"
            r"|(?:[須须](?:待|由|[經经]|[獲获])?|[尚有]待|待).{0,22}(?:批准|[審审][議议])"
            r"|[尚仍]未(?:[決决]定|批准|通[過过])",
            clause,
        ):
            return "dividend_decision_pending"
        proposal = re.search(r"(?:建[議议]|[擬拟]).{0,18}(?:宣派|派[發发]|派付|分派)", clause)
        shareholders_approved = re.search(r"股[東东](?:周年)?大[會会](?:已|正式)?(?:批准|通[過过])", clause)
        if proposal and not shareholders_approved:
            return "dividend_decision_pending"
        if re.search(
            r"(?:(?:不(?:[會会]|予|再)?|未(?:有)?)(?:就.{1,26})?(?:宣派|派[發发]|派付|分派)|取消|撤回)"
            r".{0,14}(?:股息|股利|派息|分[紅红])",
            clause,
        ):
            return "dividend_no_distribution"
    return None


def extract_hk_disclosure_shocks(
    disclosures_payload: dict[str, Any] | None,
    as_of_date: date,
    *,
    extra_blocked: list[str] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Parse ALL live HKEX filings (`key.startswith("hk-stock:")`) with negative-first guards.

    Captures:
      - Negative/governance events FIRST: profit warnings (`盈利警告`), discounted placements (`配售新股`),
        trading halts (`短暫停牌`), regulatory inquiries, auditor changes (`變更會計師事務所`).
      - Positive/fundamental catalysts: NDA acceptance (`藥品上市許可申請獲受理`), maiden/interim cash
        dividends (`現金股息`/`中期股息`/`利潤分配`), ESOP transfers (`非交易過戶完成`), and Next Day
        Disclosure Return buybacks identified by the exchange title tag `[股份購回]`.
      - Dividend decision dates and unlabelled Next Day Disclosure Returns are kept for review.
      - Routine notices (`董事名單`/`公司人員`/`海外監管公告`) are audited in `parsed_log` with zero
        valuation distortion so ALL 16/16 live HKEX filing stocks are cleanly tracked.
    """
    if not disclosures_payload:
        return {}, [], {}

    stock_shocks: dict[str, list[dict[str, Any]]] = {}
    parsed_log: list[dict[str, Any]] = []
    by_stock: dict[str, list[dict[str, Any]]] = {}

    for row in disclosures_payload.get("rows") or []:
        key = str(row.get("key") or "")
        if not key.startswith("hk-stock:"):
            continue
        ticker = normalize_hk_ticker(key)
        if is_delisted_blocked(ticker, extra_blocked):
            continue
        docs = row.get("documents") or []
        if not docs:
            continue

        for doc in docs:
            title = str(doc.get("title") or doc.get("headline") or "").strip()
            if not title:
                continue
            doc_date = _parse_iso_date(
                doc.get("at") or doc.get("published_at") or doc.get("date"),
                as_of_date,
            )
            age_days = float((as_of_date - doc_date).days)
            if not 0.0 <= age_days <= 30.0:
                continue

            category = "routine_notice"
            node_id: str | None = None
            intensity = 0.0
            haircut = 0.0
            reason = f"港交所披露：{title}"
            secondary: tuple[str, float] | None = None

            # 1. Negative / Governance / Dilution checked FIRST
            if re.search(r"立案調查|調查|清盤|非標準審計|保留意見|停牌", title):
                category = "governance_alert"
                node_id, intensity, haircut = "COMPANY_GOVERNANCE_HAIRCUT", 1.30, 6.0
            elif re.search(r"盈利警告|盈警|虧損擴大|由盈轉虧", title):
                category = "profit_warning"
                node_id, intensity, haircut = "COMPANY_EARNINGS_PEAD", -1.10, 0.0
            elif re.search(r"配售新股|先舊後新|折讓配售|供股", title):
                category = "dilutive_placement"
                node_id, intensity, haircut = "HK_BUYBACK_CANCELLATION_WAVE", -1.10, 2.5
            elif re.search(r"變更會計師事務所|更換核數師|核數師辭任", title):
                category = "auditor_change"
                # Routine Big-4 state-bank rotation vs private-company auditor resignation
                is_soe_bank = ticker in ("00939.HK", "01398.HK", "03968.HK", "00857.HK", "00883.HK", "01088.HK")
                node_id = "COMPANY_GOVERNANCE_HAIRCUT"
                intensity = 0.20 if is_soe_bank else 0.75
                haircut = 0.0 if is_soe_bank else 3.0
                reason = f"港交所公告（{'国有大行常规轮换关注' if is_soe_bank else '核数师变更警戒'}）：{title}"

            # 2. High-Conviction Fundamental & Shareholder Return Catalysts
            elif re.search(r"藥品上市許可申請獲受理|上市許可申請獲受理|新藥.*獲批|臨床試驗.*批准|NDA", title):
                category = "nda_catalyst"
                node_id, intensity = "COMPANY_CAPACITY_NDA_ORDER", 0.95
                secondary = ("HK_BIOTECH_18A_BD_LICENSING", 0.70)
                reason = f"港交所重磅研发催化：{title}"
            elif dividend_status := _hk_dividend_title_status(title):
                category = dividend_status
                if dividend_status == "dividend_decision_pending":
                    reason = f"港交所披露股息审议或建议，等待决定生效：{title}"
                else:
                    reason = f"港交所披露不派发或撤回股息：{title}"
            elif re.search(r"首次.*現金股息|特別股息", title):
                category = "maiden_or_special_dividend"
                node_id, intensity = "COMPANY_DIVIDEND_BUYBACK", 0.90
                reason = f"港交所现金股息重磅催化：{title}"
            elif re.search(r"中期股息|末期股息|利潤分配方案|派發股息", title):
                category = "dividend_update"
                node_id, intensity = "COMPANY_DIVIDEND_BUYBACK", 0.75
                reason = f"港交所分红派息落地：{title}"
            elif re.search(r"員工持股.*非交易過戶完成|激勵計劃.*完成", title):
                category = "esop_completion"
                node_id, intensity = "COMPANY_DIVIDEND_BUYBACK", 0.55
                reason = f"港交所员工持股过户落地：{title}"
            elif re.search(r"盈利預喜|盈喜|扭虧為盈", title):
                category = "profit_alert_positive"
                node_id, intensity = "COMPANY_EARNINGS_PEAD", 0.90
            elif "翌日披露報表" in title:
                if title.endswith("[股份購回]"):
                    category = "next_day_disclosure_buyback"
                    node_id = "HK_BUYBACK_CANCELLATION_WAVE"
                    intensity = 0.40 if ticker in _EARNINGS_CLIFF_DAMPENED_BUYBACK else 0.75
                    reason = f"港交所翌日披露报表[股份购回]{'（受盈利断崖阻尼）' if ticker in _EARNINGS_CLIFF_DAMPENED_BUYBACK else ''}：{title}"
                else:
                    category = "share_capital_change_unverified"
                    reason = f"港交所翌日披露报表，股本变动或股份购回待核正文：{title}"
            elif re.search(r"董事名單|公司人員|董事會會議決議|臨時股東會|章程|持有人會議|海外監管公告|英文版面", title):
                category = "routine_notice"

            entry_meta = {
                "ticker": ticker,
                "date": doc_date.isoformat(),
                "at": doc.get("at") or doc_date.isoformat(),
                "title": title,
                "category": category,
                "node_id": node_id,
                "intensity": 0.0,
                "haircut_pct": 0.0,
                "url": doc.get("url") or "",
            }

            if node_id and (abs(intensity) > 0.0 or haircut > 0.0) and node_id in HK_ALL_NODES:
                node = HK_ALL_NODES[node_id]
                decay = time_decay(age_days, node.half_life_days)
                eff_i = round(intensity * decay, 3)
                eff_h = round(haircut * decay, 2)
                entry_meta["intensity"] = eff_i
                entry_meta["haircut_pct"] = eff_h
                shock_entry = {
                    "node_id": node_id,
                    "intensity": eff_i,
                    "label_zh": title[:38],
                    "reason_zh": reason,
                    "haircut_pct": eff_h,
                    "source_id": f"hkex:{ticker}:{doc_date.isoformat()}",
                    "category": category,
                    "date": doc_date.isoformat(),
                    "url": doc.get("url") or "",
                }
                # H2: Deduplicate same-(ticker, date, node_id, category) filings by max |intensity| (e.g. 06030!)
                dedup_key = (ticker, doc_date.isoformat(), node_id, category)
                existing_list = stock_shocks.setdefault(ticker, [])
                replaced = False
                for idx_ex, ex in enumerate(existing_list):
                    if (ticker, ex.get("date"), ex.get("node_id"), ex.get("category")) == dedup_key:
                        if abs(eff_i) > abs(float(ex.get("intensity") or 0.0)):
                            existing_list[idx_ex] = shock_entry
                        existing_list[idx_ex]["haircut_pct"] = max(float(existing_list[idx_ex].get("haircut_pct") or 0.0), eff_h)
                        replaced = True
                        break
                if not replaced:
                    existing_list.append(shock_entry)

                if secondary:
                    sec_nid, sec_i = secondary
                    sec_node = HK_ALL_NODES.get(sec_nid)
                    if sec_node:
                        sec_decay = time_decay(age_days, sec_node.half_life_days)
                        sec_eff = round(sec_i * sec_decay, 3)
                        sec_key = (ticker, doc_date.isoformat(), sec_nid, category)
                        if not any((ticker, ex.get("date"), ex.get("node_id"), ex.get("category")) == sec_key for ex in existing_list):
                            existing_list.append(
                                {
                                    "node_id": sec_nid,
                                    "intensity": sec_eff,
                                    "label_zh": title[:38],
                                    "reason_zh": reason,
                                    "haircut_pct": 0.0,
                                    "source_id": f"hkex:{ticker}:{doc_date.isoformat()}:sec",
                                    "category": category,
                                    "date": doc_date.isoformat(),
                                    "url": doc.get("url") or "",
                                }
                            )

            by_stock.setdefault(ticker, []).append(entry_meta)
            parsed_log.append(entry_meta)

    return stock_shocks, parsed_log, by_stock


def extract_hk_etf_inventory(
    inventory_payload: dict[str, Any] | None,
    etf_universe: list[dict[str, Any]],
    non_equity_hk_navs: dict[str, dict[str, Any]],
    *,
    gold_locked: bool,
    as_of_date: date | None = None,
    cutoff: str | None = None,
    calendar_overrides=None,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Extract live close, NAV, discount/premium & fees for ALL 35 HK ETFs across all 3 channels."""
    inv_by_code: dict[str, dict[str, Any]] = {}
    for row in (inventory_payload or {}).get("rows") or []:
        c = str(row.get("code") or "").strip()
        if c:
            inv_by_code[c] = row

    etf_shocks: dict[str, list[dict[str, Any]]] = {}
    etf_meta: dict[str, dict[str, Any]] = {}
    fallback_day = as_of_date.isoformat() if as_of_date else ""

    for e in etf_universe:
        code = str(e.get("ticker") or e.get("code") or "").strip()
        if code not in HK_ETF_PROFILES:
            continue
        prof = HK_ETF_PROFILES[code]
        inv = inv_by_code.get(code) or {}
        close_px = _safe_float(inv.get("close"))
        close_day = str(inv.get("day") or inv.get("close_date") or fallback_day)[:10]
        nav_val = _safe_float(inv.get("nav"))
        premium = visible_etf_premium(inv, e, cutoff, calendar_overrides)
        dev_pct = premium["premium_pct"] if premium else None
        nav_source = "edition_inventory" if nav_val is not None else "missing"
        if premium:
            close_px, nav_val = premium["close"], premium["nav"]
            nav_source = premium["basis"]

        # C3: Guard stale `non_equity_hk_nav` dates (`03081` 11/26 & `02840` 11/27 vs 11/30 close)!
        # Never compute cross-date premium/discount when NAV observation date != close date!
        ne_nav = non_equity_hk_navs.get(code)
        if nav_val is None and ne_nav and ne_nav.get("nav") is not None:
            nav_val = float(ne_nav["nav"])
            nav_day = str(ne_nav.get("nav_date") or "")[:10]
            if nav_day and close_day and nav_day != close_day:
                dev_pct = None
                nav_source = f"stale_nav({nav_day})"
            else:
                nav_source = f"non_equity_hk_nav({nav_day or 'latest'})"

        raw_fee = _safe_float(inv.get("fee"))
        if raw_fee is None:
            raw_fee = _safe_float(e.get("fee_total_pct") or e.get("fee"))
        ter_pct = float(prof.get("ter_pct") or raw_fee or 0.50)
        look_through_ter_pct = float(prof.get("look_through_ter_pct") or ter_pct)
        ac = str(prof["asset_class"])
        ch = str(prof["channel"])
        is_gold_locked = bool(gold_locked and (ac == "gold" or code in GOLD_HARD_LOCK_ETFS))

        etf_meta[code] = {
            "code": code,
            "name": str(e.get("name") or inv.get("name") or code),
            "channel": ch,
            "asset_class": ac,
            "region": str(prof["region"]),
            "style": str(prof["style"]),
            "close": round(close_px, 4) if close_px is not None else None,
            "nav": round(nav_val, 4) if nav_val is not None else None,
            "nav_source": nav_source,
            "deviation_pct": round(dev_pct, 2) if dev_pct is not None else None,
            "premium_input_evidence": premium["evidence"] if premium else None,
            "fee_pct": ter_pct,
            "look_through_ter_pct": look_through_ter_pct,
            "feeder_target": prof.get("feeder_target"),
            "gold_locked": is_gold_locked,
            "premium_status": str(e.get("premium_status") or "").lower() or None,
        }

        # C3: Gate `ETF_QDII_PREMIUM_HALT` on onshore Connect/QDII (>=2.0%) or confirmed same-day offshore dislocation (>=3.0%)!
        is_onshore_channel = ch in ("境内QDII", "境内非QDII港股通")
        prem_threshold = 2.0 if is_onshore_channel else 3.0
        if dev_pct is not None and dev_pct >= prem_threshold:
            prem_i = min(1.8, (dev_pct - 1.5) / 4.0)
            etf_shocks.setdefault(code, []).append(
                {
                    "node_id": "ETF_QDII_PREMIUM_HALT",
                    "intensity": round(prem_i, 3),
                    "label_zh": f"场内溢价 +{dev_pct:.2f}%",
                    "reason_zh": f"二级市场较参考净值溢价 +{dev_pct:.2f}%，存在溢价回落磨损与临停风险",
                    "haircut_pct": round(min(15.0, dev_pct), 2),
                }
            )
    return etf_shocks, etf_meta


def _extract_hk_quant_signals(
    market_state: dict[str, Any],
    gold_snapshot: dict[str, Any],
    core_klines: dict[str, Any],
    hk_fundamentals: dict[str, Any],
    hsahp_stats: dict[str, Any],
    buyback_filing_count: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Extract quantitative HK LERS, HIBOR/SOFR, Southbound, Short-Sell, ADT, EM & AH signals."""
    shocks: list[dict[str, Any]] = []
    hk = (market_state.get("markets") or {}).get("hk_stock") or {}
    rates_fx = (market_state.get("cross_market_linkages") or {}).get("rates_fx_chain") or {}
    policy_hk = (market_state.get("policy_radars") or {}).get("hk_stock") or {}
    series = core_klines.get("series") or {}

    def _emit(
        node_id: str,
        intensity: float,
        source_id: str,
        title_zh: str,
        detail_zh: str,
        dedup_bucket: str,
        *,
        vol_only: bool = False,
    ) -> None:
        if abs(intensity) < 0.04:
            return
        shocks.append(
            {
                "node_id": node_id,
                "intensity": round(intensity, 3),
                "source_type": "quant_hk_micro",
                "source_id": source_id,
                "title_zh": title_zh,
                "detail_zh": detail_zh,
                "dedup_bucket": dedup_bucket,
                "age_days": 0.0,
                "vol_only": vol_only,
            }
        )

    # 1. HK_LERS_AGG_BAL_VALVE (USD/HKD + HKMA Agg Balance + T+1/T+2 forecasts + 400亿 brake!)
    usd_hkd = _safe_float(rates_fx.get("usd_hkd")) or _series_last(series, "fx_USDHKD") or 7.8297
    agg_bal = _safe_float(rates_fx.get("hkma_agg_bal_hkd_100m")) or 561.72
    forecasts = rates_fx.get("hkma_aggregate_balance_forecasts_hkd_100m") or []
    min_forecast = min([float(x) for x in forecasts if _safe_float(x) is not None], default=agg_bal)
    eff_agg_bal = min(agg_bal, min_forecast)

    # Exact LERS surcharge formula (§6A)
    delta_lers_pct = max(0.0, usd_hkd - 7.81) * 8.0 + max(0.0, (600.0 - agg_bal) / 600.0) * 0.40
    us10y = _safe_float(rates_fx.get("us10y_pct")) or _series_last(series, "rate_US10Y") or 4.94
    r_usd_eff_pct = us10y + delta_lers_pct

    lers_i = 0.0
    if usd_hkd >= 7.815:
        lers_i += min(0.85, (usd_hkd - 7.815) / 0.035 * 0.85)
    elif usd_hkd <= 7.765:
        lers_i -= min(0.80, (7.765 - usd_hkd) / 0.015 * 0.70)
    if eff_agg_bal < 600.0:
        lers_i += min(0.65, (600.0 - eff_agg_bal) / 300.0 * 0.55)
        if eff_agg_bal < 400.0:
            lers_i += min(0.80, (400.0 - eff_agg_bal) / 150.0 * 0.80)  # nonlinear crisis cliff!
    elif eff_agg_bal > 1000.0:
        lers_i -= min(0.40, (eff_agg_bal - 1000.0) / 1500.0)
    _emit(
        "HK_LERS_AGG_BAL_VALVE",
        max(-1.4, min(1.8, lers_i)),
        "quant:hk_lers_valve",
        f"港汇 {usd_hkd:.4f} / HKMA总结余 {agg_bal:.2f}亿(预测{min_forecast:.2f}亿)",
        f"联汇抽水附加成本 +{delta_lers_pct:.2f}%（400亿危机熔断线监控）",
        "hk_lers",
    )

    # 2. HK_HIBOR_SOFR_CARRY (600d 1M HIBOR level, 5d spike in bp & SOFR-HIBOR carry!)
    hibor_series = (hk_fundamentals.get("rate_series") or {}).get("hibor_fixing_1m") or []
    hibor_1m = _safe_float(rates_fx.get("hibor_1m_pct")) or (hibor_series[-1][1] if hibor_series else 3.27441)
    hibor_3m = _safe_float(rates_fx.get("hibor_3m_pct")) or 3.462
    sofr = _safe_float(rates_fx.get("sofr_pct")) or 3.98
    carry_bp = _safe_float(rates_fx.get("sofr_hibor1m_carry_bp"))
    if carry_bp is None:
        carry_bp = round((sofr - hibor_1m) * 100.0, 2)
    hibor_5d_bp = None
    hibor_600d_pctile = None
    if len(hibor_series) >= 6:
        hibor_5d_bp = round((hibor_series[-1][1] - hibor_series[-6][1]) * 100.0, 2)
        vals = [x[1] for x in hibor_series]
        hibor_600d_pctile = round(100.0 * sum(1 for x in vals if x <= hibor_1m) / len(vals), 1)

    hibor_i = 0.0
    if hibor_5d_bp is not None and abs(hibor_5d_bp) >= 10.0:
        hibor_i += max(-0.65, min(0.80, hibor_5d_bp / 60.0))
    if carry_bp >= 40.0:
        hibor_i += min(0.55, (carry_bp - 30.0) / 140.0)
    if hibor_1m >= 3.5:
        hibor_i += min(0.35, (hibor_1m - 3.5) / 1.5)
    _emit(
        "HK_HIBOR_SOFR_CARRY",
        max(-1.0, min(1.5, hibor_i)),
        "quant:hk_hibor_carry",
        f"1M HIBOR {hibor_1m:.3f}%（5日{hibor_5d_bp or 0.0:+.1f}bp）/ SOFR利差 {carry_bp:+.1f}bp",
        f"3M HIBOR {hibor_3m:.3f}%，600日分位 {hibor_600d_pctile or 50.0:.0f}%，影响本地地产/房托与港银息差",
        "hk_hibor",
    )

    # 3. HK_SOUTHBOUND_FLOW_TAX_ARB (Southbound net flow + CN10Y asset scarcity + dividend tax cut toggle)
    sb_daily_b = _safe_float(hk.get("southbound_daily_hkd_b")) or 0.0
    sb_yi = round(sb_daily_b * 10.0, 2)
    cgb10y = _safe_float(rates_fx.get("cgb10y_pct")) or _series_last(series, "rate_CN10Y") or 1.584
    div_tax_cut = bool(hk_fundamentals.get("dividend_tax_cut_enacted"))

    sb_i = max(-0.8, min(0.95, sb_daily_b / 8.0))
    if cgb10y <= 1.85:
        sb_i += min(0.35, (1.95 - cgb10y) / 1.0)
    if div_tax_cut:
        sb_i += 1.80
    _emit(
        "HK_SOUTHBOUND_FLOW_TAX_ARB",
        max(-1.2, min(1.8, sb_i)),
        "quant:hk_southbound",
        f"港股通南向净流入 {sb_yi:+.2f}亿港元（CN10Y {cgb10y:.3f}%）",
        f"红利税减免落地={'是' if div_tax_cut else '否（红筹28%/H股20%现行口径）'}",
        "hk_southbound",
    )

    # 4. HK_FOREIGN_LO_HF_EM_ROTATION (20d HSI relative return vs KR/IN/JP/TW EM substitution)
    hsi_20d = _series_return_pct(series, "idx_hkHSI", 20)
    peers = [
        _series_return_pct(series, kid, 20)
        for kid in ("idx_KS11", "idx_NSEI", "idx_N225", "idx_TWII")
    ]
    valid_peers = [p for p in peers if p is not None]
    em_rel_20d = round(hsi_20d - (sum(valid_peers) / len(valid_peers)), 2) if (hsi_20d is not None and valid_peers) else None
    if em_rel_20d is not None and abs(em_rel_20d) >= 2.0:
        _emit(
            "HK_FOREIGN_LO_HF_EM_ROTATION",
            max(-1.0, min(1.0, em_rel_20d / 9.0)),
            "quant:hk_em_rotation",
            f"恒指近20日相对日韩印台EM偏离 {em_rel_20d:+.2f}%",
            f"恒指20日 {hsi_20d:+.2f}% vs 亚太EM均值 {sum(valid_peers)/len(valid_peers):+.2f}%，映射外资仓位轮动",
            "hk_em_rot",
        )

    # 5. HK_SHORT_SELL_SQUEEZE_DYN (short ratio >= 19% bear overhang vs >=22% + 5d > 4% squeeze flip!)
    short_ratio = _safe_float(hk.get("short_sell_ratio_pct"))
    hsi_5d = _series_return_pct(series, "idx_hkHSI", 5) or 0.0
    hstech_5d = _series_return_pct(series, "idx_hkHSTECH", 5) or 0.0
    if short_ratio is not None:
        if short_ratio >= 22.0 and max(hsi_5d, hstech_5d) > 4.0:
            # Regime flip: crowded short-covering squeeze (negative stress = bullish right-tail!)
            short_i = -min(1.1, (short_ratio - 18.0) / 8.0)
            s_desc = "空头拥挤叠加5日急涨>4%，触发反向逼空回补体制切换"
        elif short_ratio >= 18.0:
            short_i = min(1.1, (short_ratio - 15.5) / 6.5)
            s_desc = "主板卖空占比处高位警戒带，压制短线漂移并放大双边波动"
        elif short_ratio <= 13.0:
            short_i = -0.25
            s_desc = "主板卖空占比回落至低位，空头压制温和"
        else:
            short_i = 0.0
            s_desc = "主板卖空占比处常规区间"
        _emit(
            "HK_SHORT_SELL_SQUEEZE_DYN",
            short_i,
            "quant:hk_short_sell",
            f"港交所主板卖空占比 {short_ratio:.1f}%（恒科5日 {hstech_5d:+.2f}%）",
            s_desc,
            "hk_short",
        )

    # 6. HK_HKEX_ADT_IPO_VELOCITY (C4: turnover_hkd_b is Billion HKD -> *10 = 亿港元!)
    adt_b = _safe_float(hk.get("turnover_hkd_b"))
    adt_yi = round(adt_b * 10.0, 1) if adt_b is not None else None
    if adt_b is not None and adt_yi is not None:
        adt_i = max(-0.7, min(1.1, (adt_b - 180.0) / 140.0))
        _emit(
            "HK_HKEX_ADT_IPO_VELOCITY",
            adt_i,
            "quant:hkex_adt",
            f"港交所主板成交额 {adt_yi:,.1f}亿港元",
            "高成交额直接增厚港交所(00388)与中资券商交易费并支撑IPO承接",
            "hkex_adt",
        )

    # 7. HK_AH_PARITY_MEAN_REVERSION (stitched 503d HSAHP z-score!)
    hsahp_z = hsahp_stats.get("z_score")
    hsahp_last = hsahp_stats.get("last") or _safe_float(hk.get("hsahp_index"))
    if hsahp_z is not None and abs(hsahp_z) >= 0.4:
        # High HSAHP (+1.6 sigma) -> H-shares deeply discounted vs A -> bullish H-share catch-up!
        ah_i = max(-1.1, min(1.1, hsahp_z * 0.48))
        _emit(
            "HK_AH_PARITY_MEAN_REVERSION",
            ah_i,
            "quant:hsahp_503d_zscore",
            f"恒生AH溢价 {hsahp_last:.2f}（503日Z={hsahp_z:+.2f}σ，{hsahp_stats.get('pctile')}%分位）",
            "H股深度折价增强深折H股均值回归引力，但对倒挂标的(03750/02359/03968)具反向拖累",
            "hk_ah_parity",
        )

    # 8. HK_CN_SOE_DIVIDEND_ANCHOR (CN10Y <= 1.85% drives IFRS9 FVOCI bid into HK SOE div)
    if cgb10y <= 1.85:
        soe_i = min(1.05, (2.05 - cgb10y) / 0.50)
        _emit(
            "HK_CN_SOE_DIVIDEND_ANCHOR",
            soe_i,
            "quant:hk_soe_div_ifrs9",
            f"境内低利率(CN10Y {cgb10y:.3f}%)驱动险资IFRS9配置港股央企高股息",
            "稳定港股能源、电讯与国有行估值中枢并收敛左尾波动",
            "hk_soe_div",
        )

    # 9. HK_BUYBACK_CANCELLATION_WAVE (live HKEX Next Day Disclosure buyback pulse)
    if buyback_filing_count > 0:
        bb_i = min(0.85, 0.25 + 0.06 * buyback_filing_count)
        _emit(
            "HK_BUYBACK_CANCELLATION_WAVE",
            bb_i,
            "quant:hkex_buyback_wave",
            f"港交所当日 {buyback_filing_count} 只核心股披露翌日披露报表/回购进展",
            "蓝筹持续回购注销对冲外资波动并垫高每股现金回报",
            "hk_buyback",
        )

    # 10. HK_US_PART851_ADR_SANCTION (H5: scrub raw slug into plain Chinese!)
    geo_flag = str(policy_hk.get("cross_border_geopolitics") or "").lower()
    if geo_flag.startswith("red"):
        _emit(
            "HK_US_PART851_ADR_SANCTION",
            0.85,
            "quant:hk_part851_geo_radar",
            "涉港跨境地缘监管红灯（Part 851 / 香港301关税 / BIS实体清单）",
            _format_geo_radar_zh(geo_flag),
            "hk_part851",
        )

    # 11. HK_OVERNIGHT_FUTURES_ADR_GAP (strictly only when live non-null!)
    night_live = _safe_float(hk.get("hsi_night_live"))
    adr_implied = _safe_float(hk.get("hsi_adr_implied"))
    hsi_close = _safe_float(hk.get("benchmark_hsi"))
    if hsi_close and hsi_close > 0 and (night_live is not None or adr_implied is not None):
        ref = night_live if night_live is not None else adr_implied
        gap_pct = (float(ref) / hsi_close - 1.0) * 100.0
        if abs(gap_pct) >= 0.35:
            _emit(
                "HK_OVERNIGHT_FUTURES_ADR_GAP",
                max(-1.2, min(1.2, gap_pct / 1.5)),
                "quant:hk_overnight_gap",
                f"恒指夜期/ADR隐含跳空 {gap_pct:+.2f}%",
                "超短半衰期(2日)战术开盘映射",
                "hk_overnight",
            )

    # C1: Expose gold fair value & spot USD from gold/data_snapshot.json for unbiased gold ETF FV!
    gold_fv_usd = _safe_float(gold_snapshot.get("fair_value_usd"))
    gold_spot_usd = _safe_float(
        gold_snapshot.get("spot_gold_live_usd")
        or gold_snapshot.get("spot_gold_ny_close_usd")
        or gold_snapshot.get("spot_gold_quote_header_usd")
    )

    metrics = {
        "usd_hkd": usd_hkd,
        "hkma_agg_bal_hkd_100m": agg_bal,
        "hkma_agg_bal_min_forecast_100m": min_forecast,
        "delta_lers_pct": round(delta_lers_pct, 3),
        "us10y_pct": us10y,
        "r_usd_eff_pct": round(r_usd_eff_pct, 3),
        "cgb10y_pct": cgb10y,
        "hibor_1m_pct": hibor_1m,
        "hibor_3m_pct": hibor_3m,
        "hibor_1m_5d_chg_bp": hibor_5d_bp,
        "hibor_1m_600d_pctile": hibor_600d_pctile,
        "sofr_pct": sofr,
        "sofr_hibor1m_carry_bp": carry_bp,
        "southbound_daily_hkd_yi": sb_yi,
        "turnover_hkd_b": adt_b,
        "turnover_hkd_yi": adt_yi,
        "short_sell_ratio_pct": short_ratio,
        "hsahp_503d": hsahp_stats,
        "em_rel_20d_pct": em_rel_20d,
        "hsi_5d_pct": round(hsi_5d, 2),
        "hstech_5d_pct": round(hstech_5d, 2),
        "dividend_tax_cut_enacted": div_tax_cut,
        "hk_lamp": hk.get("lamp"),
        "hk_score": hk.get("score"),
        "offshore_equity_cap_pct": hk.get("offshore_equity_cap_pct"),
        "onshore_connect_cap_pct": hk.get("onshore_connect_cap_pct"),
        "gold_locked": not gold_buy_authorized(
            gold_snapshot, edition=market_state.get("edition_id"), cutoff=market_state.get("as_of_cst"),
        ),
        "gold_fair_value_usd": gold_fv_usd,
        "gold_spot_usd": gold_spot_usd,
    }
    return shocks, metrics


def _classify_hk_news_and_events(
    policy_cal: dict[str, Any],
    as_of_date: date,
    extra_news: list[dict[str, Any]] | None = None,
    *,
    cutoff: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    """Map policy briefs, scheduled events & optional news onto HK + shared nodes (zero double-counting)."""
    global_shocks: list[dict[str, Any]] = []
    stock_direct: dict[str, list[dict[str, Any]]] = {}
    etf_direct: dict[str, list[dict[str, Any]]] = {}

    def _emit_hk(
        node_id: str,
        intensity: float,
        item: dict[str, Any],
        reason_zh: str,
        bucket: str,
        age_days: float,
        *,
        is_sched: bool,
        vol_only: bool = False,
    ) -> None:
        node = HK_ALL_NODES.get(node_id)
        if not node or abs(intensity) < 0.05:
            return
        decay = time_decay(age_days, node.half_life_days)
        if decay <= 0.01:
            return
        tier = str(item.get("impact_tier") or "P2").upper()
        tier_w = 1.15 if tier == "P0" else (1.0 if tier == "P1" else 0.75)
        eff_vo = bool(vol_only or is_sched or news_status(item) in NON_DIRECTIONAL_STATES)
        eff = (abs(intensity) if eff_vo else intensity) * tier_w * decay
        global_shocks.append(
            {
                "node_id": node_id,
                "intensity": round(eff, 3),
                "source_type": "scheduled_event" if is_sched else "news_brief",
                "source_id": str(item.get("id") or item.get("event_id") or "")[:36],
                "date_cst": _parse_iso_date(item.get("date_cst"), as_of_date).isoformat(),
                "age_days": age_days,
                "title_zh": str(item.get("headline") or item.get("title") or "").strip(),
                "detail_zh": reason_zh,
                "dedup_bucket": bucket,
                "vol_only": eff_vo,
            }
        )

    def _process(item: dict[str, Any], *, is_sched: bool) -> None:
        title = str(item.get("headline") or item.get("title") or "").strip()
        summary = str(item.get("expected_consensus" if is_sched else "summary") or item.get("notes") or "").strip()
        text = f"{title} {summary}"
        text_l = text.lower()
        ev_date = _parse_iso_date(item.get("date_cst"), as_of_date)
        age_days = float((as_of_date - ev_date).days)
        if is_sched and age_days > 0.0:
            return
        if age_days > 45.0 or age_days < -14.0:
            return

        # Pre-check whether this item triggers bespoke HK Part 851 / HK 301 / BIS node (H1!)
        triggers_hk_part851 = bool(re.search(r"part\s*85[01]|对外投资拟议规定|香港.*301|实体清单|apex", text_l))
        affected = item.get("affected_markets")
        has_aff_list = isinstance(affected, list) and len(affected) > 0
        hk_affected = (not has_aff_list) or any(m in affected for m in ("hk_stock", "hk-stock"))

        # 1. Reuse shared classifier for global/US/CN nodes with H1 & H2 guards:
        #    - Strip `US_TECH_EXPORT_CONTROLS` if the SAME item fires `HK_US_PART851_ADR_SANCTION` (H1)
        #    - Skip `COMPANY_DIVIDEND_BUYBACK` when `affected_markets` excludes `hk_stock` (H2: stops Moutai bleed!)
        g_sh, _, _ = _classify_shared_news_item(item, as_of_date, is_scheduled_event=is_sched)
        for s in g_sh:
            nid = s["node_id"]
            if nid not in HK_ALL_NODES or nid in HK_EXCLUDED_SHARED_NODES:
                continue
            if triggers_hk_part851 and nid == "US_TECH_EXPORT_CONTROLS":
                continue
            if nid == "COMPANY_DIVIDEND_BUYBACK" and not hk_affected:
                continue
            global_shocks.append(s)

        # 2. Bespoke HK bilingual classification onto the 20 HK nodes
        # Hang Seng / HSTECH 30->50 / MSCI rebalance (broad market = vol-only!)
        if re.search(r"恒生科技|恒生指数.*调整|恒生.*季检|成份股扩至\s*50|msci.*港股|生科.*季检", text_l):
            _emit_hk(
                "HK_INDEX_REBALANCE_FLOW",
                1.15 if "50" in text_l else 0.85,
                item,
                "恒生系列(12/04 恒科30扩50)/MSCI季检尾盘换仓（仅放大双向波动，不预设涨跌方向）",
                "hk_rebalance_vol",
                age_days,
                is_sched=is_sched,
                vol_only=True,
            )

        # Part 851 / HK 301 / BIS Entity List
        if triggers_hk_part851:
            _emit_hk(
                "HK_US_PART851_ADR_SANCTION",
                0.95,
                item,
                "美31 CFR Part 851对外投资限制(12/07截止)与涉港制裁窗口",
                "hk_part851",
                age_days,
                is_sched=is_sched,
                vol_only=is_sched,
            )

        # HKMA Aggregate Balance / HIBOR / SOFR news
        if re.search(r"总结余|金管局|hibor|港汇", text_l):
            _emit_hk(
                "HK_LERS_AGG_BAL_VALVE",
                0.55,
                item,
                "香港银行体系总结余与联汇流动性监测",
                "hk_lers",
                age_days,
                is_sched=is_sched,
            )

        # Meituan / Internet platform earnings & price-war inflection
        if re.search(r"美团|京东|阿里|即时零售|外卖.*补贴|骑手社保", text_l):
            if re.search(r"拐点|改善|缓和|超预期|增长", text_l):
                _emit_hk(
                    "HK_CN_INTERNET_REG_PRICEWAR",
                    -0.65,
                    item,
                    "互联网平台业绩/UE拐点信号缓和本地生活补贴战担忧",
                    "hk_internet_war",
                    age_days,
                    is_sched=is_sched,
                )
            elif re.search(r"补贴战|亏损|反垄断|社保成本|降佣", text_l):
                _emit_hk(
                    "HK_CN_INTERNET_REG_PRICEWAR",
                    0.80,
                    item,
                    "中国互联网平台竞争与监管成本承压",
                    "hk_internet_war",
                    age_days,
                    is_sched=is_sched,
                )

        # Macau GGR / Tourism
        if re.search(r"澳门|博彩|ggr|自由行|签注", text_l):
            sign = -0.70 if re.search(r"下滑|不及预期|收紧", text_l) else 0.75
            _emit_hk("HK_MACAU_GGR_TRAVEL_CYCLE", sign, item, "澳门博彩GGR与跨境签注景气", "hk_macau", age_days, is_sched=is_sched)

        # Named issuer evidence is applied only to that issuer. An individual
        # approval or a headline alone does not establish industry-wide direction.
        if re.search(r"版号|游戏审批|数字广告", text_l):
            if not is_sched and hk_affected and item.get("event_id") and (
                item.get("source_kind") in {"authority", "issuer", "exchange"}
                and news_status(item) in {"confirmed", "effective"}
                and event_record_error(item) is None
            ):
                seen = set()
                for exposure in item.get("exposures") or []:
                    instrument = exposure.get("instrument_id", "")
                    direction = {"up": 1, "down": -1}.get(exposure.get("direction"))
                    if not re.fullmatch(r"hk-stock:\d{1,5}\.HK", instrument) or direction is None or instrument in seen:
                        continue
                    if not exposure.get("mechanism") or not exposure.get("invalidation"):
                        continue
                    seen.add(instrument)
                    ticker = normalize_hk_ticker(instrument)
                    intensity = 0.75 * direction * time_decay(
                        age_days, HK_ALL_NODES["HK_CN_GAMING_LICENSE_ADSPEND"].half_life_days,
                    )
                    if abs(intensity) >= 0.05:
                        stock_direct.setdefault(ticker, []).append({
                            "node_id": "HK_CN_GAMING_LICENSE_ADSPEND", "intensity": round(intensity, 3),
                            "label_zh": "已核游戏或广告公司事件", "reason_zh": exposure["mechanism"],
                            "haircut_pct": 0.0, "source_id": item["event_id"],
                        })

        # Buybacks in news (e.g. Yum China / Tencent / HSBC)
        if re.search(r"两地回购|回购注销|股份购回", text_l):
            unconfirmed = re.search(r"否认|辟谣|传闻|尚未|未执行|拟议|计划|员工持股|股权激励|denied|rumou?r|proposed|not completed", text_l)
            completed = re.search(r"已执行|已完成|完成回购|已注销|完成注销|executed|completed", text_l)
            if hk_affected and not unconfirmed and (completed or is_sched):
                _emit_hk(
                    "HK_BUYBACK_CANCELLATION_WAVE", 0.45, item,
                    "已执行的回购注销可能提高每股权益", "hk_buyback", age_days, is_sched=is_sched,
                )

    for brief in policy_news(policy_cal, cutoff or as_of_date.isoformat(), extra_news):
        _process(brief, is_sched=False)
    for ev in scheduled_events(policy_cal, cutoff or as_of_date.isoformat()):
        _process(ev, is_sched=True)

    # Auto-arm deterministic HK calendar microstructure countdowns (zero look-ahead, strictly vs as_of_date!)
    # A. 2026-12-04 HSTECH 30->50 & HSI/HSCEI rebalance + 2026-12-11 Biotech rebalance
    rebal_1204_days = (date(2026, 12, 4) - as_of_date).days
    if -1 <= rebal_1204_days <= 6:
        prox = max(0.35, min(1.0, 1.0 - abs(rebal_1204_days) / 8.0))
        global_shocks.append(
            {
                "node_id": "HK_INDEX_REBALANCE_FLOW",
                "intensity": round(1.10 * prox, 3),
                "source_type": "scheduled_event",
                "source_id": "hk_cal:2026-12-04_hstech50",
                "date_cst": "2026-12-04",
                "age_days": float(-rebal_1204_days),
                "title_zh": "12/04 恒生科技30扩50与恒指/国指合并季检(>125亿美元流)",
                "detail_zh": f"距12/04收市实施还有 {rebal_1204_days} 天，大盘仅放大双向波动（不预设涨跌方向），个股按纳入/稀释/剔除定向传波",
                "dedup_bucket": "hk_rebalance_vol",
                "vol_only": True,
            }
        )
        # Signed stock-level passive flow shocks for confirmed additions, dilutions & removals
        rebal_stock_map = {
            "hstech50_add": (0.85, "12/04 恒生科技30扩50新纳入被动买盘"),
            "msci_hstech50_double_add": (1.05, "11/30 MSCI + 12/04 恒科50双纳入被动买盘"),
            "hsi_hstech_inflow": (0.80, "12/04 恒生系列权重上调预计超8亿美元流入"),
            "hsi_inflow": (0.50, "12/04 恒生指数权重重置被动流入"),
            "hstech50_dilute": (-0.50, "12/04 恒生科技30扩50老成份股权重稀释抛压"),
            "hscei_removal": (-1.10, "12/04 恒生国企指数剔除被动卖出"),
        }
        for tk, ov in HK_STOCK_OVERRIDES.items():
            ev_tag = (ov.get("special") or {}).get("rebalance_event")
            if ev_tag in rebal_stock_map:
                ri, rdesc = rebal_stock_map[ev_tag]
                stock_direct.setdefault(tk, []).append(
                    {
                        "node_id": "HK_INDEX_REBALANCE_FLOW",
                        "intensity": round(ri * prox, 3),
                        "label_zh": "12/04 恒生季检被动资金流",
                        "reason_zh": rdesc,
                        "haircut_pct": 0.0,
                        "source_id": f"hk_cal:rebal:{tk}",
                    }
                )

    # B. 2026-11-30 MSCI HK rebalance (01928 removal vs 00027 survivor)
    msci_days = (as_of_date - date(2026, 11, 30)).days
    if -2 <= msci_days <= 3:
        stock_direct.setdefault("01928.HK", []).append(
            {
                "node_id": "HK_INDEX_REBALANCE_FLOW",
                "intensity": -1.15,
                "label_zh": "11/30 MSCI香港剔除抛压",
                "reason_zh": "金沙中国于11/30 MSCI季检被剔除，尾盘及次日承接压力大",
                "haircut_pct": 0.0,
                "source_id": "hk_cal:msci_01928",
            }
        )
        stock_direct.setdefault("00027.HK", []).append(
            {
                "node_id": "HK_INDEX_REBALANCE_FLOW",
                "intensity": 0.55,
                "label_zh": "11/30 MSCI保留标的承接轮动",
                "reason_zh": "银河娱乐留任MSCI香港，承接同业01928剔除后的资金切换",
                "haircut_pct": 0.0,
                "source_id": "hk_cal:msci_00027",
            }
        )

    # C. 2026-12-11 Hang Seng Biotech staggered rebalance (M1: active vol_only=True direct shock on 03069!)
    bio_days = (date(2026, 12, 11) - as_of_date).days
    if -1 <= bio_days <= 14:
        bio_prox = max(0.35, min(1.0, 1.0 - abs(bio_days) / 16.0))
        etf_direct.setdefault("03069", []).append(
            {
                "node_id": "HK_INDEX_REBALANCE_FLOW",
                "intensity": round(0.85 * bio_prox, 3),
                "vol_only": True,
                "label_zh": "12/11 恒生生科错峰季检窗口（仅放大双向波动，不预设涨跌方向）",
                "reason_zh": f"距12/11生科季检(12/14生效)还有{bio_days}天，仅放大双向波动、不预设涨跌方向",
                "haircut_pct": 0.0,
                "source_id": "hk_cal:biotech_1211",
            }
        )

    # D. Jan-2027 A-to-H Cornerstone Lockup Supply Countdown (`02475.HK` & `03308.HK`; `01276.HK` cleared!)
    for tk, ov in HK_STOCK_OVERRIDES.items():
        sp = ov.get("special") or {}
        lu_str = sp.get("lockup_date")
        if not lu_str:
            continue
        lu_dt = _parse_iso_date(lu_str, as_of_date)
        days_to_lu = (lu_dt - as_of_date).days
        if -10 <= days_to_lu <= 70:
            # Smooth countdown ramp scaled by stock's lockup beta & size (03308 270.4亿 > 02475 117.5亿!)
            lu_beta = float((ov.get("betas") or {}).get("HK_CORNERSTONE_LOCKUP_SUPPLY", 1.0))
            sz = float(sp.get("lockup_size_hkd_100m") or 100.0)
            size_mult = min(1.35, 0.85 + sz / 450.0)
            base_ramp = 1.15 if days_to_lu <= 30 else max(0.55, 1.15 * math.exp(-(days_to_lu - 30.0) / 55.0))
            ramp = min(1.55, base_ramp * (lu_beta / 1.15) * size_mult)
            hc = min(4.0, (1.2 + (sz / 220.0) * 1.4) * (1.0 if days_to_lu <= 45 else 0.78))
            stock_direct.setdefault(tk, []).append(
                {
                    "node_id": "HK_CORNERSTONE_LOCKUP_SUPPLY",
                    "intensity": round(ramp, 3),
                    "label_zh": f"{lu_str} 基石解禁供给({sz:.1f}亿港元)",
                    "reason_zh": f"距A-to-H次新股6个月基石禁售到期仅剩 {days_to_lu} 天（规模约 {sz:.1f} 亿港元），压制估值并放大解禁前波动",
                    "haircut_pct": round(hc, 2),
                    "source_id": f"hk_cal:lockup:{tk}",
                }
            )

    return global_shocks, stock_direct, etf_direct


def build_hk_causal_state(
    repo_root: Path,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    hk_fundamentals: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble the complete, deduplicated, strictly causal HK Factor Graph state."""
    if as_of_override is None:
        return _build_hk_causal_state(repo_root, extra_news=extra_news, hk_fundamentals=hk_fundamentals)
    if extra_news is not None or hk_fundamentals is not None:
        raise ValueError("港股历史回放仅接受已封存的模型输入")
    if "." in (__package__ or ""):
        from ..hk_panoramic_replay import frozen_view
    else:  # pragma: no cover - script-dir top-level import
        from hk_panoramic_replay import frozen_view
    with frozen_view(Path(repo_root), as_of_override) as (view, receipt):
        state = _build_hk_causal_state(view, as_of_override=receipt["model_cutoff_cst"])
        return {**state, "replay_evidence": receipt}


def _build_hk_causal_state(
    repo_root: Path,
    *,
    extra_news: list[dict[str, Any]] | None = None,
    as_of_override: str | None = None,
    hk_fundamentals: dict[str, Any] | None = None,
) -> dict[str, Any]:
    repo = repo_root.resolve()
    state_dir = repo / "equity/state"

    market_state = json.loads((state_dir / "market_state.json").read_text(encoding="utf-8"))
    gold_snapshot = json.loads((repo / "gold/data_snapshot.json").read_text(encoding="utf-8"))
    policy_cal = json.loads((state_dir / "policy_calendar.json").read_text(encoding="utf-8"))
    etf_raw = json.loads((state_dir / "etf_universe.json").read_text(encoding="utf-8"))
    etf_list = etf_raw.get("etfs", etf_raw) if isinstance(etf_raw, dict) else etf_raw

    funding_study = None
    fs_path = state_dir / "equity_funding_study.json"
    if fs_path.exists():
        try:
            funding_study = json.loads(fs_path.read_text(encoding="utf-8"))
        except Exception:
            funding_study = None

    if hk_fundamentals is None:
        hk_fundamentals = load_hk_fundamentals_offline(repo)

    edition_id = str(market_state.get("edition_id") or "")
    require_nonhistorical_override(as_of_override, policy_cal.get("as_of_cst"))
    as_of_str = as_of_override or str(market_state.get("as_of_cst") or policy_cal.get("as_of_cst") or "")
    as_of_date = _parse_iso_date(as_of_str, date(2026, 11, 30))
    core_klines = load_equity_model_shard(
        repo, "core.json", market_state.get("as_of_cst"), market_state.get("calendar_overrides"),
    )

    hk_mkt = (market_state.get("markets") or {}).get("hk_stock") or {}
    extra_blocked = hk_mkt.get("delisted_blocked_tickers") or []

    # 1. Live HKEX Disclosures (ALL 16 stocks in edition_disclosures/<edition>/)
    disc_payload = read_cas_latest(state_dir / "edition_disclosures" / edition_id)
    disc_stock_shocks, disc_log, disc_by_stock = extract_hk_disclosure_shocks(
        visible_disclosures(disc_payload, as_of_str or as_of_date.isoformat()),
        as_of_date, extra_blocked=extra_blocked
    )
    buyback_filing_count = sum(
        1 for tk, docs in disc_by_stock.items() if any(d["category"] == "next_day_disclosure_buyback" for d in docs)
    )

    # 2. Live HK ETF Inventory (all 35 HK ETFs incl. 19 onshore discounts + 03152/02840/03081 NAVs)
    inv_payload = {"rows": list(load_enriched_etf_inventory(repo, cutoff=as_of_str).values())}
    gold_locked = not gold_buy_authorized(
        gold_snapshot, edition=market_state.get("edition_id"), cutoff=market_state.get("as_of_cst"),
    )
    inv_etf_shocks, etf_meta = extract_hk_etf_inventory(
        inv_payload,
        etf_list,
        hk_fundamentals.get("non_equity_hk_navs") or {},
        gold_locked=gold_locked,
        as_of_date=as_of_date,
        cutoff=as_of_str,
        calendar_overrides=market_state.get("calendar_overrides"),
    )

    # 3. Quantitative Shared + Bespoke HK Liquidity & Microstructure Shocks (ZERO double-counting!)
    shared_quant, shared_metrics = _extract_shared_liquidity_signals(
        market_state, gold_snapshot, core_klines, funding_study
    )
    filtered_shared_quant = [
        s for s in shared_quant if s["node_id"] in HK_ALL_NODES and s["node_id"] not in HK_EXCLUDED_SHARED_NODES
    ]
    hsahp_stats = load_hsahp_503d_stats(
        state_dir, core_klines, market_state.get("as_of_cst"), market_state.get("calendar_overrides"),
    )
    hk_quant, hk_metrics = _extract_hk_quant_signals(
        market_state, gold_snapshot, core_klines, hk_fundamentals, hsahp_stats, buyback_filing_count
    )
    quant_shocks = filtered_shared_quant + hk_quant
    quant_buckets = {(s["node_id"], s["dedup_bucket"]) for s in quant_shocks}

    # 4. Policy Calendar, HK Rebalance & Lockup Countdowns + Optional Extra News
    news_shocks, cal_stock_direct, cal_etf_direct = _classify_hk_news_and_events(
        policy_cal, as_of_date, extra_news=extra_news, cutoff=as_of_str or None
    )

    stock_direct: dict[str, list[dict[str, Any]]] = {}
    for src in (disc_stock_shocks, cal_stock_direct):
        for tk, arr in src.items():
            stock_direct.setdefault(tk, []).extend(arr)

    etf_direct: dict[str, list[dict[str, Any]]] = {}
    for src in (inv_etf_shocks, cal_etf_direct):
        for ec, arr in src.items():
            etf_direct.setdefault(ec, []).extend(arr)

    # 5. Deterministic Sorted Geometric Deduplication
    all_global_events: list[dict[str, Any]] = []
    raw_node_sums: dict[str, float] = {}
    vol_only_sums: dict[str, float] = {}
    node_event_traces: dict[str, list[dict[str, Any]]] = {}

    for s in quant_shocks:
        all_global_events.append(s)
        nid = s["node_id"]
        if s.get("vol_only"):
            vol_only_sums[nid] = vol_only_sums.get(nid, 0.0) + abs(float(s["intensity"]))
        else:
            raw_node_sums[nid] = raw_node_sums.get(nid, 0.0) + float(s["intensity"])
        node_event_traces.setdefault(nid, []).append(s)

    brief_buckets = {
        (s["node_id"], s["dedup_bucket"]) for s in news_shocks if s["source_type"] == "news_brief"
    }
    grouped_news: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for s in news_shocks:
        key = (s["node_id"], s["dedup_bucket"])
        if s["source_type"] == "scheduled_event" and s["age_days"] == 0.0 and key in brief_buckets:
            continue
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

    # 6. Build Active Node Radar Summary
    active_nodes: list[dict[str, Any]] = []
    for nid in sorted(set(raw_node_sums) | set(vol_only_sums)):
        node = HK_ALL_NODES.get(nid)
        if not node:
            continue
        raw_sum = raw_node_sums.get(nid, 0.0)
        vol_sum = vol_only_sums.get(nid, 0.0)
        sat = saturate_intensity(raw_sum, node.saturation_cap)
        sat_vol = saturate_intensity(vol_sum, node.saturation_cap)
        if abs(sat) < 0.05 and sat_vol < 0.08:
            continue
        if nid == "GOLD_RED_LIGHT_LOCK":
            hk_impact = "compliance_lock"
        elif abs(sat) < 0.05:
            hk_impact = "vol_only"
        else:
            unit_eff = node.unit_val_pct - (node.unit_erp_bp / 10.0) * 1.1
            if abs(unit_eff) < 1e-6:
                hk_impact = "bearish" if (node.is_stress_node and sat > 0) else "neutral"
            else:
                hk_impact = "bullish" if (sat * unit_eff) > 0 else "bearish"
        ring_meta = HK_RINGS.get(node.ring, {"short_zh": node.ring})
        active_nodes.append(
            {
                "node_id": nid,
                "ring": node.ring,
                "ring_short_zh": ring_meta["short_zh"],
                "name_zh": node.name_zh,
                "is_stress_node": bool(node.is_stress_node),
                "hk_impact": hk_impact,
                "raw_intensity": round(raw_sum, 3),
                "saturated_intensity": round(sat, 3),
                "vol_only_intensity": round(sat_vol, 3),
                "source_count": len(node_event_traces.get(nid, [])),
                "sources": [
                    {
                        "source_type": ev["source_type"],
                        "title_zh": _sanitize_reader_text(str(ev["title_zh"])),
                        "detail_zh": _sanitize_reader_text(str(ev["detail_zh"])),
                        "intensity": ev["intensity"],
                        "vol_only": bool(ev.get("vol_only")),
                    }
                    for ev in sorted(node_event_traces.get(nid, []), key=lambda x: abs(x["intensity"]), reverse=True)[:4]
                ],
            }
        )
    active_nodes.sort(key=lambda x: max(abs(x["saturated_intensity"]), x["vol_only_intensity"] * 0.6), reverse=True)

    delisted_guard = {
        "blocked_tickers": sorted(set(DELISTED_BLOCKED_TICKERS) | {normalize_hk_ticker(x) for x in extra_blocked if x}),
        "check_00011": check_delisted_guard("00011.HK", market_state),
        "active_pool_clean": not any(is_delisted_blocked(t, extra_blocked) for t in (hk_fundamentals.get("stocks") or {})),
    }

    return {
        "edition_id": edition_id,
        "as_of_date": as_of_date.isoformat(),
        "as_of_cst": as_of_str,
        "gold_locked": gold_locked,
        "delisted_guard": delisted_guard,
        "quant_metrics": {**shared_metrics, **hk_metrics},
        "node_raw_intensities": {k: round(v, 4) for k, v in raw_node_sums.items()},
        "vol_only_intensities": {k: round(v, 4) for k, v in vol_only_sums.items()},
        "active_nodes": active_nodes,
        "global_event_count": len(all_global_events),
        "stock_direct_shocks": stock_direct,
        "disclosures": {
            "stocks_with_filings": len(disc_by_stock),
            "documents_parsed": len(disc_log),
            "by_stock": disc_by_stock,
            "log": disc_log,
        },
        "etf_direct_shocks": etf_direct,
        "etf_meta": etf_meta,
    }


__all__ = [
    "build_hk_causal_state",
    "check_delisted_guard",
    "extract_hk_disclosure_shocks",
    "extract_hk_etf_inventory",
    "load_hsahp_503d_stats",
]
