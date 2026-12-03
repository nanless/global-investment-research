"""Record and verify the prospective paired Chinese sovereign-curve experiment."""

from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
from itertools import accumulate
import json
from math import ceil, fsum
from pathlib import Path
from random import Random
from statistics import NormalDist, mean, stdev

if __package__:
    from . import freeze_research_inputs as freeze, non_equity_rates as rates
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import freeze_research_inputs as freeze
    import non_equity_rates as rates
    from state_transaction import install_locked, state_read_lock, state_write_lock


DIRECTORY = Path("research/model-audits/cn-sovereign-forward-v1/registrations")
TENORS = ("cn_2Y", "cn_10Y", "cn_30Y")
PROTOCOL = {
    "version": "cn-sovereign-forward-v1",
    "cohort": list(TENORS),
    "target": "下一次官方同口径国债收益率相对起点的变化，单位基点",
    "variants": ["unchanged", "five_changes", "curve_slope", "curve_plus_news"],
    "curve": {
        "input": ["cn_10Y", "cn_2Y"],
        "training": "扩展窗口，使用同日曲线与已经公布的下一观察日变化，最长观察间隔十个自然日",
        "minimum_pairs": 60,
        "fit": "含截距普通最小二乘",
    },
    "news": "缺已核的同口径事前预期、公告与收益率暴露配对，独立版本先弃权",
    "primary": "每个目标日的三个期限等权绝对误差，配对比较曲线与两个基准",
    "minimum_gain_bp": 0.25,
    "pilot_days": 20,
    "alpha": 0.05,
    "power": 0.80,
    "comparison_count": 2,
    "uncertainty": "单侧 Bonferroni 界，成对日序列循环分块重采样，块长为日数立方根向上取整",
    "bootstrap_repeats": 1999,
    "random_seed": 8263,
    "scope": "收益率预测误差；不折算交易净收益，保留未验证状态",
}


def _matching_first_issue(archives):
    latest = next((doc for _, doc in reversed(archives)
                   if all(key in doc.get("frozen_forecasts", {}) for key in TENORS)), None)
    if latest is None:
        raise ValueError("登记时尚无完整的三期限原定预测")
    forecasts = latest["frozen_forecasts"]
    first = {}
    for digest, doc in archives:
        rows = doc.get("frozen_forecasts", {})
        for key in TENORS:
            if key in rows and rows[key]["target_date"] == forecasts[key]["target_date"]:
                first.setdefault(key, (digest, doc))
    if len({digest for digest, _ in first.values()}) != 1:
        raise ValueError("三个期限的原定首发回执不同")
    return first[TENORS[0]]


def _source(root, at):
    folder = root / rates.DIR
    with state_read_lock(root):
        index = json.loads((folder / "latest.json").read_bytes())
        visible = sorted((freeze.instant(x["captured_at"]), x["sha256"]) for x in index["captures"]
                         if freeze.instant(x["captured_at"]) <= at)
        archives = []
        for stamp, digest in visible:
            doc = rates.read_manifest(folder / "captures", digest)
            if freeze.instant(doc["captured_at"]) != stamp:
                raise ValueError("曲线回执与归档时钟不符")
            archives.append((digest, doc))
        digest, manifest = _matching_first_issue(archives)
        raw = rates.read_payloads(folder, manifest)
    return digest, manifest, raw


def _verify_curve_sources(manifest, at):
    captured = freeze.instant(manifest["captured_at"])
    sources = [ref for key, ref in manifest["sources"].items()
               if key.startswith("cn_") and "issue" not in ref]
    if not sources or captured > at:
        raise ValueError("中债训练曲线缺有效的当时收件")
    for ref in sources:
        if (not rates.is_chinabond_history_url(ref["url"]) or
                freeze.instant(ref["received_at"]) > captured):
            raise ValueError("中债训练曲线的来源或实收时点不符")


def _curve_estimate(points, spreads, origin):
    pairs = []
    for ((basis, value), (outcome, next_value)) in zip(points, points[1:]):
        if outcome > origin:
            break
        if basis in spreads and (date.fromisoformat(outcome) - date.fromisoformat(basis)).days <= 10:
            pairs.append((basis, outcome, spreads[basis], rates.delta(value, next_value, "yield")))
    if len(pairs) < PROTOCOL["curve"]["minimum_pairs"] or origin not in spreads:
        raise ValueError("同日两端曲线或已到期训练对不足")
    _, _, x, y = zip(*pairs)
    if max(x) - min(x) < 1e-9:
        raise ValueError("训练期曲线斜率没有可用变动")
    x_mean, y_mean = mean(x), mean(y)
    covariance = fsum((a - x_mean) * (b - y_mean) for a, b in zip(x, y))
    dispersion = fsum((a - x_mean) ** 2 for a in x)
    slope = covariance / dispersion
    return {
        "training_pairs": len(pairs),
        "first_origin": pairs[0][0],
        "last_training_outcome": pairs[-1][1],
        "change_bp": round(y_mean + slope * (spreads[origin] - x_mean), 7),
    }


