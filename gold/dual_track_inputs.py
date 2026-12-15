"""Reproduce the edition's D1 budget from immutable, point-in-time source receipts."""
from __future__ import annotations

import csv
from datetime import date, datetime
from hashlib import sha256
from io import StringIO
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from .entry_rules import evaluate_gold_dual_track


def _evidence(folder: Path, digest: str, suffix: str) -> bytes:
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid gold evidence SHA-256")
    raw = (folder / (digest + suffix)).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("gold input receipt digest mismatch")
    return raw


def replay_gold_inputs(root: Path, snapshot: dict) -> tuple[dict, list[float], float | None]:
    """Use only complete NY closes, lagged FRED history, and the edition's GVZ.

    Intraday spot is used separately for left-side diagnostics, never for volatility.
    No fallback to the chart shard: its short window and unfinished bar change D1.
    """
    receipt = snapshot["gold_dual_track"]["input_receipts"]
    stop = datetime.strptime(snapshot["as_of_short"], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
    close = date.fromisoformat(snapshot["spot_gold_ny_close_date"])
    if datetime(close.year, close.month, close.day, 17, tzinfo=ZoneInfo("America/New_York")) > stop:
        raise ValueError("uncompleted gold session")

    def known(stamp: str) -> None:
        observed = datetime.fromisoformat(stamp)
        if observed.tzinfo is None or observed > stop:
            raise ValueError("gold evidence was not available by cutoff")

    known(receipt["dfii10_received_at"])
    archive = json.loads(_evidence(root / "equity/state/non_equity_commodities", receipt["commodity_sha256"], ".json"))
    known(archive["captured_at"])
    xau = archive["daily"]["cmd_XAU"]
    known(xau["received_at"])
    days = [(date.fromisoformat(day), value) for day, value in xau["pairs"] if day <= close.isoformat()]
    if len(days) < 200 or days[-1][0] != close or days[-1][1] != snapshot["spot_gold_ny_close_usd"]:
        raise ValueError("gold close or history disagrees with snapshot")
    prices = [v for _, v in days]
    if any(type(v) not in (float, int) or not math.isfinite(v) or v <= 0 for v in prices):
        raise ValueError("invalid XAU price history")
    if any(a[0] >= b[0] for a, b in zip(days, days[1:])):
        raise ValueError("unordered XAU history")

    # The current NY close is t. FRED can already contain t; exclude it by date.
    data = _evidence(root / "gold/evidence", receipt["dfii10_sha256"], ".csv")
    rates = []
    for row in csv.DictReader(StringIO(data.decode("utf-8-sig"))):
        day = date.fromisoformat(row["observation_date"])
        if day < close and row["DFII10"] not in ("", "."):
            rates.append((day, float(row["DFII10"])))
    if len(rates) < 2520 or any(a[0] >= b[0] for a, b in zip(rates, rates[1:])):
        raise ValueError("need 2520 ordered lagged DFII10 observations")
    if any(not math.isfinite(v) for _, v in rates[-2520:]):
        raise ValueError("non-finite lagged DFII10")
    if rates[-1][0].isoformat() > snapshot["dfii10_fred_observation_date"]:
        raise ValueError("lagged DFII10 later than verified FRED observation")
    if (close - rates[-1][0]).days > 7:
        raise ValueError("stale lagged DFII10")
    if rates[-1][0].isoformat() == snapshot["dfii10_fred_observation_date"] and rates[-1][1] != snapshot["dfii10_fred_official_pct"]:
        raise ValueError("lagged DFII10 differs from FRED observation")
    vol = snapshot["gvz_close"]
    if type(vol) not in (int, float) or not math.isfinite(vol) or vol <= 0:
        raise ValueError("invalid GVZ close")
    model = evaluate_gold_dual_track(
        gold_prices=prices, gvz_ann_pct=vol,
        dfii10_history_lag1=[v for _, v in rates[-2520:]],
    )
    cot = None
    for series in archive.get("indicators", ()):
        if series.get("id") != "cot_088691":
            continue
        known(series["received_at"])
        values = [(long - short) / oi for day, long, short, oi in series["points"]
                  if day <= close.isoformat() and oi > 0][-156:]
        if len(values) >= 12:
            last = values[-1]
            cot = round(100 * (sum(v < last for v in values) + 0.5 * values.count(last)) / len(values), 1)
        break
    return model, prices, cot


def verify_gold_budget(actual: dict, model: dict) -> None:
    """Compare all D1 inputs and outputs; snapshots express allocation caps to cents."""
    for key in ("gvz_ann_pct", "effective_vol_ann_pct", "realized_vol_20d_ann_pct",
                "sigma_target_ann_pct", "vol_scale", "tsmom_60_120", "tsmom_clipped",
                "dfii10_lag1_pct", "dfii10_pit_percentile", "dfii10_delta_60d_bp",
                "dfii10_macro_ramp", "macro_factor", "track_a_pct", "track_b_pct", "total_gold_cap_pct"):
        value = actual.get(key)
        expected = model[key]
        if key in ("track_a_pct", "track_b_pct", "total_gold_cap_pct"):
            expected = round(expected, 2)
        if type(value) not in (int, float) or value != expected:
            raise ValueError(f"gold_dual_track.{key}: got {value!r}, expected {expected!r}")
    if actual.get("status") != "ok" or actual.get("delta60_rescue_triggered") is not model["delta60_rescue_triggered"]:
        raise ValueError("invalid gold model status or rescue trigger")
