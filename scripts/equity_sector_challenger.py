"""Three-market sector forecasts, paired expanding-window trials and immutable inputs."""

from __future__ import annotations

import argparse
import bisect
import json
import math
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from statistics import NormalDist, fmean

if __package__:
    from . import (
        a_share_industries as sw,
    )
    from . import (
        market_accuracy_audit as audit,
    )
    from . import (
        non_equity_rates as rates,
    )
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import a_share_industries as sw
    import market_accuracy_audit as audit
    import non_equity_rates as rates
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
REPORT = Path("equity/state/sector_challenger.json")
SUPPLEMENTS = Path("equity/state/sector_challenger_inputs")
DRIVERS = Path("equity/state/sector_drivers.json")
DRIVERS_V2 = Path("equity/state/sector_drivers_v2.json")
SECTOR_DRIVERS_V2_CUTOVER = "2026-12-17_0000"
STATE = Path("equity/state/market_state.json")
NAMES = {
    ("a_share", "broad_sector"): "中证全指一级行业",
    ("a_share", "shenwan"): "申万一级行业",
    ("hk_stock", "broad_sector"): "恒生综合行业",
    ("us_stock", "broad_sector"): "标普500行业基金",
}
RATES = {
    "a_share": ("cn_10Y", "中国10年期国债收益率"),
    "hk_stock": ("hibor_fixing_1m", "港元一个月拆息"),
    "us_stock": ("us_10Y", "美国10年期国债收益率"),
}
FEATURES = {
    "last_day_rank": "本组行业当日涨幅排名",
    "prior_trend_rank": "过去第20至第5个交易日涨幅排名",
    "breadth": "当天上涨行业占比",
    "rate": "当地利率此前五次报价的变化方向",
    "valuation": "申万行业盈利收益率排名",
    "activity": "申万行业换手率排名",
}
SOURCES = [
    {"name": "申万研究一级行业市盈率和换手率", "url": sw.SOURCE},
    {
        "name": "恒生综合行业指数编算方法",
        "url": "https://www.hsi.com.hk/content/dam/wpb/hsil/index/methodologies/en_hk/industry/IM_industry.pdf",
    },
    {
        "name": "道富美国行业基金与收益口径",
        "url": "https://www.ssga.com/us/en/individual/resources/sector-tracker",
    },
    {
        "name": "香港金管局银行同业流动性日度统计",
        "url": "https://apidocs.hkma.gov.hk/documentation/market-data-and-statistics/daily-monetary-statistics/daily-figures-interbank-liquidity/",
    },
    {
        "name": "美财政部国债收益率",
        "url": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates",
    },
    {
        "name": "中债收益率曲线",
        "url": "https://yield.chinabond.com.cn/cbweb-mn/yield_main",
    },
    {"name": "行业动量原始实证研究", "url": "https://doi.org/10.1111/0022-1082.00146"},
    {"name": "按预测时点向前检验", "url": "https://otexts.com/fpp3/tscv.html"},
]
METHOD = (
    "每个行业分别估计未来1、5、20个当地交易日上涨和跑赢本地宽基的概率。"
    "每到一个收盘日，先把当日刚到期的历史结果加入训练。以行业以往的上涨频率为底，"
    "按旧版20日趋势、组内前一日涨幅排名、第20至第5日涨幅排名、上涨行业占比、截至上一个有报价日的本地利率变化分别分组。"
    "申万另用行业盈利收益率和换手率排名。每项新指标按低、中、高三组或方向统计，加入相当于30次基准预测的历史权重以缓和小样本波动。"
    "历史频率、旧版概率、新指标概率的平均值三者等权。每个行业只学习自身已到期的结果。"
    "同日同行业、同期限配对比较。各期限测试窗口互不重叠，同日行业先平均，按日期估计误差。"
)
LIMITS = (
    "本页是用已采集的历史资料逐日重算。今天看到的修订值可能与历史当天的首发值有差异。"
    "当日排名只涵盖相同分类。绝对收益按本地币种价格或基金净值计算，美股现金分配未再投资。"
    "行业公告、政策、企业利润预期、外资流向等观察线索须另行核实。样本仅含三地行业篮子，缺少个股内部差异、交易成本与盘中变化。"
)
# Watchlists describe research questions, independently of the probability calculation.
TARGETS = ("absolute", "excess")


