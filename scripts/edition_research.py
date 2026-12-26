"""Refresh and account for the research inputs and forecasts of one scheduled edition."""

from __future__ import annotations

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import contextlib
import fcntl
from datetime import date, datetime, timedelta, timezone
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
    from . import freeze_research_inputs as frozen_inputs
    from .gir_core import news_materials
    from .gir_core.cas import cas_path, checked_object_bytes
    from .gir_core.git_env import clean_git_env
    from .gir_core.time_cst import edition_window
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import asset_news_alerts
    import edition_run
    import equity_annual_evidence
    import news_candidates
    import quote_sessions
    import freeze_research_inputs as frozen_inputs
    from gir_core import news_materials
    from gir_core.cas import cas_path, checked_object_bytes
    from gir_core.git_env import clean_git_env
    from gir_core.time_cst import edition_window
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
SECTOR_DRIVERS_V2_CUTOVER = "2026-12-17_0000"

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
# Heavy network steps are split into balanced waves so no single wave contends on the same state folder
# or exhausts the batch time budget concurrently.
PHASE_DAG_WAVES: dict[str, tuple[tuple[str, ...], ...]] = {
    "collect": (
        ("preopen-challengers",),
        ("markets", "industries", "companies", "cn-annual", "rates", "credit", "benchmarks", "products", "reconcile-public"),
        ("us-annual", "hk-annual", "commodities"),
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
        ("stock-challenger", "equity-register"),
        ("challenger-trials", "equity-settle"),
    ),
}

HEAVY_NETWORK_STEPS: frozenset[str] = frozenset({
    "markets",
    "us-annual",
    "hk-annual",
    "valuations",
    "commodities",
    "funds",
    "filings",
    "inventory",
})
DEFAULT_STEP_TIMEOUT_S: float = 240.0
HEAVY_STEP_TIMEOUT_S: float = 360.0
DEFAULT_BATCH_BUDGET_S: float = 300.0
GRACEFUL_SHUTDOWN_SEC: float = 5.0

# Explicit hard upstream dependencies within each phase.
# If any active upstream dependency (direct or transitive) failed (or was blocked), downstream steps
# are skipped and marked [BLOCKED] rather than consuming stale prior-edition data or colliding on writes.
STEP_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "valuations": ("markets", "companies"),
    "preopen-register": ("valuations",),
    "retail-gold": ("commodities",),
    "institutional-gold": ("commodities",),
    "funds": ("commodities",),
    "filings": ("companies",),
    "inventory": ("markets", "funds"),
    "capture-inputs": ("markets", "industries", "companies", "valuations", "preopen-register", "inventory"),
    "cross-market": ("edition-markets", "events"),
    "market-study": ("edition-markets",),
    "funding-challenger": ("edition-markets",),
    "forecast-study": ("edition-markets", "cross-market"),
    "market-quotes": ("edition-markets", "market-study"),
    "sector-challenger": ("edition-markets", "market-study"),
    "freeze": (
        "edition-markets",
        "events",
        "cross-market",
        "forecast-study",
        "market-study",
        "market-quotes",
        "sector-challenger",
        "funding-challenger",
    ),
    "stock-challenger": ("stock-study",),
    "challenger-trials": ("stock-study", "market-challenger", "stock-challenger"),
    "equity-register": ("stock-study",),
    "equity-settle": ("stock-study", "equity-register"),
}


def effective_step_dependencies(step: str) -> tuple[str, ...]:
    """Return full transitive upstream dependency closure for `step` (e.g. `markets -> valuations -> preopen-register`)."""
    ordered: list[str] = []
    seen: set[str] = set()

    def _visit(node: str) -> None:
        for dep in STEP_DEPENDENCIES.get(node, ()):
            if dep in seen:
                continue
            seen.add(dep)
            _visit(dep)
            ordered.append(dep)

    _visit(step)
    return tuple(ordered)


