"""Prospective, paired stock forecasts with a frozen event record and negative controls."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import timedelta
from hashlib import sha256
from itertools import accumulate
import json
from math import ceil
from pathlib import Path
from random import Random
import re
from statistics import NormalDist, mean, stdev
from typing import Any
from urllib.parse import urlsplit

if __package__:
    from . import equity_trial_clock
    from .gir_core import events as event_evidence, news_materials
else:
    import equity_trial_clock
    from gir_core import events as event_evidence, news_materials


# Changing any specification requires another protocol/version in the append-only trial archive.
PROTOCOL = {
    "version": "issuer-news-v1",
    "hypothesis": "Confirmed issuer-specific news improves the Brier score over price and earnings.",
    "baseline": "price_and_earnings",
    "primary": "paired_brier_gain",
    "alternatives": ["price", "price_and_earnings", "news", "news_and_surprise", "shuffled", "reversed", "duplicated"],
    "scope": "absolute stock direction, A/HK/US; one-session diagnostic only; five-session executable evaluation",
    "uncertainty": "fixed holdout; circular moving blocks of forecast dates, length ceil(n^(1/3)); Bonferroni 6 groups",
    "surprise": "sign of the same-unit same-period miss times explicit sensitivity to an upward miss known before release",
    "evidence_gate": "size the holdout on event-bearing independent dates, score all independent dates in that fixed calendar interval",
    "family_size": 6,
    "alpha": .05,
    "power": .80,
    "minimum_gain": .005,
    "pilot_dates": 20,
    "news_window_hours": 72,
    "news_shift": .025,
    "surprise_shift": .025,
    "participation_probability": .55,
    "fee_bps_per_side": 5,
    "slippage_bps_per_side": 10,
    "execution": "next regular close to target close, long or cash, one round trip",
    "holdout": "first non-overlapping dates for variance only, next fixed number for final test",
    "risk_limit": "net return lower confidence bound versus baseline must exceed zero",
    "maximum_excess_drawdown": .02,
    "coverage": "no unexplained or unscored predictions within the final holdout date interval",
    "abstention": "missing executable closes, dated source, matched outcome or adequate holdout",
}


STRICT_US_PROTOCOL = {
    **PROTOCOL,
    "version": "issuer-news-us-before-overnight-v1",
    "scope": "absolute stock direction in the U.S. strict registration window; one-session diagnostic and five-session evaluation",
    "uncertainty": "fixed holdout; circular moving blocks of forecast dates, length ceil(n^(1/3)); Bonferroni 2 groups",
    "family_size": 2,
}

FIXED_PROTOCOL = {
    **PROTOCOL,
    "version": "issuer-news-v2",
    "holdout": "select dates and event-bearing status from first registrations and fixed targets, before scoring",
    "coverage": "unresolved or excluded rows in the selected pilot or holdout prevent validation",
}
STRICT_US_FIXED_PROTOCOL = {
    **STRICT_US_PROTOCOL,
    "version": "issuer-news-us-before-overnight-v2",
    "holdout": FIXED_PROTOCOL["holdout"],
    "coverage": FIXED_PROTOCOL["coverage"],
}


MATERIAL_CUTOVER = event_evidence.cutoff_time("2026-12-04T00:00:00+08:00")
ARMS = ("price", "price_and_earnings", "news", "news_and_surprise")
PROTOCOL_V5 = "issuer-news-four-arm-v5"
REPO_ROOT = Path(__file__).resolve().parents[1]

# Statutory Venue Friction Schedule (round-trip & per-side explicit cost basis in bps).
# Distinguishes `intraday_turnaround` (same-day buy/sell rule) from `clearing_settlement`
# (CSD/DTCC/HKSCC settlement cycle); `settlement_cycle` is preserved as a backwards-compatible
# alias for `intraday_turnaround`.
MARKET_FRICTION_SCHEDULE: dict[str, dict[str, Any]] = {
    "a-share": {
        "market": "a-share",
        "stamp_duty_buy_bps": 0.0,
        "stamp_duty_sell_bps": 5.0,
        "brokerage_and_transfer_roundtrip_bps": 3.0,
        "statutory_roundtrip_bps": 8.0,
        "slippage_roundtrip_bps": 10.0,
        "total_roundtrip_bps": 18.0,
        "entry_cost_bps": 6.5,
        "exit_cost_bps": 11.5,
        "session_timezone": "Asia/Shanghai",
        "regular_close_local": "15:00",
        "intraday_turnaround": "T+1",
        "clearing_settlement": "T+1",
        "settlement_cycle": "T+1",
    },
    "hk-stock": {
        "market": "hk-stock",
        "stamp_duty_buy_bps": 10.0,
        "stamp_duty_sell_bps": 10.0,
        "stamp_duty_roundtrip_bps": 20.0,
        "levy_and_trading_fee_roundtrip_bps": 5.7,
        "statutory_roundtrip_bps": 25.7,
        "slippage_roundtrip_bps": 10.0,
        "total_roundtrip_bps": 35.7,
        "entry_cost_bps": 17.85,
        "exit_cost_bps": 17.85,
        "session_timezone": "Asia/Hong_Kong",
        "regular_close_local": "16:10",
        "intraday_turnaround": "T+0",
        "clearing_settlement": "T+2",
        "settlement_cycle": "T+0",
    },
    "us-stock": {
        "market": "us-stock",
        "stamp_duty_buy_bps": 0.0,
        "stamp_duty_sell_bps": 0.0,
        "sec_and_taf_roundtrip_bps": 1.0,
        "statutory_roundtrip_bps": 1.0,
        "slippage_roundtrip_bps": 4.0,
        "total_roundtrip_bps": 5.0,
        "entry_cost_bps": 2.0,
        "exit_cost_bps": 3.0,
        "session_timezone": "America/New_York",
        "regular_close_local": "16:00",
        "intraday_turnaround": "T+0",
        "clearing_settlement": "T+1",
        "settlement_cycle": "T+0",
    },
}


def market_friction_bps(market: str) -> dict[str, Any]:
    """Return statutory venue friction schedule for `market` or fail closed."""
    key = str(market or "").strip().lower()
    if key not in MARKET_FRICTION_SCHEDULE:
        raise ValueError(f"Unknown market for statutory friction schedule: {market!r}")
    return dict(MARKET_FRICTION_SCHEDULE[key])


# English corporate name aliases supplementing dynamically loaded 231-stock SSOT dossiers
_ENGLISH_ISSUER_ALIASES: dict[str, tuple[str, ...]] = {
    "us-stock:NVDA": ("NVIDIA", "NVIDIA Corporation"),
    "us-stock:CRM": ("Salesforce", "Salesforce, Inc."),
    "us-stock:MSFT": ("Microsoft", "Microsoft Corporation"),
    "us-stock:AAPL": ("Apple", "Apple Inc."),
    "us-stock:GOOGL": ("Alphabet", "Google"),
    "us-stock:AMZN": ("Amazon", "Amazon.com"),
    "us-stock:META": ("Meta", "Meta Platforms"),
    "us-stock:TSM": ("TSMC", "Taiwan Semiconductor", "Taiwan Semiconductor Manufacturing"),
    "us-stock:LLY": ("Eli Lilly", "Lilly"),
    "us-stock:AVGO": ("Broadcom",),
    "us-stock:AMD": ("AMD", "Advanced Micro Devices"),
    "us-stock:MU": ("Micron", "Micron Technology"),
    "us-stock:ASML": ("ASML",),
    "us-stock:ORCL": ("Oracle",),
    "us-stock:NOW": ("ServiceNow",),
    "us-stock:PLTR": ("Palantir",),
    "us-stock:CRWD": ("CrowdStrike",),
    "us-stock:JPM": ("JPMorgan", "JPMorgan Chase"),
    "us-stock:BRK-B": ("Berkshire Hathaway",),
    "us-stock:UNH": ("UnitedHealth",),
    "us-stock:JNJ": ("Johnson & Johnson",),
    "us-stock:XOM": ("ExxonMobil", "Exxon Mobil"),
    "us-stock:CVX": ("Chevron",),
    "us-stock:WMT": ("Walmart",),
    "us-stock:COST": ("Costco",),
    "us-stock:PM": ("Philip Morris", "Philip Morris International"),
    "us-stock:SO": ("Southern Company",),
    "us-stock:CAT": ("Caterpillar",),
    "us-stock:CB": ("Chubb",),
    "us-stock:LNG": ("Cheniere", "Cheniere Energy"),
    "us-stock:CME": ("CME Group",),
    "us-stock:TSLA": ("Tesla",),
    "us-stock:NFLX": ("Netflix",),
    "hk-stock:00700.HK": ("Tencent", "Tencent Holdings"),
    "hk-stock:09988.HK": ("Alibaba", "Alibaba Group"),
    "hk-stock:03690.HK": ("Meituan",),
    "hk-stock:01810.HK": ("Xiaomi",),
    "hk-stock:09618.HK": ("JD.com",),
    "hk-stock:09999.HK": ("NetEase",),
    "hk-stock:01211.HK": ("BYD",),
    "hk-stock:00388.HK": ("HKEX", "Hong Kong Exchanges and Clearing"),
    "hk-stock:00005.HK": ("HSBC", "HSBC Holdings"),
    "hk-stock:01299.HK": ("AIA", "AIA Group"),
    "hk-stock:00941.HK": ("China Mobile",),
    "hk-stock:00883.HK": ("CNOOC",),
    "hk-stock:00981.HK": ("SMIC",),
}

_DYNAMIC_ISSUER_CACHE: dict[Path, dict[str, dict[str, Any]]] = {}
_EN_BRAND_RE = re.compile(r"\b([A-Z][A-Za-z0-9&.-]{2,}(?:\s+[A-Z][A-Za-z0-9&.-]{1,}){0,2})\b")
_HK_SUFFIX_RE = re.compile(r"(?:-[A-Z]{1,3})+$")


def _normalize_alias_tokens(
    canonical_id: str,
    market: str,
    code: str,
    name: str,
    extra_aliases: tuple[str, ...] = (),
) -> tuple[str, ...]:
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(val: str | None) -> None:
        s = " ".join(str(val or "").split()).strip()
        if not s:
            return
        key = s.casefold()
        if key not in seen:
            seen.add(key)
            tokens.append(s)

    _add(canonical_id)
    _add(code)
    _add(name)
    if name:
        stripped_hk = _HK_SUFFIX_RE.sub("", name).strip()
        if stripped_hk and stripped_hk != name:
            _add(stripped_hk)
    if market == "hk-stock":
        bare = code.upper().removesuffix(".HK")
        digits = re.sub(r"\D", "", bare)
        if digits:
            padded = digits.zfill(5)
            _add(padded)
            _add(f"{padded}.HK")
            _add(f"hk-stock:{padded}")
            unpadded = digits.lstrip("0")
            # Never emit unpadded <4-digit HK numbers (e.g. "16", "27", "300", "700") as bare aliases
            if len(unpadded) >= 4:
                _add(unpadded)
                _add(f"{unpadded}.HK")
    elif market == "a-share":
        digits = re.sub(r"\D", "", code)
        if digits:
            _add(digits.zfill(6))
    elif market == "us-stock":
        _add(code.upper())
        if "-" in code:
            _add(code.replace("-", "."))
    for alias in extra_aliases:
        _add(alias)
    return tuple(tokens)


def build_dynamic_issuer_map(repo_root: Path | str | None = None) -> dict[str, dict[str, Any]]:
    """Dynamically index all 231 stocks from `deep_dossiers.json` + `stock_fundamentals.json`."""
    root = Path(repo_root).resolve() if repo_root is not None else REPO_ROOT
    dossiers_path = root / "equity" / "state" / "deep_dossiers.json"
    fundamentals_path = root / "equity" / "state" / "stock_fundamentals.json"

    if not dossiers_path.is_file() and not fundamentals_path.is_file():
        raise FileNotFoundError(
            f"Missing both SSOT stock files under {root}: deep_dossiers.json and stock_fundamentals.json"
        )

    merged: dict[str, dict[str, Any]] = {}

    if dossiers_path.is_file():
        raw_d = json.loads(dossiers_path.read_text(encoding="utf-8"))
        dossiers = raw_d.get("dossiers") if isinstance(raw_d, dict) else None
        if not isinstance(dossiers, dict):
            raise ValueError("deep_dossiers.json missing 'dossiers' dict")
        for cid, entry in dossiers.items():
            if not isinstance(entry, dict):
                continue
            market = str(entry.get("market") or cid.partition(":")[0]).strip()
            code = str(entry.get("code") or cid.partition(":")[2]).strip()
            name = str(entry.get("name") or "").strip()
            merged[cid] = {
                "canonical_id": cid,
                "market": market,
                "code": code,
                "name": name,
                "sector": None,
                "en_aliases": list(_ENGLISH_ISSUER_ALIASES.get(cid, ())),
            }

    if fundamentals_path.is_file():
        raw_f = json.loads(fundamentals_path.read_text(encoding="utf-8"))
        stocks = raw_f.get("stocks") if isinstance(raw_f, dict) else None
        if not isinstance(stocks, list):
            raise ValueError("stock_fundamentals.json missing 'stocks' list")
        for row in stocks:
            if not isinstance(row, dict):
                continue
            cid = str(row.get("canonical_id") or "").strip()
            if not cid:
                continue
            market = str(row.get("market") or cid.partition(":")[0]).strip()
            code = str(row.get("code") or cid.partition(":")[2]).strip()
            name = str(row.get("name") or "").strip()
            sector = str(row.get("sector") or "").strip() or None
            rec = merged.setdefault(
                cid,
                {
                    "canonical_id": cid,
                    "market": market,
                    "code": code,
                    "name": name,
                    "sector": sector,
                    "en_aliases": list(_ENGLISH_ISSUER_ALIASES.get(cid, ())),
                },
            )
            if not rec.get("name") and name:
                rec["name"] = name
            if not rec.get("code") and code:
                rec["code"] = code
            if sector:
                rec["sector"] = sector

    out: dict[str, dict[str, Any]] = {}
    for cid in sorted(merged.keys()):
        rec = merged[cid]
        market = rec["market"]
        code = rec["code"]
        name = rec["name"]
        bare_code = code.upper().removesuffix(".HK") if market == "hk-stock" else code
        en_aliases = tuple(dict.fromkeys(rec.get("en_aliases") or ()))
        aliases = _normalize_alias_tokens(cid, market, code, name, en_aliases)
        out[cid] = {
            "canonical_id": cid,
            "market": market,
            "code": code,
            "bare_code": bare_code,
            "name": name,
            "zh_name": name if any("\u4e00" <= ch <= "\u9fff" for ch in name) else None,
            "en_name": en_aliases[0] if en_aliases else (name if name.isascii() and name else code),
            "sector": rec.get("sector"),
            "aliases": aliases,
        }
    return out


def resolve_issuer_entry(
    issuer_id: str,
    issuer_map: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Resolve an issuer_id (including bare HK form `hk-stock:00700`) against the dynamic map."""
    key = str(issuer_id or "").strip()
    if not key:
        return None
    if key in issuer_map:
        return issuer_map[key]
    if key.startswith("hk-stock:"):
        raw_code = key.partition(":")[2].upper().removesuffix(".HK")
        digits = re.sub(r"\D", "", raw_code)
        if digits:
            cand = f"hk-stock:{digits.zfill(5)}.HK"
            if cand in issuer_map:
                return issuer_map[cand]
    return None