def sector_drivers_path(repo_root: Path | str = ROOT, *, edition_id: str | None = None) -> Path:
    """Resolve v1 frozen sector_drivers.json (< cutover) vs unified v2 (65 sectors, >= cutover)."""
    root = Path(repo_root)
    if edition_id is not None:
        if str(edition_id)[:15] >= SECTOR_DRIVERS_V2_CUTOVER and (root / DRIVERS_V2).is_file():
            return root / DRIVERS_V2
        return root / DRIVERS
    if (root / DRIVERS_V2).is_file():
        return root / DRIVERS_V2
    return root / DRIVERS


def load_sector_drivers(repo_root: Path | str = ROOT, *, edition_id: str | None = None) -> dict:
    """Load sector driver catalog honoring the 2026-12-17_0000 cutover for frozen replays."""
    return json.loads(sector_drivers_path(repo_root, edition_id=edition_id).read_bytes())


def legacy_csi_watchlist(repo_root: Path | str = ROOT) -> dict[str, str]:
    """Read pre-cutover CSI watchlist prompts from the unified v2 catalog without Python duplication."""
    root = Path(repo_root)
    path = root / DRIVERS_V2
    if not path.is_file():
        path = ROOT / DRIVERS_V2
    if not path.is_file():
        return {}
    doc = json.loads(path.read_bytes())
    return {
        row["industry"]: str(row.get("legacy_indicators") or row["indicators"])
        for row in doc.get("csi_industries") or ()
        if row.get("industry")
    }


def rate_calendar(calendar, series):
    """A close on day D can use releases dated strictly before D, subject to staleness."""
    days = sorted(series)
    output = []
    for d in calendar:
        j = bisect.bisect_left(days, d) - 1
        if (
            j < 5
            or (date.fromisoformat(d) - date.fromisoformat(days[j])).days > 10
            or (date.fromisoformat(days[j]) - date.fromisoformat(days[j - 5])).days > 20
        ):
            output.append(None)
            continue
        delta = round((series[days[j]] - series[days[j - 5]]) * 100, 5)
        output.append(
            {
                "as_of": days[j],
                "from": days[j - 5],
                "change_bp": delta,
                "bin": (delta > 0) - (delta < 0),
            }
        )
    return output


def third(value):
    return 0 if value < 1 / 3 else 2 if value > 2 / 3 else 1


def input_data(root):
    with state_read_lock(root):
        pointer = json.loads((root / audit.REPORT).read_bytes())
        source = audit.read_inputs(root, pointer)
        store = json.loads((root / sw.FILE).read_bytes())
        state = json.loads((root / STATE).read_bytes())
        if source["observation_cutoff"] != state["as_of_cst"]:
            raise ValueError("行业行情与本期权益截点不同")
        edition = state["edition_id"]
        drivers_doc = load_sector_drivers(root, edition_id=edition)
        watch = drivers_doc["industries"]
        csi_rows = drivers_doc.get("csi_industries") or []
    cutoff = source["observation_cutoff"]
    sw.validate(store)
    sw_days = sw.materialize(
        store,
        known_at=datetime.fromisoformat(source["shenwan_retrieved_at"]),
        through=source["markets"]["a_share"]["calendar"][-1],
    )
    macro = rates.settlement_observations(root, known_at=cutoff)
    supp = {
        "version": 1,
        "input_sha256": pointer["input_sha256"],
        "edition_id": edition,
        "rates_captured_at": macro["captured_at"],
        "rate_series": {
            code: macro["series"].get(code, {}) for code, _ in RATES.values()
        },
        "sw_fields": ["pe", "turnover_pct"],
        "sw_values": {
            d: {c: [v[2], v[4]] for c, v in day.items()} for d, day in sw_days.items()
        },
        "watchlist": {
            m: {
                w["industry"]: w["indicators"]
                for w in watch
                if w["market"] == m.replace("_", "-")
            }
            for m in RATES
        },
    }
    if csi_rows:
        supp["csi_watchlist"] = {
            w["industry"]: w["indicators"] for w in csi_rows
        }
    supp["captured_at"] = datetime.now(timezone.utc).isoformat()
    return source, supp


