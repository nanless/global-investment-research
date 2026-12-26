"""Pure-stdlib Mainland China & Hong Kong verified HTTP-200 L1 official provider pack.

Covers 8 official zero-key CN/HK primary data domains with deterministic offline parsers
and hardened live fetchers routed through `gir_core.http_transport`:
  1. ChinaBond 9-family sovereign & credit yield curves (`POST yield.chinabond.com.cn/cbweb-mn/yc/searchYc`)
  2. HKEX Derivatives Daily Reports with `IV%` (`hsio`, `htio`, `hhio`, `cusf`)
  3. CFETS full money-market & FX suite (`FrrHis`, `ShiborHis`, `LprHis`, `CcprHisNew`, `RmbIdxHis`)
  4. SHFE / INE daily market quotes JSON & new-format registered warehouse receipts HTML
  5. SGE daily spot/deferred quotes & China's 14 official physical Gold ETF daily NAV table
  6. SSE ETF Options Put/Call Ratio (with mandatory `Referer: https://www.sse.com.cn/`)
  7. HKMA Open API extensions (EFBN yields, RMB liquidity facility, composite rate, FX reserves)
  8. Hong Kong C&SD (Census and Statistics Department) Open Data JSON
"""

from __future__ import annotations

import csv
from datetime import date
from html import unescape
from html.parser import HTMLParser
from io import StringIO
import json
import math
import re
from typing import Any, Sequence
from urllib.parse import urlencode

try:
    from ..gir_core import http_transport
    from .l1_registry import L1_OFFICIAL_TIER
except ImportError:  # pragma: no cover - script-dir import
    from gir_core import http_transport
    from providers.l1_registry import L1_OFFICIAL_TIER


# ---------------------------------------------------------------------------
# Endpoint & Universe Constants
# ---------------------------------------------------------------------------

CHINABOND_SEARCH_YC_URL = "https://yield.chinabond.com.cn/cbweb-mn/yc/searchYc"

# 9 official ChinaBond curve families (sovereign, policy bank, local govt, credit, bank T2, NCD)
CHINABOND_9_CURVES: dict[str, dict[str, str]] = {
    "CGB": {"ycDefId": "2c9081e50a2f9606010a3068cae70001", "name_zh": "中债国债收益率曲线"},
    "CDB": {"ycDefId": "2c9081e50a2f9606010a309f4af50111", "name_zh": "中债国开债收益率曲线"},
    "LGB": {"ycDefId": "2c9081e534d28b5a0134d2a1b43b0001", "name_zh": "中债地方政府债收益率曲线(AAA)"},
    "AAA_MTN": {"ycDefId": "2c9081e50a2f9606010a30a4c71d015b", "name_zh": "中债中短期票据收益率曲线(AAA)"},
    "AA_PLUS_MTN": {"ycDefId": "2c9081e50a2f9606010a30a4c71d015d", "name_zh": "中债中短期票据收益率曲线(AA+)"},
    "AA_MTN": {"ycDefId": "2c9081e50a2f9606010a30a4c71d015f", "name_zh": "中债中短期票据收益率曲线(AA)"},
    "COMM_BANK_T2_AAA": {"ycDefId": "2c9081e544c9e0b50144cb4d2b450012", "name_zh": "中债商业银行二级资本债收益率曲线(AAA-)"},
    "CORP_AAA": {"ycDefId": "2c9081e50a2f9606010a30a38b0a0142", "name_zh": "中债企业债收益率曲线(AAA)"},
    "NCD_AAA": {"ycDefId": "2c9081e54c518e44014c521c8a0f0009", "name_zh": "中债商业银行同业存单收益率曲线(AAA)"},
}

HKEX_DERIVATIVES_REPORT_URLS: dict[str, str] = {
    "hsio": "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hsio{yymmdd}.htm",
    "htio": "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/htio{yymmdd}.htm",
    "hhio": "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/hhio{yymmdd}.htm",
    "cusf": "https://www.hkex.com.hk/eng/stat/dmstat/dayrpt/cusf{yymmdd}.htm",
}

CFETS_ENDPOINTS: dict[str, str] = {
    "FrrHis": "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/FrrHis",
    "ShiborHis": "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-shibor/ShiborHis",
    "LprHis": "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-currency/LprHis",
    "CcprHisNew": "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-ccpr/CcprHisNew",
    "RmbIdxHis": "https://www.chinamoney.com.cn/ags/ms/cm-u-bk-fx/RmbIdxHis",
}

SHFE_DAILY_MARKET_URL = "https://www.shfe.com.cn/data/dailydata/kx/kx{yyyymmdd}.dat"
INE_DAILY_MARKET_URL = "https://www.ine.cn/data/dailydata/kx/kx{yyyymmdd}.dat"
SHFE_WAREHOUSE_HTML_URL = "https://www.shfe.com.cn/data/dailydata/{yyyymmdd}dailystock.dat"

SGE_DAILY_QUOTE_URL = "https://www.sge.com.cn/sjzx/mrhqsj"
SGE_GOLD_ETF_NAV_URL = "https://www.sge.com.cn/sjzx/hjetf"