def _default_issuer_map() -> dict[str, dict[str, Any]]:
    cached = _DYNAMIC_ISSUER_CACHE.get(REPO_ROOT)
    if cached is None:
        cached = build_dynamic_issuer_map(REPO_ROOT)
        _DYNAMIC_ISSUER_CACHE[REPO_ROOT] = cached
    return cached


# Bilingual US / HK / CN Guidance, Earnings Surprise & Capital Return Classifier
_CLAUSE_SPLIT_RE = re.compile(r"[。；！？!?;]+|(?<!\d)\.(?=\s|$)")
_ZH_NEGATION_RE = re.compile(
    r"(?:非盈喜|非盈警|并非盈喜|並非盈喜|并非盈警|並非盈警|"
    r"不构成|不構成|不涉及|"
    r"(?:终止|終止|取消|放弃|放棄|暂停|暫停)\s*(?:股份)?(?:回购|回購|增持|减持|減持|派息)|"
    r"(?:不再|未|并未|並未|无|無)\s*(?:实施|进行|進行|计划|計劃|考虑|考慮)?\s*(?:回购|回購|增持|减持|減持|派息|上调|下调)|"
    r"(?:并非|並非|不是)\s*(?:盈利预告|盈利預告|正面盈利预告|正面盈利預告|盈利警告|业绩预告|業績預告))"
)
_EN_NEGATION_RE = re.compile(
    r"\b(?:does\s+not|did\s+not|do\s+not|will\s+not|cannot|can't|didn't|doesn't|won't|"
    r"not\s+to|no\s+longer|declines?\s+to|refuses?\s+to)\s+"
    r"(?:(?:expect|plan|intend)\s+to\s+)?"
    r"(?:raise|increase|lift|hike|boost|lower|cut|slash|trim|reduce|withdraw|beat|top|exceed|miss|repurchase|buyback|issue|provide|revise)\b"
    r"|\b(?:was|were|is|are|has|have)\s+not\s+(?:been\s+)?"
    r"(?:raised|increased|lifted|hiked|boosted|lowered|cut|slashed|trimmed|reduced|withdrawn)\b"
    r"|\b(?:no\s+(?:guidance|outlook|forecast|buyback|repurchase|dividend|profit\s+alert)|"
    r"not\s+a\s+(?:profit\s+alert|profit\s+warning|buyback|guidance)|"
    r"without\s+(?:raising|lowering|cutting|changing)\s+(?:guidance|outlook|forecast))\b"
    r"|\b(?:cancels?|canceled|cancelled|terminates?|terminated|suspends?|suspended|halts?|halted)\b"
    r"[^,]{0,30}\b(?:share\s+repurchase|stock\s+buyback|buyback\s+program|dividend)\b",
    re.IGNORECASE,
)
_PRIOR_PERIOD_LOSS_RE = re.compile(
    r"(?:上年同期|去年同期|上年度|去年|上期|同比基期)[^，,]{0,12}?(?:录得|錄得|为|為|净|淨)?(?:亏损|虧損)"
)
_TURNAROUND_PROFIT_RE = re.compile(r"(?:扭亏为盈|扭虧為盈|由亏转盈|由虧轉盈|实现扭亏|實現扭虧)")

