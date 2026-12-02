"""Five-observation sovereign yield intervals from a verified historical source vintage."""
from __future__ import annotations

from collections import deque
from math import floor, isfinite, sqrt
from pathlib import Path

if __package__:
    from . import non_equity_rates as rates
else:
    import non_equity_rates as rates

HORIZON = 5
VOL_WINDOW = 20
CALIBRATION_WINDOWS = 20
METHOD = "sovereign-five-observation-interval-v1"


def quantile(values, probability):
    ordered = sorted(values)
    rank = (len(ordered) - 1) * probability
    low = floor(rank)
    weight = rank - low
    return ordered[low] * (1 - weight) + ordered[min(low + 1, len(ordered) - 1)] * weight


def interval_score(actual, low, high):
    """Central 80% interval score; width and outside penalties in basis points."""
    return high - low + 10 * max(low - actual, actual - high, 0.0)


def rolling_intervals(points):
    """Both methods use identical preceding, fully settled, non-overlapping windows."""
    dates = sorted(points)
    levels = [float(points[day]) * 100 for day in dates]  # annual yield in % to basis points
    if not all(isfinite(yield_bp) for yield_bp in levels):
        raise ValueError("Non-finite yield in sovereign curve history")
    changes = [b - a for a, b in zip(levels, levels[1:])]
    calibration = deque(maxlen=CALIBRATION_WINDOWS)
    predictions = []
    for i in range(VOL_WINDOW, len(dates) - HORIZON, HORIZON):
        trailing = changes[i - VOL_WINDOW:i]
        scale = sqrt(sum(x * x for x in trailing) / VOL_WINDOW)
        if scale <= 0:
            # No observed volatility with which to standardize this outcome.
            calibration.append(None)
            continue
        realized = levels[i + HORIZON] - levels[i]
        if len(calibration) == CALIBRATION_WINDOWS and all(x is not None for x in calibration):
            raw = [value for value, _ in calibration]
            normalized = [ratio for _, ratio in calibration]
            predictions.append({
                "origin": dates[i], "settled": dates[i + HORIZON], "actual_bp": realized,
                "empirical": [quantile(raw, 0.1), quantile(raw, 0.9)],
                "scaled": [scale * quantile(normalized, 0.1), scale * quantile(normalized, 0.9)],
            })
        # The realized change first enters training at the next origin (i + HORIZON).
        calibration.append((realized, realized / scale))
    return predictions


def summarize(predictions, model):
    if not predictions:
        return None
    hits, width, score = 0, 0.0, 0.0
    for row in predictions:
        low, high = row[model]
        actual = row["actual_bp"]
        hits += low <= actual <= high
        width += high - low
        score += interval_score(actual, low, high)
    n = len(predictions)
    return {"hits": hits, "coverage_pct": round(100 * hits / n, 2),
            "mean_width_bp": round(width / n, 3), "mean_interval_score_bp": round(score / n, 3)}


def directional_comparison(book):
    """Rebuild the filed one-observation drift and unchanged-level benchmark."""
    groups = (
        ("中债名义国债", ("cn_2Y", "cn_10Y", "cn_30Y")),
        ("美国名义国债", ("us_2Y", "us_10Y", "us_30Y")),
        ("美国通胀保值国债", ("tips_5Y", "tips_10Y", "tips_30Y")),
    )
    rows = []
    for name, keys in groups:
        by_series = []
        for key in keys:
            points = sorted(book.get(key, {}).items())
            scored = {}
            for i in range(5, len(points) - 1):
                origin, current = points[i]
                target, observed = points[i + 1]
                predicted = round(rates.delta(points[i - 5][1], current, "yield") / 5, 7)
                actual = rates.delta(current, observed, "yield")
                scored[origin, target] = ((predicted - actual) ** 2, actual ** 2)
            by_series.append(scored)
        windows = sorted(set.intersection(*(set(item) for item in by_series)))
        if not windows:
            continue
        loss_by_day = [(sum(item[window][0] for item in by_series) / len(keys),
                        sum(item[window][1] for item in by_series) / len(keys)) for window in windows]
        n = len(windows)
        rows.append({
            "name": name, "series": list(keys), "shared_windows": n,
            "first_target": windows[0][1], "last_target": windows[-1][1],
            "model_rmse_bp": round(sqrt(sum(x[0] for x in loss_by_day) / n), 4),
            "baseline_rmse_bp": round(sqrt(sum(x[1] for x in loss_by_day) / n), 4),
            "model_better_days": sum(a < b for a, b in loss_by_day),
        })
    return rows


def read_report(root: Path, known_at):
    manifest, blobs = rates._bundle(root, known_at)
    book, _, _ = rates.read_sources(manifest, blobs)
    rows = []
    for region, label in (("cn", "中国"), ("us", "美国")):
        for years in (2, 10, 30):
            key = f"{region}_{years}Y"
            values = book.get(key, {})
            pred = rolling_intervals(values)
            rows.append({
                "series": key, "name": f"{label}{years}年期国债",
                "input_count": len(values), "input_start": min(values, default=None),
                "input_end": max(values, default=None), "n": len(pred),
                "first_origin": pred[0]["origin"] if pred else None,
                "last_settlement": pred[-1]["settled"] if pred else None,
                "empirical": summarize(pred, "empirical"), "scaled": summarize(pred, "scaled"),
            })
    sources = [
        {"id": key, "url": source["url"], "sha256": source["sha256"], "received_at": source["received_at"]}
        for key, source in sorted(manifest["sources"].items())
        if key.startswith(("cn_", "us_", "tips_")) and key in blobs
    ]
    return {"method": METHOD, "status": "historical_reconstruction", "captured_at": manifest["captured_at"],
            "input_manifest_sha256": rates.sha(rates.encoded(manifest)), "sources": sources, "rows": rows,
            "directional_reconstruction": directional_comparison(book)}