def _blocked_dependencies(
    root: Path,
    edition: str,
    step: str,
    allowed_steps: set[str],
    failed_steps: set[str],
) -> list[str]:
    blocked_by: list[str] = []
    for dep in effective_step_dependencies(step):
        if dep not in allowed_steps:
            continue
        if dep in failed_steps:
            blocked_by.append(dep)
            continue
        rec = read_record(root, edition, dep)
        if rec is None or needs_resume(rec) or rec["attempts"][-1]["status"] != "ok":
            blocked_by.append(dep)
    return blocked_by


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


def capture_non_equity_hk_nav(root=ROOT, *, codes=None, fetcher=None) -> dict:
    """Optional companion helper to capture HK ETF official NAVs without altering PHASE_DAG_WAVES counts."""
    if __package__:
        from . import non_equity_hk_nav as hk_nav
    else:
        import non_equity_hk_nav as hk_nav
    return hk_nav.capture_optional(codes=codes, root=Path(root), fetcher=fetcher)


REQUIRED_LOCAL = set(CHALLENGER_COMMANDS) | {"cn-annual", "capture-inputs", "freeze", "check-assets", "check-public", "seal-public"}
MARKETS = ("a-share", "hk-stock", "us-stock")


def stamp():
    return datetime.now(CST).isoformat(timespec="seconds")


