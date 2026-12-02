"""Comparable ETF prices, indicative values and previous NAVs for research and publication."""
from __future__ import annotations

from datetime import datetime
import math
import re

SSE_LOTS = "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/exchange/c/c_20260424_10816482.shtml"
HUABAO_INCOME = "https://www.fsfund.com/fund/511990/fundDetail.shtml"
HEALTH_TAX = "https://fgk.chinatax.gov.cn/zcfgk/c102416/c5202544/content.html"
SYNC = re.compile(r"(\d\d/\d\d) (\d\d:\d\d) 官收 ([\d.]+) 元，对比同刻参考净值（IOPV）([\d.]+) 元")
PREVIOUS = re.compile(r"(\d\d/\d\d) 官收 ([\d.]+) 元，对比 (\d\d/\d\d) 官净 ([\d.]+) 元差幅")
ONSHORE_LOTS = {"reverse_repo": ("511360", "511880"), "convertible_bonds": ("511180", "511380")}


def positive(value):
    return type(value) in (float, int) and math.isfinite(value) and value > 0


def dated_stamp(value):
    try:
        result = datetime.fromisoformat(str(value))
        return result if result.tzinfo is not None else None
    except ValueError:
        return None


def premium_observation(etf, day, cutoff=None):
    """Read an explicit same-instant observation or migrate a dated legacy catalogue assertion."""
    obs = etf.get("premium_observation") or etf.get("iopv_observation")
    if obs is None:
        note = str(etf.get("premium_note") or "")
        match = SYNC.search(note)
        if not match or not isinstance(day, str) or day != etf.get("updated_at"):
            return None
        mmdd, clock, price, value = match.groups()
        if day[5:].replace("-", "/") != mmdd:
            return None
        at = f"{day}T{clock}:00+08:00"
        try:
            price, value = float(price), float(value)
        except ValueError:
            return None
        obs = dict(close=price, iopv=value, observed_at=at, iopv_at=at,
                   source=f"当期基金目录 {etf.get('code', '')} 收盘及同刻参考净值记录",
                   source_kind="catalogue_observation", currency="CNY")
    if not isinstance(obs, dict):
        return None
    at = dated_stamp(obs.get("observed_at"))
    nav_at = dated_stamp(obs.get("iopv_at"))
    horizon = dated_stamp(cutoff) if cutoff else None
    received = dated_stamp(obs.get("received_at")) if "received_at" in obs else None
    if cutoff and (not horizon or not at or at > horizon or received and received > horizon):
        return None
    if "received_at" in obs and (not received or not at or received < at):
        return None
    if (not at or not nav_at or at != nav_at or at.date().isoformat() != day
            or not positive(obs.get("close")) or not positive(obs.get("iopv"))
            or not isinstance(obs.get("source"), str) or not obs["source"].strip() or not obs.get("currency")):
        return None
    return {**obs, "premium_pct": (obs["close"] / obs["iopv"] - 1) * 100}


def fund_view(row, day, cutoff=None):
    observation = premium_observation(row, day, cutoff)
    out = dict(row)
    if observation:
        out["premium_observation"] = observation
    match = PREVIOUS.search(str(row.get("premium_note") or ""))
    if not observation and match and match[1] != match[3]:
        price, nav = float(match[2]), float(match[4])
        if positive(nav) and positive(price):
            if row.get("code") == "511990":
                out["premium_note"] = (f"{match[1]} 收盘 {price:g} 元。管理人按百份公布已实现收益，"
                                       "该指标与场内每份成交价单位不同。当日同刻净值与折溢价待核。")
                original = f"{match[3]} 官方单位净值 {match[4]} 元"
                out["aum"] = str(row.get("aum") or "").replace(
                    original, f"{match[3]} 管理人公布每百份已实现收益 {match[4]} 元")
                out["income_reference"] = {"unit": "元/百份", "value": nav, "source_url": HUABAO_INCOME}
            else:
                note = str(row["premium_note"])
                risks = []
                if "暂停申购" in note:
                    risks.append("原刊记录暂停申购，最新开放状态以管理人公告为准。")
                if "拟议退市" in note:
                    risks.append("深市 LOF 场内退出规则仍属提案，须跟进正式规则与基金公告。")
                out["premium_note"] = (f"{match[1]} 收盘 {price:g} 元，相对 {match[3]} 公布净值 {nav:g} 元"
                                       f"变动 {(price/nav-1)*100:+.2f}%。当日同刻参考净值与折溢价待核。"
                                       + "".join(risks))
                out["prior_nav_comparison"] = {"price_day": match[1], "close": price, "nav_day": match[3], "nav": nav}
                out["prior_nav_change_pct"] = (price / nav - 1) * 100
                secondary = str(row.get("yield_or_pe") or "")
                if match[3] in secondary and "单位净值" in secondary and "溢价扩至" in secondary:
                    out["yield_or_pe"] = out["premium_note"]
            if out.get("premium_status") == "normal":
                out["premium_status"] = "watch"
    return out


def lot_text(code, quotes, day):
    q = quotes.get(code, {})
    if q.get("latest_date") != day or q.get("currency") != "CNY" or q.get("stale") is not False or not positive(q.get("latest_close")):
        return f"{code} 每手 100 份，单价与金额待核"
    price = q["latest_close"]
    return f"{code} 每手 100 份 × {price:g} 元 ≈ {100*price:,.2f} 元（{day} 收盘，未计费用）"


def health_deduction(*, income, annual_premium, eligible_months):
    """Withholding for self-purchased eligible health insurance after submitting the policy."""
    if income not in {"salary", "continuous_labor"} or not positive(annual_premium):
        return None
    if type(eligible_months) is not int or not 0 <= eligible_months <= 12:
        raise ValueError("可扣除月份须为 0 至 12")
    return min(annual_premium / 12, 200) * eligible_months