def aligned(panel, group):
    instruments = [x for x in panel["series"] if x["group"] == group]
    start = min(x["series"][0][0] for x in instruments)
    end = max(x["series"][-1][0] for x in instruments)
    days = [d for d in panel["calendar"] if start <= d <= end]
    base = dict(panel["benchmark"]["series"])
    rows = {}
    for x in instruments:
        quotes = dict(x["series"])
        rows[x["code"]] = [quotes.get(d) for d in days]
    return days, [base.get(d) for d in days], instruments, rows


def gap_count(levels):
    gaps = [0]
    for x in levels:
        gaps.append(gaps[-1] + int(x is None))
    return gaps


def features_for(days, quotes, macro, sw_days):
    features = {code: [] for code in quotes}
    last_stats = {}
    gaps = {code: gap_count(vals) for code, vals in quotes.items()}
    for i, d in enumerate(days):
        day_returns, momentum, yield_pct, turnover = {}, {}, {}, {}
        for code, levels in quotes.items():
            if i >= 1 and gaps[code][i + 1] == gaps[code][i - 1]:
                day_returns[code] = levels[i] / levels[i - 1] - 1
            if i >= 20 and gaps[code][i - 5 + 1] == gaps[code][i - 20]:
                momentum[code] = levels[i - 5] / levels[i - 20] - 1
            pe, volumes = sw_days.get(d, {}).get(code, (None, None))
            if pe is not None and pe > 0:
                yield_pct[code] = 1 / pe
            if volumes is not None and volumes >= 0:
                turnover[code] = volumes
        min_members = max(2, math.ceil(0.8 * len(quotes)))
        rank = {
            k: sw._ranks(v) if len(v) >= min_members else {}
            for k, v in (
                ("last_day_rank", day_returns),
                ("prior_trend_rank", momentum),
                ("valuation", yield_pct),
                ("activity", turnover),
            )
        }
        breadth = (
            sum(v > 1e-12 for v in day_returns.values()) / len(day_returns)
            if len(day_returns) >= min_members
            else None
        )
        for code in quotes:
            cats = {
                key: third(vals[code]) for key, vals in rank.items() if code in vals
            }
            if breadth is not None:
                cats["breadth"] = third(breadth)
            if macro[i] is not None:
                cats["rate"] = macro[i]["bin"]
            features[code].append(tuple(cats.items()))
            if quotes[code][i] is not None:
                last_stats[code] = {
                    "day_change_pct": round(100 * day_returns[code], 4)
                    if code in day_returns
                    else None,
                    "breadth_pct": round(breadth * 100, 2)
                    if breadth is not None
                    else None,
                    "trend_percentile": round(rank["prior_trend_rank"][code] * 100, 2)
                    if code in rank["prior_trend_rank"]
                    else None,
                    "pe": sw_days.get(d, {}).get(code, (None, None))[0],
                    "turnover_pct": turnover.get(code),
                    "lagged_rate": macro[i],
                    "features_used": [k for k, _ in cats.items()],
                }
    return features, last_stats