def window(edition):
    parsed = edition_run.EDITION_RE.fullmatch(edition)
    if not parsed or edition[:15] < FIRST_EDITION:
        raise ValueError("请填写启用新版研究流程后的完整期号")
    return edition_window(edition)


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
        "preopen-register": ["equity_forward_trial.py", "register", "--eligible-only", "--allow-legacy-v1-write"],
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
        "capture-inputs": ["freeze_research_inputs.py", "--capture", "--edition", edition],
        "edition-markets": ["market_observations.py", "--refresh"],
        "events": ["company_event_research.py", "sync"],
        "cross-market": ["forecast_research.py", "refresh-cross-market"],
        "forecast-study": ["forecast_research.py", "refresh"],
        "market-study": ["market_accuracy_audit.py", "refresh"],
        "market-quotes": ["market_accuracy_audit.py", "source-check"],
        "freeze": ["freeze_research_inputs.py", "--edition", edition],
        "stock-study": ["equity_stock_accuracy.py", "refresh", "--through", max(stock_days.values()), *stock_args],
        "equity-register": ["equity_forward_trial.py", "register", "--eligible-only", "--allow-legacy-v1-write"],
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
    for entry in doc["attempts"]:
        started = datetime.fromisoformat(entry["started_at"])
        finished = datetime.fromisoformat(entry["finished_at"])
        if (started.utcoffset() is None or finished.utcoffset() is None or finished < started
                or entry["status"] not in {"ok", "failed"}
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
    window(edition)
    if start.utcoffset() is None or finish.utcoffset() is None or start > finish:
        raise ValueError("编辑线索收件时间无效")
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
    window(edition)
    directory = root / DIRECTORY / edition
    if (directory / "evidence.json").exists():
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
    if cutoff.utcoffset() is None or cutoff > now:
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


def prior_publication(root, edition, cutoff):
    """Restrict the search floor to the latest successful, content-bound deployment."""
    directory = root / MARKET.parent / "editorial_forecasts"
    candidates = []
    for path in directory.glob("*/deployment.json"):
        prior = path.parent.name
        if prior == edition or prior[:15] > edition[:15]:
            continue
        receipt = json.loads(path.read_bytes())
        published = datetime.fromisoformat(receipt["public_at"])
        if published > cutoff:
            continue
        manuscript = path.with_name("manuscripts.json")
        raw = manuscript.read_bytes()
        sealed = json.loads(raw)
        stop = datetime.fromisoformat(sealed["as_of_cst"])
        if (receipt["edition_id"] != prior or sealed["edition_id"] != prior
                or not receipt.get("proof") or sha256(raw).hexdigest() != receipt["manuscripts_sha256"]
                or not stop <= datetime.fromisoformat(sealed["sealed_at"]) <= published):
            raise ValueError(f"前次公开部署与封存稿不一致：{prior}")
        candidates.append((published, stop, (path.relative_to(root), manuscript.relative_to(root))))
    if not candidates:
        return None, ()
    _, stop, paths = max(candidates)
    return stop, paths


def _capture_news_candidates(root, edition, deadline, *, followup=False):
    phase = "edition" if followup else "collect"
    try:
        with step_lock(root, f"{edition}-news-candidates"):
            batch = edition[:15] >= GLOBAL_NEWS_DISCOVERY_FROM
            now = datetime.now(CST)
            earliest, _ = window(edition)
            alert_cutoff = None
            if followup and batch:
                state = json.loads((root / MARKET).read_bytes())
                if state.get("edition_id") == edition:
                    cutoff = datetime.fromisoformat(state["as_of_cst"])
                    if cutoff.utcoffset() is not None and cutoff <= now:
                        alert_cutoff = state["as_of_cst"]
            targets = _news_focus_targets(root, edition, alert_cutoff=alert_cutoff)
            due = [*targets, news_candidates.BATCH_SOURCE] if batch else targets
            if not _news_capture_allowed(root, edition, datetime.now(CST), followup=followup, targets=due):
                return
            first = DIRECTORY / edition / NEWS_CANDIDATES_FILE
            extra = followup and (root / first).is_file()
            since = earliest - timedelta(days=1)
            previous, _ = prior_publication(root, edition, now)
            if previous:
                since = min(since, previous)
            if extra:
                prior, _ = _read_news_attachment(root, edition, first)
                if (set(due).issubset(_completed_news_sources(prior))
                        and (not previous or (prior.get("since") and datetime.fromisoformat(prior["since"]) <= previous))):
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
            lock_wait = min(10.0, max(0.0, deadline - time.monotonic()))
            with state_write_lock(root, blocking=True, timeout=lock_wait):
                if (time.monotonic() >= deadline or target.exists()
                        or not _news_capture_allowed(
                            root, edition, datetime.now(CST), followup=followup, targets=due)):
                    return
                install_locked(root, [(target, data)])
        if all_failed:
            print(f"所有编辑线索源均未取得数据，已保留尝试凭证。同班可重试 {phase}。")
        else:
            print(f"编辑线索已留存，{len(collection['candidates'])} 条待核。收件时间 {collection['finished_at']}。")
    except (BlockingIOError, ResearchStepBusy, subprocess.TimeoutExpired) as exc:
        print(f"编辑线索未留存，同班可重试 {phase}（{type(exc).__name__}）。")


def fingerprints(root, edition):
    # Store one digest per real output and per attempt. Identical prices may legitimately retain
    # an older observation time. The run receipt and the captured source are deliberately separate.
    state_dir = MARKET.parent
    state = json.loads((root / MARKET).read_bytes())
    drivers_file = (
        "sector_drivers_v2.json"
        if edition[:15] >= SECTOR_DRIVERS_V2_CUTOVER and (root / state_dir / "sector_drivers_v2.json").is_file()
        else "sector_drivers.json"
    )
    primary = [
        "market_observations.json", "a_share_industries.json", "company_research.json", "event_research.json",
        "forecast_research.json", "forecast_research_cross_market.json", "forecast_research_ledger.jsonl",
        "market_accuracy_audit.json", "market_accuracy_audit_quotes.json", "stock_accuracy.json",
        "published_equity_accuracy.json", drivers_file, "valuation_bases.json", "klines/manifest.json",
    ]
    if edition[:15] >= CHALLENGERS_FROM:
        primary.extend(["market_challenger.json", "sector_challenger.json", "stock_challenger.json",
                        "equity_funding_study.json", "challenger_trials/summary.json", "sector_challenger_history.json"])
    pointers = ("annual_valuation_evidence", "cn_annual_evidence", "hk_annual_evidence", "valuation_checks",
                "non_equity_commodities", "non_equity_rates", "non_equity_products", "non_equity_funds",
                "non_equity_credit", "non_equity_benchmarks")
    files = [state_dir / path for path in primary]
    # Reverification must follow the original seal even when a subsequent
    # reconciliation supplies additional deployment receipts.
    existing = _seal_path(root, edition)
    if existing.is_file():
        original = _validate_seal(root, edition, existing.read_bytes())
        files.extend(Path(name) for name in original["files"] if Path(name).parent == frozen_inputs.MODEL_VERSIONS)
        files.extend(Path(name) for name in original["files"]
                     if name.startswith("equity/state/editorial_forecasts/") and
                     Path(name).parent.name != edition and Path(name).name in ("deployment.json", "manuscripts.json"))
    elif edition[:15] >= GLOBAL_NEWS_DISCOVERY_FROM and state.get("as_of_cst"):
        _, prior_files = prior_publication(root, edition, datetime.fromisoformat(state["as_of_cst"]))
        files.extend(prior_files)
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
    if edition[:15] >= VERSIONED_SEALS_FROM:
        files.append(MARKET)
        files.extend(_pointer_targets(root, [p for p in files if p.name == "latest.json"]))
    return {str(path): sha256((root / path).read_bytes()).hexdigest() for path in sorted(set(files))}


def _pointer_targets(root, pointers):
    """Verify the immediate source object named by each publisher's checked latest receipt."""
    for pointer in pointers:
        packet = json.loads((root / pointer).read_bytes())
        digest = packet["sha256"]
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError(f"无效的当班收件指针摘要：{pointer}")
        folder = pointer.parent
        if folder.name == "non_equity_products":
            name = packet["file"]
            if not re.fullmatch(r"observations-[0-9T]+\.json", name):
                raise ValueError(f"无效的产品收件路径：{pointer}")
            target = folder / name
        else:
            if folder.name in {"non_equity_rates", "non_equity_benchmarks"}:
                folder = folder / "captures"
            path = cas_path(root / folder, digest)
            if path is None:
                raise FileNotFoundError(f"缺少当班指针引用的研究原件：{pointer}")
            target = path.relative_to(root)
        path = root / target
        if path.resolve() != root.resolve() / target:
            raise ValueError(f"当班指针未引用仓内原件：{pointer}")
        body = checked_object_bytes(path) if path.name.endswith(".gz") else path.read_bytes()
        if sha256(body).hexdigest() != digest:
            raise ValueError(f"当班收件指针与目标原件不符：{pointer}")
        yield target
        if pointer.parent.name in {"non_equity_rates", "non_equity_benchmarks"}:
            # Both production readers need the collected response bytes as well as the selected manifest.
            if __package__:
                from .non_equity_rates import read_payloads
            else:
                from non_equity_rates import read_payloads
            manifest = json.loads(body)
            for key in read_payloads(root / pointer.parent, manifest):
                raw_path = pointer.parent / "raw" / (manifest["sources"][key]["sha256"] + ".gz")
                if (root / raw_path).resolve() != root.resolve() / raw_path:
                    raise ValueError(f"封存须保留仓内原始响应：{raw_path}")
                yield raw_path


VERSIONED_SEALS_FROM = "2026-12-04_0730"


@contextlib.contextmanager
def edition_work_lock(root, edition, *, sealing=False):
    """Keep seal creation exclusive with workers of this edition, including surviving subprocesses."""
    window(edition)
    folder = root / DIRECTORY / edition
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if sealing else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def _seal_path(root, edition):
    return root / DIRECTORY / edition / "evidence.json"


def _parent_edition(edition):
    base, sep, revision = edition.partition("_r")
    if not sep:
        return None
    number = int(revision)
    return base if number == 2 else f"{base}_r{number - 1}"


def _validate_seal(root, edition, raw):
    """Verify a seal and its immutable parent links without consulting today's mutable market data."""
    first = True
    child_time = None
    while True:
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get("edition_id") != edition
                or not isinstance(data.get("files"), dict)):
            raise ValueError("研究封存期号或文件清单无效")
        if first:
            original = data
            first = False
        elif data.get("schema_version") == 2:
            _archived_files(root, data)
        if edition[:15] < VERSIONED_SEALS_FROM:
            if set(data) != {"edition_id", "files"}:
                raise ValueError("历史研究封存格式无效")
            return original
        parent = _parent_edition(edition)
        expected_keys = {"schema_version", "edition_id", "files", "sealed_at"} | ({"correction"} if parent else set())
        if (set(data) != expected_keys or data.get("schema_version") != 2 or not data["files"]
                or any(not isinstance(name, str) or not name.startswith(("gold/", "equity/"))
                       or ".." in Path(name).parts or str(Path(name)) != name
                       or not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest)
                       for name, digest in data["files"].items())):
            raise ValueError("研究封存版本或字段无效")
        sealed_at = datetime.fromisoformat(data["sealed_at"])
        window(edition)
        if sealed_at.utcoffset() is None or (child_time is not None and sealed_at > child_time):
            raise ValueError("研究封存时点无效或父修订顺序错误")
        if not parent:
            return original
        correction = data["correction"]
        if (not isinstance(correction, dict) or set(correction) != {"parent_edition", "parent_sha256", "reason"}
                or correction["parent_edition"] != parent or not isinstance(correction["reason"], str)
                or not correction["reason"].strip()):
            raise ValueError("研究修订须登记上一版本及更正原因")
        raw = _seal_path(root, parent).read_bytes()
        if sha256(raw).hexdigest() != correction["parent_sha256"]:
            raise ValueError("研究修订引用的父封存摘要不一致")
        edition, child_time = parent, sealed_at


