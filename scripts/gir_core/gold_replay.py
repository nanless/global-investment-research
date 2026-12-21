"""Bind cross-market dual-track (Track A left + Track B right) authorization to the edition's two D1 originals."""
from __future__ import annotations

from pathlib import Path
import sys

from .cas import validate_sha256
from .gold_authorization import gold_snapshot_time, requires_gold_receipts

# Fixed income discovers its input set under ReadScope. Load code before that audit.
if "." not in __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from gold.dual_track_inputs import replay_gold_inputs, verify_gold_budget


GOLD_KEYS = frozenset({"gold_d1_commodity", "gold_d1_dfii10"})
_ACTIVE_DUAL_TRACK_MODES = frozenset({"left_base_only", "dual_open", "right_probe_only"})


def _dual_track_active(gold: dict) -> bool:
    if gold.get("new_buy_allowed") is True:
        return True
    dt = gold.get("gold_dual_track")
    if isinstance(dt, dict):
        if dt.get("left_buy_allowed") is True or dt.get("right_buy_allowed") is True:
            return True
        if dt.get("mode") in _ACTIVE_DUAL_TRACK_MODES:
            return True
    return False


def _receipt_paths(gold: dict, market: dict, *, allow_left: bool) -> dict[str, Path]:
    active = _dual_track_active(gold) if allow_left else (gold.get("new_buy_allowed") is True)
    if (not active or not requires_gold_receipts(gold)
            or gold_snapshot_time(gold, edition=market.get("edition_id"), cutoff=market.get("as_of_cst")) is None):
        return {}
    dt = gold.get("gold_dual_track")
    refs = dt.get("input_receipts") if isinstance(dt, dict) else None
    if not isinstance(refs, dict):
        raise ValueError("黄金双轨授权缺少双轨输入凭证" if allow_left else "黄金新买授权缺少双轨输入凭证")
    commodity = validate_sha256(refs.get("commodity_sha256"))
    dfii10 = validate_sha256(refs.get("dfii10_sha256"))
    return {
        "gold_d1_commodity": Path(f"equity/state/non_equity_commodities/{commodity}.json"),
        "gold_d1_dfii10": Path(f"gold/evidence/{dfii10}.csv"),
    }


def dual_track_receipt_paths(gold: dict, market: dict) -> dict[str, Path]:
    """Pin both D1 originals (`gold_d1_commodity`, `gold_d1_dfii10`) whenever Track A or Track B is active."""
    return _receipt_paths(gold, market, allow_left=True)


def right_receipt_paths(gold: dict, market: dict) -> dict[str, Path]:
    """Pin D1 originals ONLY when right-side new buying is authorized (`new_buy_allowed is True`)."""
    return _receipt_paths(gold, market, allow_left=False)


def _verify_receipts(root: Path, gold: dict, paths: dict[str, Path]) -> dict[str, Path]:
    if paths:
        root = root.resolve()
        for relative in paths.values():
            if (root / relative).resolve() != root / relative:
                raise ValueError(f"黄金双轨输入路径无效 {relative}")
        model, _, _ = replay_gold_inputs(root, gold)
        verify_gold_budget(gold["gold_dual_track"], model)
    return paths


def verified_dual_track_receipts(root: Path, gold: dict, market: dict) -> dict[str, Path]:
    """Verify both D1 originals whenever Track A or Track B is active."""
    return _verify_receipts(root, gold, dual_track_receipt_paths(gold, market))


def verified_right_receipts(root: Path, gold: dict, market: dict) -> dict[str, Path]:
    """Verify D1 originals ONLY when right-side new buying is authorized (`new_buy_allowed is True`)."""
    return _verify_receipts(root, gold, right_receipt_paths(gold, market))