def issuance(root, issued_at):
    at = freeze.instant(issued_at)
    digest, manifest, raw = _source(root, at)
    _verify_curve_sources(manifest, at)
    receipts = {}
    series, _, _ = rates.read_sources(manifest, raw, curve_receipts=receipts)
    forecasts = manifest.get("frozen_forecasts", {})
    if any(tenor not in forecasts for tenor in TENORS):
        raise ValueError("留档缺少完整的三期限原定预测")
    original = {tenor: forecasts[tenor] for tenor in TENORS}
    origins = {f["base_date"] for f in original.values()}
    targets = {f["target_date"] for f in original.values()}
    if len(origins) != 1 or len(targets) != 1:
        raise ValueError("三个期限的起点或终值日期不一致")
    origin, target = origins.pop(), targets.pop()
    spreads = {d: (series["cn_10Y"][d] - series["cn_2Y"][d]) * 100
               for d in series["cn_10Y"].keys() & series["cn_2Y"].keys() if d <= origin}
    if rates.prospective(origin, at, "cn_2Y") != target:
        raise ValueError("目标完整交易日的登记窗口已关闭")
    start = rates.registration_window("cn_2Y", original["cn_2Y"])["window_start"]
    rows = []
    for tenor in TENORS:
        forecast = original[tenor]
        source = receipts.get(tenor, {}).get(origin)
        points = sorted(series.get(tenor, {}).items())
        if (not source or freeze.instant(source["received_at"]) > at or len(points) < 6 or
                points[-1] != (origin, forecast["base_value"]) or
                forecast["unit"] != "基点" or forecast["registered_at"] != manifest["captured_at"] or
                forecast["baseline_change"] != 0 or
                forecast["model_change"] != round(rates.delta(points[-6][1], points[-1][1], "yield") / 5, 7)):
            raise ValueError(f"留档中的官方起点或原定预测不符 {tenor}")
        curve = _curve_estimate(points, spreads, origin)
        rows.append({
            "id": tenor, "base_value_pct": forecast["base_value"], "official_origin": source,
            "training": {key: value for key, value in curve.items() if key != "change_bp"},
            "predicted_change_bp": {"unchanged": 0, "five_changes": forecast["model_change"],
                                    "curve_slope": curve["change_bp"], "curve_plus_news": None},
        })
    return {
        "protocol": PROTOCOL, "registered_at": at.isoformat(), "source_manifest_sha256": digest,
        "source_captured_at": manifest["captured_at"], "base_date": origin, "target_date": target,
        "window_start": start, "slope_bp": round(spreads[origin], 7), "rows": rows,
    }


def _registration_name(doc, raw):
    return f'{doc["target_date"]}-{freeze.digest(raw)}.json'


def _read_registration(path):
    raw = path.read_bytes()
    doc = json.loads(raw)
    if path.name != _registration_name(doc, raw):
        raise ValueError(f"登记原件 {path.name} 的逐字摘要无法复算")
    return doc


def register(root):
    doc = issuance(root, datetime.now(timezone.utc).isoformat())
    raw = freeze.encoded(doc)
    directory = root / DIRECTORY
    path = directory / _registration_name(doc, raw)
    with state_write_lock(root):
        previous = sorted(directory.glob(f'{doc["target_date"]}-*.json'))
        if len(previous) > 1:
            raise ValueError("同一目标日存在多份登记")
        if previous:
            path = previous[0]
            saved = _read_registration(path)
        else:
            saved = None
            if datetime.now(timezone.utc) >= freeze.instant(doc["window_start"]):
                raise ValueError("目标完整交易日已开始")
            install_locked(root, [(path, raw)])
    if saved is not None and issuance(root, saved["registered_at"]) != saved:
        raise ValueError("本日已存在无法复算的登记原件")
    return path