def _check_sealed_files(root, edition, raw, hashes):
    sealed = _validate_seal(root, edition, raw)
    if sealed["files"] != hashes:
        raise ValueError("已封口的研究收件不能重绑；变更须走新修订期号")
    return sealed


def _archived_files(root, document):
    for name, digest in document["files"].items():
        obj = frozen_inputs._model_object_path(root, digest)
        if obj is None or obj.resolve() != root.resolve() / obj.relative_to(root):
            raise ValueError(f"缺少已封存研究原件：{name}")
        checked_object_bytes(obj)


def verify_archived(root, edition, expected_sha256=None, *, legacy_commit=None):
    """Verify the retained edition independently of the current market state and mutable latest pointers."""
    window(edition)
    relative = DIRECTORY / edition / "evidence.json"
    if legacy_commit is not None:
        if (edition[:15] >= VERSIONED_SEALS_FROM or not re.fullmatch("[0-9a-f]{40}", legacy_commit)):
            raise ValueError("历史来源须为旧格式期号的完整 Git 提交")
        def original(name):
            return subprocess.check_output(
                ["git", "-C", str(root), "cat-file", "blob", f"{legacy_commit}:{name}"],
                env=clean_git_env(),
                timeout=15,
            )
        raw = original(relative)
    else:
        raw = (root / relative).read_bytes()
    actual = sha256(raw).hexdigest()
    if expected_sha256 is not None and expected_sha256 != actual:
        raise ValueError("指定的研究封存摘要与凭证不符")
    doc = _validate_seal(root, edition, raw)
    if "schema_version" in doc:
        _archived_files(root, doc)
    elif legacy_commit is None:
        raise ValueError("旧版研究凭证需指定原始发行提交才能离线校验")
    else:
        for name, digest in doc["files"].items():
            if sha256(original(name)).hexdigest() != digest:
                raise ValueError(f"原始发行提交与研究封存摘要不符：{name}")
    return actual