# All 14 official Mainland China physical Gold ETFs tracked on SSE/SZSE/SGE
CHINA_14_GOLD_ETFS: dict[str, dict[str, str]] = {
    "518880": {"name": "华安黄金ETF", "exchange": "SSE", "fee_tier": "standard"},
    "159934": {"name": "易方达黄金ETF", "exchange": "SZSE", "fee_tier": "standard"},
    "159937": {"name": "博时黄金ETF", "exchange": "SZSE", "fee_tier": "standard"},
    "518800": {"name": "国泰黄金ETF", "exchange": "SSE", "fee_tier": "standard"},
    "518660": {"name": "工银黄金ETF", "exchange": "SSE", "fee_tier": "low_fee"},
    "518850": {"name": "华夏黄金ETF", "exchange": "SSE", "fee_tier": "low_fee"},
    "518600": {"name": "广发上海金ETF", "exchange": "SSE", "fee_tier": "shanghai_gold"},
    "518680": {"name": "富国上海金ETF", "exchange": "SSE", "fee_tier": "shanghai_gold"},
    "159812": {"name": "前海开源黄金ETF", "exchange": "SZSE", "fee_tier": "standard"},
    "518890": {"name": "中银上海金ETF", "exchange": "SSE", "fee_tier": "shanghai_gold"},
    "159830": {"name": "天弘上海金ETF", "exchange": "SZSE", "fee_tier": "shanghai_gold"},
    "159831": {"name": "嘉实上海金ETF", "exchange": "SZSE", "fee_tier": "shanghai_gold"},
    "159834": {"name": "南方上海金ETF", "exchange": "SZSE", "fee_tier": "shanghai_gold"},
    "518860": {"name": "建信上海金ETF", "exchange": "SSE", "fee_tier": "shanghai_gold"},
}

SSE_OPTION_DAILY_URL = (
    "https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ZQPZ_YSP_QQ_SJTJ_MRTJ_CX"
)
SSE_MANDATORY_REFERER = "https://www.sse.com.cn/"

HKMA_EXTENDED_URLS: dict[str, str] = {
    "efbn_yields": (
        "https://api.hkma.gov.hk/public/market-data-and-statistics/"
        "daily-monetary-statistics/efbn-indicative-price"
    ),
    "rmb_liquidity_facility": (
        "https://api.hkma.gov.hk/public/market-data-and-statistics/"
        "daily-monetary-statistics/daily-figures-rmb-liquidity"
    ),
    "composite_interest_rate": (
        "https://api.hkma.gov.hk/public/market-data-and-statistics/"
        "monthly-statistical-bulletin/er-ir/composite-interest-rate"
    ),
    "fx_reserves": (
        "https://api.hkma.gov.hk/public/market-data-and-statistics/"
        "monthly-statistical-bulletin/reserve/official-foreign-currency-reserve-assets"
    ),
}

HK_CSD_API_URL = "https://www.censtatd.gov.hk/api/get.php"


# ---------------------------------------------------------------------------
# Internal Helpers
# ---------------------------------------------------------------------------

def _decode_text(raw: bytes | str, fallback: str = "utf-8") -> str:
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8-sig", fallback, "gb18030", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    s = str(val).strip().replace(",", "").replace("%", "").replace("¥", "").replace("HK$", "")
    if not s or s.lower() in ("-", "--", "n/a", "na", "null", "none", "---"):
        return None
    try:
        f = float(s)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    return int(round(f)) if f is not None else None


class _HTMLTableExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._cur_row = []
        elif t in ("td", "th") and self._cur_row is not None:
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._cur_cell is not None and self._cur_row is not None:
            self._cur_row.append(" ".join(unescape("".join(self._cur_cell)).split()))
            self._cur_cell = None
        elif t == "tr" and self._cur_row is not None:
            if any(c for c in self._cur_row):
                self.rows.append(self._cur_row)
            self._cur_row = None

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)


