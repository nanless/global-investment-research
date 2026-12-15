"""Evaluate issuer earnings with matched, expanding-window equity probability forecasts."""

from __future__ import annotations

import argparse
import json
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median

if __package__:
    from . import (
        cn_annual_evidence as cn,
    )
    from . import (
        edition_disclosures as notices,
    )
    from . import (
        equity_annual_evidence as sec,
    )
    from . import (
        equity_stock_accuracy as old,
    )
    from . import (
        equity_valuation_check as valuations,
    )
    from . import (
        hk_annual_evidence as hk,
    )
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import cn_annual_evidence as cn
    import edition_disclosures as notices
    import equity_annual_evidence as sec
    import equity_stock_accuracy as old
    import equity_valuation_check as valuations
    import hk_annual_evidence as hk
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = old.ROOT
REPORT = old.STATE / "stock_challenger.json"
ARCHIVE = old.STATE / "stock_challenger_inputs"
LEGACY_VERSION = "stock-pool-earnings-v1"
VERSION = "stock-pool-earnings-v2"
SOURCES = [
    {
        "label": "SEC 财报接收时间、原始申报和按单位归集的 XBRL 每股收益",
        "url": "https://www.sec.gov/search-filings/edgar-application-programming-interfaces",
    },
    {
        "label": "港交所披露易公司公告查阅",
        "url": "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh",
    },
    {
        "label": "巨潮资讯上市公司定期报告",
        "url": "https://www.cninfo.com.cn/new/commonUrl/pageOfSearch?url=disclosure/list/search",
    },
    {
        "label": "肯尼斯·弗伦奇研究数据库中的价值、动量和短期反转组合及其构造",
        "url": "https://mba.tuck.dartmouth.edu/pages/faculty/Ken.french/data_library.html",
    },
    {
        "label": "费城联储研究：财报后价格反应随盈利消息来源而异",
        "url": "https://www.philadelphiafed.org/-/media/frbp/assets/working-papers/2021/wp21-07.pdf",
    },
    {"label": "样本外检验和简单历史基准", "url": "https://www.nber.org/papers/w11468"},
]
LIMITS = [
    "研究对象是今天仍在观察的公司，历史名单、退市回报及逐日历史行业成员不全。回看结果只适用于这份名单。",
    "同市同业的盈利收益率比较仅用本日的行业归属和挂牌价。年度每股收益可能已落后于最新业务变化，且不衡量资本占用或现金流。",
    "金融资料由本期从公告回溯整理。旧公告修订、尚未收齐的公司与过去数据订阅实际可以取得的覆盖范围，都可能改变结果。",
    "A股及港股仅将可回查的年度盈利正负用于历史研究。美股在可核的普通股中比较本期与上一年同期每股收益，不能据此判断超出分析师预期多少。",
    "公告栏目记录官方索引里的标题、时间与链接。股权稀释、监管措施、指引和订单的方向与规模还需读原文。公告没有逐日历史，当前公告与同业估值均不进入回看。",
    "证券采用冻结行情中的复权口径或披露的原始收盘回退。复权历史可能修订，跨源复权、税费、汇率与成交成本会改变实盘结果。",
    "固定一半上涨概率的误差恒为 0.25。收缩对照把这只股票自己的历史频率和一半各取等权，可检验额外资料是否比单纯降低预测幅度有效。",
    "每个交易日先平均各股，再比较概率误差。同一天多只股票同步变化，不能把上万条股票记录视作上万个独立日期。多期限检验未校正，需事前留样复核。",
]


def compared_pair(facts, end, annual, *, quarter_bounds=(75, 122)):
    """Select the two unique fiscal durations in the same accession; reject ambiguous contexts.

    `quarter_bounds=(75, 122)` covers 12-, 13-, and 16/17-week retail quarters (e.g. 52/53-week
    issuers such as Costco) while excluding two-quarter YTD durations (>=155 days).
    """
    day = date.fromisoformat(end)
    bounds = (350, 378) if annual else quarter_bounds
    pairs = {}
    for item in facts:
        if (
            not item.get("start")
            or type(item.get("val")) not in (int, float)
            or not math.isfinite(item["val"])
        ):
            continue
        first, last = date.fromisoformat(item["start"]), date.fromisoformat(item["end"])
        if bounds[0] <= (last - first).days <= bounds[1]:
            pairs.setdefault((first, last), set()).add(item["val"])
    now = [x for x in pairs if x[1] == day]
    if len(now) != 1:
        return None
    start, end = now[0]
    prev = [
        x
        for x in pairs
        if 350 <= (start - x[0]).days <= 378 and 350 <= (end - x[1]).days <= 378
    ]
    if len(prev) != 1 or len(pairs[now[0]]) != 1 or len(pairs[prev[0]]) != 1:
        return None
    return {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "current_eps": next(iter(pairs[now[0]])),
        "prior_start": prev[0][0].isoformat(),
        "prior_end": prev[0][1].isoformat(),
        "prior_eps": next(iter(pairs[prev[0]])),
    }


