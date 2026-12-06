"""CFFEX official index-futures & treasury-futures institutional positioning XML adapter (zero-key)."""

from __future__ import annotations

from datetime import date
from typing import Any
from xml.etree import ElementTree as ET

from .http import FetchReceipt, fetch_bytes

CFFEX_RANK_URL = "http://www.cffex.com.cn/sj/ccpm/{ym}/{dd}/{product}_1.xml"
SUPPORTED_PRODUCTS: frozenset[str] = frozenset({"IF", "IH", "IC", "IM", "T", "TF", "TL", "TS"})


def _decode_xml(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_int(text: str | None) -> int:
    if not text:
        return 0
    cleaned = text.strip().replace(",", "")
    if not cleaned:
        return 0
    try:
        return int(round(float(cleaned)))
    except ValueError:
        return 0


def parse_cffex_member_xml(
    raw: bytes | str,
    product: str,
    *,
    include_members: bool = False,
) -> dict[str, Any]:
    """Parse CFFEX top-20 member long/short positioning XML into institutional net bias.

    CFFEX XML encodes `datatypeid`:
      - `"0"`: trading volume rank
      - `"1"`: long open-interest rank (`volume` = long OI, `varvolume` = daily change)
      - `"2"`: short open-interest rank (`volume` = short OI, `varvolume` = daily change)

    When `include_members=True`, also returns `<shortname>` per-member breakdown
    (`by_member`, `top_net_delta_buyers`, `top_net_delta_sellers`).
    """
    text = _decode_xml(raw)
    root = ET.fromstring(text)
    prod = product.strip().upper()
    by_contract: dict[str, dict[str, int]] = {}
    by_member: dict[str, dict[str, Any]] = {}
    trade_day: str | None = None

    for node in root.findall(".//data"):
        inst = (node.findtext("instrumentid") or "").strip().upper()
        if not inst or not inst.startswith(prod):
            continue
        suffix = inst[len(prod):]
        if not suffix or not suffix.isdigit():
            continue
        td_raw = (node.findtext("tradingday") or "").strip()
        if len(td_raw) == 8 and td_raw.isdigit():
            trade_day = f"{td_raw[:4]}-{td_raw[4:6]}-{td_raw[6:8]}"
        elif len(td_raw) >= 10 and td_raw[4:5] == "-" and td_raw[7:8] == "-":
            trade_day = td_raw[:10]
        dtype = (node.findtext("datatypeid") or "").strip()
        vol = _parse_int(node.findtext("volume"))
        chg = _parse_int(node.findtext("varvolume"))
        slot = by_contract.setdefault(
            inst,
            {"top20_long": 0, "top20_long_chg": 0, "top20_short": 0, "top20_short_chg": 0},
        )
        if dtype == "1":
            slot["top20_long"] += vol
            slot["top20_long_chg"] += chg
        elif dtype == "2":
            slot["top20_short"] += vol
            slot["top20_short_chg"] += chg

        if include_members and dtype in ("1", "2"):
            member_key = (node.findtext("shortname") or "").strip() or "UNKNOWN"
            mem = by_member.setdefault(
                member_key,
                {
                    "shortname": member_key,
                    "long_oi": 0,
                    "long_delta": 0,
                    "short_oi": 0,
                    "short_delta": 0,
                    "net_oi": 0,
                    "net_delta": 0,
                },
            )
            if dtype == "1":
                mem["long_oi"] += vol
                mem["long_delta"] += chg
            else:
                mem["short_oi"] += vol
                mem["short_delta"] += chg

    if not by_contract:
        raise ValueError(f"CFFEX XML contains no positioning entries for {product}")

    total_long = sum(v["top20_long"] for v in by_contract.values())
    total_short = sum(v["top20_short"] for v in by_contract.values())
    total_long_chg = sum(v["top20_long_chg"] for v in by_contract.values())
    total_short_chg = sum(v["top20_short_chg"] for v in by_contract.values())
    net_oi = total_long - total_short
    net_chg = total_long_chg - total_short_chg
    denom = total_long + total_short
    net_ratio_pct = round(100.0 * net_oi / denom, 2) if denom > 0 else 0.0

    result: dict[str, Any] = {
        "product": prod,
        "trade_date": trade_day,
        "contracts": sorted(by_contract),
        "top20_long": total_long,
        "top20_short": total_short,
        "top20_net": net_oi,
        "top20_net_change": net_chg,
        "net_ratio_pct": net_ratio_pct,
    }
    if include_members:
        members = list(by_member.values())
        for m_row in members:
            m_row["net_oi"] = m_row["long_oi"] - m_row["short_oi"]
            m_row["net_delta"] = m_row["long_delta"] - m_row["short_delta"]
        result["by_member"] = by_member
        result["top_net_delta_buyers"] = sorted(members, key=lambda r: r["net_delta"], reverse=True)[:5]
        result["top_net_delta_sellers"] = sorted(members, key=lambda r: r["net_delta"])[:5]
    return result


def fetch_cffex_positioning(
    product: str,
    trade_date: str,
    *,
    timeout: int = 20,
    include_members: bool = False,
) -> tuple[dict[str, Any], FetchReceipt]:
    prod = product.upper()
    if prod not in SUPPORTED_PRODUCTS:
        raise ValueError(f"Unsupported CFFEX product: {product!r}")
    day = date.fromisoformat(trade_date)
    url = CFFEX_RANK_URL.format(ym=day.strftime("%Y%m"), dd=day.strftime("%d"), product=prod)
    raw, receipt = fetch_bytes(url, headers={"Referer": "http://www.cffex.com.cn/"}, timeout=timeout)
    return parse_cffex_member_xml(raw, prod, include_members=include_members), receipt