_US_GUIDANCE_UP_RE = re.compile(
    r"\b(?:raises?|raised|increases?|increased|lifts?|lifted|hikes?|hiked|ups|upped|boosts?|boosted)\b"
    r"[^.;]{0,80}\b(?:guidance|outlook|forecast|revenue\s+target|eps\s+target)\b",
    re.IGNORECASE,
)
_US_GUIDANCE_PASSIVE_UP_RE = re.compile(
    r"\b(?:guidance|outlook|forecast|revenue\s+target|eps\s+target)\s+"
    r"(?:(?:was|were|is|are|has\s+been|have\s+been|will\s+be|being)\s+)?"
    r"(?:(?:sharply|modestly|slightly|significantly|materially|further)\s+)?"
    r"(?:raised|increased|lifted|hiked|upped|boosted|revised\s+up(?:ward)?)\b",
    re.IGNORECASE,
)
_US_GUIDANCE_DOWN_RE = re.compile(
    r"\b(?:lowers?|lowered|cuts?|slashe[sd]?|trims?|trimmed|reduces?|reduced|withdraws?|withdrew)\b"
    r"[^.;]{0,80}\b(?:guidance|outlook|forecast|revenue\s+target|eps\s+target)\b",
    re.IGNORECASE,
)
_US_GUIDANCE_PASSIVE_DOWN_RE = re.compile(
    r"\b(?:guidance|outlook|forecast|revenue\s+target|eps\s+target)\s+"
    r"(?:(?:was|were|is|are|has\s+been|have\s+been|will\s+be|being)\s+)?"
    r"(?:(?:sharply|modestly|slightly|significantly|materially|further)\s+)?"
    r"(?:lowered|cut|slashed|trimmed|reduced|withdrawn|revised\s+down(?:ward)?)\b",
    re.IGNORECASE,
)
_US_EARNINGS_BEAT_RE = re.compile(
    r"\b(?:beats?|tops?|exceeds?|surpasses?|above)\b[^.;]{0,60}\b(?:estimates?|consensus|expectations?|eps|revenue)\b",
    re.IGNORECASE,
)
_US_EARNINGS_MISS_RE = re.compile(
    r"\b(?:misses?|missed|falls?\s+short|below)\b[^.;]{0,60}\b(?:estimates?|consensus|expectations?|eps|revenue)\b",
    re.IGNORECASE,
)
_US_CAPITAL_RETURN_RE = re.compile(
    r"\b(?:share\s+repurchase|stock\s+buyback|buyback\s+program|raises?\s+(?:its\s+)?dividend|"
    r"increases?\s+(?:its\s+)?(?:quarterly\s+)?dividend|special\s+dividend)\b",
    re.IGNORECASE,
)
_HK_PROFIT_ALERT_UP_RE = re.compile(
    r"(?:盈喜|正面盈利预告|正面盈利預告|预期溢利(?:大幅)?(?:增长|增加|上升)|預期溢利(?:大幅)?(?:增長|增加|上升)|"
    r"扭亏为盈|扭虧為盈|由亏转盈|由虧轉盈)"
)
_HK_PROFIT_ALERT_DOWN_RE = re.compile(
    r"(?:盈警|盈利警告|盈利预警|盈利預警|预期溢利(?:大幅)?(?:减少|下降|下跌)|預期溢利(?:大幅)?(?:減少|下降|下跌)|"
    r"预期(?:录得)?亏损|預期(?:錄得)?虧損|由盈转亏|由盈轉虧)"
)
_HK_BUYBACK_RE = re.compile(
    r"(?:翌日披露报表.{0,20}(?:购回|回购)|翌日披露報表.{0,20}(?:購回|回購)|股份购回|股份購回|场内回购|場內回購)"
)
_HK_DIVIDEND_UP_RE = re.compile(r"(?:特别股息|特別股息|提高派息|增加派息|上调派息)")
_HK_DIVIDEND_ROUTINE_RE = re.compile(r"(?:派息|末期股息|中期股息|宣派股息)")
_CN_EARNINGS_UP_RE = re.compile(
    r"(?:业绩预增|業績預增|业绩预告.{0,30}(?:预增|略增|扭亏|续盈|同比增长|增长)|"
    r"业绩快报.{0,35}(?:同比增长|净利润增长|盈利增长))"
)
_CN_EARNINGS_DOWN_RE = re.compile(
    r"(?:业绩预减|業績預減|首亏|续亏|业绩预告.{0,30}(?:预减|略减|首亏|续亏|同比下降|下滑|亏损)|"
    r"业绩快报.{0,35}(?:同比下降|净利润下降|下滑|亏损))"
)
_CN_BUYBACK_STAKE_UP_RE = re.compile(r"(?:回购股份|拟回购|回购方案|股东增持|增持股份|增持计划|高管增持)")
_CN_STAKE_DOWN_RE = re.compile(r"(?:股东减持|拟减持|减持股份|减持计划|大宗减持)")


