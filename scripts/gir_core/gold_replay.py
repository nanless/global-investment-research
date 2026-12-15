"""Bind cross-market right-side authorization to the edition's two D1 originals."""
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


def right_receipt_paths(gold: dict, market: dict) -> dict[str, Path]:
    """Mirror the short circuit in gold_buy_authorized, including stale and legacy snapshots."""
    if (gold.get("new_buy_allowed") is not True or not requires_gold_receipts(gold)
            or gold_snapshot_time(gold, edition=market.get("edition_id"), cutoff=market.get("as_of_cst")) is None):
        return {}
    dt = gold.get("gold_dual_track")
    refs = dt.get("input_receipts") if isinstance(dt, dict) else None
    if not isinstance(refs, dict):
        raise ValueError("黄金右侧授权缺少双轨输入凭证")
    commodity = validate_sha256(refs.get("commodity_sha256"))
    dfii10 = validate_sha256(refs.get("dfii10_sha256"))
    return {
        "gold_d1_commodity": Path(f"equity/state/non_equity_commodities/{commodity}.json"),
        "gold_d1_dfii10": Path(f"gold/evidence/{dfii10}.csv"),
    }


def verified_right_receipts(root: Path, gold: dict, market: dict) -> dict[str, Path]:
    """Missing, late or inconsistent inputs invalidate a capture even when live evaluation locks."""
    paths = right_receipt_paths(gold, market)
    if paths:
        root = root.resolve()
        for relative in paths.values():
            if (root / relative).resolve() != root / relative:
                raise ValueError(f"黄金双轨输入路径无效 {relative}")
        model, _, _ = replay_gold_inputs(root, gold)
        verify_gold_budget(gold["gold_dual_track"], model)
    return paths
