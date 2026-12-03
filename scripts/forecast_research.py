#!/usr/bin/env python3
"""Version, replay and settle equity forecasts from timestamped public evidence.

append takes a JSON object or array of forecast/observation events. The canonical
ledger is append-only. refresh collects matching local closing bars and rebuilds
the public summary transactionally; replay returns a historical view without writes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import operator
import re
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from . import forecast_research_asia as asia
    from . import forecast_research_cross_market as cross_market
    from .forecast_research_backtest import MARKETS, clean_rows, market_runs, sector_runs
    from .quote_sessions import closing_quote_available
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import forecast_research_asia as asia
    import forecast_research_cross_market as cross_market
    from forecast_research_backtest import MARKETS, clean_rows, market_runs, sector_runs
    from quote_sessions import closing_quote_available
    from state_transaction import install_locked, state_read_lock, state_write_lock

ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state")
LEDGER = STATE / "forecast_research_ledger.jsonl"
SUMMARY = STATE / "forecast_research.json"
INPUT_HISTORY = STATE / "forecast_research_inputs"
CORE = STATE / "klines/core.json"
OBS = STATE / "market_observations.json"
TIMESTAMP = timezone(timedelta(hours=8))
WEB_MARKET = {"a_share": "A 股", "hk_stock": "港股", "us_stock": "美股"}
OPERATORS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}
RANGE_FIELDS = {"type", "series", "low", "high", "prior_close", "prior_date", "prior_source_url"}
PROBABILITY_FIELDS = {"type", "series", "unit", "op", "threshold", "probability",
                      "baseline_probability", "baseline_note", "baseline_source_url"}
BASE_FIELDS = {"kind", "id", "version", "source_url", "registered_at"}
FORECAST_FIELDS = BASE_FIELDS | {
    "market", "label", "target", "session_date", "issued_at", "expires_at", "rule",
    "source_quote", "publication_url", "entry_mode", "scenario_weight",
}
OBS_FIELDS = BASE_FIELDS | {
    "series", "session_date", "value", "observed_at", "available_at", "unit",
}
SPX_LEGACY_METHOD = "spx-sign-laplace-60-v1"
SPX_RAW_METHOD = "spx-raw-close-sign-laplace-60-v1"
SPX_RAW_SERIES = "idx_SPX.raw_close"
SPX_RAW_FIELD = "day"
NOTES = [
    "日报登记摘取可复算的首发原句。区间只检验收盘点位，原稿的情景权重还包含成交或政策假设。",
    "同一目标的修订单列，同一收盘只形成一次实际结果。条件谓词触发与指数方向分别结算。",
    "前推试算是依据现存历史行情重建的研究基准；模型、目标与暖机期于本次研究选择。收益为价格或拆股校正的净值变化，未计现金分配和交易成本。",
    "登记的单一二元事件使用 Brier 平方误差与该条预测预先登记的概率基准比较。历史四情景权重只作原稿存档。",
    "内部事前研究按真实登记时刻冻结，单列于公开日报之外。内部模型的行情链接仅说明输入来源。",
    "行业前推按共同起点按行业等权平均误差，测试区间互不重叠。五日和二十日分别计分，各行业和各期结果存在相关性。",
    "按测试日期平分前后两段以观察稳定性。另将每条模型误差与基准误差配对，每次连续抽取 5 个测试时点，循环重采样 1500 次，报告优势的第 2.5 和 97.5 百分位。少于 25 个时点时留空。区间仅描述已有样本的波动，未作多重比较校正。",
]


def timestamp(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("时间须为带时区的 ISO 日期时间")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("时间须含时区")
    return result


def iso(when: datetime) -> str:
    return when.astimezone(TIMESTAMP).isoformat()


def day(value: str) -> str:
    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
        raise ValueError("交易日须为 YYYY-MM-DD")
    return value


def numeric(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def http_source(value) -> bool:
    if not isinstance(value, str):
        return False
    u = urlsplit(value)
    return u.scheme == "https" and bool(u.hostname)


def encoded(data) -> bytes:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def observation_id(series: str, session: str) -> str:
    return f"{series}.{session}"


def _spx_tencent_url(start, end, limit):
    # The US endpoint requires this request parameter even when it returns the raw day field.
    return f"https://web.ifzq.gtimg.cn/appstock/app/usfqkline/get?param=us.INX,day,{start},{end},{limit},qfq"


def _spx_cash_close(session, rules):
    day_at_early_close = datetime.combine(date.fromisoformat(session), time(13), ZoneInfo("America/New_York"))
    return (day_at_early_close if closing_quote_available(session, "us-stock", day_at_early_close.isoformat(), rules)
            else day_at_early_close.replace(hour=16))


def validate(event: dict) -> None:
    if not isinstance(event, dict) or event.get("kind") not in ("forecast", "observation"):
        raise ValueError("记录类型须为 forecast 或 observation")
    is_forecast = event["kind"] == "forecast"
    shadow = is_forecast and event.get("entry_mode") == "shadow"
    if shadow:
        expected = FORECAST_FIELDS | {"model_inputs"}
    elif is_forecast:
        expected = FORECAST_FIELDS
    else:
        expected = OBS_FIELDS | {"response_price_field"} if event.get("series") == SPX_RAW_SERIES else OBS_FIELDS
    if set(event) != expected:
        raise ValueError(f"记录字段差异 {sorted(set(event) ^ expected)}")
    if (not isinstance(event["id"], str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,119}", event["id"])
            or type(event["version"]) is not int or event["version"] < 1 or not http_source(event["source_url"])):
        raise ValueError("记录标识、版本或来源非法")
    session = day(event["session_date"])
    registered = timestamp(event["registered_at"])
    if not is_forecast:
        if (event["id"] != observation_id(event["series"], session)
                or not isinstance(event["unit"], str) or not event["unit"].strip()
                or not numeric(event["value"])
                or not timestamp(event["observed_at"]) <= timestamp(event["available_at"]) <= registered):
            raise ValueError("观测日期、可得时间、数值或单位非法")
        if event["series"] == SPX_RAW_SERIES and (
            event["unit"] != "点" or event["source_url"] != _spx_tencent_url(session, session, 20)
            or event["response_price_field"] != SPX_RAW_FIELD
            or timestamp(event["observed_at"]).astimezone(ZoneInfo("America/New_York")).date().isoformat() != session
        ):
            raise ValueError("标普500原始收盘的证券、来源或交易日不符")
        return
    if (event["market"] not in MARKETS or
            not all(isinstance(event[k], str) and event[k].strip() for k in ("label", "target", "source_quote"))
            or (event["publication_url"] is not None if shadow else not http_source(event["publication_url"]))):
        raise ValueError("预测缺少市场、目标、原句或发布凭证")
    issued, due = timestamp(event["issued_at"]), timestamp(event["expires_at"])
    if issued >= due or issued > registered or event["entry_mode"] not in ("archived", "prospective", "shadow"):
        raise ValueError("预测的发布时间、到期时间或登记类型非法")
    if event["entry_mode"] in ("prospective","shadow") and registered >= due:
        raise ValueError("已到期预测仅可作为历史补录")
    if not isinstance(event["rule"], dict):
        raise ValueError("缺少可结算规则")
    if shadow and (registered != issued or event["rule"].get("type") != "probability"):
        raise ValueError("内部概率预测须在实际登记时刻冻结")
    if shadow:
        inputs = event["model_inputs"]
        model_probability, baseline = shadow_probabilities(inputs, session)
        raw = inputs["method"] == SPX_RAW_METHOD
        registration_et = registered.astimezone(ZoneInfo("America/New_York"))
        if (registration_et.date().isoformat() != session or registration_et.time() >= time(9,30)
                or timestamp(inputs["feed_snapshot_at"]) > issued
                or event["market"] != "us_stock" or event["rule"].get("series") != (SPX_RAW_SERIES if raw else "idx_SPX")
                or (event["rule"].get("unit"), event["rule"].get("op")) != ("点", ">")
                or (model_probability, baseline) != (event["rule"].get("probability"), event["rule"].get("baseline_probability"))
                or event["rule"].get("threshold") != inputs["closes"][-1][1]):
            raise ValueError("内部收涨概率或阈值与冻结输入不符")
        if raw:
            source = _spx_tencent_url(inputs["closes"][0][0], inputs["closes"][-1][0], 90)
            if event["source_url"] != source or event["rule"].get("baseline_source_url") != source:
                raise ValueError("内部原始指数行情须保存指定来源")
    w = event["scenario_weight"]
    if w is not None and (not numeric(w) or not 0 <= w <= 1):
        raise ValueError("情景权重必须在 0 至 1 之间")
    rule = event["rule"]
    if rule.get("type") == "probability":
        if (set(rule) != PROBABILITY_FIELDS or not rule["series"] or not rule["unit"]
                or rule["op"] not in OPERATORS or not numeric(rule["threshold"])
                or any(not numeric(rule[k]) or not 0 <= rule[k] <= 1 for k in ("probability","baseline_probability"))
                or not rule["baseline_note"] or not http_source(rule["baseline_source_url"]) or w is not None):
            raise ValueError("二元事件须单独登记标的、阈值、概率及基准依据")
    elif rule.get("type") == "range":
        if (set(rule) != RANGE_FIELDS or not rule["series"]
                or not all(numeric(rule[k]) for k in ("low", "high", "prior_close"))
                or not 0 < rule["low"] <= rule["high"] or rule["prior_close"] <= 0
                or day(rule["prior_date"]) >= session or not http_source(rule["prior_source_url"])):
            raise ValueError("价格区间或前收基准非法")
    elif rule.get("type") in ("all", "any"):
        criteria = rule.get("criteria")
        if set(rule) != {"type", "criteria"} or not isinstance(criteria, list) or not criteria:
            raise ValueError("缺少条件")
        for condition in criteria:
            if (not isinstance(condition, dict) or set(condition) != {"series", "op", "threshold", "unit"}
                    or not condition["series"] or not condition["unit"] or condition["op"] not in OPERATORS
                    or not numeric(condition["threshold"])):
                raise ValueError("条件比较符、数值或单位非法")
    else:
        raise ValueError("未知的预测规则")


def public_time(event: dict) -> datetime:
    if event["kind"] == "observation":
        return timestamp(event["available_at"])
    if event["entry_mode"] in ("prospective", "shadow"):
        return max(timestamp(event["issued_at"]), timestamp(event["registered_at"]))
    return timestamp(event["issued_at"])


def check_chain(rows: list) -> None:
    latest = {}
    prev_reg = None
    for row in rows:
        validate(row)
        reg = timestamp(row["registered_at"])
        if prev_reg is not None and reg < prev_reg:
            raise ValueError("登记时间发生倒序")
        prev_reg = reg
        key = (row["kind"], row["id"])
        prev = latest.get(key)
        if row["version"] != (prev["version"] + 1 if prev else 1):
            raise ValueError(f"{row['id']} 的版本须连续递增")
        if prev:
            if public_time(row) <= public_time(prev) or prev["session_date"] != row["session_date"]:
                raise ValueError(f"{row['id']} 修订时间或交易日非法")
            if row["kind"] == "forecast":
                if (prev["market"], prev["expires_at"], prev["rule"]["type"], prev["target"], prev["entry_mode"] == "shadow") != (
                        row["market"], row["expires_at"], row["rule"]["type"], row["target"], row["entry_mode"] == "shadow"):
                    raise ValueError("修订必须保留市场、时间范围与目标")
                prev_series = prev["rule"].get("series")
                if prev_series != row["rule"].get("series"):
                    raise ValueError("区间修订必须保留标的")
                if row["rule"]["type"] == "probability":
                    if any(prev["rule"][k] != row["rule"][k] for k in ("series","op","threshold","unit")):
                        raise ValueError("改变二元事件定义须新设目标")
            elif row["unit"] != prev["unit"] or row["observed_at"] != prev["observed_at"]:
                raise ValueError("数据修订必须保留观察时点与单位")
        latest[key] = row


def append_events(rows: list, incoming: list, registered: datetime) -> tuple[list, bytes]:
    previous = {(r["kind"], r["id"], r["version"]): r for r in rows}
    additions = []
    for item in incoming:
        if not isinstance(item, dict) or "registered_at" in item or not {"kind","id","version"} <= set(item):
            raise ValueError("实际登记时间由系统写入")
        key = (item["kind"], item["id"], item["version"])
        old = previous.get(key)
        if old:
            if {k: v for k, v in old.items() if k != "registered_at"} != item:
                raise ValueError(f"同一不可变记录有不同内容 {key}")
            continue
        row = dict(item, registered_at=iso(registered))
        validate(row)
        additions.append(row)
        previous[key] = row
    check_chain(rows + additions)
    return rows + additions, b"".join(encoded(r) + b"\n" for r in additions)


def read_ledger(path: Path) -> tuple[bytes, list]:
    raw = path.read_bytes() if path.exists() else b""
    if raw and not raw.endswith(b"\n"):
        raise ValueError("预测账本含不完整记录")
    rows = [json.loads(line) for line in raw.splitlines()]
    check_chain(rows)
    return raw, rows


def result(row: dict, observations: dict, cutoff: datetime) -> dict:
    rule = row["rule"]
    status = dict(status="pending", verdict="尚未到期", observations=[])
    if cutoff < timestamp(row["expires_at"]):
        return status
    keys = required_series(row)
    facts = [observations.get(observation_id(k, row["session_date"])) for k in keys]
    # For a close announced after the deadline, the underlying official observation
    # may still be the designated session close; observation time and visibility differ.
    facts = [f if f and timestamp(f["observed_at"]) <= timestamp(row["expires_at"]) else None for f in facts]
    status["observations"] = [
        {**{key: f[key] for key in ("series", "value", "unit", "observed_at", "available_at", "source_url", "version")},
         **({"response_price_field": f["response_price_field"]} if f["series"] == SPX_RAW_SERIES else {})}
        for f in facts if f
    ]
    if any(f is None for f in facts):
        status.update(status="awaiting_data", verdict="已到期，等待指定观测及其来源")
        return status
    if rule["type"] == "probability":
        fact = facts[0]
        if rule["unit"] != fact["unit"]:
            raise ValueError("二元阈值与实际观测单位不一致")
        occurred = OPERATORS[rule["op"]](fact["value"], rule["threshold"])
        status.update(status="probability_scored", verdict="事件发生" if occurred else "事件未发生",
                      occurred=occurred, brier=(rule["probability"]-int(occurred))**2,
                      baseline_brier=(rule["baseline_probability"]-int(occurred))**2)
    elif rule["type"] == "range":
        value = facts[0]["value"]
        if facts[0]["unit"] != "点":
            raise ValueError("收盘价格区间与观测单位不一致")
        hit = rule["low"] <= value <= rule["high"]
        half = (rule["high"] - rule["low"]) / 2
        center = rule["prior_close"]
        status.update(status="covered" if hit else "outside", verdict="收盘落入区间" if hit else "收盘超出区间",
                      baseline_covered=center - half <= value <= center + half,
                      baseline_low=round(center-half, 4), baseline_high=round(center+half, 4))
    else:
        if any(c["unit"] != f["unit"] for c, f in zip(rule["criteria"], facts)):
            raise ValueError("条件阈值与观测单位不一致")
        checks = [OPERATORS[c["op"]](f["value"], c["threshold"]) for c, f in zip(rule["criteria"], facts)]
        fired = all(checks) if rule["type"] == "all" else any(checks)
        status.update(status="triggered" if fired else "not_triggered",
                      verdict="已触发原稿条件" if fired else "原稿条件未触发", criteria_met=checks)
    return status


def replay(rows: list, cutoff: datetime, mode="public") -> list:
    if mode not in ("public", "registered", "combined"):
        raise ValueError("未知回放模式")
    visible = [r for r in rows if public_time(r) <= cutoff
               and (mode != "registered" or timestamp(r["registered_at"]) <= cutoff)
               and (mode != "public" or r.get("entry_mode") != "shadow")]
    facts = {r["id"]: r for r in visible if r["kind"] == "observation"}
    forecasts = []
    for r in visible:
        if r["kind"] != "forecast":
            continue
        out = {key: r[key] for key in ("id", "market", "label", "target", "session_date", "version",
                                       "issued_at", "expires_at", "registered_at", "entry_mode",
                                       "rule", "source_quote", "publication_url", "scenario_weight")}
        out.update(evidence_url=r["source_url"], market_label=WEB_MARKET[r["market"]])
        out.update(result(r, facts, cutoff))
        forecasts.append(out)
    return sorted(forecasts, key=lambda r: (timestamp(r["issued_at"]), r["id"], r["version"]))


def _closed_through_by_symbol(cutoff: datetime) -> dict[str, str]:
    from datetime import time as dt_time

    def closed_through(zone: str, close_t: dt_time) -> str:
        local = cutoff.astimezone(ZoneInfo(zone))
        day = local.date() if local.time() >= close_t else local.date() - timedelta(days=1)
        return day.isoformat()

    limits = {
        "a_share": closed_through("Asia/Shanghai", dt_time(15)),
        "hk_stock": closed_through("Asia/Hong_Kong", dt_time(16, 10)),
        "us_stock": closed_through("America/New_York", dt_time(16)),
        "japan": closed_through("Asia/Tokyo", dt_time(15, 30)),
        "korea": closed_through("Asia/Seoul", dt_time(15, 30)),
    }
    return {
        "idx_SOX": limits["us_stock"],
        "idx_SPX": limits["us_stock"],
        "idx_hkHSI": limits["hk_stock"],
        "idx_sh000300": limits["a_share"],
        "idx_TOPIX": limits["japan"],
        "idx_KS11": limits["korea"],
    }


def freeze_inputs(root: Path, cross_input: bytes | None = None, *, cutoff: datetime | None = None) -> dict:
    """Keep exact data used in the study and hashes of the source artefacts."""
    raw = {CORE: (root/CORE).read_bytes(), OBS: (root/OBS).read_bytes(),
           cross_market.INPUT: (root/cross_market.INPUT).read_bytes() if cross_input is None else cross_input}
    core = json.loads(raw[CORE])["series"]
    symbols = ["idx_SOX", *(code for _,code in MARKETS.values())]
    for symbol in asia.SESSION_RULES["markets"]:
        if symbol in core:
            if core[symbol].get("provider") != "cnbc_harmony":
                raise ValueError(f"{symbol} 已更换资料商，请先核验日线所属时区")
            symbols.append(symbol)
    sym_limits = _closed_through_by_symbol(cutoff) if cutoff is not None else {}
    bars = {
        symbol: {
            "bars": [
                row[:5]
                for row in core[symbol]["bars"]
                if not sym_limits.get(symbol) or str(row[0]) <= sym_limits[symbol]
            ]
        }
        for symbol in symbols
    }
    panel = {}
    for market, data in json.loads(raw[OBS])["markets"].items():
        def columns(rec):
            return {key: rec[key] for key in ("code","series")}
        panel[market] = {"benchmark":columns(data["benchmark"]), "sectors":[columns(s) for s in data["sectors"]]}
    return {"schema_version":2, "core":{"series":bars}, "industry":{"markets":panel},
            "asia_sessions":asia.SESSION_RULES,
            "cross_market":json.loads(raw[cross_market.INPUT]),
            "source_sha256":{str(k):hashlib.sha256(v).hexdigest() for k,v in raw.items()}}


def frozen_bytes(inputs: dict) -> tuple[str,bytes]:
    raw = encoded(inputs) + b"\n"
    return hashlib.sha256(raw).hexdigest(),raw


def summary(root: Path, rows: list, cutoff: datetime, raw: bytes, cross_input: bytes | None = None,
            *, inputs: dict | None = None) -> dict:
    forecasts = replay(rows, cutoff, "combined")
    first = [f for f in forecasts if f["version"] == 1]
    shadow = [f for f in forecasts if f["entry_mode"] == "shadow"]
    first_shadow = sum(f["version"] == 1 for f in shadow)
    # Use only dates completed before the reconstruction day. Current-day late
    # prints or vendor NAVs cannot enter an intraday walk-forward retrospectively.
    last_day = (cutoff.astimezone(ZoneInfo("America/New_York")).date()-timedelta(days=1)).isoformat()
    if inputs is None:
        inputs = freeze_inputs(root, cross_input, cutoff=cutoff)
    studies = market_runs(inputs["core"],last_day,inputs["industry"]) + sector_runs(inputs["industry"],last_day)
    studies.extend(cross_market.run(inputs["core"],inputs["cross_market"],last_day))
    if inputs.get("schema_version") == 2:
        studies.extend(asia.run(inputs["core"],inputs["cross_market"],last_day,inputs["asia_sessions"]))
    return {
        "schema_version": 1, "as_of": iso(cutoff), "ledger_sha256": hashlib.sha256(raw).hexdigest(),
        "forecasts": forecasts, "n_first": len(first), "n_versions": len(forecasts),
        "n_public_first": len(first)-first_shadow, "n_public_versions": len(forecasts)-len(shadow),
        "n_shadow_first": first_shadow, "n_shadow_versions": len(shadow),
        "first_status_counts": dict(Counter(f["status"] for f in first)),
        "walk_forward_cutoff_date": last_day,
        "walk_forward": studies, "notes": NOTES,
        "walk_forward_input_sha256": inputs["source_sha256"],
        "walk_forward_snapshot_sha256": frozen_bytes(inputs)[0],
    }


def study_snapshot_path(saved: dict) -> Path:
    value = saved.get("walk_forward_snapshot_sha256")
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("缺少有效的冻结行情快照标识")
    return INPUT_HISTORY / f"{value}.json"


def verify_summary_inputs(root: Path, saved: dict, raw: bytes, rows: list, snapshot: bytes) -> None:
    """Verify exact supplied bytes while the caller holds its own read or write lock."""
    if hashlib.sha256(snapshot).hexdigest() != saved["walk_forward_snapshot_sha256"]:
        raise ValueError("冻结行情快照校验和不一致")
    if saved != summary(root, rows, timestamp(saved["as_of"]), raw, inputs=json.loads(snapshot)):
        raise ValueError("预测摘要与当时的账本或冻结行情不一致")


def verify_saved_summary(root: Path) -> dict:
    """Verify from the immutable research snapshot, independently of later editions."""
    with state_read_lock(root):
        saved = json.loads((root/SUMMARY).read_bytes())
        raw, rows = read_ledger(root/LEDGER)
        snapshot = (root / study_snapshot_path(saved)).read_bytes()
        verify_summary_inputs(root, saved, raw, rows, snapshot)
        return saved


def required_series(row: dict) -> list:
    rule = row["rule"]
    return [rule["series"]] if "series" in rule else [c["series"] for c in rule["criteria"]]


def shadow_probabilities(inputs: dict, session: str) -> tuple[float, float]:
    """Estimate next-session up frequency conditioned on the preceding sign."""
    fields = {"method", "closes", "feed_snapshot_at"}
    method = inputs.get("method") if isinstance(inputs, dict) else None
    if (method not in {SPX_LEGACY_METHOD, SPX_RAW_METHOD}
            or set(inputs) != (fields | {"response_price_field"} if method == SPX_RAW_METHOD else fields)
            or (method == SPX_RAW_METHOD and inputs["response_price_field"] != SPX_RAW_FIELD)):
        raise ValueError("内部收涨模型冻结输入错误")
    closes = clean_rows(inputs["closes"], session, 2, (1,))
    if len(closes) != 62 or len(inputs["closes"]) != 62 or closes[-1][0] >= session:
        raise ValueError("60 个相邻日方向训练样本须有严格早于目标日的 62 个有效收盘")
    moves = [b[1] > a[1] for a,b in zip(closes, closes[1:])]
    matched = [outcome for previous,outcome in zip(moves, moves[1:]) if previous == moves[-1]]
    return (1+sum(matched))/(2+len(matched)), (1+sum(moves[1:]))/62


def shadow_us(root: Path, session: str, now: datetime, rows: list) -> list:
    ident = f"us_stock.spx_close_up.{day(session)}"
    if any(r["kind"] == "forecast" and r["id"] == ident for r in rows):
        return []
    zone = ZoneInfo("America/New_York")
    target = date.fromisoformat(session)
    opening = datetime.combine(target, time(9,30), zone)
    state = json.loads((root/STATE/"market_state.json").read_bytes())
    coverage = json.loads((root/"gold/market_calendar.json").read_bytes())["coverage"]
    overrides = state["calendar_overrides"]
    if (now.astimezone(zone).date() != target or now >= opening
            or not coverage["start_date"] <= session <= coverage["end_date"]
            or not closing_quote_available(session, "us-stock", session, overrides)):
        raise ValueError("内部研究仅可在已核证的纽约交易日、常规开盘前登记")
    close = _spx_cash_close(session, overrides)
    previous = target - timedelta(days=1)
    while not closing_quote_available(previous.isoformat(), "us-stock", previous.isoformat(), overrides):
        previous -= timedelta(days=1)
    if previous.isoformat() < coverage["start_date"]:
        raise ValueError("上一交易日超出假期核证覆盖范围")
    core = json.loads((root/CORE).read_bytes())
    source_at = timestamp(core["generated_at_cst"])
    data = core["series"]["idx_SPX"]
    basis = data.get("price_adjustment")
    if (source_at > now or data["provider"] != "tencent_usfqkline"
            or basis not in {"qfq", "unadjusted"}
            or not closing_quote_available(previous.isoformat(), "us-stock", source_at.isoformat(), overrides)):
        raise ValueError("上一收盘的行情来源、价格口径或可得时间无法核证")
    bars = clean_rows(data["bars"], previous.isoformat(), 5, (4,))
    if not bars or bars[-1][0] != previous.isoformat():
        raise ValueError("行情缺少实际上一交易日，不能生成事前研究")
    closes = [[b[0],b[4]] for b in bars[-62:]]
    raw = basis == "unadjusted"
    inputs = dict(closes=closes, feed_snapshot_at=iso(source_at),
                  method=SPX_RAW_METHOD if raw else SPX_LEGACY_METHOD)
    if raw:
        inputs["response_price_field"] = SPX_RAW_FIELD
    probability, baseline = shadow_probabilities(inputs, session)
    url = _spx_tencent_url(closes[0][0], closes[-1][0], 90)
    baseline_note = "最近 60 个已完成的逐日涨跌样本，收涨次数加一、样本数加二。持平计入未上涨。"
    return [dict(kind="forecast", id=ident, version=1, market="us_stock", entry_mode="shadow",
                 label="内部事前研究 · 标普 500 收涨概率", session_date=session, issued_at=iso(now),
                 expires_at=iso(close), publication_url=None, scenario_weight=None,
                 source_url=url, target="标普 500 当地交易日终盘高于上一交易日终盘",
                 source_quote=(f"截至 {closes[-1][0]} 收盘，统计最近 60 组相邻日涨跌。"
                               "选取前一天方向与最新收盘方向相同的样本，收涨次数加一、样本数加二。"
                               + ("历史与目标均用原始指数收盘。" if raw else "")),
                 model_inputs=inputs, rule=dict(type="probability", series=SPX_RAW_SERIES if raw else "idx_SPX", unit="点", op=">",
                                               threshold=closes[-1][1], probability=probability,
                                               baseline_probability=baseline, baseline_note=baseline_note,
                                               baseline_source_url=url))]


def local_observations(root: Path, rows: list, now: datetime) -> list:
    """Record only published, complete daily bars eligible for an existing forecast."""
    core = json.loads((root / CORE).read_text(encoding="utf-8"))
    available = timestamp(core["generated_at_cst"])
    data = core["series"]
    # For early closes these conservative upper limits may require a separate
    # timestamped official print. Never set observation time to the forecast expiry.
    closes = {"idx_sh000300": ("Asia/Shanghai", time(15, 0), "newfqkline", "sh000300"),
              "idx_hkHSI": ("Asia/Hong_Kong", time(16, 10), "hkfqkline", "hkHSI"),
              "idx_hkHSTECH": ("Asia/Hong_Kong", time(16, 10), "hkfqkline", "hkHSTECH"),
              "idx_SPX": ("America/New_York", time(16, 0), "usfqkline", "us.INX"),
              "rate_US10Y": ("America/New_York", time(16, 0), None, None)}
    existing = {r["id"] for r in rows if r["kind"] == "observation"}
    pending = {}
    # Earlier observed snapshots retain their own acquisition times. A later
    # edition may have a newer capture time yet an older economic cutoff.
    snapshots = []
    files = [root / OBS, *(root/STATE/"market_observations_history").glob("*.json")]
    for path in files:
        if path.is_file():
            snap = json.loads(path.read_bytes())
            noticed = timestamp(snap["retrieved_at"])
            cutoff = timestamp(snap.get("as_of_cst",snap["retrieved_at"]))
            if max(cutoff,noticed) <= now:
                snapshots.append((noticed,cutoff,snap))
    series_data = {}
    for noticed,cutoff,snap in sorted(snapshots,key=lambda s: s[:2]):
        entries = []
        for market,panel in snap["markets"].items():
            unit = "美元/份" if market == "us_stock" else "点"
            for rec in [panel["benchmark"],*panel["sectors"]]:
                entries.append((f"{market}.{rec['code']}",market,rec,unit))
        for field,series,market in (("csi300_200w","idx_sh000300","a_share"),
                                     ("hsi_200d","idx_hkHSI","hk_stock"),
                                     ("hstech_200d","idx_hkHSTECH","hk_stock"),
                                     ("sp500_200d","idx_SPX","us_stock")):
            rec = snap.get("moving_averages",{}).get(field)
            if rec:
                entries.append((series,market,rec,"点"))
        for series,market,rec,unit in entries:
            if http_source(rec.get("source_url")):
                series_data.setdefault(series,[]).append((market,dict(rec["series"]),unit,
                                                           rec["source_url"],noticed,cutoff))
    for r in rows:
        if r["kind"] != "forecast" or timestamp(r["expires_at"]) > now:
            continue
        for series in required_series(r):
            session = r["session_date"]
            ident = observation_id(series, session)
            if ident in existing or ident in pending:
                continue
            if series == SPX_RAW_SERIES:
                tape = data.get("idx_SPX", {})
                zone = ZoneInfo("America/New_York")
                if (available > now or session >= available.astimezone(zone).date().isoformat()
                        or tape.get("provider") != "tencent_usfqkline" or tape.get("price_adjustment") != "unadjusted"):
                    continue
                state = json.loads((root/STATE/"market_state.json").read_bytes())
                observed = _spx_cash_close(session, state["calendar_overrides"])
                if (observed != timestamp(r["expires_at"])
                        or not closing_quote_available(session, "us-stock", observed.isoformat(), state["calendar_overrides"])):
                    continue
                bar = next((b for b in tape.get("bars", []) if b[0] == session), None)
                if bar and len(bar) >= 5 and numeric(bar[4]) and bar[4] > 0:
                    pending[ident] = dict(kind="observation", id=ident, version=1, series=series,
                                          session_date=session, value=bar[4], unit="点",
                                          observed_at=iso(observed), available_at=iso(available),
                                          source_url=_spx_tencent_url(session, session, 20),
                                          response_price_field=SPX_RAW_FIELD)
                continue
            for market, daily, unit, url, noticed, cutoff in series_data.get(series,[]):
                loc, close_clock = {"a_share": ("Asia/Shanghai", time(15, 0)),
                                    "hk_stock": ("Asia/Hong_Kong", time(16, 10)),
                                    "us_stock": ("America/New_York", time(16, 0))}[market]
                market_tz = ZoneInfo(loc)
                observed = datetime.combine(date.fromisoformat(session), close_clock, tzinfo=market_tz)
                if session in daily and observed <= min(cutoff,noticed,timestamp(r["expires_at"])):
                    pending[ident] = dict(kind="observation", id=ident, version=1, series=series,
                                          session_date=session, value=daily[session], unit=unit,
                                          observed_at=iso(observed), available_at=iso(noticed),
                                          source_url=url)
                    break
            if ident in pending:
                continue
            if available > now or series not in closes or series not in data:
                continue
            timezone_name, closing_time, route, key = closes[series]
            zone = ZoneInfo(timezone_name)
            # Intraday daily bars may be provisional, never promote those to closes.
            if session >= available.astimezone(zone).date().isoformat():
                continue
            bar = next((b for b in data[series]["bars"] if b[0] == session), None)
            if not bar:
                continue
            observed = datetime.combine(date.fromisoformat(session), closing_time, tzinfo=zone)
            if observed > timestamp(r["expires_at"]):
                continue
            tape = data[series]
            provider = tape.get("provider", "")
            if route and tape.get("price_adjustment") == "qfq" and provider == f"tencent_{route}":
                url = f"https://web.ifzq.gtimg.cn/appstock/app/{route}/get?param={key},day,{session},{session},20,qfq"
            elif route in {"newfqkline", "hkfqkline"} and tape.get("price_adjustment") == "qfq" and provider == "tencent_proxy_newfqkline":
                url = ("https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
                       f"?param={key},day,{session},{session},20,qfq")
            elif series == "rate_US10Y" and provider.startswith("us_treasury"):
                month = session[:7].replace("-", "")
                url = ("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
                       f"pages/xml?data=daily_treasury_yield_curve&field_tdr_date_value_month={month}")
            else:
                # Unknown/mismatched vendors require a separately identified observation.
                continue
            pending[ident] = dict(kind="observation", id=ident, version=1, series=series, session_date=session,
                                  value=bar[4], unit="%" if series == "rate_US10Y" else "点",
                                  observed_at=iso(observed), available_at=iso(available), source_url=url)
    return list(pending.values())


def updated_files(root, raw, rows, addition, now, fresh_bytes=None):
    """Prepare a ledger, research summary and frozen input update inside the caller's write lock."""
    inputs = freeze_inputs(root, fresh_bytes, cutoff=now)
    report = summary(root, rows, now, raw, inputs=inputs)
    writes = [(root / LEDGER, raw)] if addition or not (root / LEDGER).exists() else []
    digest, frozen = frozen_bytes(inputs)
    destination = root/INPUT_HISTORY/f"{digest}.json"
    if destination.is_file():
        if destination.read_bytes() != frozen:
            raise ValueError("已有冻结行情快照与文件名不一致")
    else:
        writes.append((destination,frozen))
    if fresh_bytes is not None and (not (root/cross_market.INPUT).exists() or (root/cross_market.INPUT).read_bytes() != fresh_bytes):
        writes.append((root/cross_market.INPUT, fresh_bytes))
    report_bytes = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)+"\n").encode()
    current = json.loads((root/SUMMARY).read_bytes()) if (root/SUMMARY).exists() else None
    if current is None or {**report, "as_of": current["as_of"]} != current:
        writes.append((root / SUMMARY, report_bytes))
    return writes, report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    actions = parser.add_subparsers(dest="command", required=True)
    append = actions.add_parser("append", help="登记预测或来源观测，使用实际写入时刻")
    append.add_argument("file", type=Path)
    shadow = actions.add_parser("shadow-us", help="纽约开盘前实际登记一个内部标普 500 研究预测")
    shadow.add_argument("--session", required=True, help="美国交易所当地日期")
    actions.add_parser("refresh", help="由已完成的本地行情结算，并重新计算走步对照")
    actions.add_parser("refresh-cross-market", help="重取中证行业开盘及收盘，重新计算隔夜配对")
    actions.add_parser("check", help="验证账本及已生成的门户摘要")
    show = actions.add_parser("replay", help="按指定来源公开时点或系统登记时点回放")
    show.add_argument("--as-of", required=True)
    show.add_argument("--mode", choices=("public","registered","combined"), default="public")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    now = datetime.now(TIMESTAMP)
    try:
        if args.command == "check":
            report = verify_saved_summary(root)
            print(f"已从冻结输入核验 {report['n_versions']} 个预测版本、{len(report['walk_forward'])} 组前推检验。")
            return 0
        if args.command == "replay":
            with state_read_lock(root):
                _, rows = read_ledger(root / LEDGER)
                print(json.dumps(replay(rows, timestamp(args.as_of), args.mode), ensure_ascii=False, indent=2))
            return 0
        fresh = cross_market.get_inputs(root, now) if args.command == "refresh-cross-market" else None
        with state_write_lock(root):
            now = datetime.now(TIMESTAMP)
            fresh_bytes = None
            if fresh is not None:
                active_market = json.loads((root / OBS).read_bytes())["markets"]["a_share"]
                if active_market["benchmark"]["series"][-1][0] != fresh["end"]:
                    raise ValueError("中证行情抓取期间市场截点已更新，请重试")
                old_cross = json.loads((root/cross_market.INPUT).read_bytes()) if (root/cross_market.INPUT).exists() else None
                if old_cross and all(fresh[k] == old_cross[k] for k in ("start","end","series")):
                    fresh = old_cross
                fresh_bytes = encoded(fresh) + b"\n"
            raw, rows = read_ledger(root / LEDGER)
            if args.command == "append":
                payload = json.loads(args.file.read_text(encoding="utf-8"))
                incoming = payload if isinstance(payload, list) else [payload]
            elif args.command == "shadow-us":
                incoming = shadow_us(root, args.session, now, rows)
            else:
                incoming = local_observations(root, rows, now)
            rows, addition = append_events(rows, incoming, now)
            raw += addition
            writes, report = updated_files(root, raw, rows, addition, now, fresh_bytes)
            install_locked(root, writes)
            print(f"新登记 {len(addition.splitlines())} 条，首发 {report['n_first']} 项，"
                  f"含修订 {report['n_versions']} 项。")
        return 0
    except (ValueError, KeyError, TypeError, OSError) as e:
        print(f"forecast_research: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