def classify_bilingual_issuer_event(title: str, summary: str = "") -> dict[str, Any]:
    """Classify US (8-K/6-K), HK (盈喜/盈警/派息/回购), and CN (业绩预告/快报/增持回购) events."""
    t_str = " ".join(str(title or "").split())
    s_str = " ".join(str(summary or "").split())
    text = f"{t_str} {s_str}".strip()
    if not text:
        return {
            "matched": False,
            "direction": "neutral",
            "sign": 0,
            "category": "unclassified",
            "language": "unknown",
            "market_hint": "unknown",
            "conflict": False,
            "matched_signals": [],
        }

    has_zh = any("\u4e00" <= ch <= "\u9fff" for ch in text)
    has_en = bool(re.search(r"[A-Za-z]{3,}", text))
    language = "bilingual" if (has_zh and has_en) else ("zh" if has_zh else "en")

    pos_hits: list[tuple[str, str]] = []  # (category, market_hint)
    neg_hits: list[tuple[str, str]] = []
    neutral_hits: list[tuple[str, str]] = []

    def _add_unique(bucket: list[tuple[str, str]], item: tuple[str, str]) -> None:
        if item not in bucket:
            bucket.append(item)

    clauses = [
        c.strip()
        for part in (t_str, s_str)
        if part
        for c in _CLAUSE_SPLIT_RE.split(part)
        if c.strip()
    ]

    for clause in clauses:
        if _ZH_NEGATION_RE.search(clause) or _EN_NEGATION_RE.search(clause):
            continue

        # Mask prior-period comparative loss phrases (e.g. "上年同期亏损") when evaluating negative triggers
        neg_clause = _PRIOR_PERIOD_LOSS_RE.sub("", clause)
        has_turnaround = bool(_TURNAROUND_PROFIT_RE.search(clause))

        if _US_GUIDANCE_UP_RE.search(clause) or _US_GUIDANCE_PASSIVE_UP_RE.search(clause):
            _add_unique(pos_hits, ("guidance_raise", "us-stock"))
        if _US_GUIDANCE_DOWN_RE.search(clause) or _US_GUIDANCE_PASSIVE_DOWN_RE.search(clause):
            _add_unique(neg_hits, ("guidance_cut", "us-stock"))
        if _US_EARNINGS_BEAT_RE.search(clause):
            _add_unique(pos_hits, ("earnings_beat", "us-stock"))
        if _US_EARNINGS_MISS_RE.search(clause):
            _add_unique(neg_hits, ("earnings_miss", "us-stock"))
        if _US_CAPITAL_RETURN_RE.search(clause):
            _add_unique(pos_hits, ("us_capital_return", "us-stock"))

        if _CN_EARNINGS_UP_RE.search(clause):
            _add_unique(pos_hits, ("cn_earnings_preannouncement_positive", "a-share"))
        elif _HK_PROFIT_ALERT_UP_RE.search(clause):
            _add_unique(pos_hits, ("hk_profit_alert_positive", "hk-stock"))

        if _HK_PROFIT_ALERT_DOWN_RE.search(neg_clause):
            _add_unique(neg_hits, ("hk_profit_alert_negative", "hk-stock"))
        if _HK_BUYBACK_RE.search(clause):
            _add_unique(pos_hits, ("hk_buyback", "hk-stock"))
        if _HK_DIVIDEND_UP_RE.search(clause):
            _add_unique(pos_hits, ("hk_dividend_positive", "hk-stock"))
        elif _HK_DIVIDEND_ROUTINE_RE.search(clause):
            _add_unique(neutral_hits, ("hk_dividend", "hk-stock"))

        # When a clause explicitly reports turning from loss to profit ("扭亏为盈"),
        # strip generic "亏损" tokens from the negative-pattern view unless explicit negative loss terms appear.
        cn_neg_view = re.sub(r"亏损|虧損", "", neg_clause) if has_turnaround else neg_clause
        if _CN_EARNINGS_DOWN_RE.search(cn_neg_view):
            _add_unique(neg_hits, ("cn_earnings_preannouncement_negative", "a-share"))
        if _CN_BUYBACK_STAKE_UP_RE.search(clause):
            _add_unique(pos_hits, ("cn_buyback_or_stake_increase", "a-share"))
        if _CN_STAKE_DOWN_RE.search(clause):
            _add_unique(neg_hits, ("cn_stake_reduction", "a-share"))

    all_signals = [c for c, _ in pos_hits] + [c for c, _ in neg_hits] + [c for c, _ in neutral_hits]
    if pos_hits and neg_hits:
        return {
            "matched": True,
            "direction": "uncertain",
            "sign": 0,
            "category": "conflicting_signals",
            "language": language,
            "market_hint": pos_hits[0][1],
            "conflict": True,
            "matched_signals": all_signals,
        }
    if pos_hits:
        cat, mkt = pos_hits[0]
        return {
            "matched": True,
            "direction": "up",
            "sign": 1,
            "category": cat,
            "language": language,
            "market_hint": mkt,
            "conflict": False,
            "matched_signals": all_signals,
        }
    if neg_hits:
        cat, mkt = neg_hits[0]
        return {
            "matched": True,
            "direction": "down",
            "sign": -1,
            "category": cat,
            "language": language,
            "market_hint": mkt,
            "conflict": False,
            "matched_signals": all_signals,
        }
    if neutral_hits:
        cat, mkt = neutral_hits[0]
        return {
            "matched": True,
            "direction": "neutral",
            "sign": 0,
            "category": cat,
            "language": language,
            "market_hint": mkt,
            "conflict": False,
            "matched_signals": all_signals,
        }
    return {
        "matched": False,
        "direction": "neutral",
        "sign": 0,
        "category": "unclassified",
        "language": language,
        "market_hint": "unknown",
        "conflict": False,
        "matched_signals": [],
    }