def _cross_day_channel_view(channel, fund, day):
    """Correct legacy LOF claims only when the ETF has an explicitly dated prior-NAV comparison."""
    basis = PREVIOUS.search(str(fund.get("premium_note") or ""))
    prior = fund.get("prior_nav_comparison") or {}
    if basis:
        prior = {"price_day":basis[1],"close":float(basis[2]),"nav_day":basis[3],"nav":float(basis[4])}
    if not prior or fund.get("updated_at") != day or prior["price_day"] == prior["nav_day"]:
        return channel
    close, nav = prior["close"], prior["nav"]
    if not positive(close) or not positive(nav):
        return channel
    closing_pct = f"{(close / nav - 1)*100:+.2f}%"
    def correct(value):
        if isinstance(value, dict):
            return {k: correct(v) for k,v in value.items()}
        if isinstance(value, list):
            return [correct(item) for item in value]
        if not isinstance(value, str):
            return value
        compared = closing_pct
        noon = re.search(r"11:30 午收 ([0-9.]+) 元", value)
        if noon and prior["nav_day"] in value:
            compared = f"{(float(noon[1]) / nav - 1)*100:+.2f}%"
        if compared not in value or "溢价" not in value:
            return value
        output = re.sub(r"(?:仍)?溢价(?:再扩至|扩至|高达)?\s*" + re.escape(compared),
                        f"跨日差幅 {compared}（同刻折溢价待核）", value)
        return re.sub(r"二级市场多付的 [0-9.]+% 溢价会直接变成永久亏损[！!]",
                      "持有人承担成交价偏离同刻净值的风险，跨日差幅不能确定实际损失。", output)
    return correct(channel)


def channels_view(catalog, etfs, manifest, day, cutoff=None):
    if not catalog:
        return catalog
    by_code = {r["code"]: r for r in etfs}
    quotes = {q["code"]: q for q in (manifest or {}).get("catalog", []) if q.get("id") == "etf_" + str(q.get("code"))}
    rows = []
    for item in catalog.get("channels", []):
        ch = dict(item)
        cid = ch.get("id")
        if cid in ONSHORE_LOTS:
            lots = "；".join(lot_text(code, quotes, day) for code in ONSHORE_LOTS[cid])
            entry = "逆回购 1,000 元起" if cid == "reverse_repo" else "普通证券账户可交易场内转债 ETF，个券准入另核"
            ch.update(min_threshold=f"{entry}。{lots}。场外基金起购金额以销售份额规则为准。",
                      short_threshold=entry+"；场内 ETF 按每手 100 份计价")
            if cid == "convertible_bonds":
                ch["how_to_buy_steps"] = [
                    {**step, "detail": step["detail"].replace("百元起T+0", "按每手100份计价，可当日回转")}
                    for step in ch.get("how_to_buy_steps", [])]
            ch["tax_sources"] = [*(ch.get("tax_sources") or []), {"label": "上交所竞价申报单位 3.3.8", "url": SSE_LOTS}]
        if cid == "tax_advantaged_accounts":
            full = health_deduction(income="salary", annual_premium=2400, eligible_months=12)
            december = health_deduction(income="salary", annual_premium=2400, eligible_months=0)
            eligibility = ("个人养老金按自然年实际缴费据实扣除，年度上限 12,000 元。"
                           "自行购买合规税优健康险的工资薪金或连续性劳务所得者，向扣缴单位交保单凭证后次月起按月扣除，"
                           f"每月最多 200 元，全年最多 {full:,.0f} 元。12 月首次交凭证，当年按此路径可扣 {december:g} 元。"
                           "经营所得者按实际经营所得申报方式和主管机关规定另核。")
            ch.update(beginner_one_liner=eligibility, today_alert=eligibility, short_threshold="个人养老金及税优健康险分别核算")
            ch["how_to_buy_steps"] = [
                {**step, "detail": eligibility if "健康险再抵" in step["detail"] else step["detail"]}
                for step in ch.get("how_to_buy_steps", [])]
            ch["rules_and_redlines"] = [eligibility if "2,400" in rule and "缴存" in rule else rule for rule in ch.get("rules_and_redlines", [])]
            ch["tax_sources"] = [*(ch.get("tax_sources") or []), {"label": "税优健康险扣除规则", "url": HEALTH_TAX}]
        if cid == "commodity_etfs":
            ch = _cross_day_channel_view(ch, by_code.get("161226", {}), day)
        rows.append(ch)
    comparisons = []
    for item in catalog.get("qdii_channel_comparison") or []:
        codes = re.findall(r"(?<!\d)\d{6}(?!\d)", str(item.get("on_exchange_code", "")))
        notes, values = [], []
        for code in dict.fromkeys(codes):
            record = by_code.get(code, {})
            obs = premium_observation(record, day, cutoff)
            if obs:
                values.append(obs["premium_pct"])
                notes.append(f"{code} {obs['observed_at'][:16].replace('T',' ')} 成交 {obs['close']:g} / "
                             f"同刻参考净值 {obs['iopv']:g}，折溢价 {obs['premium_pct']:+.2f}%（{obs['source']}）。")
            else:
                notes.append(f"{code} 当期同刻折溢价待核。")
        comparisons.append({**item, "on_exchange_premium_note": " ".join(notes) or "仅列场外份额，场内折溢价不适用。",
                            "on_exchange_premium_pct": values[0] if len(codes) == len(values) == 1 else None})
    return {**catalog, "channels": rows, "qdii_channel_comparison": comparisons}
