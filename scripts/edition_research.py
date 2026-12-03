"""Refresh and account for the research inputs and forecasts of one scheduled edition."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import contextlib
import fcntl
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import os
import signal
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

if __package__:
    from . import asset_news_alerts, edition_run, equity_annual_evidence, news_candidates, quote_sessions
    from .gir_core import news_materials
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import asset_news_alerts
    import edition_run
    import equity_annual_evidence
    import news_candidates
    import quote_sessions
    from gir_core import news_materials
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
CST = ZoneInfo("Asia/Shanghai")
FIRST_EDITION = edition_run.review_evidence.FROZEN_RESEARCH_REQUIRED
DIRECTORY = Path("equity/state/edition_research")
MARKET = Path("equity/state/market_state.json")
NEWS_CANDIDATES_FROM = "2026-12-03_0730"
NEWS_CANDIDATES_FILE = "news-candidates.json"
NEWS_CANDIDATES_FOLLOWUP_FILE = "news-candidates-followup.json"
NEWS_CANDIDATES_FAILED_PREFIX = "news-candidates-failed-"
NEWS_CANDIDATES_TIMEOUT = 35.0
NEWS_CANDIDATES_WALL_TIME = 25.0
NEWS_CANDIDATES_REFRESH_AGE = timedelta(minutes=30)
GLOBAL_NEWS_DISCOVERY_FROM = "2026-12-04_0730"

# One fixed command per call keeps the automatic client's 300-second limit per tool call.
# CLI arguments containing dates are calculated locally from the actual collection time.
PHASES = {
    "collect": (
        "markets", "industries", "companies", "us-annual", "cn-annual", "hk-annual", "valuations", "preopen-register",
        "commodities", "retail-gold", "institutional-gold", "rates", "credit", "benchmarks",
        "funds", "products", "inventory", "filings", "reconcile-public", "capture-inputs",
    ),
    "edition": ("edition-markets", "events", "cross-market", "forecast-study", "market-study",
                "market-quotes", "freeze"),
    "close": ("stock-study", "equity-register", "equity-settle", "check-assets", "check-public", "seal-public"),
}
LABELS = dict(zip(
    sum(PHASES.values(), ()),
    ("三市大盘与行业收盘", "申万行业", "公司行业归属", "美国年报", "境内年报资料复核", "香港年报资料复核",
     "个股估值与收盘", "取价后的盘前登记", "黄金与商品行情", "银行黄金牌价", "实物黄金持仓与储备", "利率与汇率",
     "信用利差", "转债与不动产投资信托指数", "基金行情与预测", "个人投资产品", "基金全池", "公司公告", "上期公开预测时间",
     "研究材料留存", "本期三市行业观察", "本期事件与公司记录", "海外与境内行业传导",
     "预测台账及到期复核", "大盘和行业模型检验", "行业行情二次核对", "研报截点材料冻结",
     "个股模型检验", "下一交易日预测登记", "到期预测结算", "非股票资产复算", "历史公开预测复算", "本期公开判断原文"),
))
CHALLENGERS_FROM = "2026-12-01_0730"
CHALLENGER_COMMANDS = {
    "preopen-challengers": ("equity_challenger_trials.py", "按最近完成的研究先登记开盘前判断"),
    "market-challenger": ("equity_market_challenger.py", "逐指数方向与五日风险"),
    "sector-challenger": ("equity_sector_challenger.py", "行业相对强弱与绝对涨跌"),
    "funding-challenger": ("equity_funding_study.py", "三地融资环境与次日涨跌"),
    "stock-challenger": ("equity_stock_challenger.py", "逐股盈利、估值与预测比较"),
    "challenger-trials": ("equity_challenger_trials.py", "新旧方法开盘前登记与到期核对"),
}
PHASES["collect"] = ("preopen-challengers", *PHASES["collect"])
PHASES["edition"] = (*PHASES["edition"][:-1], "sector-challenger", "funding-challenger", "freeze")
PHASES["close"] = ("stock-study", "market-challenger", "stock-challenger", "challenger-trials", *PHASES["close"][1:])
LABELS.update({key: label for key, (_, label) in CHALLENGER_COMMANDS.items()})

# Dependency-respecting parallel execution waves within each phase.
# Every step in a wave reads/writes disjoint state targets and serializes receipt installs via state_write_lock.
PHASE_DAG_WAVES: dict[str, tuple[tuple[str, ...], ...]] = {
    "collect": (
        ("preopen-challengers",),
        (
            "markets", "industries", "companies", "us-annual", "cn-annual", "hk-annual",
            "commodities", "rates", "credit", "benchmarks", "products", "reconcile-public",
        ),
        ("valuations", "retail-gold", "institutional-gold", "funds", "filings"),
        ("preopen-register", "inventory"),
        ("capture-inputs",),
    ),
    "edition": (
        ("edition-markets", "events"),
        ("cross-market", "market-study", "funding-challenger"),
        ("forecast-study", "market-quotes", "sector-challenger"),
        ("freeze",),
    ),
    "close": (
        ("stock-study", "market-challenger", "check-assets", "check-public", "seal-public"),
        ("stock-challenger",),
        ("challenger-trials", "equity-register", "equity-settle"),
    ),
}


def waves_for(edition, phase):
    allowed = set(steps_for(edition, phase))
    waves = []
    for wave in PHASE_DAG_WAVES[phase]:
        filtered = tuple(step for step in wave if step in allowed)
        if filtered:
            waves.append(filtered)
    return waves


def steps_for(edition, phase=None):
    ordered = PHASES[phase] if phase else sum(PHASES.values(), ())
    return [s for s in ordered if edition[:15] >= CHALLENGERS_FROM or s not in CHALLENGER_COMMANDS]


REQUIRED_LOCAL = set(CHALLENGER_COMMANDS) | {"cn-annual", "capture-inputs", "freeze", "check-assets", "check-public", "seal-public"}
MARKETS = ("a-share", "hk-stock", "us-stock")


def stamp():
    return datetime.now(CST).isoformat(timespec="seconds")


def window(edition):
    parsed = edition_run.EDITION_RE.fullmatch(edition)
    if not parsed or edition[:15] < FIRST_EDITION:
        raise ValueError("请填写启用新版研究流程后的完整期号")
    day = date.fromisoformat(parsed[1])
    slot = datetime(day.year, day.month, day.day, int(parsed[2][:2]), int(parsed[2][2:]), tzinfo=CST)
    return slot - timedelta(minutes=5), slot + timedelta(hours=6)


def latest_close(market, now, rules):
    zone = ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0])
    day = now.astimezone(zone).date()
    for _ in range(28):
        if quote_sessions.closing_quote_available(day.isoformat(), market, now.isoformat(), rules):
            return day.isoformat()
        day -= timedelta(days=1)
    raise ValueError("交易日历内没有找到最近的收盘")


def commands(edition, now, state, root=ROOT):
    rules = state.get("calendar_overrides", [])
    days = {market: latest_close(market, now, rules) for market in MARKETS}
    # SW publishes after 15:15. Its official source, unlike a cash index, is not ready at 15:00.
    industry_day = date.fromisoformat(latest_close("a-share", now - timedelta(minutes=15), rules))
    valuation_args = [x for m in MARKETS for x in ("--" + m, days[m])]
    # Clamp stock-study dates to market_observations.json when an upstream market observation lags wall clock.
    stock_days = dict(days)
    obs_path = Path(root) / "equity/state/market_observations.json"
    if obs_path.is_file():
        try:
            obs_doc = json.loads(obs_path.read_text(encoding="utf-8"))
            obs_mkts = obs_doc.get("markets") if isinstance(obs_doc, dict) else {}
            for m, key in (("a-share", "a_share"), ("hk-stock", "hk_stock"), ("us-stock", "us_stock")):
                obs_d = str(((obs_mkts or {}).get(key) or {}).get("observation_date") or "").strip()[:10]
                if len(obs_d) == 10 and obs_d < stock_days[m]:
                    stock_days[m] = obs_d
        except (OSError, ValueError):
            pass
    stock_args = [x for m in MARKETS for x in ("--" + m, stock_days[m])]
    return {
        **{k: [v[0], "refresh"] for k, v in CHALLENGER_COMMANDS.items()},
        "markets": ["market_observations.py", "--observe", now.isoformat()],
        "industries": ["a_share_industries.py", "refresh", "--start", (industry_day - timedelta(days=14)).isoformat(), "--end", industry_day.isoformat()],
        "companies": ["company_event_research.py", "sync", "--refresh-sectors"],
        "us-annual": ["equity_annual_evidence.py", "capture", "--quote-date", days["us-stock"]],
        "cn-annual": ["cn_annual_evidence.py", "check"],
        "hk-annual": ["hk_annual_evidence.py", "refresh", "--quote-date", days["hk-stock"]],
        "valuations": ["equity_valuation_check.py", "capture", *valuation_args],
        "preopen-register": ["equity_forward_trial.py", "register", "--eligible-only"],
        "commodities": ["refresh_non_equity.py", "capture", "--part", "commodities"],
        "retail-gold": ["refresh_non_equity.py", "capture", "--part", "retail"],
        "institutional-gold": ["refresh_non_equity.py", "capture", "--part", "institutions"],
        "rates": ["non_equity_rates.py", "capture"],
        "credit": ["non_equity_credit.py", "capture"],
        "benchmarks": ["non_equity_benchmarks.py", "capture"],
        "funds": ["refresh_non_equity.py", "capture", "--part", "funds"],
        "products": ["non_equity_products.py", "capture"],
        "inventory": ["edition_inventory.py", "capture", "--edition", edition],
        "reconcile-public": ["edition_public_claims.py", "reconcile", "--edition", edition],
        "seal-public": ["edition_public_claims.py", "seal", "--edition", edition],
        "filings": ["edition_disclosures.py", "capture", "--edition", edition],
        "capture-inputs": ["freeze_research_inputs.py", "--capture"],
        "edition-markets": ["market_observations.py", "--refresh"],
        "events": ["company_event_research.py", "sync"],
        "cross-market": ["forecast_research.py", "refresh-cross-market"],
        "forecast-study": ["forecast_research.py", "refresh"],
        "market-study": ["market_accuracy_audit.py", "refresh"],
        "market-quotes": ["market_accuracy_audit.py", "source-check"],
        "freeze": ["freeze_research_inputs.py", "--edition", edition],
        "stock-study": ["equity_stock_accuracy.py", "refresh", "--through", max(stock_days.values()), *stock_args],
        "equity-register": ["equity_forward_trial.py", "register", "--eligible-only"],
        "equity-settle": ["equity_forward_trial.py", "settle"],
        "check-assets": ["refresh_non_equity.py", "check"],
        "check-public": ["published_equity_accuracy.py", "check"],
    }


def receipt_path(root, edition, step):
    window(edition)
    if step not in LABELS:
        raise ValueError("未知研究项目")
    return root / DIRECTORY / edition / (step + ".json")


def read_record(root, edition, step):
    path = receipt_path(root, edition, step)
    if not path.exists():
        return None
    doc = json.loads(path.read_bytes())
    if doc.get("edition_id") != edition or doc.get("step") != step or not doc.get("attempts"):
        raise ValueError(f"研究凭证与期号或项目不符 {step}")
    earliest, latest = window(edition)
    for entry in doc["attempts"]:
        started = datetime.fromisoformat(entry["started_at"])
        finished = datetime.fromisoformat(entry["finished_at"])
        if (not earliest <= started <= latest or finished < started or entry["status"] not in {"ok", "failed"}
                or not re.fullmatch(r"[0-9a-f]{64}", entry["output_sha256"]) or type(entry["returncode"]) != int
                or (entry["status"] == "ok") != (entry["returncode"] == 0)):
            raise ValueError(f"研究凭证的时间、返回状态或摘要无效 {step}")
    return doc


def caveat_for(state, step):
    entries = state.get("data_caveats", [])
    rows = entries.values() if isinstance(entries, dict) else entries
    for item in rows:
        for row in (item if isinstance(item, list) else [item]):
            if isinstance(row, dict) and row.get("id") == "research-" + step:
                return row
    return None


def check_attempts(root, edition, *, state=None):
    window(edition)
    state = state if state is not None else json.loads((root / MARKET).read_bytes())
    if state.get("edition_id") != edition:
        raise ValueError("待发权益期号与研究凭证不符")
    pending = []
    for step in steps_for(edition):
        doc = read_record(root, edition, step)
        if needs_resume(doc) or (doc["attempts"][-1]["status"] != "ok"
                       and (step in REQUIRED_LOCAL or not caveat_for(state, step))):
            pending.append(step)
    if pending:
        raise ValueError("缺少当班成功凭证或公开缺数说明：" + ", ".join(pending))
    return True


def _news_candidate_digest(collection):
    return sha256(json.dumps(collection, ensure_ascii=False, separators=(",", ":"),
                             sort_keys=True, allow_nan=False).encode()).hexdigest()


def _checked_news_candidate_digest(collection, edition):
    start = datetime.fromisoformat(collection["started_at"])
    finish = datetime.fromisoformat(collection["finished_at"])
    earliest, latest = window(edition)
    if (start.utcoffset() is None or finish.utcoffset() is None
            or not earliest <= start <= finish <= latest):
        raise ValueError("编辑线索收件时间超出当班窗口")
    if (not isinstance(collection["sources"], list) or not collection["sources"]
            or not isinstance(collection["candidates"], list)):
        raise ValueError("编辑线索收件格式无效")
    return _news_candidate_digest(collection)


def _all_news_sources_failed(collection):
    return all(source["state"] == "取数失败" for source in collection["sources"])


def _verified_news_attachment(root, edition, attachment=None):
    attachment = attachment or DIRECTORY / edition / NEWS_CANDIDATES_FILE
    if edition[:15] < NEWS_CANDIDATES_FROM or not (root / attachment).is_file():
        return None
    _read_news_attachment(root, edition, attachment)
    return attachment


def _read_news_attachment(root, edition, attachment):
    path = root / attachment
    if path.resolve() != root.resolve() / attachment:
        raise ValueError("编辑线索收件路径无效")
    return checked_news_attachment(path.read_bytes(), edition, attachment.name)


def _completed_news_sources(collection):
    return {
        source["name"] for source in collection["sources"]
        if source["state"] in ("取得线索", "没有符合时窗的线索") and source.get("window_complete") is True
    }


def checked_news_attachment(raw, edition, name):
    record = json.loads(raw)
    collection = record["collection"]
    digest = _checked_news_candidate_digest(collection, edition)
    if _all_news_sources_failed(collection):
        expected_names = {f"{NEWS_CANDIDATES_FAILED_PREFIX}{digest}.json"}
    else:
        expected_names = {NEWS_CANDIDATES_FILE}
        if edition[:15] >= edition_run.review_evidence.NEWS_REVIEW_FROM:
            expected_names.add(NEWS_CANDIDATES_FOLLOWUP_FILE)
    if record["edition_id"] != edition or record["collection_sha256"] != digest or name not in expected_names:
        raise ValueError("当班编辑线索摘要不符")
    return collection, sha256(raw).hexdigest()


def _news_capture_allowed(root, edition, now, *, followup=False, targets=()):
    if edition[:15] < NEWS_CANDIDATES_FROM:
        return False
    earliest, latest = window(edition)
    directory = root / DIRECTORY / edition
    if not earliest <= now < latest or (directory / "evidence.json").exists():
        return False
    first = directory / NEWS_CANDIDATES_FILE
    if not followup:
        return not first.exists()
    if (edition[:15] < edition_run.review_evidence.NEWS_REVIEW_FROM
            or (directory / NEWS_CANDIDATES_FOLLOWUP_FILE).exists()):
        return False
    state = json.loads((root / MARKET).read_bytes())
    if state.get("edition_id") != edition:
        return False
    cutoff = datetime.fromisoformat(state["as_of_cst"])
    if cutoff.utcoffset() is None or not earliest <= cutoff <= now:
        return False
    if not first.is_file():
        return True
    initial, _ = _read_news_attachment(root, edition, first.relative_to(root))
    return (cutoff - datetime.fromisoformat(initial["finished_at"]) >= NEWS_CANDIDATES_REFRESH_AGE
            or not set(targets).issubset(_completed_news_sources(initial)))


def _news_focus_targets(root, edition, *, alert_cutoff=None):
    """Separate trading venue from the market a fund invests in."""
    if edition[:15] < edition_run.review_evidence.NEWS_REVIEW_FROM:
        return []
    state = MARKET.parent
    try:
        dossiers = json.loads((root / state / "deep_dossiers.json").read_bytes())["dossiers"]
    except (OSError, TypeError, ValueError, KeyError):
        dossiers = {}
    try:
        funds = json.loads((root / state / "etf_universe.json").read_bytes())["etfs"]
    except (OSError, TypeError, ValueError, KeyError):
        funds = []
    dossiers = dossiers if isinstance(dossiers, dict) else {}
    funds = funds if isinstance(funds, list) else []
    start = (date.fromisoformat(edition[:10]) - timedelta(days=7)).isoformat()

    def recently_reviewed(item):
        if not isinstance(item, dict):
            return False
        day = str(item.get("updated_at") or "")[:10]
        return start <= day <= edition[:10]

    if edition[:15] >= GLOBAL_NEWS_DISCOVERY_FROM:
        return _global_news_focus(root, edition, dossiers, funds, recently_reviewed, alert_cutoff)
    companies = [(key.split(":", 1)[1], str(row["updated_at"])) for key, row in dossiers.items()
                 if re.fullmatch(r"a-share:(?:00|30)[0-9]{4}", key) and recently_reviewed(row)]
    etfs = [(row["code"], str(row["updated_at"])) for row in funds
            if recently_reviewed(row) and re.fullmatch(r"15[0-9]{4}", str(row.get("code")))
            and row.get("premium_status") in ("high_risk", "watch")]
    return [
        f"{kind}:{code}" for kind, rows in (("szse_stock", companies), ("szse_fund", etfs))
        for code, _ in sorted(rows, key=lambda item: item[1], reverse=True)[:2]
    ]


def _global_news_focus(root, edition, dossiers, funds, recently_reviewed, alert_cutoff):
    slot = {"0730": 0, "1130": 1, "1800": 2}[edition[11:15]]
    rotation = date.fromisoformat(edition[:10]).toordinal() + slot
    domestic = {"境内场内", "境内QDII", "境内非QDII港股通"}
    stocks = [(key, row) for key, row in dossiers.items() if recently_reviewed(row)]
    products = [row for row in funds if recently_reviewed(row)]

    def choose(rows, fallback):
        if not rows:
            return fallback
        priority = {"high_risk": 2, "watch": 1}
        ranked = sorted(rows, key=lambda item: (priority.get(item[1].get("premium_status"), 0),
                                                item[1]["updated_at"], item[0]), reverse=True)
        rank = priority.get(ranked[0][1].get("premium_status"), 0), ranked[0][1]["updated_at"]
        top = [code for code, row in ranked if (priority.get(row.get("premium_status"), 0), row["updated_at"]) == rank]
        return top[rotation % len(top)]

    def china(stock_type, fund_type, stock_pattern, fund_pattern, prefer_fund, fallback):
        stock_rows = [(f"{stock_type}:{key.split(':', 1)[1]}", row) for key, row in stocks
                      if re.fullmatch(rf"a-share:{stock_pattern}", key)]
        fund_rows = [(f"{fund_type}:{row['code']}", row) for row in products
                     if row.get("channel") in domestic and re.fullmatch(fund_pattern, str(row.get("code")))]
        return choose((fund_rows or stock_rows) if prefer_fund else (stock_rows or fund_rows), fallback)

    shanghai = china("sse_stock", "sse_fund", r"6[0-9]{5}", r"5[0-9]{5}", slot != 1, "sse_fund:513300")
    shenzhen = china("szse_stock", "szse_fund", r"(?:00|30)[0-9]{4}", r"15[0-9]{4}", slot != 2, "szse_fund:159509")
    beijing = choose([(f"bse_stock:{key.split(':', 1)[1]}", row) for key, row in stocks
                      if re.fullmatch(r"a-share:[489][0-9]{5}", key)], "bse_stock:920002")
    hk_funds = [(f"hkex_fund:{row['code']}", row) for row in products
                if row.get("channel") == "离岸港交所" and re.fullmatch(r"[0-9]{5}", str(row.get("code")))]
    hk_stocks = [(f"hkex_stock:{key.split(':', 1)[1].removesuffix('.HK')}", row) for key, row in stocks
                 if re.fullmatch(r"hk-stock:[0-9]{5}(?:\.HK)?", key)]
    hong_kong = choose(hk_funds if slot == 1 else hk_stocks,
                       "hkex_fund:03033" if slot == 1 else "hkex_stock:00388")

    try:
        annual = equity_annual_evidence.read_snapshot(root, known_at=alert_cutoff or datetime.now(CST).isoformat())
    except (OSError, ValueError, KeyError, TypeError):
        annual = None
    cik_by_ticker = {"NVDA": 1045810}
    for row in (annual or {}).get("rows", ()):
        key = row.get("key") if isinstance(row, dict) else None
        sec = row.get("sec") if isinstance(row, dict) else None
        if not isinstance(key, str) or not key.startswith("us-stock:") or not isinstance(sec, dict):
            continue
        ticker = key.split(":", 1)[1].replace(".", "-")
        cik = sec.get("cik")
        tickers, receipt = sec.get("tickers"), sec.get("submissions_sha256")
        if (type(cik) is int and 0 < cik < 10**10 and isinstance(tickers, list) and ticker in tickers
                and isinstance(receipt, str) and re.fullmatch(r"[0-9a-f]{64}", receipt)):
            cik_by_ticker[ticker] = cik
    us_rows = []
    for key, row in stocks:
        if key.startswith("us-stock:"):
            ticker = key.split(":", 1)[1].replace(".", "-")
            if ticker in cik_by_ticker:
                us_rows.append((f"us_stock:{ticker}@{cik_by_ticker[ticker]:010d}", row))
    united_states = "us_fund:GLD@0001222333" if slot == 1 else choose(us_rows, "us_stock:NVDA@0001045810")
    japan = "jp_fund:13054" if slot == 1 else "jp_stock:72030"
    planned = [shanghai, shenzhen, beijing, hong_kong, united_states, japan, "twse_stock:2317", "chinaamc_fund:513300"]
    if not alert_cutoff:
        return planned
    venues = {name.partition("_")[0] for name in planned[:-1]}
    preferred = {}
    try:
        alerts = asset_news_alerts.lookup_focus(root, cutoff=alert_cutoff, cik_by_ticker={**cik_by_ticker, "GLD": 1222333})
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        alerts = ()
    for name in alerts:
        if news_candidates.is_news_source_name(name) and (venue := name.partition("_")[0]) in venues:
            preferred.setdefault(venue, name)
    return [preferred.get(name.partition("_")[0], name) for name in planned]


def _capture_news_candidates(root, edition, deadline, *, followup=False):
    phase = "edition" if followup else "collect"
    try:
        with step_lock(root, f"{edition}-news-candidates"):
            batch = edition[:15] >= GLOBAL_NEWS_DISCOVERY_FROM
            now = datetime.now(CST)
            earliest, latest = window(edition)
            alert_cutoff = None
            if followup and batch and earliest <= now < latest:
                state = json.loads((root / MARKET).read_bytes())
                if state.get("edition_id") == edition:
                    cutoff = datetime.fromisoformat(state["as_of_cst"])
                    if cutoff.utcoffset() is not None and earliest <= cutoff <= now:
                        alert_cutoff = state["as_of_cst"]
            targets = _news_focus_targets(root, edition, alert_cutoff=alert_cutoff)
            due = [*targets, news_candidates.BATCH_SOURCE] if batch else targets
            if not _news_capture_allowed(root, edition, datetime.now(CST), followup=followup, targets=due):
                return
            first = DIRECTORY / edition / NEWS_CANDIDATES_FILE
            extra = followup and (root / first).is_file()
            since = earliest - timedelta(days=1)
            if extra:
                prior, _ = _read_news_attachment(root, edition, first)
                if set(due).issubset(_completed_news_sources(prior)):
                    since = datetime.fromisoformat(prior["started_at"]) - NEWS_CANDIDATES_REFRESH_AGE
            focus = [arg for name in targets for arg in ("--focus", name)]
            if batch:
                focus.extend(("--filings-edition", edition))
            remaining = min(NEWS_CANDIDATES_TIMEOUT, deadline - time.monotonic())
            if remaining <= 2:
                return
            wall_time = min(NEWS_CANDIDATES_WALL_TIME, remaining - 2)
            result = subprocess.run(
                [sys.executable, str(root / "scripts/news_candidates.py"),
                 "--wall-time", str(wall_time), *focus, "--since", since.isoformat()],
                cwd=root, capture_output=True, check=True, timeout=remaining,
            )
            collection = json.loads(result.stdout)
            digest = _checked_news_candidate_digest(collection, edition)
            all_failed = _all_news_sources_failed(collection)
            name = NEWS_CANDIDATES_FOLLOWUP_FILE if extra else NEWS_CANDIDATES_FILE
            if all_failed:
                name = f"{NEWS_CANDIDATES_FAILED_PREFIX}{digest}.json"
            record = {"edition_id": edition, "collection": collection, "collection_sha256": digest}
            data = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode()
            target = root / DIRECTORY / edition / name
            with state_write_lock(root, blocking=False):
                if (time.monotonic() >= deadline or target.exists()
                        or not _news_capture_allowed(
                            root, edition, datetime.now(CST), followup=followup, targets=due)):
                    return
                install_locked(root, [(target, data)])
        if all_failed:
            print(f"所有编辑线索源均未取得数据，已保留尝试凭证。同班可重试 {phase}。")
        else:
            print(f"编辑线索已留存，{len(collection['candidates'])} 条待核。收件时间 {collection['finished_at']}。")
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        print(f"编辑线索未留存，同班可重试 {phase}（{type(exc).__name__}）。")


def fingerprints(root, edition):
    # Store one digest per real output and per attempt. Identical prices may legitimately retain
    # an older observation time. The run receipt and the captured source are deliberately separate.
    state_dir = MARKET.parent
    state = json.loads((root / MARKET).read_bytes())
    primary = [
        "market_observations.json", "a_share_industries.json", "company_research.json", "event_research.json",
        "forecast_research.json", "forecast_research_cross_market.json", "forecast_research_ledger.jsonl",
        "market_accuracy_audit.json", "market_accuracy_audit_quotes.json", "stock_accuracy.json",
        "published_equity_accuracy.json", "sector_drivers.json", "valuation_bases.json", "klines/manifest.json",
    ]
    if edition[:15] >= CHALLENGERS_FROM:
        primary.extend(["market_challenger.json", "sector_challenger.json", "stock_challenger.json",
                        "equity_funding_study.json", "challenger_trials/summary.json", "sector_challenger_history.json"])
    pointers = ("annual_valuation_evidence", "cn_annual_evidence", "hk_annual_evidence", "valuation_checks",
                "non_equity_commodities", "non_equity_rates", "non_equity_products", "non_equity_funds",
                "non_equity_credit", "non_equity_benchmarks")
    files = [state_dir / path for path in primary]
    files.extend(state_dir / folder / "latest.json" for folder in pointers)
    for key, directory in (("inventory", "edition_inventory"), ("filings", "edition_disclosures")):
        if read_record(root, edition, key)["attempts"][-1]["status"] == "ok":
            files.append(state_dir / directory / edition / "latest.json")
    if edition[:15] >= CHALLENGERS_FROM:
        records = root / state_dir / "challenger_trials"
        files.extend(p.relative_to(root) for name in ("registrations", "outcomes") for p in (records / name).glob("*.json"))
    pointer = state["frozen_research_inputs"]["path"]
    if not pointer.startswith("equity/state/frozen_research/") or ".." in Path(pointer).parts:
        raise ValueError("研究冻结清单路径无效")
    files.extend([Path(pointer), state_dir / "editorial_forecasts" / edition / "manuscripts.json"])
    files.extend((DIRECTORY / edition / (step + ".json")) for step in steps_for(edition))
    if attachment := _verified_news_attachment(root, edition):
        files.append(attachment)
    policy_path = root / state_dir / "policy_calendar.json"
    if edition[:15] >= news_materials.FIRST_EDITION and policy_path.is_file():
        policy = json.loads(policy_path.read_bytes())
        for path in news_materials.event_material_paths(policy):
            raw = news_materials.read_material(root, path)
            if sha256(raw).hexdigest() != path.stem:
                raise ValueError(f"当班新闻材料与归档摘要不符：{path}")
            files.append(path)
    if edition[:15] >= edition_run.review_evidence.NEWS_REVIEW_FROM:
        attachment = DIRECTORY / edition / NEWS_CANDIDATES_FOLLOWUP_FILE
        if receipt := _verified_news_attachment(root, edition, attachment):
            files.append(receipt)
    if edition[:15] >= NEWS_CANDIDATES_FROM:
        for attempt in (root / DIRECTORY / edition).glob(f"{NEWS_CANDIDATES_FAILED_PREFIX}*.json"):
            receipt = _verified_news_attachment(root, edition, attempt.relative_to(root))
            if receipt:
                files.append(receipt)
    sealed = json.loads((root / state_dir / "editorial_forecasts" / edition / "manuscripts.json").read_bytes())
    for track in sealed["tracks"].values():
        path = Path(track["path"])
        if path.is_absolute() or ".." in path.parts or path.parts[:2] not in (("equity", "daily"), ("gold", "daily")):
            raise ValueError("封存原稿路径无效")
        if sha256((root / path).read_bytes()).hexdigest() != track["sha256"]:
            raise ValueError("原稿发生变化，需要重新检查编辑判断")
        files.append(path)
    for name in ("forward_trials/registrations", "forward_trials/receipts", "non_equity_fund_trials",
                 "non_equity_commodities/trials", "non_equity_commodities/retail", "non_equity_commodities/institutions"):
        files.extend(path.relative_to(root) for path in (root / state_dir / name).rglob("*.json"))
    return {str(path): sha256((root / path).read_bytes()).hexdigest() for path in sorted(set(files))}


def bind(root, edition):
    path = root / DIRECTORY / edition / "evidence.json"
    with state_write_lock(root):
        check_attempts(root, edition)
        hashes = fingerprints(root, edition)
        doc = {"edition_id": edition, "files": hashes}
        if path.exists():
            previous = json.loads(path.read_bytes())
            if _bound_news_digests(previous["files"], edition) != _bound_news_digests(hashes, edition):
                raise ValueError("已封口的编辑线索摘要不能重绑")
            if previous == doc:
                return
        data = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        install_locked(root, [(path, data)])


def _bound_news_digests(files, edition):
    directory = DIRECTORY / edition
    captured = {(directory / NEWS_CANDIDATES_FILE).as_posix()}
    if edition[:15] >= edition_run.review_evidence.NEWS_REVIEW_FROM:
        captured.add((directory / NEWS_CANDIDATES_FOLLOWUP_FILE).as_posix())
    failed = (directory / NEWS_CANDIDATES_FAILED_PREFIX).as_posix()
    return {name: digest for name, digest in files.items() if name in captured or name.startswith(failed)}


def read_sealed_news_collections(root, edition):
    if edition[:15] < NEWS_CANDIDATES_FROM:
        return []
    window(edition)
    directory = DIRECTORY / edition
    seal = root / directory / "evidence.json"
    if not seal.is_file():
        return []
    receipt = json.loads(seal.read_bytes())
    if receipt["edition_id"] != edition:
        raise ValueError("研究收件期号不符")
    collections = []
    for name, expected in _bound_news_digests(receipt["files"], edition).items():
        attachment = Path(name)
        if attachment.parent != directory or (root / attachment).resolve() != (root.resolve() / attachment):
            raise ValueError("编辑线索收件路径无效")
        collection, actual = _read_news_attachment(root, edition, attachment)
        if actual != expected:
            raise ValueError("编辑线索收件与封存摘要不符")
        collections.append(collection)
    return sorted(collections, key=lambda collection: datetime.fromisoformat(collection["finished_at"]))


def verify(root, edition, *, state=None):
    check_attempts(root, edition, state=state)
    path = root / DIRECTORY / edition / "evidence.json"
    expected = {"edition_id": edition, "files": fingerprints(root, edition)}
    if not path.is_file() or json.loads(path.read_bytes()) != expected:
        raise ValueError("当期收件与实物摘要不同，请核对变动后重新收束 close 阶段")
    return True


@contextlib.contextmanager
def step_lock(root, step):
    gitdir = subprocess.check_output(["git", "-C", str(root), "rev-parse", "--absolute-git-dir"], text=True).strip()
    folder = Path(gitdir) / "edition-research-locks"
    folder.mkdir(exist_ok=True)
    with (folder / step).open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"该项研究已有采集进程 {step}") from exc
        yield lock.fileno()


RESUMABLE = 75


def needs_resume(record):
    return not record or record["attempts"][-1].get("interrupted_by_budget") is True


def execute(root, edition, step, *, retry=False, deadline=None):
    if deadline is not None and time.monotonic() >= deadline:
        return RESUMABLE
    with step_lock(root, step) as lock_fd:
        old = read_record(root, edition, step)
        if not retry and old and old["attempts"][-1]["status"] == "ok":
            print(f"{step} 已在本班完成")
            return 0
        start = datetime.now(CST)
        earliest, latest = window(edition)
        if not earliest <= start <= latest:
            raise ValueError("采集开始时间超出该期真实运行窗口")
        state = json.loads((root / MARKET).read_bytes())
        if step not in PHASES["collect"] and state["edition_id"] != edition:
            raise ValueError("须先写入当期权益状态")
        cmd = commands(edition, start, state, root=root)[step]
        sealed_dirs = {"inventory": "edition_inventory", "filings": "edition_disclosures"}
        if step in sealed_dirs and (root / MARKET.parent / sealed_dirs[step] / edition / "latest.json").is_file():
            if step == "filings" and retry:
                cmd.append("--retry-missing")
            else:
                cmd[1] = "check"
        with tempfile.TemporaryFile() as log:
            remaining = 240.0 if deadline is None else min(240.0, deadline - time.monotonic())
            if remaining <= 0:
                return RESUMABLE
            interrupted = False
            with subprocess.Popen([sys.executable, str(root / "scripts" / cmd[0]), *cmd[1:]],
                                  cwd=root, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                  pass_fds=(lock_fd,)) as process:
                try:
                    returncode = process.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    interrupted = remaining < 240
                    returncode = 124
                    log.write(("本批时间用尽，下批续跑。" if interrupted else "单项采集超过 240 秒。").encode())
            log.seek(0)
            payload = log.read()
        lines = [s for s in payload.decode(errors="replace").replace(str(root), ".").splitlines() if s.strip()]
        detail = "\n".join(lines[:2] + (lines[-3:] if len(lines) > 5 else lines[2:]))[:900]
        detail = detail.replace(str(Path.home()), "~")
        item = {"started_at": start.isoformat(timespec="seconds"), "finished_at": stamp(),
                "status": "ok" if returncode == 0 else "failed", "returncode": returncode,
                "command": cmd, "output_sha256": sha256(payload).hexdigest(), "summary": detail}
        if interrupted:
            item["interrupted_by_budget"] = True
        doc = old or {"edition_id": edition, "step": step, "attempts": []}
        doc["attempts"].append(item)
        content = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        with state_write_lock(root):
            install_locked(root, [(receipt_path(root, edition, step), content)])
        print(f"{step} {item['status']} {detail}")
        return RESUMABLE if interrupted else int(returncode != 0)


def run(action, edition, root=ROOT, *, retry=False, batch=True, max_workers=6, time_budget_s=180.0,
        include_news_candidates=True):
    window(edition)
    if retry and action not in LABELS:
        raise ValueError("重试需要填写具体项目")
    if action == "verify":
        verify(root, edition)
        print(f"{edition} 已核对 {len(steps_for(edition))} 项研究凭证。")
        return 0
    if action in PHASES:
        deadline = time.monotonic() + time_budget_s
        collect_news = (action == "collect" and include_news_candidates
                        and _news_capture_allowed(root, edition, datetime.now(CST)))
        followup = (action == "edition" and include_news_candidates
                    and edition[:15] >= edition_run.review_evidence.NEWS_REVIEW_FROM)

        def review_news():
            if collect_news:
                _capture_news_candidates(root, edition, deadline)
            elif followup:
                _capture_news_candidates(root, edition, deadline, followup=True)

        if not batch:
            for step in steps_for(edition, action):
                if needs_resume(read_record(root, edition, step)):
                    code = execute(root, edition, step, deadline=deadline)
                    review_news()
                    print(f"下次继续运行 {action}；每次只执行一项。")
                    return code
            review_news()
            if action == "close":
                bind(root, edition)
            print(f"{action} 已逐项尝试。可按项目名称重试失败项。")
            return 0

        any_failed = False
        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            if (collect_news or followup) and max_workers > 1:
                pool.submit(review_news)
            for wave in waves_for(edition, action):
                pending = iter(step for step in wave if needs_resume(read_record(root, edition, step)))
                active = {}
                while True:
                    while len(active) < max(1, max_workers) and time.monotonic() < deadline:
                        step = next(pending, None)
                        if step is None:
                            break
                        future = pool.submit(execute, root, edition, step, deadline=deadline)
                        active[future] = step
                    if not active:
                        break
                    finished, _ = wait(active, return_when=FIRST_COMPLETED)
                    for future in finished:
                        step = active.pop(future)
                        try:
                            if future.result() not in (0, RESUMABLE):
                                any_failed = True
                        except Exception as exc:
                            any_failed = True
                            print(f"{step} failed {type(exc).__name__}: {exc}")
                if time.monotonic() >= deadline or any(needs_resume(read_record(root, edition, s)) for s in wave):
                    break
        if max_workers <= 1:
            review_news()
        remaining = [s for s in steps_for(edition, action) if needs_resume(read_record(root, edition, s))]
        if remaining and any_failed:
            print(f"{action} 执行失败，需排查以上回执或错误。未完成：{', '.join(remaining)}")
            return 1
        if remaining:
            print(f"阶段可续跑 {action}，剩余 {len(remaining)} 项：{', '.join(remaining)}")
            return RESUMABLE
        if action == "close":
            bind(root, edition)
        failed = [s for s in steps_for(edition, action) if read_record(root, edition, s)["attempts"][-1]["status"] == "failed"]
        if failed:
            print(f"{action} 已完成全部尝试，失败项目：{', '.join(failed)}。请查阅回执并核对公开缺数说明。")
        else:
            print(f"{action} 已完成全部并发波次。")
        return int(any_failed or bool(failed))
    if action == "status":
        for step in steps_for(edition):
            record = read_record(root, edition, step)
            print(f"{step:22} {record['attempts'][-1]['status'] if record else 'pending'}  {LABELS[step]}")
        return 0
    if action not in steps_for(edition):
        raise ValueError("未知研究阶段或项目")
    return execute(root, edition, action, retry=retry)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-current", required=True, action="store_true", help="只读校验当前权益期号的收件")
    parser.parse_args()
    with state_read_lock(ROOT):
        current = json.loads((ROOT / MARKET).read_bytes())
        if current["edition_id"][:15] >= FIRST_EDITION:
            verify(ROOT, current["edition_id"], state=current)
            print(current["edition_id"], "已核对当班凭证及对应资料")
        else:
            print(current["edition_id"], "为实施逐班研究收件前的历史期号")
