"""同期限人民币曲线利差、美元信用基金OAS与美联储月度信用指标。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime, timedelta
from hashlib import sha256
from io import StringIO
import json
from math import isfinite
from pathlib import Path
import re
from statistics import mean, median
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .non_equity_rates import CN_CURVE_RELEASE, is_available
    from .non_equity_funds import ishares_nav
    from .non_equity_products import ExchangeTable, gain_interval
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from non_equity_rates import CN_CURVE_RELEASE, is_available
    from non_equity_funds import ishares_nav
    from non_equity_products import ExchangeTable, gain_interval
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
DIR = Path("equity/state/non_equity_credit")
CST = ZoneInfo("Asia/Shanghai")
TENORS = ("3月", "6月", "1年", "3年", "5年", "7年", "10年", "30年")
CURVES = {"中债国债收益率曲线": "government", "中债商业银行普通债收益率曲线(AAA)": "bank",
          "中债中短期票据收益率曲线(AAA)": "notes"}
CURRENT = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_ZH"
HISTORY = "https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery?"
FED = "https://www.federalreserve.gov/econres/notes/feds-notes/ebp_csv.csv"
FED_NOTE = "https://www.federalreserve.gov/econres/notes/feds-notes/updating-the-recession-risk-and-the-excess-bond-premium-20161006.html"
ISSUERS = {"LQD": "https://www.ishares.com/us/products/239566/ishares-iboxx-investment-grade-corporate-bond-etf",
           "USHY": "https://www.ishares.com/us/products/291299/ishares-broad-usd-high-yield-corporate-bond-etf"}


def number(v):
    x = float(v)
    if not isfinite(x):
        raise ValueError("利率或利差非有限数")
    return x


def china_rows(raw, historical):
    table = ExchangeTable()
    table.feed(raw.decode("utf-8"))
    header = None
    values = {}
    for row in table.rows:
        cells = [re.sub(r"\s+", "", x) for x in row]
        if cells[-len(TENORS):] == list(TENORS):
            if historical and cells[:2] == ["曲线名称", "日期"]:
                header = "dated"
            elif not historical and re.fullmatch(r"\d{4}-\d{2}-\d{2}\(%\)", cells[0]):
                header = date.fromisoformat(cells[0][:-3]).isoformat()
            continue
        if header is None or cells[0] not in CURVES:
            continue
        day = date.fromisoformat(cells[1]).isoformat() if historical else header
        rates = cells[2:] if historical else cells[1:]
        if len(rates) != len(TENORS):
            raise ValueError("中债人民币曲线期限数量异常")
        key = CURVES[cells[0]]
        daily = values.setdefault(day, {})
        if key in daily:
            raise ValueError("同一曲线和日期重复")
        daily[key] = [None if not v or v in ("--", "-") else number(v) for v in rates]
    if not values or any(set(record) != set(CURVES.values()) for record in values.values()):
        raise ValueError("中债日期、期限或曲线身份不全")
    return values


def fed_history(raw):
    rows = csv.DictReader(StringIO(raw.decode("utf-8-sig")))
    if not {"date", "ebp", "gz_spread"}.issubset(rows.fieldnames or []):
        raise ValueError("美联储信用数据缺少两条已定义的月度序列")
    series = []
    for row in rows:
        d = date.fromisoformat(row["date"])
        if d.day != 1 or (series and d.isoformat() <= series[-1][0]):
            raise ValueError("美联储月份标记重复或乱序")
        series.append([d.isoformat(), number(row["gz_spread"]), number(row["ebp"])])
    if not series:
        raise ValueError("美联储月度数据为空")
    return series


def issuer_metric(raw, code):
    _, fields = ishares_nav(raw, code)
    metric = next(x for x in fields if x["label"] == "期权调整利差" and x["unit"] == "基点")
    return {"day": date.fromisoformat(metric["day"]).isoformat(), "value": number(metric["value"])}


def encoded(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()


def _read_credit_digest(folder, digest):
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("信用观察摘要无效")
    data = (folder / (digest + ".json")).read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError("信用观察包摘要不符")
    return json.loads(data)


def read_packet(folder, known_at=None):
    pointer = json.loads((folder / "latest.json").read_bytes())
    digest = pointer["sha256"]
    latest = _read_credit_digest(folder, digest)
    if known_at is None:
        return latest
    cutoff = datetime.fromisoformat(known_at) if isinstance(known_at, str) else known_at
    if cutoff.utcoffset() is None:
        raise ValueError("信用观察截点须有时区")
    if datetime.fromisoformat(latest["captured_at"]) <= cutoff:
        return latest
    eligible = []
    for path in sorted(folder.glob("*.json")):
        if path.stem == digest or not re.fullmatch("[a-f0-9]{64}", path.stem):
            continue
        packet = _read_credit_digest(folder, path.stem)
        captured = datetime.fromisoformat(packet["captured_at"])
        if captured <= cutoff:
            eligible.append((captured, path.stem, packet))
    if not eligible:
        raise FileNotFoundError("该截点缺少信用观察凭证")
    return max(eligible)[2]


def inputs_at(todays_date):
    start = todays_date - timedelta(days=364)
    url = HISTORY + urlencode({"startDate": start.isoformat(), "endDate": todays_date.isoformat(),
                               "gjqx": "0", "qxId": "ycqx", "locale": "cn_ZH"})
    return {"cn": ("中债当日三条曲线", CURRENT, lambda b: china_rows(b, False)),
            "history": ("中债历史三条曲线", url, lambda b: china_rows(b, True)),
            "fed": ("美联储GZ利差及超额债券溢价", FED, fed_history),
            **{code: (f"贝莱德{code}披露的组合期权调整利差", source, lambda b, code=code: issuer_metric(b, code))
               for code, source in ISSUERS.items()}}


def collect_source(item):
    key, (name, url, parse) = item
    try:
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=18) as r:
            raw = r.read()
        return key, {"name": name, "url": url, "received_at": datetime.now(CST).isoformat(timespec="microseconds"),
                     "response_sha256": sha256(raw).hexdigest(), "values": parse(raw)}
    except (OSError, ValueError, IndexError, KeyError, StopIteration) as exc:
        return key, {"name": name, "url": url, "error": type(exc).__name__}


def curve_bundle(sources, known_at=None):
    def visible_curve(key):
        source = sources.get(key) or {}
        rows = source.get("values") or {}
        stamp = source.get("received_at")
        if not stamp:
            return rows if known_at is None else {}
        received = datetime.fromisoformat(stamp)
        if received.utcoffset() is None or (known_at is not None and received > known_at):
            return {}
        return {day: row for day, row in rows.items() if is_available(day, received, CST, CN_CURVE_RELEASE)}

    current = visible_curve("cn")
    history = visible_curve("history")
    data = dict(history)
    for day, curves in current.items():
        if day in history and curves != history[day]:
            raise ValueError("中债当日页面与同日历史表的期限或数值不一致")
        data[day] = curves
    return data


def spread_series(bundle, kind, index):
    out = {}
    for d, curves in sorted(bundle.items()):
        rates = curves.get(kind, ())
        base = curves.get("government", ())
        if len(rates) != len(TENORS) or len(base) != len(TENORS):
            raise ValueError("信用与国债期限不一致")
        if rates[index] is not None and base[index] is not None:
            out[d] = round(100 * (number(rates[index]) - number(base[index])), 6)
    return out


def next_spread(values):
    recent = values[-6:]
    return recent[-1] + median(b - a for a, b in zip(recent, recent[1:]))


def retrospective(series):
    days = list(series)
    levels = list(series.values())
    if len(levels) < 25:
        return None
    candidate_errors, baseline_errors = [], []
    for i in range(6, len(levels)):
        candidate_errors.append(abs(levels[i] - next_spread(levels[i - 6:i])))
        baseline_errors.append(abs(levels[i] - levels[i - 1]))
    gains = [b - c for b, c in zip(baseline_errors, candidate_errors)]
    return {"n": len(gains), "start": days[6], "end": days[-1], "mae": mean(candidate_errors),
            "baseline_mae": mean(baseline_errors), "gain_interval": gain_interval(gains),
            "unit": "基点", "candidate": next_spread(levels), "baseline": levels[-1]}


def registrations(prior, bundle, now):
    if now.utcoffset() is None:
        raise ValueError("信用登记时间须有时区")
    now = now.astimezone(CST)
    bundle = {d: values for d, values in bundle.items() if is_available(d, now, CST, CN_CURVE_RELEASE)}
    records = [dict(r) for r in prior]
    day = now.date().isoformat()
    known = {(r["id"], r["origin"]) for r in records}
    for i, tenor in enumerate(TENORS):
        for kind in ("bank", "notes"):
            key = f"{kind}-{tenor}"
            s = spread_series(bundle, kind, i)
            for r in records:
                if r["id"] != key or r["settled_at"] or r["origin"] not in s:
                    continue
                later = next((d for d in s if d > r["origin"]), None)
                if later is not None:
                    x = s[later]
                    r.update(settled_at=now.isoformat(timespec="seconds"), observation=later, actual=x,
                             error=abs(r["prediction"] - x), baseline_error=abs(r["baseline"] - x))
            if day in s and len(s) >= 6 and (key, day) not in known:
                values = list(s.values())
                records.append({"id": key, "origin": day, "registered_at": now.isoformat(timespec="seconds"),
                                "prediction": next_spread(values), "baseline": values[-1], "settled_at": None,
                                "target": "登记之后首个同时披露两腿该期限收益率的中债估值日"})
    return records


def capture(root):
    root = Path(root)
    folder = root / DIR
    now = datetime.now(CST)
    with ThreadPoolExecutor(max_workers=5) as p:
        sources = dict(p.map(collect_source, inputs_at(now.date()).items()))
    timestamp = datetime.now(CST)
    with state_write_lock(root):
        folder.mkdir(parents=True, exist_ok=True)
        prior = read_packet(folder) if (folder / "latest.json").exists() else {}
        if prior and datetime.fromisoformat(prior["captured_at"]) > timestamp:
            raise ValueError("较新的信用观察已经封存")
        failed = {k: s["error"] for k, s in sources.items() if "error" in s}
        if len(failed) == len(sources):
            raise ValueError("本次未取得新输入，保留已有观察")
        for k in failed:
            if "values" in prior.get("sources", {}).get(k, {}):
                sources[k] = prior["sources"][k]
        # Retained old management metrics preserve both their valuation date and prior receive time.
        bundle = curve_bundle(sources, timestamp)
        packet = {"schema": 1, "captured_at": timestamp.isoformat(timespec="microseconds"), "sources": sources,
                  "failed": failed, "registrations": registrations(prior.get("registrations", []), bundle, timestamp)}
        report = evaluate(packet)
        raw = encoded(packet)
        digest = sha256(raw).hexdigest()
        writes = [(folder / "latest.json", encoded({"sha256": digest}))]
        if not (folder / (digest + ".json")).exists():
            writes.insert(0, (folder / (digest + ".json"), raw))
        install_locked(root, writes)
    return report


def evaluate(packet):
    if packet["schema"] != 1:
        raise ValueError("信用观察版本无效")
    captured = datetime.fromisoformat(packet["captured_at"])
    if captured.utcoffset() != timedelta(hours=8):
        raise ValueError("信用观察须记录北京时间")
    sources = packet["sources"]
    for s in sources.values():
        if "values" in s and (not re.fullmatch(r"[0-9a-f]{64}", s["response_sha256"]) or
                              datetime.fromisoformat(s["received_at"]) > captured):
            raise ValueError("信用观察来源时间或摘要无效")
    for entry in packet["registrations"]:
        registered = datetime.fromisoformat(entry["registered_at"])
        if registered.utcoffset() is None or registered > captured or not is_available(
            entry["origin"], registered, CST, CN_CURVE_RELEASE,
        ):
            raise ValueError("信用登记早于正式估值或晚于收件包")
        if entry.get("settled_at"):
            settled = datetime.fromisoformat(entry["settled_at"])
            if settled.utcoffset() is None or not registered < settled <= captured or not is_available(
                entry["observation"], settled, CST, CN_CURVE_RELEASE,
            ):
                raise ValueError("信用终值的登记、正式估值和收件顺序不符")
    bundle = curve_bundle(sources, captured)
    last = max(bundle, default=None)
    today = curve_bundle({"cn": sources.get("cn")}, captured)
    url = CURRENT if last in today else sources["history"]["url"]
    rows, tests = [], []
    for kind, label in (("bank", "商业银行普通债AAA"), ("notes", "中短期票据AAA")):
        for i, tenor in enumerate(TENORS):
            s = spread_series(bundle, kind, i)
            test = retrospective(s)
            value = s.get(last)
            credit = bundle[last][kind][i] if last else None
            government = bundle[last]["government"][i] if last else None
            id_ = f"{kind}-{tenor}"
            assessment = "该估值日缺少相同期限的一腿，利差待核。"
            if value is not None:
                assessment = f"{label}估值收益率 {credit:.4f}%，同期限国债 {government:.4f}%，差 {value:.2f} 个基点。"
                if len(s) >= 2:
                    previous = list(s)[-2]
                    change = value - s[previous]
                    assessment += f" 相对 {previous} 已核估值{('走阔' if change > 0 else '收窄' if change < 0 else '持平')}"
                    assessment += f" {abs(change):.2f} 个基点。" if change else "。"
            if test:
                tests.append({"id": id_, "name": f"{tenor} {label}", **test})
            rows.append({"id": id_, "name": f"{tenor} {label}对国债利差", "market": "中国", "tenor": tenor,
                         "observed_on": last, "value": value, "unit": "基点", "credit_yield_pct": credit,
                         "government_yield_pct": government, "method": "中债同一估值日、相同到期期限的两条到期收益率曲线之差，百分点乘100。",
                         "source_url": url, "assessment": assessment, "history_n": len(s), "test": test})
    for code, name in (("LQD", "美元投资级公司债组合"), ("USHY", "美元高收益公司债组合")):
        source = sources[code]
        values = source.get("values", {})
        obs = values.get("day")
        x = values.get("value")
        if obs and date.fromisoformat(obs) > captured.astimezone(ZoneInfo("America/New_York")).date():
            raise ValueError("美国OAS估值晚于实际核取日")
        assessment = "缺发行人的当期组合利差披露。"
        if x is not None:
            x = number(x)
            assessment = f"发行人按持仓模型披露 {x:.2f} 个基点。组合行业、评级、期限和嵌入期权共同影响该值。"
        rows.append({"id": f"{code}-oas", "name": f"{code} {name}期权调整利差", "market": "美国", "tenor": "组合",
                     "observed_on": obs, "value": x, "unit": "基点", "history_n": 1 if x is not None else 0,
                     "source_url": source["url"], "method": "贝莱德披露的组合期权调整利差（OAS），直接读取该指标的独立估值日期。",
                     "assessment": assessment, "credit_yield_pct": None, "government_yield_pct": None, "test": None})
    fed = sources["fed"]
    monthly = fed.get("values", [])
    monthly_tests = []
    for index, (key, name, detail) in enumerate([
            ("gz_spread", "美联储美国非金融企业GZ信用利差", "非金融企业债相对现金流匹配的无风险债券计算利差，再做横截面汇总。"),
            ("ebp", "美联储超额债券溢价（EBP）", "回归分离可由预期违约解释的成分，剩余溢价可为负。")], 1):
        d, x = (monthly[-1][0], 100 * number(monthly[-1][index])) if monthly else (None, None)
        if d and date.fromisoformat(d) > captured.date():
            raise ValueError("美联储月份超出观察截止日")
        assessment = (f"{d[:7]} 的月度估计为 {x:.2f} 个基点，序列可随发行人报表及后续信息修订。"
                      if d else "美联储当期数据仍待取得。")
        month_test = retrospective({record[0]: 100 * number(record[index]) for record in monthly})
        if month_test:
            month_test.update(id=key, name=name, frequency="月度", vintage="本次取得的最新修订历史")
            monthly_tests.append(month_test)
        rows.append({"id": key, "name": name, "market": "美国", "tenor": "月度", "observed_on": d, "value": x, "unit": "基点",
                     "source_url": fed["url"], "method": detail + "官方CSV以月初日期标记整个观察月份，原始百分点乘100。",
                     "assessment": assessment, "history_n": len(monthly), "credit_yield_pct": None,
                     "government_yield_pct": None, "test": month_test, "method_url": FED_NOTE})
    summary = {k: {a: v for a, v in s.items() if a != "values"} for k, s in sources.items()}
    return {"captured_at": packet["captured_at"], "as_of": captured.date().isoformat(), "rows": rows,
            "tests": tests, "us_monthly_tests": monthly_tests, "sources": summary, "forward": packet["registrations"], "failed": packet["failed"],
            "limits": ["中债商业银行AAA样本包括同业存单和银行债。AAA票据覆盖超短融、短融及中票。信用利差中还含流动性和样本构成差异。",
                       "回看用本次取得的中债历史估值。以前五次变动的中位数推下一期，与利差维持原值对比。逐日首发版本尚未封存，各期限的样本有重叠。",
                       "美国两只基金反映各自组合OAS。美联储GZ与EBP是月度研究统计量。其滚动检验用过去五次月度变动中位数推下期，历史修订会影响结果。持有人回报还受国债久期、利差久期、违约、费用和再投资影响。"]}


def load_verified(root):
    root = Path(root)
    with state_read_lock(root):
        return evaluate(read_packet(root / DIR))


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "check"))
    args = parser.parse_args()
    report = capture(ROOT) if args.action == "capture" else load_verified(ROOT)
    print(report["captured_at"], "利差", sum(r["value"] is not None for r in report["rows"]), "/", len(report["rows"]),
          "历史逐次检验", sum(t["n"] for t in report["tests"]), "首发登记", len(report["forward"]))
    for r in report["rows"]:
        print(r["id"], r["observed_on"], r["value"], r["unit"], "历史条数", r["history_n"])


if __name__ == "__main__":
    main()