def sector_trial(dates, levels, benchmark, features, horizon):
    """At i, mature i-h labels first. Never update counts with outcomes to the right of i."""
    gaps = gap_count(
        [
            p if benchmark is None or benchmark[i] is not None else None
            for i, p in enumerate(levels)
        ]
    )
    counts = [[0, 0], [0, 0]]
    cells = defaultdict(lambda: [0, 0])
    signals = {}
    scored = []
    current = None
    start = next((i for i, p in enumerate(levels) if p is not None), len(levels))
    first_test = start + audit.LOOKBACK + audit.WARMUP + horizon - 1
    for i in range(start + audit.LOOKBACK, len(dates)):
        j = i - horizon
        if j in signals and gaps[i + 1] == gaps[j]:
            outcome = int(audit.positive_return(audit.returns(levels, benchmark, j, i)))
            old = counts[signals[j]]
            old[0] += outcome
            old[1] += 1
            for category in features[j]:
                cell = cells[category]
                cell[0] += outcome
                cell[1] += 1
        if gaps[i + 1] != gaps[i - audit.LOOKBACK]:
            continue
        signal = int(
            audit.positive_return(
                audit.returns(levels, benchmark, i - audit.LOOKBACK, i)
            )
        )
        signals[i] = signal
        n = counts[0][1] + counts[1][1]
        if n < audit.WARMUP:
            continue
        base = (counts[0][0] + counts[1][0] + 1) / (n + 2)
        wins, nc = counts[signal]
        legacy = (wins + 1) / (nc + 2) if nc >= audit.MIN_CONDITION else base
        estimates = [
            (cells[c][0] + 30 * base) / (cells[c][1] + 30) for c in features[i]
        ]
        pred = (base + legacy + (fmean(estimates) if estimates else base)) / 3
        probs = (pred, legacy, base)
        if i == len(dates) - 1:
            current = probs
        if (
            i >= first_test
            and (i - first_test) % horizon == 0
            and i + horizon < len(dates)
            and gaps[i + horizon + 1] == gaps[i]
        ):
            y = int(
                audit.positive_return(audit.returns(levels, benchmark, i, i + horizon))
            )
            scored.append((dates[i], y, probs))
    return scored, current


def score(rows):
    if not rows:
        return {
            "n_origins": 0,
            "n_sector_outcomes": 0,
            "brier": None,
            "baseline_brier": None,
            "legacy_brier": None,
            "hit_pct": None,
            "baseline_hit_pct": None,
            "legacy_hit_pct": None,
            "always_positive_hit_pct": None,
            "calibration": [],
            "uncertainty": {"status": "暂无可配对结果"},
        }
    daily = defaultdict(list)
    bands = {band: [0, 0.0, 0, set()] for band in ("低于45%", "45%至55%", "超过55%")}
    for d, y, ps in rows:
        probability = ps[0]
        band = (
            "低于45%"
            if probability < 0.45
            else "超过55%"
            if probability > 0.55
            else "45%至55%"
        )
        cell = bands[band]
        cell[0] += 1
        cell[1] += probability
        cell[2] += y
        cell[3].add(d)
        daily[d].append(
            tuple((p - y) ** 2 for p in ps)
            + tuple(float((p > 0.5) == bool(y)) for p in ps)
            + (y,)
        )
    ordered = sorted(daily)
    values = [tuple(map(fmean, zip(*daily[d]))) for d in ordered]
    b, old, base, h, oh, bh, up = map(fmean, zip(*values))
    n = len(values)
    result = {
        "n_origins": n,
        "n_sector_outcomes": len(rows),
        "from": ordered[0],
        "through": ordered[-1],
        "brier": round(b, 6),
        "legacy_brier": round(old, 6),
        "baseline_brier": round(base, 6),
        "hit_pct": round(h * 100, 2),
        "legacy_hit_pct": round(oh * 100, 2),
        "baseline_hit_pct": round(bh * 100, 2),
        "always_positive_hit_pct": round(up * 100, 2),
        "calibration": [
            {
                "band": band,
                "n_sector_outcomes": n,
                "n_origins": len(days),
                "mean_probability_pct": round(100 * total / n, 2),
                "observed_positive_pct": round(100 * wins / n, 2),
            }
            for band, (n, total, wins, days) in bands.items()
            if n
        ],
    }
    # Equal-weight sectors per date. Each study has 48 planned paired group comparisons.
    uncertainty = {
        "status": "日期数不足40",
        "gain_vs_baseline_ci": None,
        "gain_vs_legacy_ci": None,
    }
    if n >= 40:
        z = NormalDist().inv_cdf(1 - 0.05 / (2 * 48))
        for comp, col in (("baseline", 2), ("legacy", 1)):
            delta = [v[col] - v[0] for v in values]
            mean = fmean(delta)
            residuals = [x - mean for x in delta]
            variance = fmean(x * x for x in residuals)
            for lag in range(1, 5):
                cov = sum(residuals[j] * residuals[j - lag] for j in range(lag, n)) / n
                variance += 2 * (1 - lag / 5) * cov
            radius = z * math.sqrt(max(0, variance) / n)
            uncertainty["gain_vs_" + comp + "_ci"] = [
                round(mean - radius, 7),
                round(mean + radius, 7),
            ]
        uncertainty["status"] = (
            "同时优于两项基准"
            if all(
                uncertainty[k][0] > 0
                for k in ("gain_vs_baseline_ci", "gain_vs_legacy_ci")
            )
            else "优势尚未证实"
        )
    result["uncertainty"] = uncertainty
    return result