def bind(root, edition):
    path = _seal_path(root, edition)
    with edition_work_lock(root, edition, sealing=True), state_write_lock(root):
        check_attempts(root, edition)
        hashes = fingerprints(root, edition)
        if path.exists():
            sealed = _check_sealed_files(root, edition, path.read_bytes(), hashes)
            if "schema_version" in sealed:
                _archived_files(root, sealed)
            return
        now = datetime.now(CST)
        window(edition)
        doc = {"edition_id": edition, "files": hashes}
        writes = []
        if edition[:15] >= VERSIONED_SEALS_FROM:
            blobs = {}
            for name, digest in hashes.items():
                raw = (root / name).read_bytes()
                if sha256(raw).hexdigest() != digest:
                    raise ValueError(f"封存前研究原件发生变化：{name}")
                blobs[digest] = raw
            # The pre-close freeze can precede this edition's chart generation.
            # Bind the actual closing model manifest in the same atomic transaction.
            if frozen_inputs.manifest_path(edition).as_posix() in hashes:
                staged = frozen_inputs._model_version(root, now.astimezone(timezone.utc), closing=True)
                versions = [(path, body) for path, body in staged
                            if path.parent == root / frozen_inputs.MODEL_VERSIONS]
                if len(versions) != 1:
                    raise ValueError("封口缺少当刊完整模型输入，请检查各必需文件的期号与实收时间")
                version, body = versions[0]
                if json.loads(body)["edition_id"] != edition:
                    raise ValueError("封口模型版本与期号不同")
                signature = sha256(body).hexdigest()
                hashes[version.relative_to(root).as_posix()] = signature
                blobs[signature] = body
                writes.extend(staged)
            writes = list(dict(writes + frozen_inputs._model_blob_writes(root, blobs)).items())
            doc.update(schema_version=2, sealed_at=now.isoformat())
            if _parent_edition(edition):
                state = json.loads((root / MARKET).read_bytes())
                doc["correction"] = state.get("research_correction")
        data = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode()
        _validate_seal(root, edition, data)
        install_locked(root, [*writes, (path, data)])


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
    receipt = _validate_seal(root, edition, seal.read_bytes())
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
    if not path.is_file():
        raise ValueError("本期尚未完成研究封存")
    sealed = _check_sealed_files(root, edition, path.read_bytes(), fingerprints(root, edition))
    if "schema_version" in sealed:
        _archived_files(root, sealed)
    return True


