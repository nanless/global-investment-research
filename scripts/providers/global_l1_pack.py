"""Pure-stdlib Global (US/EU/Asia/Commodities/Geopolitics) verified HTTP-200 L1 official pack.

Zero third-party dependencies (100% Python 3.12+ stdlib including `.xlsx` ZIP/XML and
GDELT `.export.CSV.zip` parsers). Covers 12 official primary global data feeds:
  1. OFR Financial Stress Index (FSI) CSV + Short-Term Funding Monitor (STFM) Repo/MMF JSON
  2. NYFed Reference Rates full quantiles (`SOFR`, `EFFR`, `OBFR`, `BGCR`, `TGCR` + `p99-p50`)
  3. Japan MoF daily full-curve JGB CSV + JPX weekly investor-type `.xlsx` (stdlib ZIP/XML)
  4. Taiwan TWSE OpenAPI `BWIBBU_ALL` (PE/PB/Yield), `BFI82U` (3-inst flow), `T86` (stock flow)
  5. India NSDL daily FPI Equity & Debt net flow (compliant L1 substitute for L4-blocked NSE)
  6. LBMA London Vault Holdings `.xlsx` (23.7 KB stdlib ZIP/XML parser for gold & silver)
  7. US TreasuryDirect live auction results JSON + Treasury TIC `slt_table5.txt` foreign holdings
  8. Cleveland Fed Inflation Nowcasting JSON (CPI / Core CPI / PCE)
  9. OECD SDMX Composite Leading Indicators (CLI) JSON/CSV
 10. FINRA RegSHO daily short-sale volume pipe-delimited TXT
 11. IMF PortWatch global 24 maritime chokepoints satellite AIS JSON
 12. GDELT 2.0 15-minute static export ZIP (`lastupdate.txt` + tab-delimited `.export.CSV.zip`)
"""

from __future__ import annotations

import csv
from datetime import date
from html import unescape
from html.parser import HTMLParser
import io
from io import StringIO
import json
import math
import re
from typing import Any, Sequence
from urllib.parse import urlencode
import xml.etree.ElementTree as ET
import zipfile

try:
    from ..gir_core import http_transport
    from .l1_registry import L1_OFFICIAL_TIER
except ImportError:  # pragma: no cover - script-dir import
    from gir_core import http_transport
    from providers.l1_registry import L1_OFFICIAL_TIER


# ---------------------------------------------------------------------------
# Official Global Endpoint Constants
# ---------------------------------------------------------------------------

OFR_FSI_CSV_URL = "https://www.financialresearch.gov/financial-stress-index/data/fsi.csv"
OFR_STFM_API_URL = "https://data.financialresearch.gov/v1/series/timeseries"

NYFED_REFERENCE_RATES_URL = "https://markets.newyorkfed.org/api/rates/all/latest.json"
NYFED_SOFR_LAST_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/{n}.json"

JAPAN_MOF_JGB_CSV_URL = "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv"
JPX_WEEKLY_INVESTOR_BASE_URL = "https://www.jpx.co.jp/english/markets/statistics-equities/investor-type/index.html"

TWSE_BWIBBU_ALL_URL = "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL"
TWSE_BFI82U_URL = "https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"
TWSE_T86_URL = "https://www.twse.com.tw/rwd/zh/fund/T86?response=json&selectType=ALLBUT0999"

NSDL_FPI_DAILY_URL = "https://www.fpi.nsdl.co.in/web/Reports/Latest.aspx"
LBMA_VAULT_XLSX_URL = "https://www.lbma.org.uk/downloads/vault-data/lbma-vault-holdings.xlsx"

TREASURYDIRECT_AUCTIONS_URL = "https://www.treasurydirect.gov/TA_WS/securities/search"
TREASURY_TIC_TABLE5_URL = "https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/slt_table5.txt"

CLEVELAND_FED_NOWCAST_URL = "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting"
OECD_SDMX_CLI_URL = (
    "https://sdmx.oecd.org/public/rest/data/"
    "OECD.SDD.STES,DSD_STES@DF_CLI,4.1/USA+CHN+JPN+EA19+OECD.M.LI...AA...H"
)
FINRA_REGSHO_CNMS_URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{yyyymmdd}.txt"

IMF_PORTWATCH_AIS_URL = (
    "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/"
    "Daily_Chokepoints_Data/FeatureServer/0/query"
)
PORTWATCH_24_CHOKEPOINTS: tuple[str, ...] = (
    "Suez Canal", "Panama Canal", "Strait of Hormuz", "Bab el-Mandeb Strait",
    "Malacca Strait", "Bosporus Strait", "Gibraltar Strait", "Dover Strait",
    "Taiwan Strait", "Korea Strait", "Tsugaru Strait", "Lombok Strait",
    "Sunda Strait", "Makassar Strait", "Cape of Good Hope", "Torres Strait",
    "Luzon Strait", "Danish Straits", "Kerch Strait", "Otranto Strait",
    "Bering Strait", "Magellan Strait", "Yucatan Channel", "Windward Passage",
)

GDELT_V2_LASTUPDATE_URL = "http://data.gdeltproject.org/gdeltv2/lastupdate.txt"

_XLSX_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XLSX_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


# ---------------------------------------------------------------------------
# Internal Helpers & Pure-Stdlib XLSX Reader
# ---------------------------------------------------------------------------

def _decode_text(raw: bytes | str, fallback: str = "utf-8") -> str:
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8-sig", fallback, "cp1252", "shift_jis", "latin1"):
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
    s = str(val).strip().replace(",", "").replace("%", "").replace("$", "")
    if not s or s.lower() in ("-", "--", "n/a", "na", "null", "none", ".", "n.a."):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    try:
        f = float(s)
    except ValueError:
        return None
    if not math.isfinite(f):
        return None
    return -abs(f) if neg else f


def _to_int(val: Any) -> int | None:
    f = _to_float(val)
    return int(round(f)) if f is not None else None


def _norm_date(raw: Any) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    m_iso = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m_iso:
        try:
            return date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))).isoformat()
        except ValueError:
            return None
    if len(s) == 8 and s.isdigit():
        try:
            return date(int(s[:4]), int(s[4:6]), int(s[6:8])).isoformat()
        except ValueError:
            return None
    return None


