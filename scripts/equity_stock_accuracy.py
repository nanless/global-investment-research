"""Reconstruct security-level directional tests from frozen prices and compare simple baselines."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo
from zlib import error as ZlibError

if __package__:
    from . import (
        a_share_industries,
        company_event_research,
        fetch_kline_data,
        market_observations,
        quote_sessions,
    )
    from .gir_core.cas import cas_path, checked_object_bytes, write_cas_bytes
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import a_share_industries, company_event_research, fetch_kline_data, market_observations, quote_sessions
    from gir_core.cas import cas_path, checked_object_bytes, write_cas_bytes
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state")
REPORT = STATE / "stock_accuracy.json"
ARCHIVE = STATE / "stock_accuracy_inputs"
HORIZONS = (1, 5, 20)
TARGETS = ("absolute", "market", "sector")
MARKETS = {"a-share": "stocks_a", "hk-stock": "stocks_hk", "us-stock": "stocks_us"}
ROUTES = {"a-share": "newfqkline", "hk-stock": "hkfqkline", "us-stock": "usfqkline"}
LOOKBACK = 20
WARMUP = 40
SHRINKAGE = 10
METHOD = "direction-1"
SOURCES = [
    {"label": "样本外对照与历史均值", "url": "https://www.nber.org/papers/w11468"},
    {
        "label": "收盘、分配与退市收益的数据口径",
        "url": "https://www.crsp.org/crsp_pdf/crsp-us-stock-indexes-databases-data-descriptions-guide-crspaccess/",
    },
]


def encode(obj):
    return (
        json.dumps(
            obj,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    ).encode()


def read(path):
    return json.loads(path.read_bytes())


def quote_symbol(spec, suffixes):
    if spec.market == "us-stock":
        suffix = suffixes.get(spec.provider_symbol)
        if suffix not in fetch_kline_data.US_ALLOWED_SUFFIXES:
            raise ValueError("缺少美国挂牌地编号")
        return "us" + spec.provider_symbol + "." + suffix
    return spec.provider_symbol


def read_quote(payload, symbol, start, end):
    item = payload["data"][symbol]
    field = "qfqday" if item.get("qfqday") else "day"
    series = []
    seen = set()
    for bar in item[field]:
        day = date.fromisoformat(bar[0]).isoformat()
        if not start <= day <= end:
            continue
        price, volume = float(bar[2]), float(bar[5])
        if day in seen or not math.isfinite(price) or not math.isfinite(volume):
            raise ValueError("重复交易日或非有限数值")
        seen.add(day)
        # A zero-volume or nonpositive (e.g. back-adjusted) close cannot be a trade.
        if price > 0 and volume > 0:
            series.append([day, price])
    return field, sorted(series)


def fetch_quote(spec, suffixes, start, end):
    symbol = quote_symbol(spec, suffixes)
    url = (
        f"https://web.ifzq.gtimg.cn/appstock/app/{ROUTES[spec.market]}/get?"
        f"param={symbol},day,{start},{end},640,qfq"
    )
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=18) as response:
        field, series = read_quote(json.load(response), symbol, start, end)
    if not series:
        raise ValueError("区间内无正价成交")
    return {"source_url": url, "price_field": field, "series": series}


def alternate_quote(key, market, currency, start, end):
    code = key.split(":", 1)[1]
    if market == "a-share":
        venue = fetch_kline_data.route_cn_symbol(code, is_index=False)[:2]
        code += {"sh": ".SS", "sz": ".SZ", "bj": ".BJ"}[venue]
    elif market == "hk-stock":
        code = f"{int(code.split('.')[0]):04d}.HK"
    else:
        code = code.replace(".", "-")

    def midnight(day):
        return int(datetime.combine(day, time(), tzinfo=timezone.utc).timestamp())

    period1 = midnight(date.fromisoformat(start) - timedelta(days=1))
    period2 = midnight(date.fromisoformat(end) + timedelta(days=2))
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(code, safe='')}?"
        f"period1={period1}&period2={period2}&interval=1d&events=div%2Csplits"
    )
    try:
        req = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(req, timeout=15) as response:
            item = json.load(response)["chart"]["result"][0]
        if (
            item["meta"]["symbol"].upper() != code.upper()
            or item["meta"]["currency"] != currency
        ):
            raise ValueError("替代源证券或币种不匹配")
        zone = ZoneInfo(item["meta"]["exchangeTimezoneName"])
        flags = item["indicators"]
        quote_data = flags["quote"][0]
        cols = (
            item["timestamp"],
            quote_data["close"],
            flags["adjclose"][0]["adjclose"],
            quote_data["volume"],
        )
        if len({len(col) for col in cols}) != 1:
            raise ValueError("替代源字段行数不一致")
        rows = []
        for ts, raw, adjusted, volume in zip(*cols):
            day = datetime.fromtimestamp(ts, zone).date().isoformat()
            if start <= day <= end and all(
                isinstance(v, (float, int)) and math.isfinite(v) and v > 0
                for v in (raw, adjusted, volume)
            ):
                rows.append([day, round(raw, 6), round(adjusted, 6)])
        if not rows or len(rows) != len({r[0] for r in rows}):
            raise ValueError("替代源交易日为空或重复")
        return {"source_url": url, "series": sorted(rows)}
    except (KeyError, IndexError, TypeError, ValueError, OSError) as exc:
        return {"source_url": url, "series": [], "issue": str(exc)}


def collect_alternates(inputs):
    def take(pair):
        key, asset = pair
        market = asset["roster_market"]
        return key, alternate_quote(
            key,
            market,
            asset["currency"],
            inputs["markets"][market]["series"][0][0],
            inputs.get("market_closes", {}).get(market, inputs["through"]),
        )

    with ThreadPoolExecutor(max_workers=6) as workers:
        for key, alternate in workers.map(take, inputs["stocks"].items()):
            inputs["stocks"][key]["alternate"] = alternate
    inputs["captured_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return inputs


def collect_inputs(root, end, market_closes=None):
    date.fromisoformat(end)
    if market_closes is not None and (set(market_closes) != set(MARKETS) or max(market_closes.values()) != end):
        raise ValueError("三地交易日与总截点不符")
    with state_read_lock(root):
        companies = company_event_research.company_view(root)
        specs = fetch_kline_data.load_stock_specs(root / STATE / "deep_dossiers.json")
        suffixes = read(root / STATE / "kline_us_suffix_cache.json")["suffixes"]
        package = read(root / market_observations.OBSERVATIONS)
        sw = read(root / a_share_industries.FILE)
        rules = read(root / STATE / "market_state.json").get("calendar_overrides", []) if market_closes else []
        shards = {
            m: read(root / STATE / "klines" / (name + ".json"))["series"]
            for m, name in MARKETS.items()
        }
    available = datetime.now(timezone.utc)
    if end > available.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat():
        raise ValueError("截止日不能在未来")
    markets = {}
    sw_days = a_share_industries.materialize(sw, through=(market_closes or {}).get("a-share", end))
    close_idx = sw["fields"].index("closeindex")
    for market in MARKETS:
        item = package["markets"][market.replace("-", "_")]
        wide = item["benchmark"]
        goal = (market_closes or {}).get(market, end)
        dates = [[d, p] for d, p in wide["series"] if d <= goal]
        if not dates or goal > item["observation_date"]:
            raise ValueError(f"{market} 基准尚未到达指定日期")
        sectors = {
            row["name"]: {
                "source_url": row["source_url"],
                "series": [[d, p] for d, p in row["series"] if d <= goal],
            }
            for row in item["sectors"]
        }
        if market == "a-share":
            sectors = {
                name: {
                    "source_url": sw["source_url"],
                    "series": [
                        [d, values[code][close_idx]]
                        for d, values in sorted(sw_days.items())
                        if code in values
                    ],
                }
                for code, name in sw["industries"].items()
            }
        markets[market] = {
            "benchmark": wide["name"],
            "source_url": wide["source_url"],
            "series": dates,
            "sectors": sectors,
        }
    if set(companies) != {s.dossier_key for s in specs}:
        raise ValueError("股票档案与 K 线标识不一致")

    def take(spec):
        key = spec.dossier_key
        co = companies[key]
        saved = shards[spec.market].get(spec.id, {})
        start = markets[spec.market]["series"][0][0]
        goal = (market_closes or {}).get(spec.market, end)
        original_bars = [
            [bar[0], bar[4]]
            for bar in saved.get("bars", [])
            if start <= bar[0] <= goal and bar[4] > 0 and bar[5] > 0
        ]
        try:
            quote = fetch_quote(spec, suffixes, start, goal)
            check = dict(quote["series"])
            matches = [(v, check[d]) for d, v in original_bars if d in check]
            latest = max((d for d, _ in original_bars if d in check), default=None)
            overlap = {
                "n": len(matches),
                "equal": sum(abs(a - b) < 0.00051 for a, b in matches),
                "last_common_date": latest,
            }
        except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
            # Preserve exclusion: a degraded fallback must not silently acquire "adjusted" status.
            quote = {
                "source_url": None,
                "price_field": "archived_unspecified",
                "series": original_bars,
                "issue": str(exc),
            }
            overlap = None
        return key, {
            "name": co["name"],
            "sector": co["sector"],
            "sector_basis": co["sector_basis"],
            "sector_available_at": co["available_at"],
            "sector_observed_on": co["sector_observed_on"],
            "sector_source_url": co["sector_source_url"],
            "currency": spec.currency,
            "issuer_id": co["issuer_id"],
            "evidence_items": len(co["exposures"]),
            "roster_market": spec.market,
            "archived_overlap": overlap,
            **quote,
        }

    with ThreadPoolExecutor(max_workers=8) as workers:
        stocks = dict(workers.map(take, specs))
    return {
        "schema_version": 2 if market_closes else 1,
        **({"market_closes": market_closes, "calendar_overrides": rules} if market_closes else {}),
        "through": end,
        "captured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sector_history_retrieved_at": package["retrieved_at"],
        "markets": markets,
        "stocks": stocks,
    }


def directions(stock_rows, comparator_rows, market_days, horizon, *, after=None):
    """Mark prices first; all training labels end strictly before the signal close."""
    by_day = dict(stock_rows)
    prices = [by_day.get(d) for d in market_days]
    cmp = (
        [comparator_rows.get(d) for d in market_days]
        if comparator_rows is not None
        else [1.0] * len(prices)
    )
    missing = [0]
    for price, peer in zip(prices, cmp):
        missing.append(missing[-1] + int(price is None or peer is None))

    def beats(old, new):
        return prices[new] / prices[old] - cmp[new] / cmp[old] > 1e-10

    pending = deque()
    totals = [[0, 0], [0, 0]]
    scored = {}
    for i in range(LOOKBACK, len(prices) - horizon):
        while pending and pending[0][0] < i:
            _, sign, outcome = pending.popleft()
            totals[sign][0] += 1
            totals[sign][1] += outcome
        if after and market_days[i - LOOKBACK] <= after:
            continue
        # Do not compress holidays/suspensions/missing sessions into artificial adjacent bars.
        if missing[i + horizon + 1] != missing[i - LOOKBACK]:
            continue
        sign = int(beats(i - LOOKBACK, i))
        outcome = int(beats(i, i + horizon))
        n = totals[0][0] + totals[1][0]
        if n >= WARMUP and i % horizon == 0:
            p0 = (totals[0][1] + totals[1][1] + 1) / (n + 2)
            p = (totals[sign][1] + SHRINKAGE * p0) / (totals[sign][0] + SHRINKAGE)
            scored[market_days[i]] = (
                (p - outcome) ** 2,
                (p0 - outcome) ** 2,
                int((p > 0.5) == outcome),
                int((p0 > 0.5) == outcome),
                outcome,
                market_days[i + horizon],
            )
        pending.append((i + horizon, sign, outcome))
    return scored


def delta_interval(differences):
    """95% approximate interval, using five consecutive test origins as a cluster."""
    n = len(differences)
    if n < 25:
        return None
    center = sum(differences) / n
    blocks = [sum(x - center for x in differences[i : i + 5]) for i in range(0, n, 5)]
    k = len(blocks)
    variance = k / (k - 1) * sum(x * x for x in blocks) / n**2
    # Conservative Student critical values, indexed by lower bound for block degrees of freedom.
    criticals = (
        (4, 2.777),
        (5, 2.571),
        (6, 2.447),
        (8, 2.307),
        (10, 2.229),
        (15, 2.132),
        (20, 2.087),
        (30, 2.043),
        (60, 2.001),
    )
    critical = next(v for df, v in reversed(criticals) if k - 1 >= df)
    half = critical * math.sqrt(variance)
    return [round(center - half, 6), round(center + half, 6)]


def summarize(scored):
    rows = [scored[d] for d in sorted(scored)]
    n = len(rows)
    if not rows:
        return dict(
            n_test=0,
            start=None,
            end=None,
            hit_pct=None,
            baseline_hit_pct=None,
            brier=None,
            baseline_brier=None,
            skill_pct=None,
            block_delta_interval=None,
            up_pct=None,
        )
    sums = [sum(x[c] for x in rows) / n for c in range(5)]
    loss, base, hit, base_hit, up_rate = sums
    return dict(
        n_test=n,
        start=min(scored),
        end=max(r[5] for r in rows),
        brier=round(loss, 6),
        baseline_brier=round(base, 6),
        skill_pct=round(100 * (1 - loss / base), 3) if base else None,
        hit_pct=round(100 * hit, 2),
        baseline_hit_pct=round(100 * base_hit, 2),
        up_pct=round(100 * up_rate, 2),
        block_delta_interval=delta_interval([r[1] - r[0] for r in rows]),
    )


def pair_scores(primary, alternate):
    common = primary.keys() & alternate.keys()

    def skill(rows):
        base = sum(rows[k][1] for k in common)
        return (
            round(100 * (1 - sum(rows[k][0] for k in common) / base), 3)
            if base
            else None
        )

    return {
        "alternate_common_n": len(common),
        "primary_common_skill_pct": skill(primary),
        "alternate_skill_pct": skill(alternate),
    }


def aggregate(observations):
    """One observation per local origin, after equal-weight averaging that day's securities."""
    return {
        day: tuple(sum(x[c] for x in rows) / len(rows) for c in range(5))
        + (rows[0][5],)
        for day, rows in observations.items()
    }


