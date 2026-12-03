"""Recheck the private originals and metadata of the December 2 US closing audit."""

import argparse
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from scripts import equity_stock_accuracy as stocks, equity_trial_clock, equity_valuation_check as quotes
from scripts import freeze_research_inputs as frozen, market_observations as markets, stock_news_trial
from scripts.gir_core.cas import checked_object_bytes
from scripts.providers import us_cash_calendar
from scripts.us_factor_replay import block_network

DAY = "2026-12-02"
SOURCES = {"nasdaq_history", "tencent_cash_history", "tencent_exchange_mark", "yahoo_daily", "spy_issuer_nav"}


def failed_unless(condition, message):
    if not condition:
        raise ValueError(message)


def parse_result(key, raw, received):
    if key == "tencent_exchange_mark":
        quote = quotes.parse_tencent(raw.decode("gb18030", "replace"), "usNVDA", "us-stock", DAY)
        failed_unless(quote and frozen.instant(quote["exchange_time"]) <= received, "腾讯收盘及交易所时钟不符")
        return quote
    if key == "yahoo_daily":
        rows, splits = quotes.parse_yahoo(raw, "NVDA", "USD", {DAY})
        return {"code": "NVDA", "market_date": DAY, "close": rows[DAY], "splits": splits}
    if key == "spy_issuer_nav":
        (day, nav), = markets.nav_history(raw, "SPY", DAY, DAY)
        return {"basis": "issuer unit NAV", "code": "SPY", "market_date": day, "nav": nav}
    if key == "tencent_cash_history":
        field, values = stocks.read_quote(json.loads(raw), "usNVDA.OQ", DAY, DAY)
        (day, close), = values
        return {"basis": field, "close": close, "market_date": day, "ticker": "NVDA"}
    data = json.loads(raw)
    failed_unless(data["status"]["rCode"] == 200 and data["data"]["symbol"] == "NVDA", "纳斯达克行情代码或返回状态有误")
    table = data["data"]["tradesTable"]
    failed_unless(table["headers"]["close"] == "Close/Last", "纳斯达克历史日收字段改变")
    row, = [row for row in table["rows"] if datetime.strptime(row["date"], "%m/%d/%Y").date().isoformat() == DAY]
    close = quotes.price(row["close"].strip("$").replace(",", ""))
    volume = quotes.price(row["volume"].replace(",", ""))
    failed_unless(close and volume, "纳斯达克缺目标日价格或成交量")
    return {"basis": "Nasdaq published daily close", "close": close, "code": "NVDA", "market_date": DAY, "volume": volume}


def recheck_capture(capture, originals, strict, rejected):
    folder = originals / capture["folder"]
    receipt_raw = (folder / "receipt.json").read_bytes()
    receipt = json.loads(receipt_raw)
    failed_unless(receipt == capture["receipt"] and sha256(receipt_raw).hexdigest() == capture["receipt_sha256"], "本机原收件清单与项目记录不符")
    started, completed = (frozen.instant(receipt[key]) for key in ("started_at", "completed_at"))
    failed_unless(strict <= started <= completed and frozen.instant(receipt["strict_deadline"]) == strict
                  and receipt["origin_market_date"] == DAY and receipt["phase"] == "post_strict_reconciliation"
                  and receipt["registration_created"] is False
                  and set(receipt["sources"]) == SOURCES, "收件时间、结论类别或来源清单不符")
    parsed = {}
    for key, row in receipt["sources"].items():
        asked, seen = (frozen.instant(row[key]) for key in ("requested_at", "received_at"))
        failed_unless(started <= asked <= seen <= completed and frozen.instant(row["received_at_cst"]) == seen,
                      f"收件时钟不符 {key}")
        failed_unless(row["raw_path"] == key + ".response", f"原件路径不符 {key}")
        raw = (folder / row["raw_path"]).read_bytes()
        failed_unless(len(raw) == row["bytes"] and sha256(raw).hexdigest() == row["sha256"], f"原件摘要不符 {key}")
        if "parsed" in row:
            result = parse_result(key, raw, seen)
            failed_unless(result == row["parsed"], f"原件读数不同 {key}")
            parsed[key] = result
        else:
            error = json.loads(raw)
            if key == "nasdaq_history":
                status = error["status"]
                failure, = status["bCodeMessage"]
                failed_unless(error["data"] is None and row["status"] == rejected["http_status"]
                              and status["rCode"] == rejected["application_code"]
                              and failure == {"code": rejected["provider_error_code"], "errorMessage": rejected["message"]}, "纳斯达克首轮拒绝记录不符")
            else:
                failed_unless(key == "tencent_cash_history" and error["code"] == 1 and error["msg"] == "bad params", "初轮错误响应不符")
    failed_unless(quotes.agree(parsed["tencent_exchange_mark"]["close"], parsed["yahoo_daily"]["close"]), "股票双源收盘不一致")
    return parsed