def _norm_iso_date(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    m = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
        except ValueError:
            return None
    if len(s) >= 8 and s[:8].isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# 1. ChinaBond 9-Family Sovereign & Credit Yield Curves
# ---------------------------------------------------------------------------

def _normalize_tenor_key(raw_tenor: Any) -> str | None:
    s = str(raw_tenor or "").strip().upper().replace("年", "Y").replace("月", "M")
    if not s:
        return None
    m_y = re.fullmatch(r"(\d+(?:\.\d+)?)\s*Y?", s)
    if m_y:
        val = float(m_y.group(1))
        if abs(val - round(val)) < 1e-6:
            return f"{int(round(val))}Y"
        if abs(val - 0.25) < 0.02:
            return "3M"
        if abs(val - 0.5) < 0.02:
            return "6M"
        return f"{val:g}Y"
    m_m = re.fullmatch(r"(\d+)\s*M", s)
    if m_m:
        return f"{int(m_m.group(1))}M"
    return s


def parse_chinabond_yield_curves(payload: dict[str, Any] | list[Any] | bytes | str) -> dict[str, Any]:
    """Parse ChinaBond `searchYc` JSON/HTML response across up to 9 curve families."""
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        data: Any = json.loads(text) if text.startswith(("{", "[")) else text
    elif isinstance(payload, str):
        text = payload.strip()
        data = json.loads(text) if text.startswith(("{", "[")) else text
    else:
        data = payload

    curves: dict[str, dict[str, float]] = {}
    trade_date: str | None = None

    def _map_curve_code(name_or_id: str) -> str:
        s = name_or_id.strip()
        if s in CHINABOND_9_CURVES:
            return s
        for code, meta in CHINABOND_9_CURVES.items():
            if s == meta["ycDefId"] or meta["name_zh"] in s:
                return code
        if "国债" in s:
            return "CGB"
        if "国开" in s:
            return "CDB"
        if "地方" in s:
            return "LGB"
        if "二级资本" in s:
            return "COMM_BANK_T2_AAA"
        if "同业存单" in s:
            return "NCD_AAA"
        if "企业债" in s:
            return "CORP_AAA"
        if "AA+" in s:
            return "AA_PLUS_MTN"
        if "AA" in s and "AAA" not in s:
            return "AA_MTN"
        if "AAA" in s:
            return "AAA_MTN"
        return s or "UNKNOWN"

    if isinstance(data, dict):
        # Format A: {"trade_date": ..., "curves": {"CGB": {"1Y": 1.4, "10Y": 1.9}}}
        if isinstance(data.get("curves"), dict):
            trade_date = _norm_iso_date(data.get("trade_date") or data.get("workTime"))
            for k, pts in data["curves"].items():
                if not isinstance(pts, dict):
                    continue
                code = _map_curve_code(str(k))
                for tk, tv in pts.items():
                    t_norm = _normalize_tenor_key(tk)
                    v = _to_float(tv)
                    if t_norm and v is not None:
                        curves.setdefault(code, {})[t_norm] = round(v, 4)
        # Format B: ChinaBond searchYc JSON list under "data" or series array
        rows = data.get("data") or data.get("series") or data.get("list") or []
        if isinstance(rows, list):
            for item in rows:
                if not isinstance(item, dict):
                    continue
                trade_date = trade_date or _norm_iso_date(
                    item.get("workTime") or item.get("trade_date") or item.get("date")
                )
                code = _map_curve_code(
                    str(item.get("curve") or item.get("ycDefId") or item.get("name") or item.get("ycName") or "")
                )
                if isinstance(item.get("points"), list):
                    for pt in item["points"]:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            t_norm = _normalize_tenor_key(pt[0])
                            v = _to_float(pt[1])
                            if t_norm and v is not None:
                                curves.setdefault(code, {})[t_norm] = round(v, 4)
                else:
                    t_norm = _normalize_tenor_key(item.get("tenor") or item.get("standardTerm") or item.get("x"))
                    v = _to_float(item.get("yield") if item.get("yield") is not None else item.get("y"))
                    if t_norm and v is not None:
                        curves.setdefault(code, {})[t_norm] = round(v, 4)
    elif isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            trade_date = trade_date or _norm_iso_date(item.get("workTime") or item.get("date"))
            code = _map_curve_code(str(item.get("ycDefId") or item.get("ycName") or item.get("name") or ""))
            t_norm = _normalize_tenor_key(item.get("tenor") or item.get("standardTerm") or item.get("x"))
            v = _to_float(item.get("yield") if item.get("yield") is not None else item.get("y"))
            if t_norm and v is not None:
                curves.setdefault(code, {})[t_norm] = round(v, 4)
    elif isinstance(data, str):
        parser = _HTMLTableExtractor()
        parser.feed(data)
        if parser.rows:
            hdr = parser.rows[0]
            for row in parser.rows[1:]:
                if len(row) < 2:
                    continue
                t_norm = _normalize_tenor_key(row[0])
                if not t_norm:
                    continue
                for idx in range(1, min(len(hdr), len(row))):
                    v = _to_float(row[idx])
                    if v is not None:
                        code = _map_curve_code(hdr[idx])
                        curves.setdefault(code, {})[t_norm] = round(v, 4)

    if not curves:
        raise ValueError("ChinaBond yield curve payload yielded zero valid curve points")

    cgb = curves.get("CGB") or {}
    aa_plus = curves.get("AA_PLUS_MTN") or {}
    aaa_mtn = curves.get("AAA_MTN") or {}
    cgb_10_2_bps = (
        round((cgb["10Y"] - cgb["2Y"]) * 100.0, 2) if ("10Y" in cgb and "2Y" in cgb) else None
    )
    credit_aa_plus_3y_bps = (
        round((aa_plus["3Y"] - cgb["3Y"]) * 100.0, 2) if ("3Y" in aa_plus and "3Y" in cgb) else None
    )
    credit_aaa_3y_bps = (
        round((aaa_mtn["3Y"] - cgb["3Y"]) * 100.0, 2) if ("3Y" in aaa_mtn and "3Y" in cgb) else None
    )

    return {
        "source": "chinabond_9_yield_curves",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": trade_date,
        "curve_count": len(curves),
        "curves": curves,
        "spreads_bps": {
            "cgb_10y_minus_2y_bps": cgb_10_2_bps,
            "aaa_mtn_minus_cgb_3y_bps": credit_aaa_3y_bps,
            "aa_plus_mtn_minus_cgb_3y_bps": credit_aa_plus_3y_bps,
        },
    }


def fetch_chinabond_yield_curves(
    work_date: str,
    *,
    curve_keys: Sequence[str] = tuple(CHINABOND_9_CURVES.keys()),
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """POST to official ChinaBond `searchYc` endpoint for selected 9-family curves."""
    day = date.fromisoformat(work_date).isoformat()
    ids = [CHINABOND_9_CURVES[k]["ycDefId"] for k in curve_keys if k in CHINABOND_9_CURVES]
    if not ids:
        raise ValueError(f"No valid ChinaBond curve keys specified: {curve_keys!r}")
    body = urlencode(
        {
            "ycDefIds": ",".join(ids),
            "zxlx": "0",
            "wrjxCBFlag": "0",
            "workTime": day,
            "dxbj": "0",
            "qxId": "hzsylqx",
            "yqqxN": "N",
            "yqqxK": "K",
        }
    ).encode("utf-8")
    raw, receipt = http_transport.fetch_with_receipt(
        CHINABOND_SEARCH_YC_URL,
        method="POST",
        data=body,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": "https://yield.chinabond.com.cn/cbweb-mn/yield_main",
        },
        timeout=timeout,
    )
    parsed = parse_chinabond_yield_curves(raw)
    if not parsed["trade_date"]:
        parsed["trade_date"] = day
    return parsed, receipt


# ---------------------------------------------------------------------------
# 2. HKEX Derivatives Daily Reports with IV% (`hsio`, `htio`, `hhio`, `cusf`)
# ---------------------------------------------------------------------------

_HKEX_OPT_LINE_RE = re.compile(
    r"^\s*([A-Z]{3}-\d{2})\s+(\d+(?:\.\d+)?)\s+([CP])\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)"
)
_HKEX_FUT_LINE_RE = re.compile(
    r"^\s*([A-Z]{3}-\d{2})\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)\s+([\d,.-]+)\s+([+\-\d,.]+)\s+([\d,.-]+)\s+([\d,.-]+)"
)


def parse_hkex_derivatives_daily_report(
    payload: bytes | str,
    *,
    product: str = "hsio",
) -> dict[str, Any]:
    """Parse HKEX Derivatives Daily Report (`hsio`/`htio`/`hhio`/`cusf`) including `IV%` & PCR."""
    prod = str(product or "").strip().lower()
    if prod not in HKEX_DERIVATIVES_REPORT_URLS:
        raise ValueError(f"Unsupported HKEX derivatives product {product!r}; expected hsio/htio/hhio/cusf")

    text = _decode_text(payload, fallback="latin1")
    plain = unescape(re.sub(r"<[^>]+>", " ", text))
    m_date = re.search(r"(\d{4}-\d{2}-\d{2}|\d{1,2}\s+[A-Z]{3}\s+\d{4})", plain[:2000], re.IGNORECASE)
    trade_date = _norm_iso_date(m_date.group(1)) if m_date else None

    call_vol = 0
    put_vol = 0
    call_oi = 0
    put_oi = 0
    total_vol = 0
    total_oi = 0
    weighted_iv_num = 0.0
    weighted_iv_den = 0.0
    iv_samples: list[float] = []
    contracts: list[dict[str, Any]] = []

    is_futures = prod == "cusf"
    for line in plain.splitlines():
        s = line.strip()
        if not s:
            continue
        if not is_futures:
            m = _HKEX_OPT_LINE_RE.match(s)
            if not m:
                continue
            month, strike_s, cp, _open, _hi, _lo, settle_s, iv_s, vol_s, oi_s = m.groups()
            strike = _to_float(strike_s)
            settle = _to_float(settle_s)
            iv_pct = _to_float(iv_s)
            vol = _to_int(vol_s) or 0
            oi = _to_int(oi_s) or 0
            if iv_pct is not None and 0.0 < iv_pct < 300.0:
                iv_samples.append(iv_pct)
                weight = max(vol, oi, 1)
                weighted_iv_num += iv_pct * weight
                weighted_iv_den += weight
            if cp == "C":
                call_vol += vol
                call_oi += oi
            else:
                put_vol += vol
                put_oi += oi
            total_vol += vol
            total_oi += oi
            contracts.append({
                "month": month,
                "strike": strike,
                "type": cp,
                "settlement": settle,
                "iv_pct": iv_pct,
                "volume": vol,
                "open_interest": oi,
            })
        else:
            m = _HKEX_FUT_LINE_RE.match(s)
            if not m:
                continue
            month, _o, _h, _l, settle_s, chg_s, vol_s, oi_s = m.groups()
            settle = _to_float(settle_s)
            vol = _to_int(vol_s) or 0
            oi = _to_int(oi_s) or 0
            total_vol += vol
            total_oi += oi
            contracts.append({
                "month": month,
                "settlement": settle,
                "change": _to_float(chg_s),
                "volume": vol,
                "open_interest": oi,
            })

    if not contracts:
        raise ValueError(f"HKEX {prod} daily report yielded zero parseable contract rows")

    weighted_iv = round(weighted_iv_num / weighted_iv_den, 2) if weighted_iv_den > 0 else None
    vol_pcr = round(put_vol / call_vol, 4) if (not is_futures and call_vol > 0) else None
    oi_pcr = round(put_oi / call_oi, 4) if (not is_futures and call_oi > 0) else None

    return {
        "source": f"hkex_derivatives_{prod}",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "product": prod,
        "trade_date": trade_date,
        "contract_count": len(contracts),
        "total_volume": total_vol,
        "total_open_interest": total_oi,
        "weighted_iv_pct": weighted_iv,
        "median_iv_pct": round(sorted(iv_samples)[len(iv_samples) // 2], 2) if iv_samples else None,
        "volume_pcr": vol_pcr,
        "oi_pcr": oi_pcr,
        "contracts": contracts,
    }


def fetch_hkex_derivatives_daily_report(
    product: str,
    trade_date: str,
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    prod = str(product or "").strip().lower()
    if prod not in HKEX_DERIVATIVES_REPORT_URLS:
        raise ValueError(f"Unknown HKEX product {product!r}")
    day = date.fromisoformat(trade_date)
    url = HKEX_DERIVATIVES_REPORT_URLS[prod].format(yymmdd=day.strftime("%y%m%d"))
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout)
    parsed = parse_hkex_derivatives_daily_report(raw, product=prod)
    if not parsed["trade_date"]:
        parsed["trade_date"] = day.isoformat()
    return parsed, receipt


# ---------------------------------------------------------------------------
# 3. CFETS Full Money Market & FX Suite
# ---------------------------------------------------------------------------

def parse_cfets_series(
    payload: dict[str, Any] | bytes | str,
    *,
    endpoint_name: str,
) -> dict[str, Any]:
    """Parse CFETS JSON (`FrrHis`, `ShiborHis`, `LprHis`, `CcprHisNew`, `RmbIdxHis`)."""
    if endpoint_name not in CFETS_ENDPOINTS:
        raise ValueError(f"Unsupported CFETS endpoint {endpoint_name!r}; expected {sorted(CFETS_ENDPOINTS)}")
    if isinstance(payload, (bytes, bytearray, str)):
        parsed = json.loads(_decode_text(payload))
    else:
        parsed = payload
    if not isinstance(parsed, dict):
        raise ValueError(f"CFETS {endpoint_name} payload must be a JSON object")

    records = parsed.get("records") or (parsed.get("data") or {}).get("records") or []
    if not isinstance(records, list) or not records:
        raise ValueError(f"CFETS {endpoint_name} payload yielded zero records")

    rows: list[dict[str, Any]] = []
    for r in records:
        if not isinstance(r, dict):
            continue
        day = _norm_iso_date(
            r.get("showDateEN") or r.get("showDateCN") or r.get("date") or r.get("tradeDate")
        )
        if not day:
            continue
        metrics: dict[str, float] = {}
        for k, v in r.items():
            if k in ("showDateEN", "showDateCN", "date", "tradeDate", "values"):
                continue
            fv = _to_float(v)
            if fv is not None:
                metrics[k] = round(fv, 6)
        if isinstance(r.get("values"), list):
            for idx, v in enumerate(r["values"]):
                fv = _to_float(v)
                if fv is not None:
                    metrics[f"v{idx}"] = round(fv, 6)
        if metrics:
            rows.append({"date": day, "metrics": metrics})

    if not rows:
        raise ValueError(f"CFETS {endpoint_name} contained zero numeric observations")
    rows.sort(key=lambda x: x["date"])
    return {
        "source": f"cfets_{endpoint_name.lower()}",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "endpoint": endpoint_name,
        "observations": len(rows),
        "latest_date": rows[-1]["date"],
        "latest": rows[-1]["metrics"],
        "history": rows,
    }


def fetch_cfets_series(
    endpoint_name: str,
    *,
    page_size: int = 30,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    if endpoint_name not in CFETS_ENDPOINTS:
        raise ValueError(f"Unknown CFETS endpoint {endpoint_name!r}")
    url = f"{CFETS_ENDPOINTS[endpoint_name]}?{urlencode({'pageSize': str(page_size), 'pageNo': '1'})}"
    raw, receipt = http_transport.fetch_with_receipt(
        url,
        headers={"Referer": "https://www.chinamoney.com.cn/chinese/"},
        timeout=timeout,
    )
    return parse_cfets_series(raw, endpoint_name=endpoint_name), receipt


# ---------------------------------------------------------------------------
# 4. SHFE / INE Daily Market Quotes JSON & New Warehouse Receipt HTML
# ---------------------------------------------------------------------------

def parse_shfe_ine_market_json(
    payload: dict[str, Any] | bytes | str,
    *,
    exchange: str = "SHFE",
) -> dict[str, Any]:
    """Parse SHFE/INE `kx{yyyymmdd}.dat` JSON into main-contract quotes by product."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    if not isinstance(data, dict):
        raise ValueError("SHFE/INE market payload must be a JSON object")

    rows = data.get("o_curinstrument") or data.get("data") or []
    if not isinstance(rows, list):
        raise ValueError("SHFE/INE market payload missing o_curinstrument list")

    trade_date = _norm_iso_date(data.get("report_date") or data.get("trade_date"))
    by_product: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        prod = str(r.get("PRODUCTID") or r.get("product") or "").strip().split("_")[0].lower()
        dm = str(r.get("DELIVERYMONTH") or r.get("contract") or "").strip()
        if not prod or not dm or "小计" in dm or "总计" in dm:
            continue
        settle = _to_float(r.get("SETTLEMENTPRICE") or r.get("settlement"))
        close = _to_float(r.get("CLOSEPRICE") or r.get("close"))
        oi = _to_int(r.get("OPENINTEREST") or r.get("open_interest")) or 0
        vol = _to_int(r.get("VOLUME") or r.get("volume")) or 0
        px = settle if settle is not None else close
        if px is None or px <= 0:
            continue
        by_product.setdefault(prod, []).append({
            "contract": f"{prod}{dm}",
            "product": prod,
            "close": close,
            "settlement": settle,
            "price_used": px,
            "volume": vol,
            "open_interest": oi,
        })

    if not by_product:
        raise ValueError("SHFE/INE market JSON yielded zero valid contract rows")

    main_contracts: dict[str, dict[str, Any]] = {}
    for prod, items in by_product.items():
        items.sort(key=lambda x: (-x["open_interest"], -x["volume"], x["contract"]))
        main_contracts[prod] = items[0]

    return {
        "source": f"{exchange.lower()}_daily_market",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "exchange": exchange.upper(),
        "trade_date": trade_date,
        "product_count": len(main_contracts),
        "main_contracts": main_contracts,
    }


def parse_shfe_ine_warehouse_html(payload: bytes | str) -> dict[str, Any]:
    """Parse SHFE/INE new-format registered warehouse receipts HTML/JSON (gold/silver/copper/crude)."""
    text = _decode_text(payload).strip()
    by_commodity: dict[str, dict[str, Any]] = {}
    trade_date: str | None = None

    if text.startswith("{"):
        data = json.loads(text)
        trade_date = _norm_iso_date(data.get("report_date") or data.get("o_date"))
        for r in data.get("o_cursor") or []:
            if not isinstance(r, dict):
                continue
            name = str(r.get("VARNAME") or "").split("$$")[0].strip()
            wh = str(r.get("WHABBRNAME") or "")
            if "总计" not in wh and "合计" not in wh:
                continue
            warrant = _to_float(r.get("WRTWGHTS"))
            delta = _to_float(r.get("WRTCHANGE"))
            if name and warrant is not None:
                by_commodity[name] = {
                    "commodity": name,
                    "registered_warrant": round(warrant, 2),
                    "daily_change": round(delta, 2) if delta is not None else 0.0,
                }
    else:
        m_d = re.search(r"(\d{4}[-/年]\d{1,2}[-/月]\d{1,2})", text[:2000])
        if m_d:
            trade_date = _norm_iso_date(m_d.group(1).replace("年", "-").replace("月", "-"))
        parser = _HTMLTableExtractor()
        parser.feed(text)
        current_commodity = ""
        for row in parser.rows:
            if not row:
                continue
            joined = " ".join(row)
            if len(row) == 1 and any(k in joined for k in ("黄金", "白银", "铜", "铝", "原油", "Gold", "Silver", "Copper", "Crude")):
                current_commodity = row[0].strip()
                continue
            if len(row) >= 3 and ("合计" in row[0] or "总计" in row[0] or "Total" in row[0]):
                comm = current_commodity or row[0].replace("总计", "").replace("合计", "").strip()
                warrant = _to_float(row[1])
                delta = _to_float(row[2])
                if comm and warrant is not None:
                    by_commodity[comm] = {
                        "commodity": comm,
                        "registered_warrant": round(warrant, 2),
                        "daily_change": round(delta, 2) if delta is not None else 0.0,
                    }
            elif len(row) >= 3 and any(k in row[0] for k in ("黄金", "白银", "铜", "原油")):
                warrant = _to_float(row[1])
                delta = _to_float(row[2])
                if warrant is not None:
                    by_commodity[row[0].strip()] = {
                        "commodity": row[0].strip(),
                        "registered_warrant": round(warrant, 2),
                        "daily_change": round(delta, 2) if delta is not None else 0.0,
                    }

    if not by_commodity:
        raise ValueError("SHFE/INE warehouse receipt payload yielded zero commodity totals")

    return {
        "source": "shfe_ine_warehouse_receipts",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": trade_date,
        "commodity_count": len(by_commodity),
        "by_commodity": by_commodity,
    }


# ---------------------------------------------------------------------------
# 5. SGE Spot Quotes & China 14 Physical Gold ETFs Official Daily NAV Table
# ---------------------------------------------------------------------------

def parse_sge_spot_table(payload: bytes | str) -> dict[str, Any]:
    """Parse Shanghai Gold Exchange (SGE) official daily spot/deferred HTML/CSV table."""
    text = _decode_text(payload)
    parser = _HTMLTableExtractor()
    parser.feed(text)
    rows = parser.rows
    if not rows:
        rows = [[c.strip() for c in r] for r in csv.reader(StringIO(text)) if any(c.strip() for c in r)]

    by_contract: dict[str, dict[str, Any]] = {}
    for row in rows:
        if len(row) < 5:
            continue
        contract = row[0].strip()
        if not re.match(r"^(?:Au|Ag|Pt|mAu|iAu|NYAu)", contract, re.IGNORECASE):
            continue
        close_px = _to_float(row[4])
        if close_px is None:
            continue
        by_contract[contract] = {
            "contract": contract,
            "open": _to_float(row[1]),
            "high": _to_float(row[2]),
            "low": _to_float(row[3]),
            "close": round(close_px, 2),
            "weighted_avg": _to_float(row[5]) if len(row) > 5 else None,
            "volume_kg": _to_float(row[6]) if len(row) > 6 else None,
        }

    if not by_contract:
        raise ValueError("SGE spot payload yielded zero valid precious-metal contracts")

    return {
        "source": "sge_daily_spot",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "contract_count": len(by_contract),
        "by_contract": by_contract,
    }


def parse_china_14_gold_etfs_nav(
    payload: dict[str, Any] | list[dict[str, Any]] | bytes | str,
    *,
    au9999_cny_g: float | None = None,
) -> dict[str, Any]:
    """Parse official daily NAV table for China's 14 physical Gold ETFs + tonnage estimation."""
    records: list[dict[str, Any]] = []
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        payload = json.loads(text) if text.startswith(("{", "[")) else text
    elif isinstance(payload, str) and payload.strip().startswith(("{", "[")):
        payload = json.loads(payload)

    if isinstance(payload, dict):
        records = [r for r in (payload.get("data") or payload.get("etfs") or []) if isinstance(r, dict)]
    elif isinstance(payload, list):
        records = [r for r in payload if isinstance(r, dict)]
    elif isinstance(payload, str):
        parser = _HTMLTableExtractor()
        parser.feed(payload)
        for row in parser.rows:
            if len(row) >= 3 and re.fullmatch(r"\d{6}", row[0].strip()):
                records.append({
                    "code": row[0].strip(),
                    "name": row[1].strip(),
                    "nav": row[2],
                    "price": row[3] if len(row) > 3 else None,
                    "shares": row[4] if len(row) > 4 else None,
                    "nav_date": row[5] if len(row) > 5 else None,
                })

    by_code: dict[str, dict[str, Any]] = {}
    total_aum_cny_100m = 0.0
    for r in records:
        code = re.sub(r"\D", "", str(r.get("code") or ""))[-6:]
        if code not in CHINA_14_GOLD_ETFS:
            continue
        nav = _to_float(r.get("nav") or r.get("unit_nav"))
        if nav is None or nav <= 0:
            continue
        px = _to_float(r.get("price") or r.get("close"))
        shares = _to_float(r.get("shares"))
        prem_pct = round(((px / nav) - 1.0) * 100.0, 3) if (px is not None and px > 0) else None
        aum_100m = round((shares * nav) / 1e8, 2) if (shares is not None and shares > 0) else None
        if aum_100m is not None:
            total_aum_cny_100m += aum_100m
        by_code[code] = {
            "code": code,
            "name": CHINA_14_GOLD_ETFS[code]["name"],
            "exchange": CHINA_14_GOLD_ETFS[code]["exchange"],
            "fee_tier": CHINA_14_GOLD_ETFS[code]["fee_tier"],
            "nav": round(nav, 4),
            "price": round(px, 4) if px is not None else None,
            "premium_discount_pct": prem_pct,
            "shares": shares,
            "aum_cny_100m": aum_100m,
            "nav_date": _norm_iso_date(r.get("nav_date") or r.get("date")),
        }

    if not by_code:
        raise ValueError("China 14 Gold ETF NAV payload yielded zero recognized gold ETF rows")

    implied_tonnes: float | None = None
    if au9999_cny_g is not None and au9999_cny_g > 0 and total_aum_cny_100m > 0:
        # 100M CNY / (CNY/g) = 1e8 / au9999 grams = (1e8 / au9999) / 1e6 tonnes = 100 / au9999 tonnes
        implied_tonnes = round((total_aum_cny_100m * 100.0) / float(au9999_cny_g), 2)

    return {
        "source": "china_14_gold_etfs_nav",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "universe_size": len(CHINA_14_GOLD_ETFS),
        "covered_count": len(by_code),
        "missing_codes": [c for c in CHINA_14_GOLD_ETFS if c not in by_code],
        "total_aum_cny_100m": round(total_aum_cny_100m, 2) if total_aum_cny_100m > 0 else None,
        "implied_gold_tonnes": implied_tonnes,
        "by_code": by_code,
    }


# ---------------------------------------------------------------------------
# 6. SSE ETF Options Put/Call Ratio (Mandatory `Referer: https://www.sse.com.cn/`)
# ---------------------------------------------------------------------------

def parse_sse_etf_option_pcr(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse SSE ETF Option daily volume/OI stats (`510050`/`510300`/`510500`/`588000`) & PCR."""
    if isinstance(payload, (bytes, bytearray, str)):
        text = _decode_text(payload).strip()
        # Handle optional JSONP wrapper `jsonpCallback(...)`
        m_jp = re.match(r"^[A-Za-z0-9_]+\((.*)\)\s*;?$", text, re.DOTALL)
        if m_jp:
            text = m_jp.group(1)
        data = json.loads(text)
    else:
        data = payload
    if not isinstance(data, dict):
        raise ValueError("SSE ETF option payload must be a JSON object")

    rows = data.get("result") or (data.get("pageHelp") or {}).get("data") or []
    if not isinstance(rows, list) or not rows:
        raise ValueError("SSE ETF option payload yielded zero records")

    by_underlying: dict[str, dict[str, Any]] = {}
    trade_date: str | None = None
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = re.sub(r"\D", "", str(r.get("SECURITY_ID") or r.get("underlying") or ""))[-6:]
        if not code:
            continue
        td = _norm_iso_date(r.get("TRADE_DATE") or r.get("trade_date"))
        if td:
            trade_date = td
        c_vol = _to_int(r.get("CALL_VOLUME") or r.get("call_volume")) or 0
        p_vol = _to_int(r.get("PUT_VOLUME") or r.get("put_volume")) or 0
        c_oi = _to_int(r.get("CALL_POSITION") or r.get("call_oi")) or 0
        p_oi = _to_int(r.get("PUT_POSITION") or r.get("put_oi")) or 0
        vol_pcr = round(p_vol / c_vol, 4) if c_vol > 0 else None
        oi_pcr = round(p_oi / c_oi, 4) if c_oi > 0 else None
        if vol_pcr is None:
            regime = "unknown"
        elif vol_pcr >= 1.15:
            regime = "elevated_hedging_fear"
        elif vol_pcr <= 0.65:
            regime = "call_speculation_froth"
        else:
            regime = "balanced"
        by_underlying[code] = {
            "underlying_code": code,
            "name": str(r.get("SECURITY_ABBR") or r.get("name") or "").strip(),
            "call_volume": c_vol,
            "put_volume": p_vol,
            "call_oi": c_oi,
            "put_oi": p_oi,
            "volume_pcr": vol_pcr,
            "oi_pcr": oi_pcr,
            "sentiment_regime": regime,
        }

    if not by_underlying:
        raise ValueError("SSE ETF option payload contained zero recognized underlyings")

    return {
        "source": "sse_etf_option_pcr",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": trade_date,
        "underlying_count": len(by_underlying),
        "by_underlying": by_underlying,
    }


def fetch_sse_etf_option_pcr(
    trade_date: str | None = None,
    *,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    """Fetch SSE ETF Option daily stats with mandatory `Referer: https://www.sse.com.cn/`."""
    url = SSE_OPTION_DAILY_URL
    if trade_date:
        url = f"{url}&{urlencode({'TRADE_DATE': date.fromisoformat(trade_date).isoformat()})}"
    raw, receipt = http_transport.fetch_with_receipt(
        url,
        headers={
            "Referer": SSE_MANDATORY_REFERER,
            "Origin": "https://www.sse.com.cn",
        },
        timeout=timeout,
    )
    return parse_sse_etf_option_pcr(raw), receipt


# ---------------------------------------------------------------------------
# 7. HKMA Open API Extensions & 8. Hong Kong C&SD JSON
# ---------------------------------------------------------------------------

def parse_hkma_extended_records(
    payload: dict[str, Any] | bytes | str,
    *,
    dataset: str,
) -> dict[str, Any]:
    """Parse HKMA Open API extended monetary/FX-reserve JSON datasets."""
    if dataset not in HKMA_EXTENDED_URLS:
        raise ValueError(f"Unsupported HKMA extended dataset {dataset!r}")
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    recs = ((data.get("result") or {}).get("records") if isinstance(data, dict) else None) or []
    if not isinstance(recs, list) or not recs:
        raise ValueError(f"HKMA {dataset} payload yielded zero records")

    latest = recs[0] if isinstance(recs[0], dict) else {}
    as_of = str(latest.get("end_of_date") or latest.get("end_of_month") or "").strip() or None
    numeric_fields = {
        k: round(v, 4)
        for k, raw_v in latest.items()
        if k not in ("end_of_date", "end_of_month") and (v := _to_float(raw_v)) is not None
    }
    return {
        "source": f"hkma_{dataset}",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0 if "daily" in HKMA_EXTENDED_URLS[dataset] else 15,
        "dataset": dataset,
        "as_of": as_of,
        "records_count": len(recs),
        "latest_metrics": numeric_fields,
    }


def fetch_hkma_extended(
    dataset: str,
    *,
    pagesize: int = 15,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    if dataset not in HKMA_EXTENDED_URLS:
        raise ValueError(f"Unknown HKMA extended dataset {dataset!r}")
    url = f"{HKMA_EXTENDED_URLS[dataset]}?{urlencode({'pagesize': str(pagesize)})}"
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout)
    return parse_hkma_extended_records(raw, dataset=dataset), receipt


def parse_hk_csd_json(
    payload: dict[str, Any] | bytes | str,
    *,
    table_id: str | None = None,
) -> dict[str, Any]:
    """Parse Hong Kong Census & Statistics Department (C&SD) Open Data JSON."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    if not isinstance(data, dict):
        raise ValueError("HK C&SD payload must be a JSON object")

    rows = data.get("dataSet") or data.get("data") or []
    if not isinstance(rows, list) or not rows:
        raise ValueError("HK C&SD payload missing dataSet array")

    series: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        period = str(r.get("period") or r.get("timePeriod") or r.get("date") or "").strip()
        val = _to_float(r.get("figure") if r.get("figure") is not None else r.get("value"))
        if not period or val is None:
            continue
        series.append({
            "period": period,
            "value": round(val, 4),
            "freq": str(r.get("freq") or "").strip() or None,
            "sv": str(r.get("sv") or r.get("series") or "").strip() or None,
        })

    if not series:
        raise ValueError("HK C&SD payload yielded zero numeric observations")
    series.sort(key=lambda x: x["period"])
    return {
        "source": "hk_csd_open_data",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 20,
        "table_id": table_id or str(data.get("tableId") or ""),
        "observations": len(series),
        "latest": series[-1],
        "series": series,
    }


def fetch_hk_csd_dataset(
    table_id: str,
    *,
    lang: str = "en",
    period_from: str | None = None,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    params: dict[str, str] = {"id": str(table_id).strip(), "lang": lang, "full_series": "1"}
    if period_from:
        params["period_from"] = period_from
    url = f"{HK_CSD_API_URL}?{urlencode(params)}"
    raw, receipt = http_transport.fetch_with_receipt(url, timeout=timeout)
    return parse_hk_csd_json(raw, table_id=table_id), receipt


__all__ = [
    "CFETS_ENDPOINTS",
    "CHINABOND_9_CURVES",
    "CHINABOND_SEARCH_YC_URL",
    "CHINA_14_GOLD_ETFS",
    "HKEX_DERIVATIVES_REPORT_URLS",
    "HKMA_EXTENDED_URLS",
    "HK_CSD_API_URL",
    "INE_DAILY_MARKET_URL",
    "SGE_DAILY_QUOTE_URL",
    "SGE_GOLD_ETF_NAV_URL",
    "SHFE_DAILY_MARKET_URL",
    "SHFE_WAREHOUSE_HTML_URL",
    "SSE_MANDATORY_REFERER",
    "SSE_OPTION_DAILY_URL",
    "fetch_cfets_series",
    "fetch_chinabond_yield_curves",
    "fetch_hk_csd_dataset",
    "fetch_hkex_derivatives_daily_report",
    "fetch_hkma_extended",
    "fetch_sse_etf_option_pcr",
    "parse_cfets_series",
    "parse_china_14_gold_etfs_nav",
    "parse_chinabond_yield_curves",
    "parse_hk_csd_json",
    "parse_hkex_derivatives_daily_report",
    "parse_hkma_extended_records",
    "parse_sge_spot_table",
    "parse_shfe_ine_market_json",
    "parse_shfe_ine_warehouse_html",
    "parse_sse_etf_option_pcr",
]