def cross_check(asset, days):
    alt = {d: (raw, adjusted) for d, raw, adjusted in asset["alternate"]["series"]}
    prices = dict(asset["series"])
    common = [day for day in days if day in alt and day in prices]
    last = common[-1] if common else None
    pairs = []
    for i in range(LOOKBACK, len(days)):
        past, now = days[i - LOOKBACK], days[i]
        if all(d in alt and d in prices for d in days[i - LOOKBACK : i + 1]):
            pairs.append(
                (
                    alt[now][1] / alt[past][1] > 1 + 1e-10,
                    prices[now] / prices[past] > 1 + 1e-10,
                )
            )
    return {
        "source_url": asset["alternate"]["source_url"],
        "common_days": len(common),
        "date": last,
        "quote_close": prices.get(last),
        "alternate_raw_close": alt[last][0] if last else None,
        "difference_bp": (
            round(10000 * (prices[last] / alt[last][0] - 1), 4) if last else None
        ),
        "direction_pairs": len(pairs),
        "direction_agree": sum(a == b for a, b in pairs),
    }


def validate_inputs(pack):
    version = pack.get("schema_version")
    if version not in (1, 2) or set(pack["markets"]) != set(MARKETS):
        raise ValueError("个股冻结数据版本或市场缺失")
    cutoff = date.fromisoformat(pack["through"])
    captured = datetime.fromisoformat(pack["captured_at"])
    if captured.utcoffset() is None:
        raise ValueError("采集时刻缺少时区")
    ends = {market: cutoff for market in MARKETS}
    if version == 1:
        if captured < datetime.combine(cutoff, time(16), tzinfo=ZoneInfo("America/New_York")):
            raise ValueError("数据需在三市收盘后采集并记录时区")
    else:
        local = pack["market_closes"]
        if set(local) != set(MARKETS) or max(local.values()) != pack["through"]:
            raise ValueError("三地交易日与总截点不符")
        for market, goal in local.items():
            ends[market] = date.fromisoformat(goal)
            if not quote_sessions.closing_quote_available(goal, market, captured.isoformat(), pack["calendar_overrides"]):
                raise ValueError("采集时该市场尚无收盘")

    def series(rows, width, last_day):
        previous = None
        for row in rows:
            if len(row) != width or not all(
                type(x) in (int, float) and math.isfinite(x) and x > 0 for x in row[1:]
            ):
                raise ValueError("收盘序列含缺失、非正或非有限价格")
            day = date.fromisoformat(row[0])
            if day > last_day or previous is not None and day <= previous:
                raise ValueError("收盘日期超前、重复或未按升序排列")
            previous = day

    for market, data in pack["markets"].items():
        series(data["series"], 2, ends[market])
        if not data["series"] or (version == 2 and data["series"][-1][0] != pack["market_closes"][market]):
            raise ValueError("缺少截至本地目标交易日的宽基行情")
        for sec in data["sectors"].values():
            series(sec["series"], 2, ends[market])
    for key, asset in pack["stocks"].items():
        market = asset["roster_market"]
        if market not in MARKETS or key.split(":", 1)[0] != market:
            raise ValueError("股票挂牌市场不一致")
        if asset["price_field"] not in ("day", "qfqday", "archived_unspecified"):
            raise ValueError("行情字段未知")
        series(asset["series"], 2, ends[market])
        series(asset["alternate"]["series"], 3, ends[market])