def sec_history(sub, concept, ticker, cik, goal, since, *, method_version=VERSION):
    if (
        str(sub["cik"]).lstrip("0") != str(cik)
        or concept["cik"] != cik
        or ticker not in sub["tickers"]
        or concept["tag"] != sec.TAG
        or concept["taxonomy"] != "us-gaap"
    ):
        raise ValueError("SEC主体、挂牌代码或每股收益标签不一致")
    by_file = defaultdict(list)
    for fact in concept["units"].get("USD/shares", []):
        by_file[fact.get("accn")].append(fact)
    filings = sub["filings"]["recent"]
    rows = []
    for i, form in enumerate(filings["form"]):
        form_kind = {"10-Q": "quarter", "10-K": "annual"}.get(form)
        amended = (
            form in {"10-Q/A", "10-K/A"}
            or form.startswith("8-K")
            and "4.02" in filings["items"][i]
        )
        if not (form_kind or amended):
            continue
        accepted_at = filings["acceptanceDateTime"][i]
        ts = datetime.fromisoformat(accepted_at.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            raise ValueError("SEC接收时刻缺少时区")
        available = max(
            filings["filingDate"][i], ts.astimezone(sec.NY).date().isoformat()
        )
        if not since <= available <= goal:
            continue
        accn = filings["accessionNumber"][i]
        filing = {k: filings[k][i] for k in ("accessionNumber", "primaryDocument")}
        doc = {
            "form": form,
            "filed": available,
            "accepted_at": accepted_at,
            "accession": accn,
            "source_url": sec.filing_url(cik, filing),
            "kind": "withdrawn",
            "signal": None,
        }
        # A filing without a comparable context retires the previous signal as well.
        if form_kind and filings["reportDate"][i]:
            eligible = [
                f
                for f in by_file[accn]
                if f.get("form") == form and f.get("filed") == filings["filingDate"][i]
            ]
            q_bounds = (75, 105) if method_version == LEGACY_VERSION else (75, 122)
            pair = compared_pair(
                eligible,
                filings["reportDate"][i],
                form_kind == "annual",
                quarter_bounds=q_bounds,
            )
            if pair:
                diff = pair["current_eps"] - pair["prior_eps"]
                doc.update(pair, kind=form_kind, signal=(diff > 0) - (diff < 0))
        rows.append(doc)
    return sorted(rows, key=lambda x: (x["filed"], x["accepted_at"], x["accession"]))


def same_day_receipts(root, snapshot, goal, files):
    """Recover a signed earlier SEC download covering the same already-closed market day."""
    if not files:
        return {}
    current = {r["key"]: r for r in snapshot["rows"]}
    recovered = {}
    path = root / sec.DIR
    for entry in sorted(path.glob("[a-f0-9]" * 64 + ".json")):
        packet = sec.read_pinned(path, entry.stem)
        if packet[
            "quote_goal"
        ] != goal or not old.quote_sessions.closing_quote_available(
            goal, "us-stock", packet["captured_at"], []
        ):
            continue
        for row in packet["rows"]:
            earlier = row.get("sec") or {}
            now = (current.get(row["key"]) or {}).get("sec") or {}
            if not earlier.get("concept") or not now.get("concept"):
                continue
            stamps = (earlier["submissions_sha256"], earlier["concept"]["sha256"])
            if (
                not all(x in files for x in stamps)
                or now["submissions_sha256"] in files
            ):
                continue
            if (
                row["listing"] != current[row["key"]]["listing"]
                or earlier["cik"] != now["cik"]
                or earlier["tickers"] != now["tickers"]
                or earlier["exchanges"] != now["exchanges"]
                or earlier["concept"]["sha256"] != now["concept"]["sha256"]
            ):
                continue

            def disclosures(source):
                return [f for f in source["filings"] if f["filingDate"] <= goal]

            if disclosures(earlier) == disclosures(now):
                recovered[row["key"]] = (stamps, entry.stem)
    return recovered


def sec_filings(root, snapshot, cache, pack, raw_dir=None, *, method_version=VERSION):
    previous = (
        cache.get("stocks", {})
        if cache.get("method_version") == method_version
        else {}
    )
    fetch = sec.Downloader()
    local_files = (
        {sec.digest(path.read_bytes()): path for path in raw_dir.glob("*.json")}
        if raw_dir
        else {}
    )
    goal = min(pack["markets"]["us-stock"]["series"][-1][0], snapshot["quote_goal"])
    since = (
        date.fromisoformat(pack["markets"]["us-stock"]["series"][0][0])
        - timedelta(days=125)
    ).isoformat()

    recovered = same_day_receipts(root, snapshot, goal, local_files)

    def one(row):
        key = row["key"]
        ticker = key.split(":")[1]
        sec_row = row.get("sec", {})
        listing = (row.get("listing") or {}).get("title", "").lower()
        if (
            not row.get("listing")
            or row["listing"]["test"] != "N"
            or row["listing"]["etf"] != "N"
            or row["listing"]["symbol"] != ticker
            or row.get("cik_hint") != sec_row.get("cik")
            or not re.search(r"\b(common (stock|shares?)|ordinary shares?)\b", listing)
            or re.search(
                r"\b(class [a-z]|depositary|registry|when.issued|preferred|warrant|units?)\b",
                listing,
            )
            or ticker in {"BRK.B", "V"}
            or not (sec_row.get("concept") or {}).get("sha256")
        ):
            return key, {
                "status": "挂牌类别与SEC实体层每股收益的对应关系待核",
                "events": [],
            }
        stamps = [sec_row["submissions_sha256"], sec_row["concept"]["sha256"]]
        saved = previous.get(key, {})
        if (
            saved.get("reference_sha256", saved.get("source_sha256")) == stamps
            and (not raw_dir or saved.get("events"))
            and saved.get("since", "9999") <= since
            and saved.get("through", "") >= goal
        ):
            return key, saved
        cik = sec_row["cik"]
        raw = []
        recovered_stamps, receipt = recovered.get(key, (stamps, None))
        for url, digest in zip(sec.urls(cik), recovered_stamps):
            path = local_files.get(digest)
            payload = path.read_bytes() if path else None
            if payload is None and not raw_dir:
                try:
                    payload = fetch(url)
                except OSError:
                    payload = None
            if payload is None or sec.digest(payload) != digest:
                return key, {
                    "status": "SEC原始回执与本期年报凭证待重新对齐",
                    "source_sha256": stamps,
                    "source_urls": list(sec.urls(cik)),
                    "since": since,
                    "through": goal,
                    "events": [],
                }
            raw.append(json.loads(payload))
        events = sec_history(*raw, ticker, cik, goal, since, method_version=method_version)
        return key, {
            "status": "核对SEC申报",
            **(
                {"reference_sha256": stamps, "receipt_snapshot_sha256": receipt}
                if receipt
                else {}
            ),
            "source_sha256": list(recovered_stamps),
            "source_urls": list(sec.urls(cik)),
            "since": since,
            "through": goal,
            "events": events,
        }

    with ThreadPoolExecutor(4) as pool:
        stocks = dict(pool.map(one, snapshot["rows"]))
    return {"method_version": method_version, "stocks": stocks}


def annual_series(root, prior):
    rows = {**cn.load_verified(root), **hk.materialize(hk.read_bundle(root))}
    latest = {
        key: [
            {
                "kind": "year_sign",
                "signal": (eps > 0) - (eps < 0),
                "current_eps": eps,
                "currency": r.get("original_currency", r["currency"]),
                "period_end": r["period_end"],
                "filed": r["filed"],
                "source_url": r["source_url"],
            }
        ]
        for key, r in rows.items()
        for eps in [r.get("original_value", r["value"])]
    }

    # Keep older, already archived annual filings when the next fiscal year arrives.
    # Eligibility for this edition still requires the current listing to pass review.
    for key, new_events in latest.items():
        filed = new_events[0]["filed"]
        earlier = [f for f in prior.get(key, []) if f["filed"] < filed]
        latest[key] = earlier + new_events
    return latest


def active_facts(events, days):
    """New filing effective strictly after its public local date, never at fiscal period end."""
    ordered = iter(events)
    pending = next(ordered, None)
    latest = None
    facts = []
    for day in days:
        while pending and pending["filed"] < day:
            latest = pending
            pending = next(ordered, None)
        live = None
        if latest and latest["signal"] is not None:
            origin = date.fromisoformat(day)
            age = (origin - date.fromisoformat(latest["filed"])).days
            limit = {"quarter": 70, "annual": 70, "year_sign": 365}[latest["kind"]]
            period_age = (origin - date.fromisoformat(latest["period_end"])).days
            if 0 <= age <= limit and 0 <= period_age <= (
                465 if latest["kind"] == "year_sign" else 180
            ):
                live = latest
        facts.append(live)
    return facts


def prepared(asset, benchmark, events):
    stock = dict(asset["series"])
    days = [row[0] for row in benchmark]
    prices = [stock.get(d) for d in days]
    ref = [row[1] for row in benchmark]
    missing = [0]
    for p in prices:
        missing.append(missing[-1] + int(p is None))
    facts = active_facts(events, days)
    cells = []
    for i, p in enumerate(prices):
        if i < 60 or missing[i + 1] != missing[i - 60]:
            cells.append(None)
        else:
            broad = ref[i] > ref[i - 5]
            medium = prices[i - 5] / prices[i - 60] > ref[i - 5] / ref[i - 60]
            yesterday = p / prices[i - 1] > ref[i] / ref[i - 1]
            cells.append((broad, medium, yesterday))
    return {"prices": prices, "missing": missing, "cells": cells, "facts": facts}


def summarize(dates):
    if not dates:
        return {
            "n_dates": 0,
            "n_predictions": 0,
            "old_brier": None,
            "new_brier": None,
            "base_brier": None,
            "price_brier": None,
            "old_hit_pct": None,
            "new_hit_pct": None,
            "paired_gain": None,
            "interval_95": None,
            "baseline_interval_95": None,
            "neutral_brier": None,
            "neutral_interval_95": None,
            "shrink_only_brier": None,
            "financial_observations": 0,
            "financial_gain": None,
            "financial_interval_95": None,
        }
    # A whole shared market day has one vote, irrespective of how many names traded.
    ordered = sorted(dates)
    rows = [dates[d] for d in ordered]
    means = [
        [sum(x[col] for x in group) / len(group) for col in (0, 1, 2, 3, 4, 5, 7)]
        for group in rows
    ]
    avg = [sum(r[j] for r in means) / len(means) for j in range(7)]
    delta = [r[0] - r[1] for r in means]
    financial = [[x[3] - x[1] for x in group if x[6]] for group in rows]
    fdays = [sum(g) / len(g) for g in financial if g]
    return {
        "n_dates": len(rows),
        "n_predictions": sum(map(len, rows)),
        "start": ordered[0],
        "last_origin": ordered[-1],
        "old_brier": round(avg[0], 6),
        "new_brier": round(avg[1], 6),
        "base_brier": round(avg[2], 6),
        "price_brier": round(avg[3], 6),
        "old_hit_pct": round(100 * avg[4], 2),
        "new_hit_pct": round(100 * avg[5], 2),
        "paired_gain": round(avg[0] - avg[1], 6),
        "interval_95": old.delta_interval(delta),
        "baseline_interval_95": old.delta_interval([r[2] - r[1] for r in means]),
        "neutral_brier": 0.25,
        "neutral_interval_95": old.delta_interval([0.25 - r[1] for r in means]),
        "shrink_only_brier": round(avg[6], 6),
        "shrink_only_interval_95": old.delta_interval([r[6] - r[1] for r in means]),
        "financial_observations": sum(map(len, financial)),
        "financial_dates": len(fdays),
        "financial_gain": round(sum(fdays) / len(fdays), 6) if fdays else None,
        "financial_interval_95": old.delta_interval(fdays),
    }


def score_market(prep, benchmark, horizon, target, *, observations=None):
    days = [x[0] for x in benchmark]
    ref = [x[1] if target == "market" else 1 for x in benchmark]
    personal = {k: [[0, 0], [0, 0]] for k in prep}
    pool = defaultdict(lambda: [0, 0.0])
    labels = {}
    tests = defaultdict(list)
    predictions = {}
    by_stock = defaultdict(dict)
    last = len(days) - 1
    for i in range(old.LOOKBACK, len(days)):
        # Strictly match equity_stock_accuracy incumbent comparator (matured prior to day i).
        matured = labels.pop(i - 1, ())
        daily = defaultdict(list)
        for k, sign, outcome, cell, fin_key in matured:
            freq = personal[k][sign]
            freq[0] += 1
            freq[1] += outcome
            if cell is not None:
                daily[cell].append(outcome)
                if fin_key is not None:
                    daily[fin_key].append(outcome)
        for c, bits in daily.items():
            pool[c][0] += 1
            pool[c][1] += sum(bits) / len(bits)
        end = i + horizon
        pending = []
        for k, asset in prep.items():
            p, gap = asset["prices"], asset["missing"]
            if gap[i + 1] != gap[i - old.LOOKBACK]:
                continue
            sign = int(
                p[i] / p[i - old.LOOKBACK] - ref[i] / ref[i - old.LOOKBACK] > 1e-10
            )
            cell = asset["cells"][i]
            fact = asset["facts"][i]
            fin_key = (
                (*cell, fact["kind"], fact["signal"])
                if cell is not None and fact
                else None
            )
            complete = end <= last and gap[end + 1] == gap[i + 1]
            if complete:
                y = int(p[end] / p[i] - ref[end] / ref[i] > 1e-10)
                pending.append((k, sign, y, cell, fin_key))
            freq = personal[k]
            n = freq[0][0] + freq[1][0]
            if (
                cell is None
                or n < old.WARMUP
                or (i != last and (not complete or i % horizon))
            ):
                continue
            base = (freq[0][1] + freq[1][1] + 1) / (n + 2)
            previous = (freq[sign][1] + old.SHRINKAGE * base) / (
                freq[sign][0] + old.SHRINKAGE
            )
            count, wins = pool[cell]
            price = (base + (wins + 40 * base) / (count + 40)) / 2
            fin_n, fin_w = pool[fin_key] if fin_key is not None else (0, 0)
            new = (price + (fin_w + 40 * price) / (fin_n + 40)) / 2 if fin_n else price
            if i == last:
                predictions[k] = {
                    "target": target,
                    "horizon": horizon,
                    "probability": round(new, 8),
                    "old_probability": round(previous, 8),
                    "baseline_probability": round(base, 8),
                    "price_probability": round(price, 8),
                    "financial_training_days": fin_n,
                    "training_observations": n,
                    "price_cell_days": count,
                    "status": "待核对开盘前登记及到期结果",
                }
            else:
                row = (
                    (previous - y) ** 2,
                    (new - y) ** 2,
                    (base - y) ** 2,
                    (price - y) ** 2,
                    int((previous > 0.5) == y),
                    int((new > 0.5) == y),
                    fin_n > 0,
                    ((base + 0.5) / 2 - y) ** 2,
                )
                tests[days[i]].append(row)
                by_stock[k][days[i]] = [row]
                if observations is not None:
                    observations[k, days[i]] = row
        if pending:
            labels[end] = pending
    return summarize(tests), predictions, {k: summarize(g) for k, g in by_stock.items()}


def paired_sources(primary, alternate):
    matched = sorted(primary.keys() & alternate.keys())

    def stats(source):
        by_day = defaultdict(list)
        for key, day in matched:
            by_day[day].append(source[key, day])
        summary = summarize(by_day)
        return {
            k: summary[k]
            for k in (
                "n_dates",
                "n_predictions",
                "new_brier",
                "old_brier",
                "base_brier",
                "new_hit_pct",
                "paired_gain",
                "interval_95",
            )
        }

    return {
        "primary": stats(primary),
        "alternate": stats(alternate),
        "alternate_basis": "雅虎按分红和拆股调整的收盘价，本市基准与主检验一致",
    }


def frozen(directory, checksum):
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("个股研究输入摘要格式不符")
    if directory.name == old.ARCHIVE.name:
        return json.loads(old.frozen_bytes(directory, checksum))
    raw = (directory / (checksum + ".json")).read_bytes()
    if sec.digest(raw) != checksum:
        raise ValueError("冻结材料与摘要不同")
    return json.loads(raw)


def describe_valuation(row, day):
    annual = row["annual_eps"]
    value = None
    if row["goal"] == day and row["price_status"] == "双源相符":
        if row["fiscal_pe"] is not None and row["fiscal_pe"] > 0:
            value = 100 / row["fiscal_pe"]
        elif (
            annual
            and row["pe_status"] == "年度盈利非正"
            and not valuations.unadjusted_splits_after_eps(
                row["market"], annual, row["split_dates"], day
            )
        ):
            value = 100 * annual["value"] / row["current"]
    if "confirmed_price_source_urls" in row:
        sources = list(row["confirmed_price_source_urls"] or ())
    else:
        sources = [row["tencent_url"], row["yahoo_url"]]
    if annual:
        sources.append(annual["source_url"])
        if annual.get("fx_url"):
            sources.append(annual["fx_url"])
    return {
        "earnings_yield_pct": round(value, 4) if value is not None else None,
        "annual_eps_status": row["pe_status"]
        if row["goal"] == day
        else "估值价对应其他交易日",
        "valuation_price_day": row["goal"],
        "valuation_price": row["current"] if row["price_status"] == "双源相符" else None,
        "price_status": row["price_status"],
        "annual_period_end": annual["period_end"] if annual else None,
        "annual_filed": annual["filed"] if annual else None,
        "source_urls": sources,
    }


def reviewed_valuation_assessments(root, cutoff, *, market=None, include_split_guard=False):
    """Read the retained quote and annual filings when the quote was known by the cutoff."""
    snapshot = valuations.read_snapshot(root)
    if datetime.fromisoformat(snapshot["captured_at"]) > cutoff:
        visible = []
        for path in (root / valuations.DIR).glob("*.json"):
            if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
                continue
            candidate = frozen(path.parent, path.stem)
            received = datetime.fromisoformat(candidate["captured_at"])
            if received <= cutoff:
                visible.append((received, path.stem, candidate))
        if not visible:
            return None
        snapshot = max(visible, key=lambda item: item[:2])[2]
    share_adj = {}
    if include_split_guard:
        if __package__:
            from . import cn_annual_evidence
        else:
            import cn_annual_evidence
        share_adj = {
            **cn_annual_evidence.share_adjustments(root, as_of=cutoff),
            **valuations.us_share_adjustments(root),
        }
    out = {}
    for row in valuations.reviewed_rows(root, snapshot, as_of=cutoff):
        if market is not None and row["market"] != market:
            continue
        desc = describe_valuation(row, row["goal"])
        if include_split_guard and desc["annual_eps_status"] == "收盘待核":
            annual = row.get("annual_eps")
            splits = (
                valuations.unadjusted_splits_after_eps(
                    row["market"], annual, row.get("split_dates") or (), row["goal"]
                )
                if annual
                else []
            )
            if splits:
                action = share_adj.get(row["key"])
                matched = (
                    action is not None
                    and splits == [action["ex_date"]]
                    and annual["value"] == action["raw_diluted_eps"]
                    and annual["period_end"] == action["annual_period_end"]
                )
                if matched and action.get("kind") == "spinoff":
                    desc["annual_eps_status"] = "分拆后持续经营收益待核"
                elif not (matched and action.get("can_adjust") and action.get("adjusted_diluted_eps", 0) > 0):
                    desc["annual_eps_status"] = "年度后拆股需调整"
        out[row["key"]] = desc
    return out


def gather(root, prices, sha, previous):
    market_state = old.read(root / old.STATE / "market_state.json")
    edition = market_state["edition_id"]
    notice_folder = root / notices.DIR / edition
    index = (
        notices.read(notice_folder)
        if (notice_folder / "latest.json").exists()
        else None
    )
    docs = {r["key"]: r for r in index["rows"]} if index else {}
    cutoff = datetime.fromisoformat(market_state["as_of_cst"])
    assessment = reviewed_valuation_assessments(root, cutoff)
    if assessment is None:
        assessment = {
            key: {
                "earnings_yield_pct": None, "annual_eps_status": "估值凭证在截点后收到",
                "valuation_price_day": None, "price_status": "缺截点内报价",
                "annual_period_end": None, "annual_filed": None, "source_urls": [],
            }
            for key in prices["stocks"]
        }
    for key, out in assessment.items():
        info = docs.get(key, {})
        out.update(
            disclosure_status=info.get("status", "unavailable"),
            documents=info.get("documents", []),
            disclosure_indexes=info.get("index_urls", []),
        )
        if info.get("issue"):
            out["disclosure_issue"] = info["issue"]
    if set(assessment) != set(prices["stocks"]):
        raise ValueError("挂牌估值与行情清单不符")
    return {
        "edition_id": edition,
        "prices_sha256": sha,
        "valuation": assessment,
        "annual": annual_series(root, previous.get("annual", {})),
        "window_start": index["window_start"] if index else None,
        "window_end": index["window_end"] if index else None,
    }


def plain_assessment(info):
    parts = []
    value = info["earnings_yield_pct"]
    peer = info["peer_median_yield_pct"]
    if value is None:
        parts.append(
            f"这只股票的年度盈利收益率仍待核实，原因是{info['annual_eps_status']}。"
        )
    else:
        parts.append(f"按最近核实的全年利润，每100元股价对应{value:.2f}元盈利。")
        if peer is not None:
            parts.append(
                f"同市同业另有{info['peer_count']}家公司可比，中间值为{peer:.2f}元。"
            )
        else:
            parts.append(
                f"另有{info['peer_count']}家同业利润和股价可核，样本太少，暂不比较高低。"
            )
    fact = info["earnings_change"]
    if fact and fact["kind"] in ("annual", "quarter"):
        period = "季度" if fact["kind"] == "quarter" else "全年"
        parts.append(
            f"截至{fact['period_end']}的{period}摊薄每股收益为{fact['current_eps']:g}美元，上年同期为{fact['prior_eps']:g}美元。"
        )
    if info["disclosure_status"] != "checked":
        parts.append("本期公司公告索引尚待补查。")
    elif info["documents"]:
        parts.append(
            f"本期官方索引检出{len(info['documents'])}份公告，可逐项查看来源。"
        )
    else:
        parts.append("本期已查的官方索引中未见新公告。")
    return "".join(parts)


def make_report(pack, extra, checksum, *, method_version=VERSION):
    stocks = []
    groups = []
    closes = {}
    for market, m in pack["markets"].items():
        benchmark = m["series"]
        days = [x[0] for x in benchmark]
        closes[market] = days[-1]
        assets = {
            k: a for k, a in pack["stocks"].items() if a["roster_market"] == market
        }
        prep = {}
        alternate = {}
        peers = defaultdict(dict)
        for k, a in assets.items():
            filing = extra["sec_filings"]["stocks"].get(k, {})
            events = (
                filing.get("events", [])
                if market == "us-stock"
                else extra["annual"].get(k, [])
            )
            prep[k] = prepared(a, benchmark, events)
            alt = a["alternate"]["series"]
            alternate[k] = prepared(
                {"series": [[d, adj] for d, _, adj in alt]}, benchmark, events
            )
            coverage = filing.get("through")
            if coverage:
                allowed = [
                    fact if d <= coverage else None
                    for fact, d in zip(prep[k]["facts"], days)
                ]
                prep[k]["facts"] = allowed
                alternate[k]["facts"] = allowed
            score = extra["valuation"][k]["earnings_yield_pct"]
            if a["sector"] and score is not None:
                peers[a["sector"]][k] = score
        stock_rows = {}
        for k, a in assets.items():
            info = dict(extra["valuation"][k])
            filing = extra["sec_filings"]["stocks"].get(k, {})
            comparison = [
                val for other, val in peers[a["sector"]].items() if other != k
            ]
            info["peer_count"] = len(comparison)
            info["peer_median_yield_pct"] = (
                round(median(comparison), 4) if len(comparison) >= 3 else None
            )
            fact = prep[k]["facts"][-1]
            info["earnings_change"] = fact
            info["earnings_status"] = (
                "有披露日可用的盈利变动"
                if fact and fact["kind"] != "year_sign"
                else "有披露日可用的年度盈利正负"
                if fact
                else filing.get("status")
                if not filing.get("events") and filing.get("status")
                else "当前缺同口径或未过期的盈利资料"
            )
            if fact and fact["source_url"] not in info["source_urls"]:
                info["source_urls"] = info["source_urls"] + [fact["source_url"]]
            info["summary"] = plain_assessment(info)
            stock_rows[k] = {
                "key": k,
                "name": a["name"],
                "market": market,
                "sector": a["sector"],
                "price_day": days[-1] if prep[k]["prices"][-1] else None,
                "assessment": info,
                "forecasts": [],
                "tests": [],
                "price_field": a.get("price_field"),
                "price_source": a.get("source_url"),
                "benchmark": m["benchmark"],
                "benchmark_source": m["source_url"],
            }
        for horizon in old.HORIZONS:
            for target in ("absolute", "market"):
                main_records, alt_records = {}, {}
                stats, predicted, single = score_market(
                    prep, benchmark, horizon, target, observations=main_records
                )
                score_market(
                    alternate, benchmark, horizon, target, observations=alt_records
                )
                sensitivity = paired_sources(main_records, alt_records)
                groups.append(
                    dict(
                        market=market,
                        horizon=horizon,
                        target=target,
                        **stats,
                        source_sensitivity=sensitivity,
                        stocks_tested=len(single),
                        stocks_best_old=sum(
                            x["new_brier"] < x["old_brier"] for x in single.values()
                        ),
                        stocks_best_neutral=sum(
                            x["new_brier"] < 0.25 for x in single.values()
                        ),
                    )
                )
                for k, row in stock_rows.items():
                    metric = single.get(k, {"n_dates": 0})
                    if k in predicted:
                        predicted[k]["stock_observed_origins"] = metric["n_dates"]
                        if not metric["n_dates"]:
                            predicted[k]["status"] = "该股尚无同期限检验，只做登记"
                        row["forecasts"].append(predicted[k])
                    else:
                        row["forecasts"].append(
                            {
                                "target": target,
                                "horizon": horizon,
                                "probability": None,
                                "old_probability": None,
                                "baseline_probability": None,
                                "status": "缺连续行情或成熟历史样本，暂停判断",
                            }
                        )
                    row["tests"].append(
                        dict(
                            target=target,
                            horizon=horizon,
                            **{
                                f: metric.get(f)
                                for f in (
                                    "n_dates",
                                    "new_brier",
                                    "old_brier",
                                    "base_brier",
                                    "new_hit_pct",
                                    "old_hit_pct",
                                    "paired_gain",
                                    "interval_95",
                                )
                            },
                        )
                    )
        stocks.extend(stock_rows.values())
    return {
        "version": 1,
        "method": "在同市比较价格变化和已公开的公司盈利",
        "method_version": method_version,
        "edition_id": extra["edition_id"],
        "inputs_sha256": extra["prices_sha256"],
        "supplement_sha256": checksum,
        "through_by_market": closes,
        "disclosure_window": [extra["window_start"], extra["window_end"]],
        "groups": groups,
        "stocks": stocks,
        "method_steps": [
            "先分别统计这只股票过去上涨和跑赢本市基准的频率。预测未来1、5和20个本市交易日，训练只用在起点前一天已经到期的结果。",
            "再按本市大盘最近5日方向、个股前60日至前5日的相对强弱、上一日的相对强弱分组。每个交易日各股等权，每个相似日期占一票。同类日期少时，保留更多个股历史频率。",
            "有已公开财报时，美股比较同一申报中本期与上年同期的摊薄每股收益。季度和全年分开统计。A股及港股区分全年盈利、持平和亏损。均从披露日期之后起用。",
            "历史目标每隔一个预测期限取一次，两次结果不重叠。对同股同日起点计算概率误差，另外用独立来源的复权价再算一遍。",
        ],
        "limits": LIMITS,
        "sources": SOURCES,
    }


def current_inputs(root):
    incumbent = old.read(root / old.REPORT)
    contents = frozen(root / old.ARCHIVE, incumbent["inputs_sha256"])
    old.validate_inputs(contents)
    return incumbent["inputs_sha256"], contents


def refresh(root=ROOT, sec_raw=None):
    root = Path(root).resolve()
    with state_read_lock(root):
        checksum, pack = current_inputs(root)
        edition = old.read(root / old.STATE / "market_state.json")["edition_id"]
        sources = [
            root / path / "latest.json"
            for path in (
                cn.DIR,
                hk.DIRECTORY,
                sec.DIR,
                valuations.DIR,
                notices.DIR / edition,
            )
        ]
        sources += [
            root / old.REPORT,
            root / REPORT,
            root / sec.DIR / "price_actions.json",
            root / cn.DIR / "share_adjustments_2026.json",
        ]

        def signatures():
            return [
                sec.digest(p.read_bytes()) if p.is_file() else None for p in sources
            ]

        initial = signatures()
        previous = {}
        if (root / REPORT).is_file():
            latest = old.read(root / REPORT)
            previous = frozen(root / ARCHIVE, latest["supplement_sha256"])
        snapshot = sec.read_snapshot(root)
        supplement = gather(root, pack, checksum, previous)
    supplement["sec_filings"] = sec_filings(
        root, snapshot, previous.get("sec_filings", {}), pack, sec_raw
    )
    supplement["captured_at"] = datetime.now(timezone.utc).isoformat()
    raw = old.encode(supplement)
    fingerprint = sec.digest(raw)
    result = make_report(pack, supplement, fingerprint)
    with state_write_lock(root):
        if (
            signatures() != initial
            or old.read(root / old.STATE / "market_state.json")["edition_id"]
            != supplement["edition_id"]
        ):
            raise ValueError("计算时行情或班次发生变化，请重试")
        path = root / ARCHIVE / (fingerprint + ".json")
        if path.exists() and path.read_bytes() != raw:
            raise ValueError("以摘要命名的输入内容有误")
        writes = [] if path.exists() else [(path, raw)]
        dest, rendered = root / REPORT, old.encode(result)
        if not dest.exists() or dest.read_bytes() != rendered:
            writes.append((dest, rendered))
        install_locked(root, writes)
    return result


def check(root=ROOT):
    root = Path(root).resolve()
    with state_read_lock(root):
        saved = old.read(root / REPORT)
        supplement = frozen(root / ARCHIVE, saved["supplement_sha256"])
        pack = frozen(root / old.ARCHIVE, saved["inputs_sha256"])
        if (
            saved["inputs_sha256"] != old.read(root / old.REPORT)["inputs_sha256"]
            or saved["edition_id"]
            != old.read(root / old.STATE / "market_state.json")["edition_id"]
        ):
            raise ValueError("个股挑战模型对应的价格或期号已过时")
    old.validate_inputs(pack)
    if supplement["prices_sha256"] != saved["inputs_sha256"] or saved != make_report(
        pack,
        supplement,
        saved["supplement_sha256"],
        method_version=saved.get("method_version", LEGACY_VERSION),
    ):
        raise ValueError("逐股评估与冻结输入复算不一致")
    return saved


def trial_series(root, report):
    pack = frozen(Path(root) / old.ARCHIVE, report["inputs_sha256"])
    for row in report["stocks"]:
        market, key = row["market"], row["key"]
        asset = pack["stocks"][key]
        quotes = dict(asset["series"])
        series = [[d, quotes.get(d), b] for d, b in pack["markets"][market]["series"]]
        yield {
            "market": market,
            "key": key,
            "basis": f"{asset['price_field']}，本地挂牌币种，基准为{row['benchmark']}",
            "series": series,
            "calendar": [d for d, _, _ in series],
        }


def trial_rows(root, report):
    stocks = {r["key"]: r for r in report["stocks"]}
    model_ver = report.get("method_version", VERSION)
    for entry in trial_series(root, report):
        row = stocks[entry["key"]]
        for f in row["forecasts"]:
            if f["probability"] is None:
                continue
            yield dict(
                **entry,
                name=row["name"],
                origin=row["price_day"],
                horizon=f["horizon"],
                target="absolute" if f["target"] == "absolute" else "excess",
                probability=f["probability"],
                price_probability=f.get("price_probability"),
                legacy_probability=f["old_probability"],
                baseline_probability=f["baseline_probability"],
                method_version=model_ver,
            )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("check", "refresh"))
    cli.add_argument(
        "--sec-raw",
        type=Path,
        help="previously downloaded SEC originals, matched by SHA-256",
    )
    args = cli.parse_args()
    result = refresh(sec_raw=args.sec_raw) if args.action == "refresh" else check()
    print(
        f"{result['edition_id']}：{len(result['stocks'])} 只股票，{len(result['groups'])} 组同日比较"
    )


if __name__ == "__main__":
    main()
