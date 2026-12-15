"""Reproducible four-gate gold budget with isolated price and rate receipts."""
from datetime import timedelta

from gold.dual_track_inputs import replay_gold_inputs
from scripts import freeze_research_inputs as freeze, panoramic_archive as archive
from scripts.gir_core.gold_authorization import ENTRY_GATE_IDS


EDITION = "2026-12-15_1800_r2"
CUTOFF = "2026-12-15T19:10:00+08:00"
MARKET = {"edition_id": EDITION, "as_of_cst": CUTOFF}
AT = freeze.instant(CUTOFF)


def put(root, relative, raw):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)


def opened_snapshot(root, edition=EDITION, stamp=AT):
    close = stamp.date() - timedelta(days=1)
    received = (stamp - timedelta(minutes=3)).isoformat()
    pairs = [[(close - timedelta(days=i)).isoformat(), 4200 - i] for i in range(250, -1, -1)]
    prices = freeze.encoded({"captured_at": received, "daily": {"cmd_XAU": {"received_at": received, "pairs": pairs}}})
    rates = ("observation_date,DFII10\n" + "".join(
        f"{close - timedelta(days=i)},2.5\n" for i in range(2520, 0, -1)
    )).encode()
    gold = {
        "edition_id": edition, "as_of_short": stamp.strftime("%Y-%m-%d %H:%M"), "new_buy_allowed": True,
        "tier_code": "Tier 1", "tier1_passed": 4, "tier1_total": 4,
        "tier1_gates": [{"id": key, "passed": True} for key in ENTRY_GATE_IDS],
        "sge_same_ts_premium_rmb": 1.0, "vix_close": 20, "spread_2y_ff_bp": 15,
        "spot_gold_ny_close_usd": 4200, "spot_gold_live_usd": 3900, "spot_gold_2026_peak_usd": 5200,
        "spot_gold_ny_close_date": close.isoformat(), "dfii10_fred_observation_date": close.isoformat(),
        "gvz_close": 21, "gold_dual_track": {"input_receipts": {
            "commodity_sha256": freeze.digest(prices), "dfii10_sha256": freeze.digest(rates),
            "dfii10_received_at": received,
        }},
    }
    put(root, f"equity/state/non_equity_commodities/{freeze.digest(prices)}.json", prices)
    put(root, f"gold/evidence/{freeze.digest(rates)}.csv", rates)
    model, _, _ = replay_gold_inputs(root, gold)
    for key in ("track_a_pct", "track_b_pct", "total_gold_cap_pct"):
        model[key] = round(model[key], 2)
    gold["gold_dual_track"].update(model)
    put(root, archive.GOLD, freeze.encoded(gold))
    return gold