def make_report(source, supp, fingerprint, *, root=ROOT):
    result = {
        "version": 1,
        "edition_id": supp["edition_id"],
        "observation_cutoff": source["observation_cutoff"],
        "input_sha256": supp["input_sha256"],
        "supplement_sha256": fingerprint,
        "method": METHOD,
        "limits": LIMITS,
        "sources": SOURCES,
        "uncertainty_method": "同日行业等权。概率误差用Brier分数，越小越好。相对两项基准的误差下降量取日期配对，滞后4个测试时点估计相关误差，对预定48项总体比较采用Bonferroni同时95%近似区间。单行业仅列描述性成绩。",
        "features": FEATURES,
        "groups": [],
    }
    csi_watchlist = supp.get("csi_watchlist") or legacy_csi_watchlist(root)
    for (market, group), name in NAMES.items():
        panel = source["markets"][market]
        days, benchmark, instruments, quotes = aligned(panel, group)
        rate_id, rate_name = RATES[market]
        macro = rate_calendar(days, supp["rate_series"][rate_id])
        feat, stats = features_for(
            days, quotes, macro, supp["sw_values"] if group == "shenwan" else {}
        )
        base = panel["benchmark"]
        basis = "申万一级行业价格指数" if group == "shenwan" else panel["basis"]
        tests = defaultdict(list)
        out = {
            "market": market,
            "group": group,
            "name": name,
            "as_of": days[-1],
            "benchmark": base["name"],
            "benchmark_code": base["code"],
            "basis": basis,
            "rate_name": rate_name,
            "rate_captured_at": supp["rates_captured_at"],
            "sectors": [],
            "tests": [],
        }
        for inst in instruments:
            code = inst["code"]
            levels = quotes[code]
            latest = max(i for i, p in enumerate(levels) if p is not None)
            dates = days[: latest + 1]
            quote = dict(stats[code])
            gaps = gap_count(
                [p if benchmark[i] is not None else None for i, p in enumerate(levels)]
            )
            relative = None
            if latest >= 20 and gaps[latest + 1] == gaps[latest - 20]:
                relative = round(
                    audit.returns(levels, benchmark, latest - 20, latest) * 100, 4
                )
            watch = (
                supp["watchlist"][market].get(inst["name"])
                if (market != "a_share" or group == "shenwan")
                else csi_watchlist.get(inst["name"])
            )
            quote.update(
                code=code,
                name=inst["name"],
                as_of=days[latest],
                relative_20d_pct=relative,
                drivers=[watch] if watch else [],
                source_url=inst["source_url"],
                forecasts=[],
            )
            for target in TARGETS:
                for horizon in audit.HORIZONS:
                    rows, current = sector_trial(
                        dates,
                        levels[: latest + 1],
                        benchmark[: latest + 1] if target == "excess" else None,
                        feat[code],
                        horizon,
                    )
                    tests[(target, horizon)].extend(rows)
                    if current is None or latest != len(days) - 1:
                        probs = [None, None, None]
                    else:
                        probs = [round(x, 10) for x in current]
                    n = len(rows)
                    quote["forecasts"].append(
                        {
                            "target": target,
                            "horizon": horizon,
                            "probability": probs[0],
                            "legacy_probability": probs[1],
                            "baseline_probability": probs[2],
                            "n_origins": n,
                            "brier": round(
                                fmean((ps[0] - y) ** 2 for _, y, ps in rows), 6
                            )
                            if n
                            else None,
                            "legacy_brier": round(
                                fmean((ps[1] - y) ** 2 for _, y, ps in rows), 6
                            )
                            if n
                            else None,
                            "baseline_brier": round(
                                fmean((ps[2] - y) ** 2 for _, y, ps in rows), 6
                            )
                            if n
                            else None,
                            "interpretation": "等待完整近期行情"
                            if probs[0] is None
                            else "历史重算的试验概率，等候事前到期检验",
                        }
                    )
            out["sectors"].append(quote)
        for (target, horizon), rows in tests.items():
            out["tests"].append(dict(target=target, horizon=horizon, **score(rows)))
        result["groups"].append(out)
    return result