def check_preflight(note):
    item = note["preflight"]
    gate = item["model_gate"]
    origin = frozen.instant(gate["origin_close"])
    strict = equity_trial_clock.strict_us_deadline("2026-12-03")
    checked = frozen.instant(item["checked_at"])
    failed_unless(origin == frozen.instant("2026-12-02T16:00:00-05:00")
                  and us_cash_calendar.completed_sessions(DAY, DAY, origin.isoformat())[0] == [DAY]
                  and not us_cash_calendar.completed_sessions(DAY, DAY, (origin - timedelta(microseconds=1)).isoformat())[0]
                  and strict == frozen.instant(gate["strict_deadline"])
                  and strict <= checked < frozen.instant(gate["regular_deadline"])
                  and item["strict_clock_classification"] == "regular_only", "现金终盘或登记窗口证据不符")
    policy_gate = item["policy_gate"]
    obj = frozen._model_object_path(ROOT, policy_gate["sha256"])
    if obj is None:
        raise FileNotFoundError("缺原政策封存对象")
    policy = json.loads(checked_object_bytes(obj))
    issuer = item["issuer"]
    visible = stock_news_trial.eligible_events(policy, policy_gate["as_of_cst"])
    failed_unless(policy["edition_id"] == policy_gate["edition_id"] and policy["as_of_cst"] == policy_gate["as_of_cst"]
                  and policy_gate["candidate_present"] is False and all(x["event_id"] != issuer["event_id"] for x in visible)
                  and frozen.instant(policy_gate["as_of_cst"]) < frozen.instant(issuer["received_at"])
                  and issuer["exposure_horizons"] == [5] and issuer["numeric_surprise"] is None, "政策版本或新闻观察时点不符")
    path = ROOT / stocks.ARCHIVE / (gate["price_input_sha256"] + ".json")
    data = checked_object_bytes(path)
    prior = json.loads(data)
    failed_unless(prior["captured_at"] == gate["price_input_captured_at"] and frozen.instant(prior["captured_at"]) < origin
                  and prior["market_closes"]["us-stock"] == gate["archived_market_close"] == "2026-12-01"
                  and prior["markets"]["us-stock"]["series"][-1][0] == gate["archived_benchmark_day"] == "2026-12-01"
                  and gate["benchmark"] == "SPY" and gate["status"] == "awaiting_frozen_model"
                  and gate["matched_model_horizons"] == [], "旧模型与当天锚点的可用性记录不符")
    return strict


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--originals", type=Path, required=True, help="外部私有 post-strict-reconciliation 目录")
    args = parser.parse_args()
    sys.addaudithook(block_network)
    note = json.loads((HERE / "evidence.json").read_bytes())
    failed_unless(note["version"] == 1 and note["origin_market_date"] == DAY
                  and note["evidence_scope"] == "post_strict_reconciliation_only", "案例版本、交易日或用途不符")
    strict = check_preflight(note)
    first, second = [recheck_capture(item, args.originals, strict, note["nasdaq_first_attempt_status"]) for item in note["captures"]]
    failed_unless(set(first) == SOURCES - {"nasdaq_history", "tencent_cash_history"} and set(second) == SOURCES
                  and quotes.agree(second["nasdaq_history"]["close"], second["tencent_exchange_mark"]["close"])
                  and second["tencent_cash_history"]["close"] == second["tencent_exchange_mark"]["close"]
                  and first == {name: second[name] for name in first}, "两轮原件、机构日收或发行人净值的对账结果不符")
    print(json.dumps({"scope": note["evidence_scope"], "raw_responses_checked": 10,
                      "NVDA_close_usd": second["nasdaq_history"]["close"], "SPY_nav_usd": second["spy_issuer_nav"]["nav"],
                      "policy_gate": "candidate_not_in_frozen_policy", "model_gate": "previous_market_date", "registration": False},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