def _col_letters_to_idx(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def read_xlsx_rows_stdlib(
    xlsx_bytes: bytes,
    *,
    sheet_hint: str | None = None,
) -> tuple[str, list[list[str]]]:
    """Generic pure-stdlib `.xlsx` ZIP/XML worksheet row reader with sparse cell support."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        names = set(zf.namelist())
        ns = {"m": _XLSX_MAIN_NS}
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall("m:si", ns):
                shared_strings.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))

        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_root:
                rid, tgt = rel.attrib.get("Id"), rel.attrib.get("Target")
                if rid and tgt:
                    rels_map[rid] = tgt

        chosen_name = "Sheet1"
        chosen_target = ""
        if "xl/workbook.xml" in names:
            wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
            sheets = wb_root.findall(".//m:sheet", ns)
            hint_low = (sheet_hint or "").strip().lower()
            for sh in sheets:
                sname = sh.attrib.get("name", "")
                rid = sh.attrib.get(f"{{{_XLSX_REL_NS}}}id", "")
                tgt = rels_map.get(rid, "").lstrip("/")
                if tgt and not tgt.startswith("xl/"):
                    tgt = f"xl/{tgt}"
                if not tgt or tgt not in names:
                    continue
                if not hint_low:
                    chosen_name, chosen_target = sname, tgt
                    break
                if sname.strip().lower() == hint_low or hint_low in sname.strip().lower():
                    chosen_name, chosen_target = sname, tgt
                    break
            if not chosen_target and sheets:
                sh0 = sheets[0]
                rid0 = sh0.attrib.get(f"{{{_XLSX_REL_NS}}}id", "")
                tgt0 = rels_map.get(rid0, "").lstrip("/")
                if tgt0 and not tgt0.startswith("xl/"):
                    tgt0 = f"xl/{tgt0}"
                if tgt0 in names:
                    chosen_name, chosen_target = sh0.attrib.get("name", "Sheet1"), tgt0

        if not chosen_target:
            sheet_candidates = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
            if not sheet_candidates:
                raise ValueError("XLSX archive contains no worksheet XML files")
            chosen_target = sheet_candidates[0]

        s_root = ET.fromstring(zf.read(chosen_target))
        rows: list[list[str]] = []
        for row_el in s_root.findall(".//m:sheetData/m:row", ns):
            row_map: dict[int, str] = {}
            max_col = -1
            seq = 0
            for c_el in row_el.findall("m:c", ns):
                ref = c_el.attrib.get("r", "")
                m_ref = _CELL_REF_RE.match(ref)
                if m_ref:
                    col_idx = _col_letters_to_idx(m_ref.group(1))
                    seq = col_idx + 1
                else:
                    col_idx = seq
                    seq += 1
                ctype = c_el.attrib.get("t", "")
                if ctype == "inlineStr":
                    txt = "".join(t.text or "" for t in c_el.findall(".//m:t", ns))
                else:
                    v_el = c_el.find("m:v", ns)
                    if v_el is None or v_el.text is None:
                        txt = ""
                    elif ctype == "s":
                        si_idx = int(v_el.text)
                        txt = shared_strings[si_idx] if 0 <= si_idx < len(shared_strings) else ""
                    else:
                        txt = v_el.text
                row_map[col_idx] = txt.strip()
                if col_idx > max_col:
                    max_col = col_idx
            if max_col >= 0:
                rows.append([row_map.get(i, "") for i in range(max_col + 1)])
        return chosen_name, rows


class _SimpleTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._r: list[str] | None = None
        self._c: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._r = []
        elif t in ("td", "th") and self._r is not None:
            self._c = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._c is not None and self._r is not None:
            self._r.append(" ".join(unescape("".join(self._c)).split()))
            self._c = None
        elif t == "tr" and self._r is not None:
            if any(self._r):
                self.rows.append(self._r)
            self._r = None

    def handle_data(self, data: str) -> None:
        if self._c is not None:
            self._c.append(data)


# ---------------------------------------------------------------------------
# 1. OFR Financial Stress Index CSV & STFM Repo/MMF JSON
# ---------------------------------------------------------------------------

def parse_ofr_fsi_csv(payload: bytes | str) -> dict[str, Any]:
    """Parse OFR Financial Stress Index (`fsi.csv`) composite & 5 sub-components."""
    text = _decode_text(payload)
    reader = csv.DictReader(StringIO(text))
    if not reader.fieldnames:
        raise ValueError("OFR FSI CSV missing header row")
    fields = {f.strip().lower(): f for f in reader.fieldnames if f}
    date_col = next((v for k, v in fields.items() if "date" in k), None)
    fsi_col = next((v for k, v in fields.items() if k in ("ofr fsi", "fsi")), None)
    if not date_col or not fsi_col:
        raise ValueError(f"OFR FSI CSV missing Date / OFR FSI columns: {reader.fieldnames}")

    history: list[dict[str, Any]] = []
    for row in reader:
        day = _norm_date(row.get(date_col))
        fsi = _to_float(row.get(fsi_col))
        if not day or fsi is None:
            continue
        sub = {
            k: round(v, 4)
            for k_low, col in fields.items()
            if col not in (date_col, fsi_col)
            and (k := re.sub(r"[^a-z0-9]+", "_", k_low).strip("_"))
            and (v := _to_float(row.get(col))) is not None
        }
        history.append({"date": day, "fsi": round(fsi, 4), "components": sub})

    if not history:
        raise ValueError("OFR FSI CSV yielded zero valid rows")
    history.sort(key=lambda x: x["date"])
    latest = history[-1]
    val = latest["fsi"]
    regime = "severe_stress" if val >= 3.0 else ("elevated_stress" if val >= 1.0 else ("calm" if val <= -1.0 else "neutral"))
    return {
        "source": "ofr_fsi",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 2,
        "observations": len(history),
        "latest_date": latest["date"],
        "latest_fsi": val,
        "components": latest["components"],
        "stress_regime": regime,
        "history": history[-30:],
    }


def parse_ofr_stfm_json(payload: list[Any] | dict[str, Any] | bytes | str, *, mnemonic: str = "REPO-TRI_AR_OO-P") -> dict[str, Any]:
    """Parse OFR Short-Term Funding Monitor (STFM) Repo/MMF JSON timeseries."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload

    rows = data if isinstance(data, list) else (data.get("data") or data.get("timeseries") or [])
    pts: list[tuple[str, float]] = []
    for item in rows:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            d, v = _norm_date(item[0]), _to_float(item[1])
        elif isinstance(item, dict):
            d = _norm_date(item.get("date") or item.get("observation_date"))
            v = _to_float(item.get("value"))
        else:
            continue
        if d and v is not None:
            pts.append((d, round(v, 6)))
    if not pts:
        raise ValueError(f"OFR STFM {mnemonic} yielded zero valid points")
    pts.sort(key=lambda x: x[0])
    return {
        "source": "ofr_stfm",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "mnemonic": mnemonic,
        "observations": len(pts),
        "latest": pts[-1],
        "points": pts[-60:],
    }


def fetch_ofr_fsi(*, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(OFR_FSI_CSV_URL, timeout=timeout)
    return parse_ofr_fsi_csv(raw), rec


def fetch_ofr_stfm(mnemonic: str, *, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    url = f"{OFR_STFM_API_URL}?{urlencode({'mnemonic': mnemonic})}"
    raw, rec = http_transport.fetch_with_receipt(url, timeout=timeout)
    return parse_ofr_stfm_json(raw, mnemonic=mnemonic), rec


# ---------------------------------------------------------------------------
# 2. NYFed Reference Rates Full Quantiles (`SOFR p99 - p50`)
# ---------------------------------------------------------------------------

def parse_nyfed_reference_rates_json(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse NYFed Reference Rates (`SOFR`/`EFFR`/`OBFR`/`BGCR`/`TGCR`) with `SOFR p99-p50`."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    rows = data.get("refRates") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("NYFed reference rates payload missing refRates list")

    by_type: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        rtype = str(r.get("type") or "").strip().upper()
        eff_date = _norm_date(r.get("effectiveDate"))
        rate = _to_float(r.get("percentRate"))
        if not rtype or not eff_date or rate is None:
            continue
        p1 = _to_float(r.get("percentPercentile1"))
        p25 = _to_float(r.get("percentPercentile25"))
        p75 = _to_float(r.get("percentPercentile75"))
        p99 = _to_float(r.get("percentPercentile99"))
        p99_p50_bps = round((p99 - rate) * 100.0, 2) if p99 is not None else None
        p99_p1_bps = round((p99 - p1) * 100.0, 2) if (p99 is not None and p1 is not None) else None
        rec = {
            "type": rtype,
            "effective_date": eff_date,
            "rate_pct": round(rate, 4),
            "volume_usd_b": _to_float(r.get("volumeInBillions")),
            "p1_pct": p1,
            "p25_pct": p25,
            "p75_pct": p75,
            "p99_pct": p99,
            "p99_minus_p50_bps": p99_p50_bps,
            "p99_minus_p1_bps": p99_p1_bps,
        }
        prev = by_type.get(rtype)
        if prev is None or eff_date >= prev["effective_date"]:
            by_type[rtype] = rec

    if not by_type:
        raise ValueError("NYFed reference rates payload yielded zero valid rate rows")

    sofr = by_type.get("SOFR") or {}
    sofr_tail_bps = sofr.get("p99_minus_p50_bps")
    funding_regime = (
        "acute_repo_tail_stress"
        if (sofr_tail_bps is not None and sofr_tail_bps >= 25.0)
        else ("elevated_quarter_end_dispersion" if (sofr_tail_bps is not None and sofr_tail_bps >= 10.0) else "normal_plumbing")
    )
    return {
        "source": "nyfed_reference_rates",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "rates": by_type,
        "sofr_p99_minus_p50_bps": sofr_tail_bps,
        "funding_plumbing_regime": funding_regime,
    }


def fetch_nyfed_reference_rates(*, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(NYFED_REFERENCE_RATES_URL, timeout=timeout)
    return parse_nyfed_reference_rates_json(raw), rec


# ---------------------------------------------------------------------------
# 3. Japan MoF Daily Full-Curve JGB CSV & JPX Weekly Investor-Type XLSX
# ---------------------------------------------------------------------------

def parse_japan_mof_jgb_csv(payload: bytes | str) -> dict[str, Any]:
    """Parse Japan MoF daily full-maturity JGB yield curve CSV (1Y..40Y)."""
    text = _decode_text(payload)
    lines = [ln for ln in text.splitlines() if ln.strip()]
    header_idx = next((i for i, ln in enumerate(lines[:10]) if "1Y" in ln and "10Y" in ln), None)
    if header_idx is None:
        raise ValueError("Japan MoF JGB CSV missing maturity header row (1Y..10Y)")

    reader = csv.reader(StringIO("\n".join(lines[header_idx:])))
    header = [c.strip() for c in next(reader)]
    history: list[dict[str, Any]] = []
    for row in reader:
        if len(row) < 2:
            continue
        day = _norm_date(row[0])
        if not day:
            continue
        curve = {
            header[i]: round(v, 4)
            for i in range(1, min(len(header), len(row)))
            if header[i] and (v := _to_float(row[i])) is not None
        }
        if curve:
            history.append({"date": day, "yields_pct": curve})

    if not history:
        raise ValueError("Japan MoF JGB CSV yielded zero valid rows")
    history.sort(key=lambda x: x["date"])
    latest = history[-1]
    y = latest["yields_pct"]
    return {
        "source": "japan_mof_jgb_curve",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "latest_date": latest["date"],
        "yields_pct": y,
        "slope_10y_2y_bps": round((y["10Y"] - y["2Y"]) * 100.0, 2) if ("10Y" in y and "2Y" in y) else None,
        "slope_30y_10y_bps": round((y["30Y"] - y["10Y"]) * 100.0, 2) if ("30Y" in y and "10Y" in y) else None,
        "observations": len(history),
    }


def parse_jpx_weekly_investor_xlsx(xlsx_bytes: bytes) -> dict[str, Any]:
    """Parse JPX weekly trading by investor type `.xlsx` (Foreigners/Individuals/Trusts) in stdlib."""
    sheet_name, rows = read_xlsx_rows_stdlib(xlsx_bytes)
    by_category: dict[str, dict[str, float]] = {}
    targets = {
        "foreigners": "foreigners",
        "individuals": "individuals",
        "trust banks": "trust_banks",
        "proprietary": "proprietary",
        "investment trusts": "investment_trusts",
        "business cos": "business_corps",
    }
    for row in rows:
        if len(row) < 4:
            continue
        label_low = row[0].strip().lower()
        matched_key = next((v for k, v in targets.items() if k in label_low), None)
        if not matched_key:
            continue
        nums = [v for cell in row[1:] if (v := _to_float(cell)) is not None]
        if len(nums) >= 3:
            sales, purchases, balance = nums[0], nums[1], nums[2]
        elif len(nums) == 2:
            sales, purchases, balance = nums[0], nums[1], round(nums[1] - nums[0], 2)
        else:
            continue
        by_category[matched_key] = {
            "sales": round(sales, 2),
            "purchases": round(purchases, 2),
            "net_balance": round(balance, 2),
        }

    if not by_category:
        raise ValueError("JPX weekly investor XLSX yielded zero recognized investor categories")
    return {
        "source": "jpx_weekly_investor_flow",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 5,
        "sheet_name": sheet_name,
        "by_category": by_category,
    }


# ---------------------------------------------------------------------------
# 4. Taiwan TWSE `BWIBBU_ALL`, `BFI82U`, `T86`
# ---------------------------------------------------------------------------

def parse_twse_bwibbu_all(payload: list[dict[str, Any]] | bytes | str) -> dict[str, Any]:
    """Parse TWSE `BWIBBU_ALL` (all-market stock PE, PB & Dividend Yield)."""
    if isinstance(payload, (bytes, bytearray, str)):
        rows = json.loads(_decode_text(payload))
    else:
        rows = payload
    if not isinstance(rows, list) or not rows:
        raise ValueError("TWSE BWIBBU_ALL payload must be a non-empty JSON list")

    by_code: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, dict):
            continue
        code = str(r.get("Code") or r.get("證券代號") or "").strip()
        if not code:
            continue
        by_code[code] = {
            "code": code,
            "name": str(r.get("Name") or r.get("證券名稱") or "").strip(),
            "pe_ratio": _to_float(r.get("PEratio") or r.get("本益比")),
            "dividend_yield_pct": _to_float(r.get("DividendYield") or r.get("殖利率(%)")),
            "pb_ratio": _to_float(r.get("PBratio") or r.get("股價淨值比")),
        }
    if not by_code:
        raise ValueError("TWSE BWIBBU_ALL yielded zero stock valuation records")
    return {
        "source": "twse_bwibbu_all",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "stock_count": len(by_code),
        "by_code": by_code,
    }


def parse_twse_bfi82u(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse TWSE `BFI82U` daily three institutional investors net buy/sell summary (TWD)."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("TWSE BFI82U payload missing data rows")

    by_inst: dict[str, dict[str, float]] = {}
    for r in rows:
        if not isinstance(r, list) or len(r) < 4:
            continue
        name = str(r[0]).strip()
        buy, sell, net = _to_float(r[1]), _to_float(r[2]), _to_float(r[3])
        if name and net is not None:
            by_inst[name] = {
                "buy_twd": round(buy, 2) if buy is not None else 0.0,
                "sell_twd": round(sell, 2) if sell is not None else 0.0,
                "net_twd": round(net, 2),
                "net_twd_100m": round(net / 1e8, 2),
            }
    if not by_inst:
        raise ValueError("TWSE BFI82U yielded zero institutional flow rows")
    return {
        "source": "twse_bfi82u",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": _norm_date(data.get("date")),
        "by_institution": by_inst,
    }


def parse_twse_t86(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse TWSE `T86` individual stock institutional net shares."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("TWSE T86 payload missing data rows")

    by_code: dict[str, dict[str, Any]] = {}
    for r in rows:
        if not isinstance(r, list) or len(r) < 5:
            continue
        code = str(r[0]).strip()
        if not code:
            continue
        foreign_net = _to_int(r[4])
        total_net = _to_int(r[-1])
        by_code[code] = {
            "code": code,
            "name": str(r[1]).strip(),
            "foreign_net_shares": foreign_net,
            "total_inst_net_shares": total_net,
        }
    if not by_code:
        raise ValueError("TWSE T86 yielded zero stock records")
    return {
        "source": "twse_t86",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": _norm_date(data.get("date")),
        "stock_count": len(by_code),
        "by_code": by_code,
    }


# ---------------------------------------------------------------------------
# 5. India NSDL Daily FPI Equity & Debt Net Flows
# ---------------------------------------------------------------------------

def parse_nsdl_fpi_daily(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse India NSDL official daily FPI Equity & Debt net investment (INR Crore / USD M)."""
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        data: Any = json.loads(text) if text.startswith(("{", "[")) else text
    elif isinstance(payload, str) and payload.strip().startswith(("{", "[")):
        data = json.loads(payload)
    else:
        data = payload

    equity_net_inr_cr: float | None = None
    debt_net_inr_cr: float | None = None
    equity_net_usd_m: float | None = None
    debt_net_usd_m: float | None = None
    trade_date: str | None = None

    if isinstance(data, dict):
        trade_date = _norm_date(data.get("date") or data.get("report_date"))
        equity_net_inr_cr = _to_float(data.get("equity_net_inr_crore"))
        debt_net_inr_cr = _to_float(data.get("debt_net_inr_crore"))
        equity_net_usd_m = _to_float(data.get("equity_net_usd_m"))
        debt_net_usd_m = _to_float(data.get("debt_net_usd_m"))
    elif isinstance(data, str):
        parser = _SimpleTableParser()
        parser.feed(data)
        for row in parser.rows:
            if len(row) < 3:
                continue
            row_low = " ".join(row).lower()
            if "equity" in row_low and "total" not in row_low and equity_net_inr_cr is None:
                nums = [v for c in row[1:] if (v := _to_float(c)) is not None]
                if nums:
                    equity_net_inr_cr = nums[-2] if len(nums) >= 2 else nums[-1]
                    equity_net_usd_m = nums[-1] if len(nums) >= 2 else None
            elif "debt" in row_low and "vrr" not in row_low and "far" not in row_low and debt_net_inr_cr is None:
                nums = [v for c in row[1:] if (v := _to_float(c)) is not None]
                if nums:
                    debt_net_inr_cr = nums[-2] if len(nums) >= 2 else nums[-1]
                    debt_net_usd_m = nums[-1] if len(nums) >= 2 else None
            m_d = re.search(r"(\d{4}-\d{2}-\d{2})", " ".join(row))
            if m_d and not trade_date:
                trade_date = m_d.group(1)

    if equity_net_inr_cr is None and debt_net_inr_cr is None:
        raise ValueError("NSDL FPI payload yielded neither Equity nor Debt net investment values")

    return {
        "source": "nsdl_fpi_daily",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "trade_date": trade_date,
        "equity_net_inr_crore": round(equity_net_inr_cr, 2) if equity_net_inr_cr is not None else None,
        "debt_net_inr_crore": round(debt_net_inr_cr, 2) if debt_net_inr_cr is not None else None,
        "equity_net_usd_m": round(equity_net_usd_m, 2) if equity_net_usd_m is not None else None,
        "debt_net_usd_m": round(debt_net_usd_m, 2) if debt_net_usd_m is not None else None,
        "total_net_inr_crore": round((equity_net_inr_cr or 0.0) + (debt_net_inr_cr or 0.0), 2),
    }


# ---------------------------------------------------------------------------
# 6. LBMA London Vault Holdings `.xlsx` (Pure-Stdlib Parser)
# ---------------------------------------------------------------------------

def parse_lbma_vault_xlsx(xlsx_bytes: bytes) -> dict[str, Any]:
    """Parse LBMA monthly London Vault Holdings `.xlsx` (gold & silver tonnes / troy oz)."""
    sheet_name, rows = read_xlsx_rows_stdlib(xlsx_bytes)
    header_idx: int | None = None
    for idx, row in enumerate(rows[:15]):
        low = " ".join(row).lower()
        if "gold" in low and ("silver" in low or "tonnes" in low or "oz" in low):
            header_idx = idx
            break
    if header_idx is None:
        raise ValueError("LBMA vault XLSX missing Gold/Silver header row")

    hdr = [c.lower() for c in rows[header_idx]]
    gold_col = next((i for i, h in enumerate(hdr) if "gold" in h), 1)
    silver_col = next((i for i, h in enumerate(hdr) if "silver" in h), 2)

    history: list[dict[str, Any]] = []
    for row in rows[header_idx + 1 :]:
        if len(row) <= gold_col:
            continue
        period = row[0].strip()
        gold_v = _to_float(row[gold_col])
        silver_v = _to_float(row[silver_col]) if silver_col < len(row) else None
        if not period or gold_v is None or gold_v <= 0:
            continue
        history.append({
            "period": period,
            "gold_tonnes": round(gold_v, 2),
            "silver_tonnes": round(silver_v, 2) if silver_v is not None else None,
        })

    if not history:
        raise ValueError("LBMA vault XLSX yielded zero monthly vault observations")
    latest = history[-1]
    mom_gold = round(latest["gold_tonnes"] - history[-2]["gold_tonnes"], 2) if len(history) >= 2 else None
    mom_silver = (
        round(latest["silver_tonnes"] - history[-2]["silver_tonnes"], 2)
        if (len(history) >= 2 and latest["silver_tonnes"] is not None and history[-2]["silver_tonnes"] is not None)
        else None
    )
    return {
        "source": "lbma_london_vault_holdings",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 7,
        "sheet_name": sheet_name,
        "observations": len(history),
        "latest_period": latest["period"],
        "latest_gold_tonnes": latest["gold_tonnes"],
        "latest_silver_tonnes": latest["silver_tonnes"],
        "gold_mom_delta_tonnes": mom_gold,
        "silver_mom_delta_tonnes": mom_silver,
        "history": history[-24:],
    }


# ---------------------------------------------------------------------------
# 7. TreasuryDirect Live Auctions JSON & TIC `slt_table5.txt`
# ---------------------------------------------------------------------------

def parse_treasurydirect_auctions_json(payload: list[dict[str, Any]] | bytes | str) -> dict[str, Any]:
    """Parse US TreasuryDirect live auction results JSON (BTC, high yield, indirect %)."""
    if isinstance(payload, (bytes, bytearray, str)):
        rows = json.loads(_decode_text(payload))
    else:
        rows = payload
    if not isinstance(rows, list) or not rows:
        raise ValueError("TreasuryDirect auctions payload must be a non-empty JSON list")

    auctions: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        issue_d = _norm_date(r.get("issueDate") or r.get("recordDate"))
        term = str(r.get("securityTerm") or "").strip()
        stype = str(r.get("securityType") or "").strip()
        hy = _to_float(r.get("highYield") or r.get("highDiscountRate"))
        btc = _to_float(r.get("bidToCoverRatio"))
        tot = _to_float(r.get("totalAccepted"))
        ind = _to_float(r.get("indirectBidderAccepted"))
        if not issue_d or hy is None:
            continue
        ind_pct = round((ind / tot) * 100.0, 2) if (ind is not None and tot and tot > 0) else None
        auctions.append({
            "cusip": str(r.get("cusip") or "").strip(),
            "issue_date": issue_d,
            "security_type": stype,
            "security_term": term,
            "high_yield_pct": round(hy, 4),
            "bid_to_cover": round(btc, 3) if btc is not None else None,
            "indirect_pct": ind_pct,
        })
    if not auctions:
        raise ValueError("TreasuryDirect auctions payload yielded zero completed auctions")
    auctions.sort(key=lambda x: x["issue_date"])
    return {
        "source": "treasurydirect_auctions",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "auction_count": len(auctions),
        "latest": auctions[-1],
        "auctions": auctions,
    }


def parse_treasury_tic_table5_txt(payload: bytes | str) -> dict[str, Any]:
    """Parse US Treasury TIC `slt_table5.txt` Major Foreign Holders of Treasury Securities (USD B)."""
    text = _decode_text(payload)
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    month_headers: list[str] = []
    by_country: dict[str, dict[str, Any]] = {}

    for ln in lines:
        if not month_headers and re.search(r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b", ln) and "Country" in ln:
            parts = re.split(r"\s{2,}|\t+", ln.strip())
            month_headers = [p.strip() for p in parts[1:] if p.strip()]
            continue
        parts = re.split(r"\s{2,}|\t+", ln.strip())
        if len(parts) < 3:
            continue
        country = parts[0].strip()
        if not country or country.lower().startswith(("country", "of which", "grand total", "note")):
            continue
        vals = [v for tok in parts[1:] if (v := _to_float(tok)) is not None]
        if not vals:
            continue
        latest_val = vals[0]
        prev_val = vals[1] if len(vals) >= 2 else None
        by_country[country] = {
            "country": country,
            "latest_usd_b": round(latest_val, 2),
            "prev_usd_b": round(prev_val, 2) if prev_val is not None else None,
            "mom_delta_usd_b": round(latest_val - prev_val, 2) if prev_val is not None else None,
        }

    if not by_country:
        raise ValueError("Treasury TIC slt_table5.txt yielded zero foreign holder rows")
    return {
        "source": "treasury_tic_table5",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 45,
        "month_headers": month_headers,
        "country_count": len(by_country),
        "by_country": by_country,
    }


# ---------------------------------------------------------------------------
# 8. Cleveland Fed Inflation Nowcast, 9. OECD SDMX CLI, 10. FINRA RegSHO
# ---------------------------------------------------------------------------

def parse_cleveland_fed_nowcast_json(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse Cleveland Fed Inflation Nowcasting JSON (CPI, Core CPI, PCE, Core PCE)."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    if not isinstance(data, dict):
        raise ValueError("Cleveland Fed nowcast payload must be a JSON object")

    metrics: dict[str, float] = {}
    src = data.get("nowcast") if isinstance(data.get("nowcast"), dict) else data
    for k in (
        "cpi_mom_pct", "core_cpi_mom_pct", "pce_mom_pct", "core_pce_mom_pct",
        "cpi_yoy_pct", "core_cpi_yoy_pct", "pce_yoy_pct", "core_pce_yoy_pct",
        "CPI", "Core CPI", "PCE", "Core PCE",
    ):
        if k in src:
            v = _to_float(src[k])
            if v is not None:
                norm_k = re.sub(r"[^a-z0-9]+", "_", k.lower()).strip("_")
                metrics[norm_k] = round(v, 3)

    if not metrics:
        raise ValueError("Cleveland Fed nowcast payload yielded zero inflation metrics")
    return {
        "source": "cleveland_fed_inflation_nowcast",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "as_of_date": _norm_date(data.get("updated") or data.get("as_of_date")),
        "metrics": metrics,
    }


def parse_oecd_sdmx_cli(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse OECD SDMX Composite Leading Indicators (CLI) in SDMX-CSV or SDMX-JSON."""
    if isinstance(payload, (bytes, bytearray)):
        text = _decode_text(payload).strip()
        data: Any = json.loads(text) if text.startswith("{") else text
    elif isinstance(payload, str):
        text = payload.strip()
        data = json.loads(text) if text.startswith("{") else text
    else:
        data = payload

    by_area: dict[str, list[tuple[str, float]]] = {}
    if isinstance(data, str):
        reader = csv.DictReader(StringIO(data))
        if reader.fieldnames:
            fields = {f.strip().upper(): f for f in reader.fieldnames if f}
            c_area = fields.get("REF_AREA") or fields.get("LOCATION")
            c_time = fields.get("TIME_PERIOD") or fields.get("TIME")
            c_val = fields.get("OBS_VALUE") or fields.get("VALUE")
            if c_area and c_time and c_val:
                for row in reader:
                    area = str(row.get(c_area) or "").strip().upper()
                    t = str(row.get(c_time) or "").strip()
                    v = _to_float(row.get(c_val))
                    if area and t and v is not None:
                        by_area.setdefault(area, []).append((t, round(v, 4)))
    elif isinstance(data, dict):
        root = data.get("data") if isinstance(data.get("data"), dict) else data
        datasets = root.get("dataSets") or []
        struct = (root.get("structures") or [root.get("structure")])[0] or {}
        dims = struct.get("dimensions") or {}
        obs_t = [
            str(v.get("id") or "")
            for v in ((dims.get("observation") or [{}])[0].get("values") or [])
            if isinstance(v, dict)
        ]
        series_dims = dims.get("series") or []
        area_vals = [
            str(v.get("id") or "")
            for v in (series_dims[0].get("values") or [] if series_dims else [])
            if isinstance(v, dict)
        ]
        if datasets and isinstance(datasets[0], dict):
            for skey, sbody in (datasets[0].get("series") or {}).items():
                a_idx = _to_int(str(skey).split(":")[0])
                area = area_vals[a_idx] if (a_idx is not None and 0 <= a_idx < len(area_vals)) else str(skey)
                for tidx_s, arr in (sbody.get("observations") or {}).items():
                    tidx = _to_int(tidx_s)
                    v = _to_float(arr[0] if isinstance(arr, list) and arr else arr)
                    if tidx is not None and 0 <= tidx < len(obs_t) and v is not None:
                        by_area.setdefault(area, []).append((obs_t[tidx], round(v, 4)))

    if not by_area:
        raise ValueError("OECD SDMX CLI payload yielded zero valid series")

    latest_by_area: dict[str, dict[str, Any]] = {}
    for area, pts in by_area.items():
        pts.sort(key=lambda x: x[0])
        val = pts[-1][1]
        mom = round(val - pts[-2][1], 4) if len(pts) >= 2 else None
        phase = (
            "expansion" if (val >= 100.0 and (mom or 0) >= 0)
            else ("slowdown" if val >= 100.0 else ("recovery" if (mom or 0) > 0 else "contraction"))
        )
        latest_by_area[area] = {"period": pts[-1][0], "cli": val, "mom_delta": mom, "cycle_phase": phase}

    return {
        "source": "oecd_sdmx_cli",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 10,
        "area_count": len(latest_by_area),
        "latest_by_area": latest_by_area,
    }


def parse_finra_regsho_daily_txt(
    payload: bytes | str,
    *,
    symbols: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Parse FINRA RegSHO daily pipe-delimited short-sale volume file."""
    text = _decode_text(payload)
    sym_filter = {s.strip().upper() for s in symbols} if symbols else None
    by_symbol: dict[str, dict[str, Any]] = {}
    trade_date: str | None = None

    for line in text.splitlines():
        s = line.strip()
        if not s or "|" not in s or s.lower().startswith("date|"):
            continue
        parts = s.split("|")
        if len(parts) < 5:
            continue
        day = _norm_date(parts[0])
        sym = parts[1].strip().upper()
        if sym_filter is not None and sym not in sym_filter:
            continue
        sh_vol = _to_int(parts[2])
        ex_vol = _to_int(parts[3]) or 0
        tot_vol = _to_int(parts[4])
        if not day or not sym or sh_vol is None or not tot_vol or tot_vol <= 0:
            continue
        trade_date = day
        by_symbol[sym] = {
            "symbol": sym,
            "date": day,
            "short_volume": sh_vol,
            "short_exempt_volume": ex_vol,
            "total_volume": tot_vol,
            "short_volume_ratio_pct": round((sh_vol / tot_vol) * 100.0, 2),
            "short_exempt_ratio_pct": round((ex_vol / tot_vol) * 100.0, 3),
        }

    if not by_symbol:
        raise ValueError("FINRA RegSHO payload yielded zero valid symbol rows")
    return {
        "source": "finra_regsho_daily",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 0,
        "trade_date": trade_date,
        "symbol_count": len(by_symbol),
        "by_symbol": by_symbol,
    }


# ---------------------------------------------------------------------------
# 11. IMF PortWatch 24 Maritime Chokepoints AIS & 12. GDELT 2.0 15m Export ZIP
# ---------------------------------------------------------------------------

def parse_imf_portwatch_ais_json(payload: dict[str, Any] | bytes | str) -> dict[str, Any]:
    """Parse IMF PortWatch ArcGIS FeatureServer JSON across global 24 maritime chokepoints."""
    if isinstance(payload, (bytes, bytearray, str)):
        data = json.loads(_decode_text(payload))
    else:
        data = payload
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list) or not features:
        raise ValueError("IMF PortWatch AIS payload missing features list")

    by_chokepoint: dict[str, list[dict[str, Any]]] = {}
    for feat in features:
        attrs = feat.get("attributes") if isinstance(feat, dict) else None
        if not isinstance(attrs, dict):
            continue
        name = str(attrs.get("portname") or attrs.get("chokepoint") or attrs.get("name") or "").strip()
        day = _norm_date(attrs.get("date"))
        n_total = _to_int(attrs.get("n_total"))
        n_tanker = _to_int(attrs.get("n_tanker"))
        n_container = _to_int(attrs.get("n_container"))
        cap = _to_float(attrs.get("capacity"))
        if not name or not day or n_total is None:
            continue
        by_chokepoint.setdefault(name, []).append({
            "date": day,
            "n_total": n_total,
            "n_tanker": n_tanker,
            "n_container": n_container,
            "capacity_mt": cap,
        })

    if not by_chokepoint:
        raise ValueError("IMF PortWatch AIS payload yielded zero valid chokepoint observations")

    summary: dict[str, dict[str, Any]] = {}
    for name, rows in by_chokepoint.items():
        rows.sort(key=lambda x: x["date"])
        latest = rows[-1]
        ma7 = round(sum(r["n_total"] for r in rows[-7:]) / min(7, len(rows)), 2)
        ma30 = round(sum(r["n_total"] for r in rows[-30:]) / min(30, len(rows)), 2)
        anomaly_pct = round(((ma7 / ma30) - 1.0) * 100.0, 2) if ma30 > 0 else None
        summary[name] = {
            **latest,
            "ma7_vessels": ma7,
            "ma30_vessels": ma30,
            "ma7_vs_ma30_pct": anomaly_pct,
            "disruption_alert": bool(anomaly_pct is not None and anomaly_pct <= -25.0),
        }

    return {
        "source": "imf_portwatch_ais_chokepoints",
        "tier": L1_OFFICIAL_TIER,
        "pit_lag_days": 1,
        "tracked_global_chokepoints": len(PORTWATCH_24_CHOKEPOINTS),
        "covered_count": len(summary),
        "by_chokepoint": summary,
    }


def parse_gdelt_lastupdate_txt(payload: bytes | str) -> dict[str, Any]:
    """Parse GDELT 2.0 `lastupdate.txt` into export / mentions / gkg ZIP URLs & hashes."""
    text = _decode_text(payload)
    entries: dict[str, dict[str, Any]] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        size_b, md5_hex, url = _to_int(parts[0]), parts[1].strip(), parts[2].strip()
        low = url.lower()
        kind = "export" if ".export.csv.zip" in low else ("mentions" if ".mentions.csv.zip" in low else ("gkg" if ".gkg.csv.zip" in low else "other"))
        entries[kind] = {"size_bytes": size_b, "md5": md5_hex, "url": url}
    if "export" not in entries:
        raise ValueError("GDELT lastupdate.txt missing .export.CSV.zip entry")
    return {"source": "gdelt_v2_lastupdate", "entries": entries}


def parse_gdelt_v2_export_zip(zip_bytes: bytes) -> dict[str, Any]:
    """Parse a GDELT 2.0 15-minute `.export.CSV.zip` archive in pure stdlib."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        csv_names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
        if not csv_names:
            raise ValueError("GDELT export ZIP contains no .CSV file")
        raw_csv = _decode_text(zf.read(csv_names[0]))

    total_events = 0
    material_conflict_events = 0
    goldstein_sum = 0.0
    goldstein_n = 0
    tone_sum = 0.0
    tone_n = 0
    country_counts: dict[str, int] = {}

    for line in raw_csv.splitlines():
        if not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) < 35:
            continue
        total_events += 1
        quad = cols[29].strip()
        if quad == "4":  # CAMEO QuadClass 4 = Material Conflict
            material_conflict_events += 1
        gs = _to_float(cols[30])
        if gs is not None:
            goldstein_sum += gs
            goldstein_n += 1
        tone = _to_float(cols[34])
        if tone is not None:
            tone_sum += tone
            tone_n += 1
        actor1_cc = cols[7].strip().upper()
        if actor1_cc:
            country_counts[actor1_cc] = country_counts.get(actor1_cc, 0) + 1

    if total_events == 0:
        raise ValueError("GDELT 2.0 export ZIP yielded zero valid tab-delimited event rows")

    conflict_ratio_pct = round((material_conflict_events / total_events) * 100.0, 2)
    top_countries = sorted(country_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    return {
        "source": "gdelt_v2_15m_export",
        "tier": "L2_geopolitical_event_stream",
        "pit_lag_days": 0,
        "event_count": total_events,
        "material_conflict_count": material_conflict_events,
        "material_conflict_ratio_pct": conflict_ratio_pct,
        "avg_goldstein_scale": round(goldstein_sum / goldstein_n, 3) if goldstein_n else None,
        "avg_tone": round(tone_sum / tone_n, 3) if tone_n else None,
        "top_actor1_countries": [{"code": k, "events": v} for k, v in top_countries],
    }


# ---------------------------------------------------------------------------
# Live Fetchers (All routed through `gir_core.http_transport`)
# ---------------------------------------------------------------------------

def fetch_japan_mof_jgb_curve(*, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(JAPAN_MOF_JGB_CSV_URL, timeout=timeout)
    return parse_japan_mof_jgb_csv(raw), rec


def fetch_twse_bwibbu_all(*, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(TWSE_BWIBBU_ALL_URL, timeout=timeout)
    return parse_twse_bwibbu_all(raw), rec


def fetch_twse_bfi82u(*, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(TWSE_BFI82U_URL, timeout=timeout)
    return parse_twse_bfi82u(raw), rec


def fetch_lbma_vault_holdings(*, timeout: int = 20) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(LBMA_VAULT_XLSX_URL, timeout=timeout)
    return parse_lbma_vault_xlsx(raw), rec


def fetch_treasurydirect_auctions(
    *,
    security_type: str = "Note",
    page_size: int = 20,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    qs = urlencode({"format": "json", "type": security_type, "pagesize": str(page_size)})
    raw, rec = http_transport.fetch_with_receipt(f"{TREASURYDIRECT_AUCTIONS_URL}?{qs}", timeout=timeout)
    return parse_treasurydirect_auctions_json(raw), rec


def fetch_treasury_tic_table5(*, timeout: int = 15) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    raw, rec = http_transport.fetch_with_receipt(TREASURY_TIC_TABLE5_URL, timeout=timeout)
    return parse_treasury_tic_table5_txt(raw), rec


def fetch_finra_regsho_daily(
    trade_date: str,
    *,
    symbols: Sequence[str] | None = None,
    timeout: int = 15,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    day = date.fromisoformat(trade_date)
    url = FINRA_REGSHO_CNMS_URL.format(yyyymmdd=day.strftime("%Y%m%d"))
    raw, rec = http_transport.fetch_with_receipt(url, timeout=timeout)
    return parse_finra_regsho_daily_txt(raw, symbols=symbols), rec


def fetch_imf_portwatch_ais(
    *,
    limit: int = 500,
    timeout: int = 20,
) -> tuple[dict[str, Any], http_transport.FetchReceipt]:
    qs = urlencode({
        "where": "1=1",
        "outFields": "portname,date,n_total,n_tanker,n_container,capacity",
        "orderByFields": "date DESC",
        "resultRecordCount": str(limit),
        "f": "json",
    })
    raw, rec = http_transport.fetch_with_receipt(f"{IMF_PORTWATCH_AIS_URL}?{qs}", timeout=timeout)
    return parse_imf_portwatch_ais_json(raw), rec


__all__ = [
    "CLEVELAND_FED_NOWCAST_URL",
    "FINRA_REGSHO_CNMS_URL",
    "GDELT_V2_LASTUPDATE_URL",
    "IMF_PORTWATCH_AIS_URL",
    "JAPAN_MOF_JGB_CSV_URL",
    "JPX_WEEKLY_INVESTOR_BASE_URL",
    "LBMA_VAULT_XLSX_URL",
    "NSDL_FPI_DAILY_URL",
    "NYFED_REFERENCE_RATES_URL",
    "NYFED_SOFR_LAST_URL",
    "OECD_SDMX_CLI_URL",
    "OFR_FSI_CSV_URL",
    "OFR_STFM_API_URL",
    "PORTWATCH_24_CHOKEPOINTS",
    "TREASURYDIRECT_AUCTIONS_URL",
    "TREASURY_TIC_TABLE5_URL",
    "TWSE_BFI82U_URL",
    "TWSE_BWIBBU_ALL_URL",
    "TWSE_T86_URL",
    "fetch_finra_regsho_daily",
    "fetch_imf_portwatch_ais",
    "fetch_japan_mof_jgb_curve",
    "fetch_lbma_vault_holdings",
    "fetch_nyfed_reference_rates",
    "fetch_ofr_fsi",
    "fetch_ofr_stfm",
    "fetch_treasury_tic_table5",
    "fetch_treasurydirect_auctions",
    "fetch_twse_bfi82u",
    "fetch_twse_bwibbu_all",
    "parse_cleveland_fed_nowcast_json",
    "parse_finra_regsho_daily_txt",
    "parse_gdelt_lastupdate_txt",
    "parse_gdelt_v2_export_zip",
    "parse_imf_portwatch_ais_json",
    "parse_japan_mof_jgb_csv",
    "parse_jpx_weekly_investor_xlsx",
    "parse_lbma_vault_xlsx",
    "parse_nsdl_fpi_daily",
    "parse_nyfed_reference_rates_json",
    "parse_oecd_sdmx_cli",
    "parse_ofr_fsi_csv",
    "parse_ofr_stfm_json",
    "parse_treasury_tic_table5_txt",
    "parse_treasurydirect_auctions_json",
    "parse_twse_bfi82u",
    "parse_twse_bwibbu_all",
    "parse_twse_t86",
    "read_xlsx_rows_stdlib",
]