def test_inputs(pack):
    validate_inputs(pack)
    stocks = []
    group_samples = defaultdict(lambda: defaultdict(list))
    primary_common = defaultdict(lambda: defaultdict(list))
    other_samples = defaultdict(lambda: defaultdict(list))
    counts = Counter()
    for key, asset in sorted(pack["stocks"].items()):
        market, code = key.split(":", 1)
        definition = pack["markets"][market]
        calendar = [d for d, _ in definition["series"]]
        alternate = [[d, p] for d, _, p in asset["alternate"]["series"]]
        sector_input = definition["sectors"].get(asset["sector"])
        references = {
            "absolute": None,
            "market": dict(definition["series"]),
            "sector": dict(sector_input["series"]) if sector_input else {},
        }
        row = {
            k: asset[k]
            for k in (
                "name",
                "currency",
                "price_field",
                "source_url",
                "sector",
                "sector_basis",
                "sector_available_at",
                "sector_source_url",
                "evidence_items",
            )
        }
        row.update(
            key=key,
            market=market,
            code=code,
            history_n=len(asset["series"]),
            alternate_check=cross_check(asset, calendar),
            sector_pit_test_n=0,
            tests=[],
        )
        for horizon in HORIZONS:
            for target, reference in references.items():
                scores, alt_scores = {}, {}
                if target != "sector" or reference:
                    scores = directions(asset["series"], reference, calendar, horizon)
                    alt_scores = directions(alternate, reference, calendar, horizon)
                if (
                    target == "sector"
                    and reference
                    and asset["sector_basis"] == "issuer_evidence"
                ):
                    available = asset["sector_available_at"][:10]
                    if available < calendar[-1]:
                        row["sector_pit_test_n"] += len(
                            directions(
                                asset["series"],
                                reference,
                                calendar,
                                horizon,
                                after=available,
                            )
                        )
                test = {
                    "horizon": horizon,
                    "target": target,
                    **summarize(scores),
                    **pair_scores(scores, alt_scores),
                }
                row["tests"].append(test)
                group = market, horizon, target
                counts[group] += bool(scores)
                for day, value in scores.items():
                    group_samples[group][day].append(value)
                    if day in alt_scores:
                        primary_common[group][day].append(value)
                        other_samples[group][day].append(alt_scores[day])
        stocks.append(row)
    groups = []
    for market in MARKETS:
        for horizon in HORIZONS:
            for target in TARGETS:
                code = market, horizon, target
                by_day = group_samples[code]
                common = pair_scores(
                    aggregate(primary_common[code]), aggregate(other_samples[code])
                )
                groups.append(
                    {
                        "market": market,
                        "horizon": horizon,
                        "target": target,
                        "n_stocks": counts[code],
                        "n_forecasts": sum(map(len, by_day.values())),
                        "n_common_forecasts": sum(
                            map(len, primary_common[code].values())
                        ),
                        **summarize(aggregate(by_day)),
                        **common,
                    }
                )
    return {
        "schema_version": 1,
        "method_version": METHOD,
        "through": pack["through"],
        **({"market_closes": pack["market_closes"]} if "market_closes" in pack else {}),
        "captured_at": pack["captured_at"],
        "stocks": stocks,
        "groups": groups,
        "sources": SOURCES,
        "benchmarks": {
            m: {"name": d["benchmark"], "source_url": d["source_url"]}
            for m, d in pack["markets"].items()
        },
        "notes": [
            "以当期231只证券回看历史。遗漏已退市和当期池外股票，行业分类按补录时点。个股档案经营数据没有进入价格模型。",
            "预测逐股未来1、5、20个本地交易日上涨、跑赢当地宽基及跑赢当前归属行业的概率。信号是过去20日相对同一基准的涨跌方向；绝对收益直接取证券价格。",
            "至少40个已经结束的历史标签后开始测试。只用在信号交易日之前收盘的训练结果。基准取该股历史上涨频率并加一平滑，模型按过去涨跌方向分组，向基准收缩10个样本。概率超过50%判涨，持平归入未涨。",
            "同市场及期限共用收盘日历和非重叠测试网格。20日信号及目标区间需要连续正价正量，停牌和缺数窗口跳过，因此选中了可交易价格完整的样本。训练标签可重叠。",
            "模型及基准比较布里尔平方误差、涨跌命中率。市场汇总先在每个测试日对股票等权，再对交易日等权。95%近似区间用于基准误差减模型误差，每5个连续测试时点为一组，不足25个时点留空。多股多期比较不构成逐股显著性证明。",
            "腾讯以实际返回的qfqday或day标记口径；雅虎逐股独立重算时使用调整后收盘。末日另以雅虎原始收盘对账。两家供应商可能共享上游，各地收盘时间及未留存的复权修订会影响对照。",
            "A股行业取申万一级价格指数；港股行业取恒生综合行业价格指数；美股取道富行业ETF净值。宽基分别取中证全指、恒生综合与SPY净值。币种均按挂牌地本币，不含实际成交、费用、税和汇率，证券与行业分配口径可能不同。",
            "行业对照按当前成分和研究归类回看；严格计数另要求行业原件已在当时登记，且其后有足够训练及测试历史。回测分数只评价这条价格规则，与过往日报的个股判断分别计分。",
        ],
    }


