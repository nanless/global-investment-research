"""Match stock cards to dated, unadjusted prices, verified annual earnings and disclosure windows."""

from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path

if __package__:
    from . import equity_valuation_check
else:
    import equity_valuation_check


def read_inputs(root: Path, edition: str, cutoff: str):
    snapshot = equity_valuation_check.read_snapshot(root)
    limit = datetime.fromisoformat(cutoff)
    if datetime.fromisoformat(snapshot["captured_at"]) > limit:
        return {}, {}, ""
    prices = {r["key"]: r for r in equity_valuation_check.reviewed_rows(root, snapshot, as_of=limit)}
    report = json.loads((root / "equity/state/stock_challenger.json").read_bytes())
    begin, end = (datetime.fromisoformat(v) for v in report["disclosure_window"])
    if report["edition_id"] != edition or end > limit:
        return prices, {}, ""
    cst = timezone(timedelta(hours=8))
    window = f'{begin.astimezone(cst):%m-%d %H:%M} 至 {end.astimezone(cst):%m-%d %H:%M}（北京）'
    return prices, {r["key"]: r for r in report["stocks"]}, window


def apply(stocks, prices, assessments, window):
    for st in stocks:
        key = f'{st["market"]}:{st["code"]}'
        checked = prices.get(key)
        st.update(valuation="本交易日年度估值待核", pe_num=None, annual_source="", div_pct=None,
                  research_benchmark="", disclosure_window="", scenario_note="", issuer_quote_source="", price_note="")
        study = assessments.get(key)
        aligned = checked and checked["goal"] == st.get("price_updated_at") and checked["current"] is not None and st.get("price_num") is not None
        if not aligned:
            st["summary"] = "本交易日的价格和年度盈利尚未完成交叉核对。"
            continue
        raw_price = checked["current"]
        if abs(raw_price - st["price_num"]) > 0.00001:
            # A dividend can change the provider's back-adjusted historical candle.
            # A daily change needs a comparable unadjusted prior close as well.
            unit = {"CNY": "元", "HKD": "港元", "USD": "美元"}[checked["currency"]]
            chart_price = st["price_num"]
            st.update(price=f'{raw_price:,.2f} {unit}', price_num=raw_price,
                      price_source=f'腾讯与雅虎未复权收盘（同期K线 {chart_price:,.2f}）')
            lo, hi = st.get("anchor_low"), st.get("anchor_high")
            mid = (lo + hi) / 2 if lo and hi and lo > 0 and hi > 0 else None
            gap = round(100 * (raw_price / mid - 1), 1) if mid else None
            st["anchor_gap_pct"] = gap if gap is not None and -80 <= gap <= 250 else None
        if key == "us-stock:CCJ" and checked["goal"] == "2026-11-27":
            st["issuer_quote_source"] = "https://www.cameco.com/invest/stock-information/stock-quote-chart"
        if key == "a-share:000333" and checked["goal"] == "2026-11-30":
            prior = checked["yahoo_closes"].get("2026-11-27")
            if prior:
                st["price"] += "（行情除息参考口径）"
                st["price_note"] = (
                    f"11 月 30 日是美的集团 A 股除息日。11 月 27 日未复权收盘为 {prior:.2f} 元，"
                    f"直接比较两个收盘价，变动为 {(raw_price / prior - 1) * 100:+.2f}%。"
                    "行情涨跌幅使用按本次分红调整的参考价。"
                )
                st["issuer_quote_source"] = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1123/2026112301326_c.pdf"
        basis = checked["annual_eps"]
        pe = checked["fiscal_pe"]
        reason = checked["pe_status"]
        if pe is not None:
            approx = "约" if reason == "按股本调整估算" else ""
            st["valuation"] = f'年度静态市盈率 {approx}{pe:.2f} 倍'
            st["pe_num"] = round(pe, 6)
        else:
            st["valuation"] = "年度市盈率 · " + reason
        if basis:
            st["annual_source"] = basis["source_url"]
            st["valuation"] += " · 财年截至 " + basis["period_end"]
        if (key == "us-stock:AAPL" and basis and basis["period_end"] == "2026-09-26"
                and "25x–26x" in st["dossier"].get("bear_case", "")):
            eps = basis["value"]
            st["scenario_note"] = (
                f"原档案的 25–26 倍情景没有列出所用的未来盈利。若采用已披露的全年每股收益 {eps:.2f} 美元，"
                f"乘以 25 和 26 分别得到 {25 * eps:.2f} 和 {26 * eps:.2f} 美元，乘以 27 得到 {27 * eps:.2f} 美元。"
                "原档案列出的价格区间采用何种盈利假设仍待核实。"
            )
        st["summary"] = checked.get("filing_issue") or reason
        if study and study.get("price_day") == checked["goal"]:
            analysis = study["assessment"]
            st["summary"] = analysis["summary"]
            st["research_benchmark"] = study["benchmark"]
            st["disclosure_window"] = window
        # Carry the archive's placement warning alongside the current evidence.
        if st["color"] == "g" and "配售" in st["dossier"].get("action_etf", ""):
            st["summary"] += " 原档案另提示核查配售风险。"


def apply_distributions(stocks, matrix):
    pairs = {(market, row[field]): row for row in matrix
             for market, field in (("a-share", "a_code"), ("hk-stock", "h_code"))}
    for stock in stocks:
        stock.update(ah_pct=None, ah_quote_date="", div_label="", div_pct=None)
        pair = pairs.get((stock["market"], stock["code"]))
        if not pair:
            continue
        side = "a" if stock["market"] == "a-share" else "h"
        price_day = stock.get("price_updated_at")
        if pair.get("quote_date") and pair["quote_date"] == price_day:
            stock.update(ah_pct=pair["ah_premium_pct"], ah_quote_date=price_day)
        if not price_day or pair.get(side + "_quote_date", pair.get("quote_date")) != price_day:
            continue
        value = pair.get(f"{side}_div_pct")
        period = pair.get("dividend_period") or ""
        if (value is None or not period or not (pair.get("dividend_sources") or {}).get(side)
                or (side == "h" and pair.get("h_not_eligible"))):
            continue
        stock["div_label"] = f"税前分派率 {value:.2f}%（{period}）"
        # Only complete, comparable calendar years enter the annual yield filter.
        if re.fullmatch(r"(\d{4})-01-01 至 \1-12-31", period):
            stock["div_pct"] = value
