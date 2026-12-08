"""Authorize a new gold allocation from the same edition's verified gate state."""
from __future__ import annotations

from datetime import datetime, timedelta
import math
import re

from .time_cst import CST, edition_window, parse_iso_aware

ENTRY_GATE_IDS = ("real_yield", "rate_spread", "vix", "ny_close")

ASHARE_GOLD_LOCKED_STOCKS: frozenset[str] = frozenset({"600547", "601899"})
GOLD_LOCKED_STOCK_CODES: frozenset[str] = frozenset({
    "600547",
    "601899",
    "02899.HK",
    "06181.HK",
    "01929.HK",
    "NEM",
    "FCX",
})
GOLD_DOSSIER_KEYS: frozenset[str] = frozenset({
    "a-share:600547",
    "a-share:601899",
    "hk-stock:02899.HK",
    "hk-stock:06181.HK",
    "hk-stock:01929.HK",
    "us-stock:NEM",
    "us-stock:FCX",
})

GOLD_COMMODITY_IDS: frozenset[str] = frozenset({
    "gold",
    "cmd_XAU",
    "cmd_GC",
    "cmd_AU0",
    "cmd_Au9999",
    "cmd_AuTD",
    "XAU",
    "XAUUSD",
    "GC",
    "AU0",
})

PHYSICAL_GOLD_ETF_CODES: frozenset[str] = frozenset({
    "518660",
    "518880",
    "518850",
    "159934",
    "159937",
    "518800",
    "02840",
    "02840.HK",
    "03081",
    "03081.HK",
    "GLD",
    "IAU",
    "IAUM",
    "GLDM",
    "IGLN",
})

GOLD_MINER_ETF_CODES: frozenset[str] = frozenset({
    "517520",
    "159562",
    "GDX",
    "GDXJ",
})

GOLD_ETF_CODES: frozenset[str] = PHYSICAL_GOLD_ETF_CODES | GOLD_MINER_ETF_CODES

GOLD_EXTRA_STOCK_CODES: frozenset[str] = frozenset({
    "600489",
    "600988",
    "000975",
    "01818.HK",
    "01787.HK",
    "02099.HK",
    "B",
    "AEM",
    "WPM",
    "FNV",
})

GOLD_EXTRA_DOSSIER_KEYS: frozenset[str] = frozenset({
    "a-share:600489",
    "a-share:600988",
    "a-share:000975",
    "hk-stock:01818.HK",
    "hk-stock:01787.HK",
    "hk-stock:02099.HK",
    "us-stock:B",
    "us-stock:AEM",
    "us-stock:WPM",
    "us-stock:FNV",
})