# This route is a research hypothesis. A confirmed rise in the issuer's comparable
# guidance supports the hypothesized sign, without proving a tradable price effect.
_GUIDANCE = re.compile(
    r"(?:the company|we) (raises|raise|lowers|lower) (?:its|our) "
    r"(?:full-year|fiscal year) (revenue|diluted earnings per share) guidance\.",
    re.IGNORECASE,
)
_METRICS = {"revenue": "issuer_revenue_guidance", "diluted earnings per share": "issuer_diluted_eps_guidance"}


def requires_material(registered_at):
    return registered_at >= MATERIAL_CUTOVER


def protocol_for_clock(clock_version, *, frozen=False, material=False, four_arm=False, v5=False):
    if material:
        base = STRICT_US_FIXED_PROTOCOL if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION else FIXED_PROTOCOL
        if four_arm:
            if v5:
                return {
                    **base,
                    "version": base["version"].replace("-v2", "-four-arm-v5"),
                    "news_evidence": "dynamic 231-stock issuer & bilingual US/HK/CN guidance/earnings bound to primary source",
                    "surprise": "verified surprise in the same guidance/earnings metric and reporting period",
                    "issuer_universe": "dynamic-231-stock-map",
                    "market_friction_schedule": MARKET_FRICTION_SCHEDULE,
                    "statistical_inference": "stationary_block_bootstrap+clark_west+dm_hln+bh_fdr+dsr",
                }
            return {**base, "version": base["version"].replace("-v2", "-four-arm-v4"),
                    "news_evidence": "issuer and direction bound to the original guidance statement",
                    "surprise": "verified surprise in the same guidance metric and reporting period"}
        return {**base, "version": base["version"].replace("-v2", "-material-v3"),
                "news_evidence": "visible primary source bytes, active effect and separately verified surprise"}
    if clock_version == equity_trial_clock.STRICT_US_CLOCK_VERSION:
        return STRICT_US_FIXED_PROTOCOL if frozen else STRICT_US_PROTOCOL
    return FIXED_PROTOCOL if frozen else PROTOCOL


def uses_four_arms(protocol):
    return isinstance(protocol, dict) and protocol.get("version", "").endswith(("-four-arm-v4", "-four-arm-v5"))


def uses_v5_protocol(protocol):
    if isinstance(protocol, str):
        return protocol.endswith("-four-arm-v5") or protocol == PROTOCOL_V5
    return isinstance(protocol, dict) and protocol.get("version", "").endswith("-four-arm-v5")


_MARKET_EXCHANGE_DOMAINS: dict[str, tuple[str, ...]] = {
    "a-share": ("sse.com.cn", "szse.cn", "bse.cn", "cninfo.com.cn"),
    "hk-stock": ("hkex.com.hk", "hkexnews.hk"),
    "us-stock": ("sec.gov", "nyse.com", "nasdaqtrader.com", "cboe.com"),
}


def _url_matches_market_exchange(url: str, market: str) -> bool:
    allowed = _MARKET_EXCHANGE_DOMAINS.get(market)
    if not allowed:
        return False
    parts = urlsplit(str(url or ""))
    if parts.scheme.lower() != "https" or parts.username is not None or parts.password is not None:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    return bool(host) and any(host == dom or host.endswith(f".{dom}") for dom in allowed)


def _short_us_ticker_matches(quote: str, ticker: str) -> bool:
    """Match short ASCII US tickers (len <= 4) case-sensitively with explicit ticker context/delimiters."""
    t = re.escape(ticker.upper())
    pattern = (
        rf"(?:\(\s*(?:(?:NYSE|NASDAQ|AMEX|ARCA|CBOE|US)\s*[:：/]\s*)?{t}\s*\))"
        rf"|(?:\[\s*(?:(?:NYSE|NASDAQ|AMEX|ARCA|CBOE|US)\s*[:：/]\s*)?{t}\s*\])"
        rf"|(?:(?<![A-Za-z0-9])\${t}(?![A-Za-z0-9]))"
        rf"|(?:(?<![A-Za-z0-9])(?:NYSE|NASDAQ|AMEX|ARCA|CBOE)\s*[:：/]?\s*{t}(?![A-Za-z0-9]))"
    )
    return bool(re.search(pattern, quote))


def _quote_mentions_issuer(quote: str, issuer: str, *, v5: bool = False, issuer_map: dict[str, dict[str, Any]] | None = None) -> bool:
    if not v5:
        issuer_name = {"us-stock:CRM": "Salesforce", "us-stock:NVDA": "NVIDIA"}.get(issuer)
        return issuer_name is not None and bool(re.search(rf"\b{re.escape(issuer_name)}\b", quote, re.IGNORECASE))
    imap = issuer_map if issuer_map is not None else _default_issuer_map()
    entry = resolve_issuer_entry(issuer, imap)
    if entry is None:
        return False
    market = entry.get("market", "")
    us_ticker_codes = (
        {entry["code"].upper(), entry["code"].replace("-", ".").upper()}
        if market == "us-stock" and entry.get("code")
        else set()
    )
    for alias in entry.get("aliases", ()):
        if len(alias) < 2:
            continue
        if alias.isascii():
            if len(alias) <= 4:
                if market == "us-stock" and alias.upper() in us_ticker_codes:
                    if _short_us_ticker_matches(quote, alias):
                        return True
                    continue
                # Short non-ticker ASCII acronyms (e.g. HSBC, TSMC, BYD) match case-sensitively
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", quote):
                    return True
                continue
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])", quote, re.IGNORECASE):
                return True
        elif alias in quote:
            return True
    return False