def supplement_path(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("补充输入摘要格式无效")
    return SUPPLEMENTS / (value + ".json")


def refresh(root=ROOT):
    root = Path(root).resolve()
    source, supp = input_data(root)
    raw = audit.encoded(supp)
    fingerprint = audit.digest(raw)
    report = make_report(source, supp, fingerprint, root=root)
    with state_write_lock(root):
        current_state = json.loads((root / STATE).read_bytes())
        if (
            json.loads((root / audit.REPORT).read_bytes())["input_sha256"]
            != supp["input_sha256"]
            or current_state["edition_id"] != supp["edition_id"]
            or current_state["as_of_cst"] != source["observation_cutoff"]
        ):
            raise ValueError("计算期间已换版，请重试")
        path = root / supplement_path(fingerprint)
        if path.exists() and path.read_bytes() != raw:
            raise ValueError("补充输入内容与摘要不同")
        writes = [] if path.exists() else [(path, raw)]
        dest = root / REPORT
        rendered = audit.encoded(report)
        if not dest.exists() or dest.read_bytes() != rendered:
            writes.append((dest, rendered))
        install_locked(root, writes)
    return report


def check(root=ROOT):
    root = Path(root).resolve()
    with state_read_lock(root):
        saved = json.loads((root / REPORT).read_bytes())
        state = json.loads((root / STATE).read_bytes())
        pointer = json.loads((root / audit.REPORT).read_bytes())
        if (saved["edition_id"] != state["edition_id"]
                or saved["observation_cutoff"] != state["as_of_cst"]
                or saved["input_sha256"] != pointer["input_sha256"]):
            raise ValueError("行业试验的期号、截点或行情已过时")
        source = audit.read_inputs(root, saved)
        key = saved["supplement_sha256"]
        raw = (root / supplement_path(key)).read_bytes()
    if audit.digest(raw) != key:
        raise ValueError("补充资料与冻结摘要不同")
    rebuilt = make_report(source, json.loads(raw), key, root=root)
    if saved != rebuilt:
        raise ValueError("行业试验结果与冻结资料重算不同")
    return saved


def trial_series(root, report):
    """Yield independently of signal availability, retaining missing local sessions for settlement."""
    source = audit.read_inputs(Path(root), report)
    for group in report["groups"]:
        market, taxonomy = group["market"], group["group"]
        panel = source["markets"][market]
        calendar = panel["calendar"]
        base = dict(panel["benchmark"]["series"])
        for instrument in panel["series"]:
            if instrument["group"] != taxonomy:
                continue
            values = dict(instrument["series"])
            if not values:
                continue
            first = min(values)
            dates = [d for d in calendar if first <= d]
            yield {
                "market": market.replace("_", "-"),
                "key": f"sector:{market}:{taxonomy}:{instrument['code']}",
                "name": instrument["name"],
                "basis": group["basis"] + "，对照" + group["benchmark"],
                "calendar": dates,
                "series": [[d, values.get(d), base.get(d)] for d in dates],
            }


def trial_rows(root, report):
    observed = {r["key"]: r for r in trial_series(root, report)}
    for group in report["groups"]:
        market, taxonomy = group["market"], group["group"]
        for sector in group["sectors"]:
            key = f"sector:{market}:{taxonomy}:{sector['code']}"
            for forecast in sector["forecasts"]:
                if forecast["probability"] is None:
                    continue
                yield {
                    **observed[key],
                    "origin": sector["as_of"],
                    "horizon": forecast["horizon"],
                    "target": forecast["target"],
                    "probability": forecast["probability"],
                    "legacy_probability": forecast["legacy_probability"],
                    "baseline_probability": forecast["baseline_probability"],
                }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "check"))
    args = parser.parse_args()
    result = (refresh if args.action == "refresh" else check)()
    print(
        f"{result['edition_id']}，共{sum(len(g['sectors']) for g in result['groups'])}个行业篮子"
    )


if __name__ == "__main__":
    main()