class ResearchStepBusy(RuntimeError):
    """Another process is already acquiring this evidence."""


@contextlib.contextmanager
def step_lock(root, step):
    gitdir = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "--absolute-git-dir"],
        env=clean_git_env(),
        text=True,
    ).strip()
    folder = Path(gitdir) / "edition-research-locks"
    folder.mkdir(exist_ok=True)
    with (folder / step).open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ResearchStepBusy(f"该项研究已有采集进程 {step}") from exc
        yield lock.fileno()


RESUMABLE = 75


def needs_resume(record):
    return not record or record["attempts"][-1].get("interrupted_by_budget") is True


def _step_timeout_cap(step: str) -> float:
    return HEAVY_STEP_TIMEOUT_S if step in HEAVY_NETWORK_STEPS else DEFAULT_STEP_TIMEOUT_S


def _terminate_process_group_gracefully(process: subprocess.Popen, *, grace_sec: float = GRACEFUL_SHUTDOWN_SEC) -> bool:
    """Send SIGTERM first so in-flight state transactions can flush cleanly; escalate to SIGKILL only if hung.

    Returns True if the process exited cleanly within `grace_sec` after SIGTERM, False if SIGKILL was required.
    """
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=max(0.05, float(grace_sec)))
        return True
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        return False


def execute(root, edition, step, *, retry=False, deadline=None, grace_sec=GRACEFUL_SHUTDOWN_SEC):
    if deadline is not None and time.monotonic() >= deadline:
        return RESUMABLE
    with edition_work_lock(root, edition) as edition_fd, step_lock(root, step) as lock_fd:
        old = read_record(root, edition, step)
        if not retry and old and old["attempts"][-1]["status"] == "ok":
            print(f"{step} 已在本班完成")
            return 0
        if _seal_path(root, edition).is_file():
            raise ValueError("研究收件已封存，不能重试修改该期材料")
        start = datetime.now(CST)
        window(edition)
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
        step_cap = _step_timeout_cap(step)
        with tempfile.TemporaryFile() as log:
            remaining = step_cap if deadline is None else min(step_cap, deadline - time.monotonic())
            if remaining <= 0:
                return RESUMABLE
            interrupted = False
            with subprocess.Popen([sys.executable, str(root / "scripts" / cmd[0]), *cmd[1:]],
                                  cwd=root, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                  pass_fds=(edition_fd, lock_fd)) as process:
                try:
                    returncode = process.wait(timeout=remaining)
                except subprocess.TimeoutExpired:
                    exited_gracefully = _terminate_process_group_gracefully(process, grace_sec=grace_sec)
                    interrupted = remaining < step_cap
                    returncode = 124
                    if interrupted:
                        note = "本批时间用尽（SIGTERM 优雅收尾），下批续跑。" if exited_gracefully else "本批时间用尽（SIGTERM 超时后强停），下批续跑。"
                    else:
                        note = f"单项采集超过 {int(step_cap)} 秒。"
                    log.write(note.encode())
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