def gold_snapshot_time(snapshot: dict, *, edition: str | None, cutoff: str | None) -> datetime | None:
    """Return the known observation time of the requested edition's gold snapshot."""
    if not edition or snapshot.get("edition_id") != edition or not cutoff:
        return None
    try:
        full_time = parse_iso_aware(snapshot["as_of_cst"]) if "as_of_cst" in snapshot else None
        if "as_of_short" in snapshot:
            minute = datetime.strptime(snapshot["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=CST)
            if full_time is not None and full_time.replace(second=0, microsecond=0) != minute:
                return None
            observed_at = full_time or minute
        else:
            observed_at = full_time
        stop = parse_iso_aware(cutoff)
        start, end = edition_window(edition)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if observed_at is not None and start <= observed_at <= stop <= end and stop - observed_at <= timedelta(hours=6):
        return observed_at
    return None


def gold_buy_authorized(snapshot: dict, *, edition: str | None, cutoff: str | None) -> bool:
    if (
        snapshot.get("new_buy_allowed") is not True
        or snapshot.get("tier_code") not in ("Tier 1", "Tier 2", "Tier 3")
        or type(snapshot.get("tier1_passed")) is not int
        or snapshot.get("tier1_passed") != 4
        or type(snapshot.get("tier1_total")) is not int
        or snapshot.get("tier1_total") != 4
    ):
        return False
    gates = snapshot.get("tier1_gates")
    if not isinstance(gates, list) or len(gates) != 4 or any(
        not isinstance(gate, dict) or gate.get("passed") is not True for gate in gates
    ):
        return False
    if tuple(gate.get("id") for gate in gates) != ENTRY_GATE_IDS:
        return False
    return gold_snapshot_time(snapshot, edition=edition, cutoff=cutoff) is not None


def gold_dual_track_authorization(
    snapshot: dict,
    *,
    edition: str | None = None,
    cutoff: str | None = None,
    gold_prices: list[float] | tuple[float, ...] | None = None,
    cot_percentile: float | None = None,
) -> dict:
    """Authorize Gold Left-Side (Track A physical base) & Right-Side (Track B / 4-gate) independently.

    Strictly fail-closed:
      - If edition/cutoff is provided and `gold_snapshot_time` fails, BOTH Left and Right fail closed to False / 0.0%.
      - Right-side authorization equals `gold_buy_authorized()` (all 4 legacy gates + edition window).
      - Left-side Track A physical-gold base authorization requires verified snapshot timing (when bounded),
        non-halted state (`gold_hard_halt == False`), positive D1 `track_a_pct <= 7.0%`, and >= 2 verified
        left-side dip triggers (including onshore bubble cleared & vol normalized).
      - High-beta gold miners & miner ETFs NEVER unlock via Track A alone (`miners_right_locked = not right_authorized`).
    """
    from gold.entry_rules import evaluate_gold_left_right_gate

    # Verify all 4 canonical right-side gates strictly in BOTH time-bounded and unbounded modes
    gates = snapshot.get("tier1_gates")
    gates_ok = (
        isinstance(gates, list)
        and len(gates) == 4
        and all(isinstance(g, dict) and g.get("passed") is True for g in gates)
        and tuple(g.get("id") for g in gates) == ENTRY_GATE_IDS
    )
    time_bounded = (edition is not None) or (cutoff is not None)
    time_valid = (
        gold_snapshot_time(snapshot, edition=edition, cutoff=cutoff) is not None
        if time_bounded
        else True
    )
    right_ok = (
        gold_buy_authorized(snapshot, edition=edition, cutoff=cutoff)
        if time_bounded
        else (
            snapshot.get("new_buy_allowed") is True
            and snapshot.get("tier_code") in ("Tier 1", "Tier 2", "Tier 3")
            and type(snapshot.get("tier1_passed")) is int
            and snapshot.get("tier1_passed") == 4
            and type(snapshot.get("tier1_total")) is int
            and snapshot.get("tier1_total") == 4
            and gates_ok
        )
    )

    gdt = snapshot.get("gold_dual_track") if isinstance(snapshot.get("gold_dual_track"), dict) else None
    pboc = snapshot.get("pboc_gold_reserves_nov_2026") if isinstance(snapshot.get("pboc_gold_reserves_nov_2026"), dict) else {}
    pboc_months = pboc.get("consecutive_months_added")
    if pboc_months is None:
        # Scan any pboc_gold_reserves* key if month changes in future editions
        for k, v in snapshot.items():
            if str(k).startswith("pboc_gold_reserves") and isinstance(v, dict) and v.get("consecutive_months_added") is not None:
                pboc_months = v.get("consecutive_months_added")
                break

    lr = evaluate_gold_left_right_gate(
        dual_track=gdt if time_valid else None,
        spot_price_usd=snapshot.get("spot_gold_ny_close_usd") or snapshot.get("spot_gold_live_usd"),
        peak_price_usd=snapshot.get("spot_gold_2026_peak_usd"),
        gold_prices=gold_prices,
        sge_same_ts_premium_rmb=snapshot.get("sge_same_ts_premium_rmb"),
        pboc_consecutive_months=pboc_months,
        cot_percentile=cot_percentile,
        vix_close=snapshot.get("vix_close"),
        spread_2y_ff_bp=snapshot.get("spread_2y_ff_bp"),
        tier1_passed=snapshot.get("tier1_passed") if type(snapshot.get("tier1_passed")) is int else 0,
        tier1_total=snapshot.get("tier1_total") if type(snapshot.get("tier1_total")) is int else 4,
        right_four_gates_open=bool(right_ok and time_valid),
    )
    if not time_valid:
        lr["mode"] = "full_red_halt"
        lr["hard_halted"] = True
        lr["left_buy_allowed"] = False
        lr["left_buy_cap_pct"] = 0.0
        lr["right_buy_allowed"] = False
        lr["right_buy_cap_pct"] = 0.0
        lr["miners_right_locked"] = True
        lr["halt_reasons"] = list(lr.get("halt_reasons") or []) + ["黄金快照时效未通过当班截点核验"]
    return {
        "right_authorized": bool(lr["right_buy_allowed"]),
        "left_authorized": bool(lr["left_buy_allowed"]),
        "hard_halted": bool(lr["hard_halted"]),
        "mode": lr["mode"],
        "left_cap_pct": float(lr["left_buy_cap_pct"]),
        "right_cap_pct": float(lr["right_buy_cap_pct"]),
        "miners_right_locked": bool(lr["miners_right_locked"]),
        "left_eligible_codes": sorted(PHYSICAL_GOLD_ETF_CODES),
        "miner_locked_codes": sorted(GOLD_MINER_ETF_CODES | GOLD_LOCKED_STOCK_CODES | GOLD_EXTRA_STOCK_CODES),
        "left_right_detail": lr,
    }


_LEFT_TRACK_A_ANCHOR_RE = re.compile(
    r"左侧.{0,24}(?:Track\s*A|实物(?:黄金|金)?底仓|低费实物|实物金\s*ETF|实物黄金\s*ETF)"
    r"|(?:Track\s*A|实物(?:黄金|金)?底仓).{0,24}左侧",
    re.IGNORECASE,
)
_LEFT_TRACK_A_DISCIPLINE_RE = re.compile(
    r"(?:上限\s*\d+(?:\.\d+)?%|≤\s*\d+(?:\.\d+)?%|分\s*[2-4]\s*批|分批|限价)",
    re.IGNORECASE,
)
_LEFT_TRACK_A_FORBIDDEN_RE = re.compile(
    r"(?:金矿|矿股|矿基|黄金股|山东黄金|中金黄金|赤峰黄金|山金国际|紫金|招金|老铺黄金|周大福|纽蒙特|巴里克|伊格尔|"
    r"Barrick|Newmont|Agnico|Wheaton|Franco|Miners?|"
    r"(?<![A-Za-z0-9])(?:517520|159562|GDX|GDXJ|NEM|FCX|AEM|WPM|FNV|"
    r"601899|600547|600489|600988|000975|002155|02899|01818|01787|02099|06181|01929)(?:\.HK)?(?![A-Za-z0-9])|"
    r"满仓|梭哈|加杠杆|杠杆|期货|期金|追涨|追高|立刻|立即|全面|重仓|大举|直接买入|加仓买|"
    r"Track\s*B|允许新买|右侧(?:开仓|新买|买入|加仓|主攻))",
    re.IGNORECASE,
)
_LEFT_TRACK_A_PCT_RE = re.compile(r"([+\-−]?)\s*(\d+(?:\.\d+)?)\s*%")
_NON_ALLOC_PCT_PREFIX_RE = re.compile(
    r"(?:回撤|跌|降|波动|年化|费率|溢价|折价|分位|偏离|利率|税|实际利率|通胀|CPI|VIX|跌幅|回落|低于|折让)\s*$",
    re.IGNORECASE,
)


def gold_left_track_a_clause_allowed(
    clause: str,
    *,
    allow_left_track_a: bool = False,
    max_cap_pct: float = 7.0,
) -> bool:
    """Return True ONLY when verified `left_base_only` is active AND a single bounded sub-clause
    refers strictly to Left-Side Track A physical-gold staged base (<= min(7.0, max_cap_pct)),
    with zero miners/jewelry/leverage/chasing/aggressive sizing.

    Fail-closed by default (`allow_left_track_a=False`). Rejects multi-sentence or pipe-delimited
    inputs so forbidden actions can never be smuggled alongside a benign Track-A phrase.
    """
    if allow_left_track_a is not True or not isinstance(clause, str) or not clause.strip():
        return False
    if isinstance(max_cap_pct, bool) or not isinstance(max_cap_pct, (int, float)) or not math.isfinite(float(max_cap_pct)):
        return False
    cap_limit = min(7.0, float(max_cap_pct))
    if cap_limit <= 0.0:
        return False
    # Never authorize across sentence boundaries or Markdown table cells
    if re.search(r"[。！？；|\n]", clause):
        return False
    if _LEFT_TRACK_A_FORBIDDEN_RE.search(clause):
        return False
    if not (_LEFT_TRACK_A_ANCHOR_RE.search(clause) and _LEFT_TRACK_A_DISCIPLINE_RE.search(clause)):
        return False
    for m in _LEFT_TRACK_A_PCT_RE.finditer(clause):
        sign = m.group(1)
        try:
            val = float(m.group(2))
        except ValueError:
            return False
        if sign in ("-", "−") and not re.search(r"[\d%]\s*$", clause[:m.start()]):
            continue
        prefix = clause[max(0, m.start() - 12) : m.start()]
        if _NON_ALLOC_PCT_PREFIX_RE.search(prefix):
            continue
        if val > cap_limit + 1e-6:
            return False
    return True
