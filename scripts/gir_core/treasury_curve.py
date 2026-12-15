"""Keep the Treasury curve and the effective-rate comparison on their own dates."""

from datetime import date
from math import isfinite


def treasury_curve_spreads(market_state, gold_snapshot):
    """Return the newest common observation for each pair, never imputing a missing date."""
    state, gold = market_state or {}, gold_snapshot or {}
    fx = (state.get("cross_market_linkages") or {}).get("rates_fx_chain") or {}
    rates = (state.get("rates_bonds_core") or {}).get("us_rates") or {}
    end = str(state.get("as_of_cst") or "")[:10]
    series = {key: {} for key in ("2y", "10y", "30y", "effr")}

    def add(tenor, day, value):
        if type(value) not in (int, float) or not isfinite(value):
            return
        try:
            if date.fromisoformat(day).isoformat() != day or (end and day > end):
                return
        except (TypeError, ValueError):
            return
        series[tenor].setdefault(day, value)

    for source in (fx, rates, gold):
        nominal = source.get("us_nominal_treasury_observation_date")
        for tenor in ("2y", "10y", "30y"):
            key = "us" + tenor
            day = source.get(key + "_treasury_date", nominal)
            add(tenor, day, source.get(key + "_treasury_official_pct"))
            observed = source.get(key + "_observation_date")
            if tenor == "2y":
                observed = observed or source.get("us2y_effr_observation_date")
            else:
                observed = observed or day
            add(tenor, observed, source.get(key + "_pct"))
        add("2y", source.get("two_year_official_date"), source.get("two_year_official_pct"))
        add("effr", source.get("effr_observation_date"), source.get("effr_pct"))

    result = {}
    for key, a, b in (("2s10s", "10y", "2y"), ("2s30s", "30y", "2y"), ("2y_effr", "2y", "effr")):
        day = max(series[a].keys() & series[b].keys(), default=None)
        result[f"spread_{key}_date"] = day
        result[f"spread_{key}_bp"] = round((series[a][day] - series[b][day]) * 100, 1) if day else None
    return result
