"""Dated observations shown on the equity market cards."""
from datetime import datetime
from pathlib import Path

if __package__:
    from . import edition_inventory
else:
    import edition_inventory


def fund_observations(root: Path, state: dict) -> dict:
    edition = edition_inventory.edition_name(state["edition_id"])
    folder = root / edition_inventory.DIR / edition
    if not (folder / "latest.json").is_file():
        return {}
    packet = edition_inventory.read_packet(folder)
    if datetime.fromisoformat(packet["captured_at"]) > datetime.fromisoformat(state["as_of_cst"]):
        return {}
    return {r["code"]: r for r in packet["rows"]}


def fund_comparison(row):
    if not row or not row.get("day") or row.get("currency") != "CNY":
        return "本期缺少可核对的人民币收盘与单位净值。"
    day = row["day"]
    close, nav = row.get("close"), row.get("nav")
    if close is None or row.get("quality") != "双渠道收盘相符":
        return f"{day} 收盘价待核，折溢价待核。"
    if row.get("last_nav_date") != day or not nav or row.get("deviation_pct") is None:
        return f"{day} 收盘 {close:g} 元，同日净值待核，折溢价待核。"
    spread = (close / nav - 1) * 100
    relation = f"折价 {abs(spread):.2f}%" if spread < 0 else f"溢价 {spread:.2f}%" if spread > 0 else "与净值相同"
    return f"{day} 收盘 {close:g} 元，同日净值 {nav:g} 元，{relation}。两地定价时刻可能不同。"


def market_breadth(observations, state, market):
    if not observations or any(observations.get(k) != state.get(k) for k in ("edition_id", "as_of_cst")):
        return "当期行业覆盖待核。"
    panel = observations.get("markets", {}).get(market, {})
    d = panel.get("dispersion") or {}
    covered, up = d.get("covered"), d.get("up")
    if (type(covered) is not int or type(up) is not int or covered < 1 or not 0 <= up <= covered
            or not panel.get("observation_date") or panel["observation_date"] != panel.get("expected_date")):
        return "当期行业覆盖待核。"
    series = {"a_share": "中证全指行业指数", "hk_stock": "恒生综合行业指数", "us_stock": "美国行业 ETF 的净值"}[market]
    return f'{panel["observation_date"]} · {series}，{covered} 个有可比数据，{up} 个上涨。'


def valuation_dates(row):
    forward, trailing = (row.get(k) or "日期待核" for k in ("pe_fwd_observation_date", "pe_ttm_observation_date"))
    return f"估值输入 {forward}" if forward == trailing else f"前瞻估值 {forward}、历史估值 {trailing}"


def vehicle_scope(code):
    mandates = {
        "513800": "日本东证 TOPIX", "159561": "德国 DAX", "159687": "富时亚太精选",
        "006105": "场外印度股票基金", "VXUS": "全球除美国股票", "VGK": "欧洲发达市场股票",
        "IEMG": "多国新兴市场股票",
    }
    return f"{code}（{mandates[code]}）" if code in mandates else code