def _lower_bound(gains):
    count = len(gains)
    block = ceil(count ** (1 / 3))
    sums = [0.0, *accumulate(gains + gains)]
    rng = Random(PROTOCOL["random_seed"])
    means = []
    for _ in range(PROTOCOL["bootstrap_repeats"]):
        total = 0.0
        for offset in range(0, count, block):
            start = rng.randrange(count)
            total += sums[start + min(block, count - offset)] - sums[start]
        means.append(total / count)
    return sorted(means)[int(len(means) * PROTOCOL["alpha"] / PROTOCOL["comparison_count"])]


def score_days(days):
    comparators = ("unchanged", "five_changes")
    pilot = PROTOCOL["pilot_days"]
    result = {"complete_days": len(days), "pilot_days": min(pilot, len(days)), "holdout_required": None,
              "holdout_days": 0, "lower_gain_bounds_bp": None, "mean_gain_bp": None,
              "both_error_gates_pass": None, "status": "试验样本不足"}
    if len(days) >= pilot:
        gains = {k: [day[k] - day["curve_slope"] for day in days] for k in comparators}
        normal = NormalDist()
        z = normal.inv_cdf(1 - PROTOCOL["alpha"] / len(comparators)) + normal.inv_cdf(PROTOCOL["power"])
        need = max(pilot, *(ceil((z * stdev(values[:pilot]) / PROTOCOL["minimum_gain_bp"]) ** 2)
                           for values in gains.values()))
        result.update(holdout_required=need, holdout_days=min(len(days) - pilot, need))
        if result["holdout_days"] == need:
            held = {k: values[pilot:pilot + need] for k, values in gains.items()}
            bounds = {k: _lower_bound(values) for k, values in held.items()}
            means = {k: mean(values) for k, values in held.items()}
            passes = all(bounds[k] > 0 and means[k] >= PROTOCOL["minimum_gain_bp"] for k in held)
            result.update(lower_gain_bounds_bp=bounds, mean_gain_bp=means, both_error_gates_pass=passes,
                          status="持出期比较完成，交易效果仍待核")
    return result


def report(root, known_at=None):
    at = freeze.instant(known_at or datetime.now(timezone.utc).isoformat())
    rows = rates.forward_results(root, at)["rows"]
    outcomes = {(r["id"], r["forecast"]["target_date"], r["registration_sha256"]): r["settlement"] for r in rows}
    dates, scores = [], []
    known_dates = set()
    for path in sorted((root / DIRECTORY).glob("*.json")):
        raw = path.read_bytes()
        archived = json.loads(raw)
        if freeze.instant(archived["registered_at"]) > at:
            continue
        if (path.name != _registration_name(archived, raw) or issuance(root, archived["registered_at"]) != archived or
                archived["target_date"] in known_dates):
            raise ValueError(f"登记原件 {path.name} 无法复算或目标日重复")
        known_dates.add(archived["target_date"])
        cutoff = freeze.instant(archived["registered_at"])
        settlements = [outcomes.get((r["id"], archived["target_date"], archived["source_manifest_sha256"]))
                       for r in archived["rows"]]
        if any(r is None or freeze.instant(r["source_received_at"]) <= cutoff for r in settlements):
            dates.append({"target_date": archived["target_date"], "status": "等待正式终值"})
            continue
        if any(r["status"] != "已计分" or r.get("unit") != "基点"
               or r.get("next_observed_date") != archived["target_date"]
               or not rates.is_chinabond_history_url(r.get("source_url"))
               or not rates.is_available(archived["target_date"], freeze.instant(r["source_received_at"]),
                                         rates.BJ, rates.CN_CURVE_RELEASE)
               for r in settlements):
            dates.append({"target_date": archived["target_date"], "status": "同口径条件未满足"})
            continue
        daily = {version: mean(abs(r["predicted_change_bp"][version] - s["actual_change"])
                                for r, s in zip(archived["rows"], settlements))
                 for version in ("unchanged", "five_changes", "curve_slope")}
        dates.append({"target_date": archived["target_date"], "status": "完整目标日", "mean_error_bp": daily})
        if all(d["status"] != "等待正式终值" for d in dates):
            scores.append(daily)
    return {"dates": dates, "statistics": score_days(scores), "news_status": PROTOCOL["news"]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("register", "report"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--known-at")
    args = parser.parse_args(argv)
    if args.mode == "register":
        if args.known_at is not None:
            parser.error("登记采用实际时钟")
        print(register(args.root))
    else:
        print(freeze.encoded(report(args.root, args.known_at or datetime.now(timezone.utc).isoformat())).decode(), end="")


if __name__ == "__main__":
    main()
