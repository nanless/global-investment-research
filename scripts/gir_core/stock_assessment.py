"""Shared contracts between stock fundamentals, scoring and the public screener."""
from __future__ import annotations

from typing import Any

# Annual / quote / implied-EPS multiples share a legacy numeric field.  Its
# provenance, NOT the field name, determines what can be shown and pooled.
PE_BASIS = {
    "px_eps": "annual", "px_xbrl": "annual", "px_vc_sec": "annual",
    "hk_px_eps": "annual", "sc_adj_ey": "adjusted", "cn_adj_eps": "adjusted",
    "ah_pe": "ah_shared", "hk_qt": "rolling", "cn_qt": "rolling",
}
PE_LABELS = {
    "annual": "年报静态市盈率", "adjusted": "股本调整后年报市盈率",
    "ah_shared": "两地共用盈利估算市盈率", "rolling": "行情滚动市盈率",
}


def guardrail_names(summary: dict[str, Any]) -> list[str]:
    """Retain every warning when crossing the verbose / compact schema boundary."""
    full = summary.get("guardrails")
    values = (
        summary.get("active_guardrails"),
        full.get("triggered") if isinstance(full, dict) else None,
    )
    return list(dict.fromkeys(
        key for seq in values if isinstance(seq, (tuple, list))
        for key in seq if isinstance(key, str) and key
    ))


def stock_observation(left: str, right: str, blocked: bool) -> dict[str, Any]:
    """No stock-specific promotion exists. Never infer it from market scores."""
    lhs = {
        "strong_dip": "估值与回撤评分较高", "staged_value": "估值与回撤评分偏高",
        "watch_wait": "估值与回撤评分居中", "no_dip_knife": "估值与回撤评分低",
    }.get(left, "估值与回撤待核")
    rhs = {
        "right_go": "趋势较强", "right_probe": "趋势偏强", "right_defend": "趋势偏弱",
    }.get(right, "趋势待核")
    if blocked:
        lhs = rhs = "风险限制"
    return {
        "action_authorized": False,
        "left_badge": lhs, "left_label": lhs, "right_badge": rhs, "right_label": rhs,
        "combined_label": "风险限制，禁新买" if blocked else "仅显示估值、回撤和趋势，不提供交易方案",
        "left_tranche_plan": "",
    }