def verified_effects(event, resolved, read, *, v5=False, issuer_map=None):
    """Accept a direct issuer's confirmed guidance revision attested in its own words."""
    issuer = event.get("issuer_id")
    if not isinstance(issuer, str):
        return []
    imap = None
    if v5:
        imap = issuer_map if issuer_map is not None else _default_issuer_map()
        issuer_entry = resolve_issuer_entry(issuer, imap)
        if issuer_entry is None:
            return []
        market = issuer_entry["market"]
        source_kind = event.get("source_kind")
        if source_kind == "issuer":
            if not event_evidence.event_source_valid(event["source_url"], "issuer", issuer):
                # In v5, market-matched exchange filings (HKEXnews/CNINFO/SSE/SZSE/SEC) also qualify
                if not (
                    event_evidence.event_source_valid(event["source_url"], "exchange", issuer)
                    and _url_matches_market_exchange(event["source_url"], market)
                ):
                    return []
        elif source_kind == "exchange":
            if not (
                event_evidence.event_source_valid(event["source_url"], "exchange", issuer)
                and _url_matches_market_exchange(event["source_url"], market)
            ):
                return []
        else:
            return []
    else:
        if not event_evidence.event_source_valid(event["source_url"], "issuer", issuer):
            return []
        if event.get("source_kind") != "issuer":
            return []

    roles = news_materials.checked_material_roles(event, read)
    if "primary" not in roles:
        return []
    quote = next(doc["quote"] for doc in event["material"]["documents"] if doc["role"] == "primary")
    if v5 and not _quote_mentions_issuer(quote, issuer, v5=True, issuer_map=imap):
        return []
    match = _GUIDANCE.match(quote.strip())
    direction = None
    metric = None
    if match:
        verb, metric = (value.casefold() for value in match.groups())
        direction = "up" if verb.startswith("raise") else "down"
    elif v5:
        # Classify strictly on the verified primary source quote (NEVER unverified editorial headline)
        classified = classify_bilingual_issuer_event(quote)
        if classified["matched"] and not classified["conflict"] and classified["direction"] in {"up", "down"}:
            direction = classified["direction"]
    if direction is None:
        return []

    # The qualitative revision supplies one leg. An independently evidenced
    # observation/expectation in the same issuer's named metric supplies the other.
    actual, expectation = event.get("actual"), event.get("expectation")
    if metric is not None:
        same_metric = all(
            isinstance(doc, dict)
            and doc.get("metric_id") == _METRICS[metric]
            and doc.get("issuer_id") == issuer
            and str(doc.get("source_label", "")).casefold() == metric
            for doc in (actual, expectation)
        )
    elif v5:
        same_metric = (
            isinstance(actual, dict)
            and isinstance(expectation, dict)
            and bool(actual.get("metric_id"))
            and actual.get("metric_id") == expectation.get("metric_id")
            and actual.get("issuer_id") == issuer
            and expectation.get("issuer_id") == issuer
            and actual.get("period") == expectation.get("period")
            and actual.get("unit") == expectation.get("unit")
        )
    else:
        same_metric = False

    surprise = resolved.get("surprise") if same_metric and "expectation" in roles else None
    if surprise:
        expected_quote = next(doc["quote"] for doc in event["material"]["documents"] if doc["role"] == "expectation")
        # A manual issuer label cannot be transferred to another company's poll.
        if not _quote_mentions_issuer(expected_quote, issuer, v5=v5, issuer_map=issuer_map):
            surprise = None

    effects = []
    for horizon in (1, 5):
        matches = [e for e in event.get("exposures", []) if e["instrument_id"] == issuer
                   and e["horizon_sessions"] == horizon]
        if {e["direction"] for e in matches} == {direction}:
            effects.append({"instrument_id": issuer, "horizon_sessions": horizon,
                            "document_sha256": news_materials.primary_source_digest(event, read),
                            "direction": 1 if direction == "up" else -1,
                            "surprise": (1 if surprise > 0 else -1) if surprise else 0})
    return effects


def eligible_events(calendar, timestamp, *, require_material=None, material_reader=None, four_arm=False, v5=False, issuer_map=None):
    cutoff = event_evidence.cutoff_time(timestamp)
    first = cutoff - timedelta(hours=PROTOCOL["news_window_hours"])
    strict = requires_material(cutoff) if require_material is None else require_material
    records = event_evidence.policy_news({"event_records": calendar.get("event_records", [])}, timestamp,
        purpose="direction" if strict else "context", material_reader=material_reader)
    records = sorted((r for r in records if r.get("source_kind") in {"authority", "issuer", "exchange"}
                   and r.get("status") in {"confirmed", "effective"}
                   and first <= event_evidence.cutoff_time(r["published_at"]) <= cutoff),
                  key=lambda r: r["event_id"])
    if not four_arm:
        return records
    originals = {}
    for item in calendar.get("event_records", []):
        if event_evidence.event_record_error(item, validate_materials=False):
            continue
        key = item["event_id"], item["revision"]
        if key in originals:
            raise ValueError("Duplicate original issuer event version in the assessment window")
        originals[key] = item
    return [
        {**r, "trial_effects": verified_effects(originals[r["event_id"], r["revision"]], r, material_reader, v5=v5, issuer_map=issuer_map)}
        for r in records
    ]


def _surprise_direction(event, exposure):
    surprise = event.get("surprise")
    sensitivity = {"up": 1, "down": -1}.get(exposure.get("sensitivity_to_positive_surprise"))
    if not surprise or not sensitivity:
        return 0
    try:
        known = event_evidence.cutoff_time(exposure["sensitivity_as_of"])
        release = event_evidence.cutoff_time(event["published_at"])
        source = urlsplit(exposure["sensitivity_source_url"])
        if (known >= release or source.scheme != "https" or not source.hostname or source.username or source.password):
            return 0
    except (KeyError, ValueError, TypeError):
        return 0
    return sensitivity if surprise > 0 else -sensitivity


def _by_security(events, *, reject_conflicts=True):
    by_security = defaultdict(dict)
    candidates = defaultdict(lambda: defaultdict(set))
    for event in events:
        for exposure in event.get("exposures", []):
            direction = {"up": 1, "down": -1}.get(exposure.get("direction"))
            if reject_conflicts and exposure.get("direction") == "uncertain":
                direction = 0
            if direction is None or not exposure.get("mechanism") or not exposure.get("invalidation"):
                continue
            key = exposure.get("instrument_id"), exposure.get("horizon_sessions")
            signal = direction, _surprise_direction(event, exposure)
            if reject_conflicts:
                candidates[key][event["event_id"]].add(signal)
            else:
                by_security[key][event["event_id"]] = signal
    for key, entries in candidates.items():
        for identity, signals in entries.items():
            directions, surprises = map(set, zip(*signals))
            if len(directions) == 1 and 0 not in directions:
                by_security[key][identity] = directions.pop(), surprises.pop() if len(surprises) == 1 else 0
    return by_security