def _finish_phase(root, edition, action):
    if action != "close":
        return 0
    try:
        bind(root, edition)
    except BlockingIOError:
        print("当期还有正在执行的研究或封存，稍后可续跑 close。")
        return RESUMABLE
    return 0


def _check_prior_phases_before_close(root, edition):
    prior = [*steps_for(edition, "collect"), *steps_for(edition, "edition")]
    if not prior:
        return
    state = json.loads((root / MARKET).read_bytes())
    if state.get("edition_id") != edition:
        raise ValueError("待发权益期号与研究凭证不符")
    pending = []
    for step in prior:
        doc = read_record(root, edition, step)
        if needs_resume(doc) or (
            doc["attempts"][-1]["status"] != "ok"
            and (step in REQUIRED_LOCAL or not caveat_for(state, step))
        ):
            pending.append(step)
    if pending:
        raise ValueError("封存前必须先完成前置研究凭证或公开缺数说明：" + ", ".join(pending))


def run(action, edition, root=ROOT, *, retry=False, batch=True, max_workers=6, time_budget_s=DEFAULT_BATCH_BUDGET_S,
        include_news_candidates=True):
    window(edition)
    if retry and action not in LABELS:
        raise ValueError("重试需要填写具体项目")
    if action == "verify":
        verify(root, edition)
        print(f"{edition} 已核对 {len(steps_for(edition))} 项研究凭证。")
        return 0
    if action == "close":
        _check_prior_phases_before_close(root, edition)
    if action in PHASES:
        deadline = time.monotonic() + time_budget_s
        collect_news = (action == "collect" and include_news_candidates
                        and _news_capture_allowed(root, edition, datetime.now(CST)))
        followup = (action == "edition" and include_news_candidates
                    and edition[:15] >= edition_run.review_evidence.NEWS_REVIEW_FROM)

        def review_news():
            try:
                if collect_news:
                    _capture_news_candidates(root, edition, deadline)
                elif followup:
                    _capture_news_candidates(root, edition, deadline, followup=True)
            except Exception as exc:
                print(f"编辑线索任务异常：{type(exc).__name__}: {exc}")
                return 1
            return 0

        phase_steps = steps_for(edition, action)
        allowed_phase_steps = set(phase_steps)

        if not batch:
            blocked_steps: set[str] = set()
            for step in phase_steps:
                if needs_resume(read_record(root, edition, step)):
                    deps = _blocked_dependencies(root, edition, step, allowed_phase_steps, blocked_steps)
                    if deps:
                        blocked_steps.add(step)
                        print(f"[BLOCKED] {step} 因前置依赖失败或未完成已跳过：{', '.join(deps)}")
                        continue
                    code = execute(root, edition, step, deadline=deadline)
                    news_code = review_news()
                    print(f"下次继续运行 {action}；每次只执行一项。")
                    return news_code or code
            news_code = review_news()
            if blocked_steps:
                print(f"{action} 剩余项目因前置依赖未满足被阻塞：{', '.join(sorted(blocked_steps))}。")
                return news_code or 1
            closure = _finish_phase(root, edition, action)
            failed = any(read_record(root, edition, step)["attempts"][-1]["status"] == "failed"
                         for step in phase_steps)
            print(f"{action} 已逐项尝试。可按项目名称重试失败项。")
            return news_code or closure or int(failed)

        any_failed = False
        failed_steps: set[str] = set()
        blocked_steps: dict[str, list[str]] = {}
        eff_workers = max(1, max_workers)
        news_pool: ThreadPoolExecutor | None = None
        news_future = None
        if (collect_news or followup) and eff_workers > 1:
            news_pool = ThreadPoolExecutor(max_workers=1)
            news_future = news_pool.submit(review_news)
        try:
            with ThreadPoolExecutor(max_workers=eff_workers) as pool:
                for wave in waves_for(edition, action):
                    runnable: list[str] = []
                    for step in wave:
                        if not needs_resume(read_record(root, edition, step)):
                            continue
                        deps = _blocked_dependencies(root, edition, step, allowed_phase_steps, failed_steps)
                        if deps:
                            any_failed = True
                            failed_steps.add(step)
                            blocked_steps[step] = deps
                            print(f"[BLOCKED] {step} 因前置依赖失败或未完成已跳过：{', '.join(deps)}")
                        else:
                            runnable.append(step)
                    pending = iter(runnable)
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
                                res_code = future.result()
                                if res_code not in (0, RESUMABLE):
                                    any_failed = True
                                    failed_steps.add(step)
                            except Exception as exc:
                                any_failed = True
                                failed_steps.add(step)
                                print(f"{step} failed {type(exc).__name__}: {exc}")
                    if time.monotonic() >= deadline or any(
                        s not in blocked_steps and needs_resume(read_record(root, edition, s)) for s in wave
                    ):
                        break
        finally:
            if news_pool is not None:
                news_pool.shutdown(wait=True)
        news_rc = 0
        if news_future is not None:
            news_rc = news_future.result()
        elif collect_news or followup:
            news_rc = review_news()
        if news_rc:
            return 1
        remaining = [s for s in phase_steps if needs_resume(read_record(root, edition, s))]
        if remaining and any_failed:
            print(f"{action} 执行失败，需排查以上回执或错误。未完成：{', '.join(remaining)}")
            return 1
        if remaining:
            print(f"阶段可续跑 {action}，剩余 {len(remaining)} 项：{', '.join(remaining)}")
            return RESUMABLE
        closure = _finish_phase(root, edition, action)
        if closure:
            return closure
        failed = [s for s in phase_steps if read_record(root, edition, s)["attempts"][-1]["status"] == "failed"]
        if failed:
            print(f"{action} 已完成全部尝试，失败项目：{', '.join(failed)}。请查阅回执并核对公开缺数说明。")
        elif not any_failed:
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
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-current", action="store_true", help="只读校验当前权益期号的收件")
    mode.add_argument("--check-archived", metavar="EDITION", help="按历史封存版实际校验原件")
    parser.add_argument("--seal-sha256", help="核对独立签署的原始封存摘要")
    parser.add_argument("--source-commit", help="旧版收件对应的完整 Git 提交")
    args = parser.parse_args()
    if args.check_current and (args.seal_sha256 or args.source_commit):
        parser.error("历史摘要和来源提交属于 --check-archived")
    with state_read_lock(ROOT):
        if args.check_archived:
            print(verify_archived(ROOT, args.check_archived, args.seal_sha256, legacy_commit=args.source_commit))
        else:
            current = json.loads((ROOT / MARKET).read_bytes())
            if current["edition_id"][:15] >= FIRST_EDITION:
                verify(ROOT, current["edition_id"], state=current)
                print(f"{current['edition_id']} 已核对当班凭证及对应资料")