def frozen_bytes(directory, digest):
    """Authenticate original bytes in both legacy and compressed stock archives."""
    path = cas_path(directory, digest)
    if path is None:
        raise FileNotFoundError(f"缺少个股冻结输入 {digest}")
    try:
        if path.is_symlink():
            raise ValueError("个股输入不得使用符号链接")
        raw = checked_object_bytes(path)
        legacy = directory / (digest + ".json")
        if path != legacy and legacy.exists() and (legacy.is_symlink() or legacy.read_bytes() != raw):
            raise ValueError("同一摘要存在冲突版本")
        return raw
    except (ValueError, OSError, EOFError, ZlibError) as exc:
        raise ValueError("个股冻结输入校验失败") from exc


def store(root, pack):
    raw = encode(pack)
    digest = sha256(raw).hexdigest()
    report = {**test_inputs(pack), "inputs_sha256": digest}
    directory = root / ARCHIVE
    with state_write_lock(root):
        if (root / REPORT).is_file():
            previous = read(root / REPORT)
            if previous["through"] > pack["through"] or (
                previous["through"] == pack["through"]
                and datetime.fromisoformat(previous["captured_at"])
                > datetime.fromisoformat(pack["captured_at"])
            ):
                raise ValueError("已有更新截点的个股检验，旧数据不能覆盖")
        files = [(root / REPORT, encode(report))]
        if cas_path(directory, digest) is not None:
            if frozen_bytes(directory, digest) != raw:
                raise ValueError("行情冻结档案校验失败")
        else:
            _, archive, disk = write_cas_bytes(directory, raw)
            files.insert(0, (archive, disk))
        install_locked(root, files)
    return report


def verify_saved(root):
    root = Path(root)
    with state_read_lock(root):
        report = read(root / REPORT)
        digest = report["inputs_sha256"]
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("个股测试输入摘要无效")
        raw = frozen_bytes(root / ARCHIVE, digest)
    if report != {**test_inputs(json.loads(raw)), "inputs_sha256": digest}:
        raise ValueError("个股摘要与冻结证据复算结果不一致")
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    actions = p.add_subparsers(dest="action", required=True)
    fetch = actions.add_parser("refresh")
    fetch.add_argument("--through", required=True, type=date.fromisoformat)
    for market in MARKETS:
        fetch.add_argument("--" + market, type=date.fromisoformat, help="该地已收盘的最后交易日")
    actions.add_parser("verify")
    args = p.parse_args()
    if args.action == "refresh":
        goals = {m: value.isoformat() for m in MARKETS if (value := getattr(args, m.replace("-", "_")))}
        report = store(ROOT, collect_alternates(collect_inputs(ROOT, args.through.isoformat(), goals or None)))
    else:
        report = verify_saved(ROOT)
    print(
        f'{report["through"]}，逐股 {len(report["stocks"])} 只，市场分组 {len(report["groups"])} 组。'
    )


if __name__ == "__main__":
    main()