def forecasts(rows, events, *, reject_conflicts=True, four_arm=False):
    """Assign signed changes only to named securities, matching the stated horizon."""
    if four_arm:
        by_security = defaultdict(dict)
        documents = defaultdict(set)
        for event in events:
            for effect in event["trial_effects"]:
                key = effect["instrument_id"], effect["horizon_sessions"]
                document = key, effect["document_sha256"]
                documents[document].add((effect["direction"], effect["surprise"], event["event_id"]))
        for (key, _), versions in documents.items():
            directions = {(direction, surprise) for direction, surprise, _ in versions}
            if len(directions) == 1:
                by_security[key][min(event for _, _, event in versions)] = directions.pop()
        repeated = by_security
    else:
        by_security = _by_security(events, reject_conflicts=reject_conflicts)
        repeated = _by_security([*events, *events], reject_conflicts=reject_conflicts)
    def shifts_for(evidence):
        return (mean(s for s, _ in evidence.values()), mean(delta for _, delta in evidence.values())) if evidence else (0, 0)

    eligible = sorted((r for r in rows if r["target"] == "absolute" and r["horizon"] in {1, 5}
                       and r.get("price_probability") is not None), key=lambda r: (r["horizon"], r["key"]))
    shifts = {}
    for row in eligible:
        key = row["key"], row["horizon"]
        evidence = by_security[key]
        shifts[key] = shifts_for(evidence)
    # Same-date permutation preserves the marginal news distribution without seeing future articles.
    shuffled = {}
    for horizon in {r["horizon"] for r in eligible}:
        keys = sorted((k for k in shifts if k[1] == horizon), key=lambda k: sha256(k[0].encode()).digest())
        for i, key in enumerate(keys):
            shuffled[key] = shifts[keys[(i + 1) % len(keys)]]
    predictions = {}
    for row in eligible:
        key = row["key"], row["horizon"]
        base = row["probability"]
        def adjust(shift):
            if four_arm and not any(shift):
                return base
            return round(max(0., min(1., base + PROTOCOL["news_shift"] * shift[0]
                                     + PROTOCOL["surprise_shift"] * shift[1])), 8)
        direction, surprise = shifts[key]
        predictions[key] = {
            "price": row["price_probability"], "price_and_earnings": base, "news": adjust((direction, 0)),
            "news_and_surprise": adjust((direction, surprise)), "shuffled": adjust(shuffled[key]),
            "reversed": adjust((-direction, -surprise)), "duplicated": adjust(shifts_for(repeated[key])),
            "event_ids": sorted(by_security[key]),
        }
        if four_arm:
            predictions[key]["surprise_event_ids"] = sorted(
                event for event, (_, effect) in by_security[key].items() if effect
            )
    return predictions


def report(batches, packets):
    """Apply the predeclared test once, on equal-weight non-overlapping forecast dates."""
    grouped = defaultdict(lambda: defaultdict(list))
    outstanding = defaultdict(Counter)
    excluded = Counter()
    excluded_dates = defaultdict(Counter)
    issued = Counter()
    horizons = defaultdict(lambda: defaultdict(set))
    events_by_origin = defaultdict(set)
    protocols = {}

    def registered_protocol(batch):
        material = "material_sha256" in batch.get("experiment", {})
        if batch.get("issued_at") and requires_material(event_evidence.cutoff_time(batch["issued_at"])) != material:
            return None
        proto = batch.get("experiment", {}).get("protocol")
        expected = protocol_for_clock(
            batch.get("clock_version", 1),
            frozen=batch.get("evidence_version") == 2,
            material=material,
            four_arm=uses_four_arms(proto),
            v5=uses_v5_protocol(proto),
        )
        return expected if proto == expected else None

    def has_registered_protocol(batch):
        return registered_protocol(batch) is not None

    split_us = any(
        has_registered_protocol(batch)
        and equity_trial_clock.us_issue_window(batch) == equity_trial_clock.US_CLOCK_STRICT
        for batch in batches.values()
    )

    def group_for(batch, row):
        window = equity_trial_clock.us_issue_window(batch) if split_us else ""
        protocol = registered_protocol(batch)
        group = batch["method_version"], batch["market"], row["horizon"], window, protocol["version"]
        protocols[group] = protocol
        return group

    for batch in batches.values():
        if not has_registered_protocol(batch):
            continue
        for row in batch["rows"]:
            if row.get("news_trial"):
                group = group_for(batch, row)
                origin = batch["origin"]
                outstanding[group][origin] += 1
                if row.get("target_date"):
                    horizons[group][origin].add(row["target_date"])
                if row["news_trial"]["event_ids"]:
                    events_by_origin[group].add(origin)
                issued[group] += 1
    settled = set()
    for packet in packets.values():
        batch = batches[packet["batch_sha256"]]
        if not has_registered_protocol(batch):
            continue
        for item in packet["outcomes"]:
            row = batch["rows"][item["row"]]
            forecast = row.get("news_trial")
            if not forecast:
                continue
            group = group_for(batch, row)
            origin = batch["origin"]
            identity = packet["batch_sha256"], item["row"]
            if identity in settled:
                raise ValueError("同一公告对照预测重复结算")
            settled.add(identity)
            outstanding[group][origin] -= 1
            if item.get("end"):
                if row.get("target_date") and item["end"] != row["target_date"]:
                    raise ValueError("公告试验终值日期与登记不符")
                horizons[group][origin].add(item["end"])
            if item.get("status") != "已结算":
                excluded[group] += 1
                excluded_dates[group][origin] += 1
                continue
            result = item["outcome"]
            losses = {k: (forecast[k] - result) ** 2 for k in PROTOCOL["alternatives"]}
            execution = item.get("news_trial_execution_return")
            base = "price_and_earnings"
            candidate = "news_and_surprise"
            net_gain = None
            net_returns = None
            if execution is not None:
                proto_obj = protocols[group]
                if uses_v5_protocol(proto_obj) and batch["market"] in MARKET_FRICTION_SCHEDULE:
                    cost = MARKET_FRICTION_SCHEDULE[batch["market"]]["total_roundtrip_bps"] / 10000
                else:
                    cost = 2 * (PROTOCOL["fee_bps_per_side"] + PROTOCOL["slippage_bps_per_side"]) / 10000
                trade = int(forecast[candidate] >= PROTOCOL["participation_probability"])
                ref = int(forecast[base] >= PROTOCOL["participation_probability"])
                net_returns = trade * (execution - cost), ref * (execution - cost)
                net_gain = net_returns[0] - net_returns[1]
            regime = "偏强" if forecast["price"] >= .55 else "偏弱" if forecast["price"] <= .45 else "中性"
            grouped[group][origin].append((losses, net_gain, bool(forecast["event_ids"]), regime, net_returns))
    groups = []
    for group in sorted(issued):
        version, market, horizon, us_window, protocol_version = group
        # A new time window has its own fixed testing family. It cannot
        # change the previous protocol's pilot and holdout sample sizes.
        protocol = protocols[group]
        family_size = protocol["family_size"]
        dates = grouped[group]
        # Never advance a fixed holdout past an unresolved earlier cross-section.
        planned = []
        last_end = ""
        for day in sorted(outstanding[group]):
            if day < last_end:
                continue
            if not horizons[group][day]:
                break
            last_end = max(horizons[group][day])
            planned.append(day)
        first_pending = next((day for day in planned if outstanding[group][day]), None)

        def daily_scores(day):
            rows = dates[day]
            daily = {k: mean(r[0][k] for r in rows) for k in PROTOCOL["alternatives"]}
            daily["net_gain"] = mean(r[1] for r in rows) if all(r[1] is not None for r in rows) else None
            daily["net_returns"] = ([mean(r[4][i] for r in rows) for i in (0, 1)]
                                    if daily["net_gain"] is not None else None)
            daily["has_event"] = day in events_by_origin[group]
            return day, daily

        independent = [
            daily_scores(day) for day in planned if day in dates and (not first_pending or day < first_pending)
        ]
        regimes = {}
        for label in ("偏强", "中性", "偏弱"):
            samples = []
            for day, _ in independent:
                matched = [r for r in dates[day] if r[3] == label]
                if matched:
                    samples.append(mean(r[0]["price_and_earnings"] - r[0]["news_and_surprise"] for r in matched))
            regimes[label] = {"independent_dates": len(samples), "mean_gain": mean(samples) if samples else None}
        size = PROTOCOL["pilot_dates"]
        minimum = PROTOCOL["minimum_gain"]
        def gain(day):
            return day[1]["price_and_earnings"] - day[1]["news_and_surprise"]
        z = NormalDist().inv_cdf(1 - PROTOCOL["alpha"] / family_size)
        required = None
        held, holdout = [], []
        event_dates = [i for i, day in enumerate(planned) if day in events_by_origin[group]]
        if len(event_dates) >= size:
            pilot_end = event_dates[size - 1] + 1
            pilot = planned[:pilot_end]
            if all(day in dates and not (outstanding[group][day] or excluded_dates[group][day]) for day in pilot):
                sd = stdev(gain(daily_scores(day)) for day in planned[:pilot_end])
                required = max(size, ceil(((z + NormalDist().inv_cdf(PROTOCOL["power"])) * sd / minimum) ** 2))
                holdout_end = event_dates[size + required - 1] + 1 if len(event_dates) >= size + required else len(planned)
                holdout = planned[pilot_end:holdout_end]
                held = [daily_scores(day) for day in holdout
                        if day in dates and not (outstanding[group][day] or excluded_dates[group][day])]
        bounds = {}
        held_events = sum(day[1]["has_event"] for day in held)
        held_excluded = sum(excluded_dates[group][day] for day in holdout)
        held_pending = sum(outstanding[group][day] for day in holdout)
        drawdowns = None
        if required is not None and held_events == required and not (held_excluded or held_pending):
            def lower(xs):
                n = len(xs)
                block = ceil(n ** (1 / 3))
                rng = Random(8263)
                samples = []
                sums = [0., *accumulate(xs + xs)]
                for _ in range(1999):
                    total = 0.
                    for offset in range(0, n, block):
                        start = rng.randrange(n)
                        total += sums[start + min(block, n - offset)] - sums[start]
                    samples.append(total / n)
                return sorted(samples)[int(len(samples) * PROTOCOL["alpha"] / family_size)]
            bounds["brier_gain"] = lower(list(map(gain, held)))
            for control in ("shuffled", "reversed"):
                bounds[control] = lower([x[1][control] - x[1]["news_and_surprise"] for x in held])
            returns = [x[1]["net_gain"] for x in held]
            if all(x is not None for x in returns):
                bounds["net_gain"] = lower(returns)
                drawdowns = []
                for side in (0, 1):
                    nav = peak = 1.
                    drawdown = 0.
                    for _, values in held:
                        nav *= max(0., 1. + values["net_returns"][side])
                        peak = max(peak, nav)
                        drawdown = max(drawdown, 1. - nav / peak)
                    drawdowns.append(drawdown)
        avg = {k: mean(x[1][k] for x in independent) if independent else None for k in PROTOCOL["alternatives"]}
        groups.append({
            "issued_rows": issued[group], "excluded_rows": excluded[group], "pending_rows": sum(outstanding[group].values()),
            "market": market, "method_version": version, "horizon": horizon, "issued_dates_scored": len(dates),
            **({"us_issue_window": us_window} if us_window else {}),
            "independent_dates": len(independent), "pilot_event_dates": min(size, len(event_dates)),
            "holdout_dates": len(held), "holdout_event_dates": held_events, "required_holdout_event_dates": required, "mean_brier": avg,
            "holdout_excluded_rows": held_excluded, "holdout_max_drawdowns": drawdowns,
            "holdout_first": holdout[0] if holdout else None, "holdout_last": holdout[-1] if holdout else None,
            "regimes": regimes, "lower_bounds": bounds, "event_matched_outcomes": sum(r[2] for rows in dates.values() for r in rows),
            **({"protocol_version": protocol_version, "planned_non_overlapping_dates": len(planned),
                "planned_holdout_dates": len(holdout), "holdout_pending_rows": held_pending}
               if protocol in (FIXED_PROTOCOL, STRICT_US_FIXED_PROTOCOL) or "news_evidence" in protocol else {}),
            "status": "前瞻已验证" if (
                "news_evidence" not in protocol and horizon == 5 and held_excluded == 0 and drawdowns is not None
                and drawdowns[0] - drawdowns[1] <= PROTOCOL["maximum_excess_drawdown"]
                and bounds.get("brier_gain", 0) > minimum
                and all(bounds.get(k, 0) > 0 for k in ("net_gain", "shuffled", "reversed"))
            ) else "试验中",
        })
    return {
        "protocol": PROTOCOL,
        "groups": groups,
        **({"material_protocols": {p["version"]: p for p in protocols.values() if "news_evidence" in p}}
           if any("news_evidence" in p for p in protocols.values()) else {}),
        **({"strict_us_protocol": STRICT_US_PROTOCOL} if split_us else {}),
        **({"fixed_protocol": FIXED_PROTOCOL, "strict_us_fixed_protocol": STRICT_US_FIXED_PROTOCOL}
           if any(p in (FIXED_PROTOCOL, STRICT_US_FIXED_PROTOCOL) for p in protocols.values()) else {}),
    }
