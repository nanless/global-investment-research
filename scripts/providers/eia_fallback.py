"""Zero-key EIA WPSR / FRED fallback & 520-day commodity archive stitcher (pure Python stdlib).

Bypasses EIA v2 API `DEMO_KEY` HTTP 429 failures via:
  1. FRED zero-key CSV spot oil/gas/copper/macro helpers (`DCOILWTICO`, `DCOILBRENTEU`,
     `DHHNGSP`, `PCOPPUSDM`, `DFII10`, `T10YIE`, `M2SL`, `CPIAUCSL`).
  2. EIA Weekly Petroleum Status Report (`WPSR`) static `.xls` URL constants & hardened
     pure-stdlib parser supporting OLE2/BIFF8 `.xls`, ZIP `.xlsx`, SpreadsheetML XML,
     unclosed HTML4/5 tables, and CSV/TSV text (accepting finite negative prices like
     WTI -$37.63), with graceful stale-preservation on transport failure and concurrent
     budgeted live fetching.
  3. Deterministic offline loader & OHLCV stitcher fusing the 520-day commodity CAS archive
     (`equity/state/non_equity_commodities/latest.json` + `institutions/*.json` +
     `retail/*.json`) with `equity/state/klines/core.json` (150-bar OHLCV), with optional
     strict `as_of_date` point-in-time truncation.

Strictly read-only on repository SSOT files; deterministic when `include_live_fetch=False`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import nullcontext
import csv
from datetime import date, datetime, timedelta
import gzip
from html.parser import HTMLParser
from io import BytesIO, StringIO
import json
import math
from pathlib import Path
import re
import struct
from typing import Any, Sequence
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from . import eia_weekly_inventory, fred
from .http import fetch_bytes

if __package__ and "." in __package__:
    from ..gir_core.cas import read_cas_json
    from ..gir_core.observations import (
        available_by,
        filter_shard_document_at_cutoff,
        shard_available_for_cutoff,
    )
else:  # script-dir top-level import
    from gir_core.cas import read_cas_json
    from gir_core.observations import (
        available_by,
        filter_shard_document_at_cutoff,
        shard_available_for_cutoff,
    )

try:
    from ..state_transaction import state_read_lock
except ImportError:  # pragma: no cover
    state_read_lock = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 1. Zero-Key FRED Commodity & Macro Catalog + EIA WPSR Static XLS Constants
# ---------------------------------------------------------------------------

FRED_COMMODITY_CATALOG: dict[str, dict[str, str]] = {
    "DCOILWTICO": {
        "alias": "eia_wti",
        "name": "Crude Oil Prices: West Texas Intermediate (WTI) - Cushing, OK",
        "unit": "USD/bbl",
        "frequency": "daily",
    },
    "DCOILBRENTEU": {
        "alias": "eia_brent",
        "name": "Crude Oil Prices: Brent - Europe",
        "unit": "USD/bbl",
        "frequency": "daily",
    },
    "DHHNGSP": {
        "alias": "eia_gas",
        "name": "Henry Hub Natural Gas Spot Price",
        "unit": "USD/MMBtu",
        "frequency": "daily",
    },
    "PCOPPUSDM": {
        "alias": "fred_copper",
        "name": "Global Price of Copper (IMF/FRED)",
        "unit": "USD/mt",
        "frequency": "monthly",
    },
    "DFII10": {
        "alias": "us10y_real",
        "name": "Market Yield on U.S. Treasury Securities at 10-Year Constant Maturity, Inflation-Indexed",
        "unit": "%",
        "frequency": "daily",
    },
    "T10YIE": {
        "alias": "us10y_breakeven",
        "name": "10-Year Breakeven Inflation Rate",
        "unit": "%",
        "frequency": "daily",
    },
    "M2SL": {
        "alias": "us_m2",
        "name": "M2 Money Stock",
        "unit": "USD_B",
        "frequency": "monthly",
    },
    "CPIAUCSL": {
        "alias": "us_cpi_u",
        "name": "Consumer Price Index for All Urban Consumers",
        "unit": "index",
        "frequency": "monthly",
    },
}

# Static EIA WPSR direct spreadsheet endpoints (zero API key, bypasses api.eia.gov DEMO_KEY 429)
EIA_WPSR_STATIC_URLS: dict[str, dict[str, str]] = {
    "crude_commercial": {
        "series_code": "WCESTUS1",
        "name": "US Commercial Crude Oil Stocks (Excl. SPR)",
        "unit": "thousand_bbl",
        "url": "https://www.eia.gov/dnav/pet/hist_xls/WCESTUS1w.xls",
    },
    "distillate_stocks": {
        "series_code": "WDISTUS1",
        "name": "US Ending Stocks of Distillate Fuel Oil",
        "unit": "thousand_bbl",
        "url": "https://www.eia.gov/dnav/pet/hist_xls/WDISTUS1w.xls",
    },
    "spr_stocks": {
        "series_code": "WCSSTUS1",
        "name": "US Ending Stocks of Crude Oil in Strategic Petroleum Reserve (SPR)",
        "unit": "thousand_bbl",
        "url": "https://www.eia.gov/dnav/pet/hist_xls/WCSSTUS1w.xls",
    },
    "refinery_utilization": {
        "series_code": "WPULEUS3",
        "name": "US Percent Utilization of Refinery Operable Capacity",
        "unit": "pct",
        "url": "https://www.eia.gov/dnav/pet/hist_xls/WPULEUS3w.xls",
    },
}

CME_COMEX_VAULT_URLS: dict[str, str] = {
    "gold_stocks": "https://www.cmegroup.com/delivery_reports/Gold_Stocks.xls",
    "silver_stocks": "https://www.cmegroup.com/delivery_reports/Silver_Stocks.xls",
}

BENCHMARK_17_IDS: tuple[str, ...] = (
    "cmd_XAU",
    "cmd_GC",
    "cmd_AU0",
    "cmd_Au9999",
    "cmd_AuTD",
    "cmd_XAG",
    "cmd_SI",
    "cmd_AG0",
    "cmd_AgTD",
    "cmd_XPT",
    "cmd_HG",
    "cmd_CU0",
    "cmd_OIL",
    "cmd_CL",
    "cmd_SC0",
    "cmd_NG",
    "dce_meal",
)

_EXCEL_EPOCH = date(1899, 12, 30)
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"

_DATE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^(\d{4})-(\d{2})-(\d{2})$"), "ymd"),
    (re.compile(r"^(\d{4})/(\d{1,2})/(\d{1,2})$"), "ymd"),
    (re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})$"), "mdy"),
    (re.compile(r"^([A-Za-z]{3})\s+(\d{1,2}),\s*(\d{4})$"), "mon_dy"),
    (re.compile(r"^(\d{1,2})-([A-Za-z]{3})-(\d{2,4})$"), "d_mon_y"),
)
_MONTH_MAP: dict[str, int] = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


# ---------------------------------------------------------------------------
# 2. Pure-Stdlib XLS / XLSX / XML / HTML / CSV Parsing Helpers
# ---------------------------------------------------------------------------

def _excel_serial_to_iso(serial: float) -> str | None:
    """Convert Excel 1900-system serial date (~1970..2050) to ISO YYYY-MM-DD."""
    if not math.isfinite(serial):
        return None
    days = int(math.floor(serial + 1e-9))
    if days < 25569 or days > 55000:
        return None
    try:
        return (_EXCEL_EPOCH + timedelta(days=days)).isoformat()
    except OverflowError:
        return None


def _parse_any_date(raw: Any) -> str | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return _excel_serial_to_iso(float(raw))
    if not isinstance(raw, str):
        return None
    s = raw.strip().strip('"').strip("'")
    if not s:
        return None
    if len(s) >= 10 and s[4:5] == "-" and s[7:8] == "-":
        try:
            return date.fromisoformat(s[:10]).isoformat()
        except ValueError:
            pass
    if re.fullmatch(r"\d{5}(?:\.\d+)?", s):
        return _excel_serial_to_iso(float(s))
    for pat, kind in _DATE_PATTERNS:
        m = pat.match(s)
        if not m:
            continue
        try:
            if kind == "ymd":
                return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
            if kind == "mdy":
                return date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat()
            if kind == "mon_dy":
                mo = _MONTH_MAP.get(m.group(1).lower())
                if mo:
                    return date(int(m.group(3)), mo, int(m.group(2))).isoformat()
            if kind == "d_mon_y":
                mo = _MONTH_MAP.get(m.group(2).lower())
                yr = int(m.group(3))
                if yr < 100:
                    yr += 1900 if yr >= 70 else 2000
                if mo:
                    return date(yr, mo, int(m.group(1))).isoformat()
        except ValueError:
            continue
    return None


def _safe_float(raw: Any) -> float | None:
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return v if math.isfinite(v) else None
    if isinstance(raw, str):
        s = raw.strip().replace(",", "").replace("$", "").rstrip("%")
        if not s or s in (".", "-", "--", "NA", "N/A", "null", "None"):
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def _sanitize_stale_points(
    points: Sequence[Sequence[Any]] | None,
) -> list[tuple[str, float]]:
    """Safely sanitize stale/cached `(date, value)` sequences (never crashes on None/NaN)."""
    cleaned: dict[str, float] = {}
    for row in points or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        d_iso = _parse_any_date(str(row[0]))
        v = _safe_float(row[1])
        if d_iso is not None and v is not None and math.isfinite(v):
            cleaned[d_iso] = v
    return sorted(cleaned.items())


def _decode_rk(rk_val: int) -> float:
    """Decode BIFF8 32-bit compressed RK numeric field."""
    div100 = bool(rk_val & 0x01)
    is_int = bool(rk_val & 0x02)
    if is_int:
        val = float(struct.unpack("<i", struct.pack("<I", rk_val))[0] >> 2)
    else:
        raw_ieee = struct.pack("<II", 0, rk_val & 0xFFFFFFFC)
        val = struct.unpack("<d", raw_ieee)[0]
    return val / 100.0 if div100 else val


def _extract_ole2_workbook_stream(raw: bytes) -> bytes | None:
    """Hardened pure-Python OLE2 Compound File extractor for BIFF8 `Workbook`/`Book` stream."""
    if len(raw) < 512 or not raw.startswith(_OLE2_MAGIC):
        return None
    try:
        sec_shift = struct.unpack_from("<H", raw, 30)[0]
        if sec_shift not in (9, 12):
            return None
        sec_size = 1 << sec_shift
        total_sectors = len(raw) // sec_size
        max_fat_entries = total_sectors + 4096

        first_dir_sec = struct.unpack_from("<i", raw, 48)[0]
        mini_cutoff = struct.unpack_from("<I", raw, 56)[0]
        first_difat_sec = struct.unpack_from("<i", raw, 68)[0]
        num_difat_sec = struct.unpack_from("<I", raw, 72)[0]
        difat = list(struct.unpack_from("<109i", raw, 76))

        def _sec_bytes(sec_id: int) -> bytes:
            if sec_id < 0:
                return b""
            off = (sec_id + 1) * sec_size
            if off < 0 or off + sec_size > len(raw):
                return b""
            return raw[off : off + sec_size]

        # Traverse extra DIFAT chain with explicit cycle detection
        cur_difat = first_difat_sec
        visited_difat: set[int] = set()
        for _ in range(min(num_difat_sec, 64)):
            if cur_difat < 0 or cur_difat in visited_difat:
                break
            visited_difat.add(cur_difat)
            chunk = _sec_bytes(cur_difat)
            if len(chunk) < sec_size:
                break
            n_entries = (sec_size // 4) - 1
            difat.extend(struct.unpack_from(f"<{n_entries}i", chunk, 0))
            cur_difat = struct.unpack_from("<i", chunk, sec_size - 4)[0]

        fat: list[int] = []
        entries_per_sec = sec_size // 4
        for fsec in difat:
            if fsec < 0:
                continue
            if len(fat) >= max_fat_entries:
                break
            chunk = _sec_bytes(fsec)
            if len(chunk) < sec_size:
                continue
            fat.extend(struct.unpack_from(f"<{entries_per_sec}i", chunk, 0))
        if len(fat) > max_fat_entries:
            fat = fat[:max_fat_entries]

        def _read_chain(start_sec: int, max_len: int | None = None) -> bytes:
            out = bytearray()
            sec = start_sec
            seen: set[int] = set()
            while 0 <= sec < len(fat) and sec not in seen:
                seen.add(sec)
                chunk = _sec_bytes(sec)
                if not chunk:
                    break
                out.extend(chunk)
                if max_len is not None and len(out) >= max_len:
                    break
                nxt = fat[sec]
                if nxt < 0:
                    break
                sec = nxt
            return bytes(out[:max_len] if max_len is not None else out)

        dir_bytes = _read_chain(first_dir_sec)
        for off in range(0, len(dir_bytes) - 127, 128):
            entry = dir_bytes[off : off + 128]
            name_len = struct.unpack_from("<H", entry, 64)[0]
            if name_len < 2 or name_len > 64:
                continue
            name = entry[: name_len - 2].decode("utf-16-le", errors="ignore").strip("\x00")
            if name.lower() in ("workbook", "book"):
                start_sec = struct.unpack_from("<i", entry, 116)[0]
                stream_sz = struct.unpack_from("<I", entry, 120)[0]
                if stream_sz >= mini_cutoff and 0 <= start_sec < len(fat) and stream_sz <= len(raw):
                    return _read_chain(start_sec, stream_sz)
    except (struct.error, IndexError, ValueError):
        return None
    return None


def _parse_biff8_stream(stream: bytes) -> list[tuple[str, float]]:
    """Scan BIFF8 records across sheets and extract `(date_iso, finite_value)` pairs."""
    sheets: list[dict[int, dict[int, float]]] = []
    cur_sheet: dict[int, dict[int, float]] | None = None
    pos = 0
    n = len(stream)
    while pos + 4 <= n:
        rec_id, rec_len = struct.unpack_from("<HH", stream, pos)
        pos += 4
        if pos + rec_len > n:
            break
        data = stream[pos : pos + rec_len]
        pos += rec_len

        if rec_id == 0x0809 and rec_len >= 4:  # BOF
            substream_type = struct.unpack_from("<H", data, 2)[0]
            if substream_type == 0x0010:
                cur_sheet = {}
                sheets.append(cur_sheet)
            else:
                cur_sheet = None
        elif rec_id == 0x000A:  # EOF
            cur_sheet = None
        elif cur_sheet is not None:
            if rec_id == 0x0203 and rec_len >= 14:  # NUMBER
                r, c = struct.unpack_from("<HH", data, 0)
                val = struct.unpack_from("<d", data, 6)[0]
                if math.isfinite(val) and c <= 3:
                    cur_sheet.setdefault(r, {})[c] = val
            elif rec_id == 0x027E and rec_len >= 10:  # RK
                r, c = struct.unpack_from("<HH", data, 0)
                rk = struct.unpack_from("<I", data, 6)[0]
                val = _decode_rk(rk)
                if math.isfinite(val) and c <= 3:
                    cur_sheet.setdefault(r, {})[c] = val
            elif rec_id == 0x00BD and rec_len >= 6:  # MULRK
                r, c_first = struct.unpack_from("<HH", data, 0)
                c_last = struct.unpack_from("<H", data, rec_len - 2)[0]
                off = 4
                for c in range(c_first, c_last + 1):
                    if off + 6 > rec_len - 2:
                        break
                    rk = struct.unpack_from("<I", data, off + 2)[0]
                    val = _decode_rk(rk)
                    if math.isfinite(val) and c <= 3:
                        cur_sheet.setdefault(r, {})[c] = val
                    off += 6

    best_pairs: list[tuple[str, float]] = []
    for sheet in sheets:
        pairs: dict[str, float] = {}
        for r in sorted(sheet):
            cols = sheet[r]
            if 0 in cols and 1 in cols:
                iso_d = _excel_serial_to_iso(cols[0])
                v = cols[1]
                if iso_d and math.isfinite(v):
                    pairs[iso_d] = v
        if len(pairs) > len(best_pairs):
            best_pairs = sorted(pairs.items())
    return best_pairs


def _parse_xlsx_bytes(raw: bytes) -> list[tuple[str, float]]:
    """Extract the densest `(date, finite_value)` series from any worksheet inside an XLSX archive."""
    try:
        with ZipFile(BytesIO(raw)) as zf:
            names = zf.namelist()
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                shared = ["".join(si.itertext()) for si in ET.fromstring(zf.read("xl/sharedStrings.xml"))]
            sheet_files = sorted(n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n))
            best: list[tuple[str, float]] = []
            for sf in sheet_files:
                pairs: dict[str, float] = {}
                root = ET.fromstring(zf.read(sf))
                for row in root.findall(".//{*}row"):
                    cells: dict[str, str] = {}
                    for c in row:
                        v = c.findtext("{*}v")
                        if c.get("t") == "inlineStr":
                            is_el = c.find("{*}is")
                            v = "".join(is_el.itertext()) if is_el is not None else None
                        if v is None:
                            continue
                        col = re.sub(r"\d+", "", c.get("r") or "")
                        if c.get("t") == "s":
                            idx = int(v)
                            cells[col] = shared[idx] if 0 <= idx < len(shared) else v
                        else:
                            cells[col] = v
                    if "A" in cells and "B" in cells:
                        d_iso = _parse_any_date(cells["A"])
                        val = _safe_float(cells["B"])
                        if d_iso and val is not None and math.isfinite(val):
                            pairs[d_iso] = val
                if len(pairs) > len(best):
                    best = sorted(pairs.items())
            return best
    except (BadZipFile, KeyError, ValueError, ET.ParseError):
        return []


class _HTMLTableParser(HTMLParser):
    """Tolerant HTML4/5 table parser that flushes unclosed `<td>`/`<th>`/`<tr>` tags cleanly."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def _flush_cell(self) -> None:
        if self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None

    def _flush_row(self) -> None:
        self._flush_cell()
        if self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "tr":
            self._flush_row()
            self._row = []
        elif t in ("td", "th"):
            if self._row is None:
                self._row = []
            self._flush_cell()
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th"):
            self._flush_cell()
        elif t in ("tr", "table", "tbody", "thead"):
            self._flush_row()

    def close(self) -> None:
        self._flush_row()
        super().close()


def _parse_text_or_xml_table(raw: bytes) -> list[tuple[str, float]]:
    """Fallback parser for SpreadsheetML XML, unclosed HTML4/5 tables, and CSV/TSV EIA extracts."""
    text = raw.decode("utf-8", errors="ignore")
    pairs: dict[str, float] = {}

    if "<Row" in text or "<ss:Row" in text:
        try:
            root = ET.fromstring(raw)
            for row in root.findall(".//{*}Row"):
                vals = ["".join(c.itertext()).strip() for c in row.findall("{*}Cell")]
                if len(vals) >= 2:
                    d_iso = _parse_any_date(vals[0])
                    v = _safe_float(vals[1])
                    if d_iso and v is not None and math.isfinite(v):
                        pairs[d_iso] = v
            if pairs:
                return sorted(pairs.items())
        except ET.ParseError:
            pass

    if "<tr" in text.lower() and ("<td" in text.lower() or "<th" in text.lower()):
        parser = _HTMLTableParser()
        parser.feed(text)
        parser.close()
        for row in parser.rows:
            if len(row) >= 2:
                d_iso = _parse_any_date(row[0])
                v = _safe_float(row[1])
                if d_iso and v is not None and math.isfinite(v):
                    pairs[d_iso] = v
        if pairs:
            return sorted(pairs.items())

    delim = "\t" if ("\t" in text[:1000] and "," not in text[:1000]) else ","
    for row in csv.reader(StringIO(text), delimiter=delim):
        if len(row) < 2:
            continue
        d_iso = _parse_any_date(row[0])
        v = _safe_float(row[1])
        if d_iso and v is not None and math.isfinite(v):
            pairs[d_iso] = v
    return sorted(pairs.items())


def parse_eia_xls_bytes(raw: bytes, *, series_key: str = "") -> list[tuple[str, float]]:
    """Parse EIA WPSR `.xls` / `.xlsx` / SpreadsheetML / HTML / CSV bytes using pure Python stdlib."""
    if not raw:
        return []
    if raw.startswith(_ZIP_MAGIC):
        pts = _parse_xlsx_bytes(raw)
        if pts:
            return pts
    if raw.startswith(_OLE2_MAGIC):
        stream = _extract_ole2_workbook_stream(raw)
        if stream:
            pts = _parse_biff8_stream(stream)
            if pts:
                return pts
    return _parse_text_or_xml_table(raw)


# ---------------------------------------------------------------------------
# 3. Live Zero-Key Fetchers (Concurrent Budgeted FRED Spot + EIA WPSR XLS)
# ---------------------------------------------------------------------------

def fetch_fred_commodity_series(
    series_id: str,
    *,
    start_date: str | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch a single FRED commodity/macro series via zero-key CSV (with optional FRED_API_KEY)."""
    meta = FRED_COMMODITY_CATALOG.get(series_id, {"name": series_id, "unit": "", "frequency": "daily"})
    try:
        points, receipt = fred.fetch_series(series_id, start_date=start_date, timeout=timeout)
        return {
            "series_id": series_id,
            "name": meta["name"],
            "unit": meta["unit"],
            "status": "ok" if points else "empty",
            "stale": False,
            "points": points,
            "latest": points[-1] if points else None,
            "receipt": receipt.as_dict(),
            "issue": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "series_id": series_id,
            "name": meta["name"],
            "unit": meta["unit"],
            "status": "error",
            "stale": True,
            "points": [],
            "latest": None,
            "receipt": None,
            "issue": str(exc)[:180],
        }


def fetch_fred_oil_gas_fallback(
    *,
    start_date: str | None = None,
    timeout: int = 15,
) -> dict[str, dict[str, Any]]:
    """Zero-key FRED fallback replacing HTTP 429 EIA API spot oil/gas feeds (`DCOILWTICO`/`DCOILBRENTEU`/`DHHNGSP`/`PCOPPUSDM`)."""
    out: dict[str, dict[str, Any]] = {}
    for sid in ("DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM"):
        res = fetch_fred_commodity_series(sid, start_date=start_date, timeout=timeout)
        alias = FRED_COMMODITY_CATALOG[sid]["alias"]
        out[alias] = res
    return out


def fetch_eia_wpsr_series(
    key: str,
    *,
    stale_fallback: Sequence[Sequence[Any]] | None = None,
    timeout: int = 15,
) -> dict[str, Any]:
    """Fetch an EIA WPSR static `.xls` table directly (zero API key, zero 429) with safe stale-preservation."""
    spec = EIA_WPSR_STATIC_URLS.get(key)
    if not spec:
        raise KeyError(f"Unknown EIA WPSR series key: {key!r}")
    url = spec["url"]
    fallback_pts = _sanitize_stale_points(stale_fallback)
    try:
        raw, receipt = fetch_bytes(url, timeout=timeout, retries=2)
        points = parse_eia_xls_bytes(raw, series_key=key)
        if not points:
            raise ValueError(f"EIA WPSR parser returned 0 rows for {key}")
        return {
            "key": key,
            "series_code": spec["series_code"],
            "name": spec["name"],
            "unit": spec["unit"],
            "url": url,
            "status": "live_ok",
            "stale": False,
            "points": points[-260:],
            "latest": points[-1],
            "receipt": receipt.as_dict(),
            "issue": None,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "key": key,
            "series_code": spec["series_code"],
            "name": spec["name"],
            "unit": spec["unit"],
            "url": url,
            "status": "stale_preserved" if fallback_pts else "unavailable",
            "stale": True,
            "points": fallback_pts,
            "latest": fallback_pts[-1] if fallback_pts else None,
            "receipt": None,
            "issue": str(exc)[:180],
        }


def fetch_eia_wpsr_bundle(
    *,
    include_live_fetch: bool = False,
    stale_cache: dict[str, Sequence[Sequence[Any]]] | None = None,
    timeout: int = 12,
    overall_timeout_s: float = 20.0,
) -> dict[str, Any]:
    """Return EIA WPSR static-XLS & FRED spot oil/gas bundle; strictly offline when `include_live_fetch=False`."""
    stale_cache = stale_cache or {}
    if not include_live_fetch:
        wpsr: dict[str, Any] = {}
        for key, spec in EIA_WPSR_STATIC_URLS.items():
            pts = _sanitize_stale_points(stale_cache.get(key))
            wpsr[key] = {
                "key": key,
                "series_code": spec["series_code"],
                "name": spec["name"],
                "unit": spec["unit"],
                "url": spec["url"],
                "status": "offline_cached" if pts else "offline_deferred",
                "stale": not bool(pts),
                "points": pts,
                "latest": pts[-1] if pts else None,
                "receipt": None,
                "issue": None if pts else "include_live_fetch=False (deterministic offline mode)",
            }
        return {
            "mode": "offline",
            "wpsr": wpsr,
            "fred_spot": {},
            "static_urls": {k: v["url"] for k, v in EIA_WPSR_STATIC_URLS.items()},
            "fred_series_ids": ["DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM"],
        }

    # Concurrent live fetch with strict overall wall-clock budget
    wpsr = {}
    fred_spot: dict[str, dict[str, Any]] = {}
    pool = ThreadPoolExecutor(max_workers=6)
    try:
        wpsr_futs = {
            pool.submit(
                fetch_eia_wpsr_series, key, stale_fallback=stale_cache.get(key), timeout=timeout
            ): key
            for key in EIA_WPSR_STATIC_URLS
        }
        fred_futs = {
            pool.submit(fetch_fred_commodity_series, sid, timeout=timeout): sid
            for sid in ("DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM")
        }
        all_futs = list(wpsr_futs) + list(fred_futs)
        done, not_done = wait(all_futs, timeout=overall_timeout_s)

        for fut, key in wpsr_futs.items():
            if fut in done:
                wpsr[key] = fut.result()
            else:
                fut.cancel()
                spec = EIA_WPSR_STATIC_URLS[key]
                pts = _sanitize_stale_points(stale_cache.get(key))
                wpsr[key] = {
                    "key": key,
                    "series_code": spec["series_code"],
                    "name": spec["name"],
                    "unit": spec["unit"],
                    "url": spec["url"],
                    "status": "stale_preserved" if pts else "timeout",
                    "stale": True,
                    "points": pts,
                    "latest": pts[-1] if pts else None,
                    "receipt": None,
                    "issue": f"overall_timeout_s={overall_timeout_s} exceeded",
                }
        for fut, sid in fred_futs.items():
            alias = FRED_COMMODITY_CATALOG[sid]["alias"]
            if fut in done:
                fred_spot[alias] = fut.result()
            else:
                fut.cancel()
                meta = FRED_COMMODITY_CATALOG[sid]
                fred_spot[alias] = {
                    "series_id": sid,
                    "name": meta["name"],
                    "unit": meta["unit"],
                    "status": "timeout",
                    "stale": True,
                    "points": [],
                    "latest": None,
                    "receipt": None,
                    "issue": f"overall_timeout_s={overall_timeout_s} exceeded",
                }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return {
        "mode": "live",
        "wpsr": wpsr,
        "fred_spot": fred_spot,
        "static_urls": {k: v["url"] for k, v in EIA_WPSR_STATIC_URLS.items()},
        "fred_series_ids": ["DCOILWTICO", "DCOILBRENTEU", "DHHNGSP", "PCOPPUSDM"],
    }


# ---------------------------------------------------------------------------
# 4. Deterministic Commodity CAS Archive Loader & 520d+150d OHLCV Stitcher
# ---------------------------------------------------------------------------

def _read_cas_payload(folder: Path, sha: str) -> dict[str, Any]:
    return dict(read_cas_json(folder, sha))


def _load_latest_subdir_json(
    folder: Path,
    *,
    preferred_snapshot_sha: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any] | None:
    """Deterministically load newest JSON inside `institutions/` or `retail/` by `(captured_at, filename)`."""
    if not folder.is_dir():
        return None
    latest_ptr = folder / "latest.json"
    if latest_ptr.is_file():
        try:
            ptr = json.loads(latest_ptr.read_text(encoding="utf-8"))
            sha = ptr.get("sha256")
            if isinstance(sha, str) and len(sha) == 64:
                doc = _read_cas_payload(folder, sha)
                if (cutoff is None or available_by(cutoff, received_at=doc.get("captured_at"))) and (
                    not preferred_snapshot_sha or doc.get("price_snapshot_sha256") == preferred_snapshot_sha
                ):
                    return doc
        except Exception:  # noqa: BLE001
            pass

    candidates: list[tuple[int, str, str, dict[str, Any]]] = []
    for path in sorted(folder.iterdir()):
        if path.name == "latest.json":
            continue
        if not (path.name.endswith(".json") or path.name.endswith(".json.gz")):
            continue
        try:
            raw = gzip.decompress(path.read_bytes()) if path.name.endswith(".json.gz") else path.read_bytes()
            doc = json.loads(raw.decode("utf-8"))
            if not isinstance(doc, dict):
                continue
            cap = str(doc.get("captured_at") or "")
            if cutoff is not None and not available_by(cutoff, received_at=cap):
                continue
            sha_match = 1 if (preferred_snapshot_sha and doc.get("price_snapshot_sha256") == preferred_snapshot_sha) else 0
            candidates.append((sha_match, cap, path.name, doc))
        except Exception:  # noqa: BLE001
            continue
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    return candidates[-1][3]


def _months_apart(ym_front: str, ym_back: str) -> int:
    y1, m1 = int(ym_front[:2]), int(ym_front[2:4])
    y2, m2 = int(ym_back[:2]), int(ym_back[2:4])
    return (y2 - y1) * 12 + (m2 - m1)


def compute_shfe_curve_history(
    shfe_records: Sequence[dict[str, Any]],
    *,
    max_date: str | None = None,
) -> dict[str, Any]:
    """Compute 260-day top-2-OI annualized roll yield history & latest curve metrics per SHFE product."""
    history: dict[str, list[tuple[str, float]]] = {}
    latest_summary: dict[str, dict[str, Any]] = {}
    valid_days = 0

    ordered_records = sorted(
        (r for r in shfe_records if isinstance(r, dict) and r.get("date")),
        key=lambda r: str(r.get("date") or ""),
    )
    for rec in ordered_records:
        products = rec.get("products")
        day = str(rec.get("date") or "")[:10]
        if not isinstance(products, dict) or not day:
            continue
        if max_date is not None and day > max_date:
            continue
        valid_days += 1
        for prod, contracts in products.items():
            valid = [
                c for c in contracts
                if isinstance(c, list) and len(c) >= 4 and c[1] and c[1] > 0 and c[2] is not None and c[2] > 0
            ]
            if len(valid) < 2:
                continue
            top2 = sorted(valid, key=lambda c: int(c[2]), reverse=True)[:2]
            top2.sort(key=lambda c: str(c[0]))
            m_front, p_front, oi_front = str(top2[0][0]), float(top2[0][1]), int(top2[0][2])
            m_back, p_back, oi_back = str(top2[1][0]), float(top2[1][1]), int(top2[1][2])
            md = _months_apart(m_front, m_back)
            if md <= 0 or p_back <= 0:
                continue
            ann_roll_pct = ((p_front / p_back) ** (12.0 / md) - 1.0) * 100.0
            if not math.isfinite(ann_roll_pct):
                continue
            history.setdefault(prod, []).append((day, round(ann_roll_pct, 4)))
            prev = latest_summary.get(prod)
            if prev is None or day >= str(prev.get("date") or ""):
                latest_summary[prod] = {
                    "date": day,
                    "front_contract": m_front,
                    "front_settle": p_front,
                    "front_oi": oi_front,
                    "deferred_contract": m_back,
                    "deferred_settle": p_back,
                    "deferred_oi": oi_back,
                    "months_apart": md,
                    "roll_yield_ann_pct": round(ann_roll_pct, 2),
                    "curve_structure": "backwardation" if ann_roll_pct > 0 else "contango",
                }

    for prod, pts in history.items():
        pts.sort(key=lambda x: x[0])
        if prod in latest_summary and pts:
            vals = [v for _, v in pts]
            cur = vals[-1]
            pctile = 100.0 * sum(1 for v in vals if v <= cur) / len(vals)
            latest_summary[prod]["history_sessions"] = len(vals)
            latest_summary[prod]["roll_pctile"] = round(pctile, 1)

    return {
        "valid_sessions": valid_days,
        "latest": latest_summary,
        "history": history,
    }


def compute_shfe_warehouse_history(
    stock_records: Sequence[dict[str, Any]],
    *,
    max_date: str | None = None,
) -> dict[str, Any]:
    """Compute 230-day SHFE registered warehouse stock history & scarcity percentiles."""
    history: dict[str, list[tuple[str, int, int]]] = {}
    valid_days = 0
    for rec in stock_records:
        stocks = rec.get("stocks")
        day = str(rec.get("date") or "")[:10]
        if not isinstance(stocks, dict) or not day:
            continue
        if max_date is not None and day > max_date:
            continue
        valid_days += 1
        for prod, vals in stocks.items():
            if isinstance(vals, list) and len(vals) >= 2:
                try:
                    qty = int(vals[0])
                    chg = int(vals[1])
                except (TypeError, ValueError):
                    continue
                if qty >= 0:
                    history.setdefault(prod, []).append((day, qty, chg))

    latest_summary: dict[str, dict[str, Any]] = {}
    for prod, pts in history.items():
        pts.sort(key=lambda x: x[0])
        qtys = [q for _, q, _ in pts]
        day, cur_q, cur_chg = pts[-1]
        pctile = 100.0 * sum(1 for q in qtys if q <= cur_q) / len(qtys)
        mu = sum(qtys) / len(qtys)
        sd = math.sqrt(sum((q - mu) ** 2 for q in qtys) / max(1, len(qtys) - 1))
        z = (cur_q - mu) / sd if sd > 1e-9 else 0.0
        latest_summary[prod] = {
            "date": day,
            "quantity": cur_q,
            "daily_change": cur_chg,
            "history_sessions": len(qtys),
            "percentile": round(pctile, 1),
            "z_score": round(z, 3),
            "squeeze_alert": pctile <= 5.0 and cur_q > 0,
        }

    return {
        "valid_sessions": valid_days,
        "latest": latest_summary,
        "history": history,
    }


def compute_cot_analytics(
    indicators: Sequence[dict[str, Any]],
    *,
    max_date: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute 137-week CFTC Disaggregated Managed Money net positions, % OI, and percentiles."""
    out: dict[str, dict[str, Any]] = {}
    for ind in indicators:
        iid = str(ind.get("id") or "")
        if not iid.startswith("cot_"):
            continue
        pts = ind.get("points") or []
        parsed: list[tuple[str, int, float, int]] = []
        for row in pts:
            if not isinstance(row, list) or len(row) < 4:
                continue
            day = str(row[0])[:10]
            if max_date is not None and day > max_date:
                continue
            lng, sht, oi = int(row[1]), int(row[2]), int(row[3])
            net = lng - sht
            net_oi_pct = (100.0 * net / oi) if oi > 0 else 0.0
            parsed.append((day, net, net_oi_pct, oi))
        if not parsed:
            continue
        parsed.sort(key=lambda x: x[0])
        cur_day, cur_net, cur_oi_pct, cur_oi = parsed[-1]
        pct_series = [x[2] for x in parsed]
        net_series = [x[1] for x in parsed]
        pctile_oi = 100.0 * sum(1 for v in pct_series if v <= cur_oi_pct) / len(pct_series)
        pctile_net = 100.0 * sum(1 for v in net_series if v <= cur_net) / len(net_series)
        mu = sum(pct_series) / len(pct_series)
        sd = math.sqrt(sum((v - mu) ** 2 for v in pct_series) / max(1, len(pct_series) - 1))
        z = (cur_oi_pct - mu) / sd if sd > 1e-9 else 0.0
        out[iid] = {
            "id": iid,
            "name": ind.get("name"),
            "latest_date": cur_day,
            "weeks": len(parsed),
            "net_lots": cur_net,
            "open_interest": cur_oi,
            "net_oi_pct": round(cur_oi_pct, 2),
            "pctile_oi": round(pctile_oi, 1),
            "pctile_net": round(pctile_net, 1),
            "z_score": round(z, 3),
            "history": parsed,
        }
    return out


def compute_seasonal_inventory_analytics(
    points: Sequence[Sequence[Any]],
    *,
    max_date: str | None = None,
) -> dict[str, Any] | None:
    """Compute same-week seasonal mean & z-score with circular ISO year-boundary week wrap."""
    clean: list[tuple[str, float]] = []
    for row in points:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            day = str(row[0])[:10]
            if max_date is not None and day > max_date:
                continue
            v = _safe_float(row[1])
            if v is not None and math.isfinite(v) and v >= 0.0:
                clean.append((day, v))
    if len(clean) < 10:
        return None
    clean.sort(key=lambda x: x[0])
    cur_day, cur_val = clean[-1]
    cur_wk = date.fromisoformat(cur_day).isocalendar().week

    def _wk_near(d_iso: str) -> bool:
        w = date.fromisoformat(d_iso).isocalendar().week
        diff = abs(w - cur_wk)
        return min(diff, abs(52 - diff), abs(53 - diff)) <= 1

    same_wk_vals = [v for d, v in clean[:-1] if _wk_near(d)]
    if len(same_wk_vals) < 2:
        same_wk_vals = [v for _, v in clean[:-1]]
    mu = sum(same_wk_vals) / len(same_wk_vals)
    sd = math.sqrt(sum((v - mu) ** 2 for v in same_wk_vals) / max(1, len(same_wk_vals) - 1))
    diff = cur_val - mu
    z = diff / sd if sd > 1e-9 else 0.0
    return {
        "latest_date": cur_day,
        "latest_value": round(cur_val, 2),
        "same_week_mean": round(mu, 2),
        "diff_vs_seasonal": round(diff, 2),
        "seasonal_z": round(z, 3),
        "weeks": len(clean),
        "history": clean,
    }


def archived_real_yield_points(indicator, *, max_date=None):
    """Load the retained real yield points before applying any fallback."""
    real_yield_map: dict[str, float] = {}
    for r in indicator.get("points") or []:
        if isinstance(r, list) and len(r) >= 2:
            day = str(r[0])[:10]
            if max_date is not None and day > max_date:
                continue
            v = _safe_float(r[1])
            if v is not None:
                real_yield_map[day] = v
    return real_yield_map


def select_commodity_archive(folder, cutoff, *, pointer, reader):
    """Read the eligible snapshot through the caller's closure-aware object reader."""
    digest = str(pointer["sha256"])
    if cutoff is None or available_by(cutoff, received_at=pointer.get("captured_at")):
        payload = reader(digest)
        if pointer.get("captured_at") != payload.get("captured_at"):
            raise ValueError("商品归档指针与收件时间不符")
        return digest, payload
    candidates = []
    for path in sorted(folder.glob("*.json")):
        if path.stem == digest or not re.fullmatch(r"[a-f0-9]{64}", path.stem):
            continue
        candidate = reader(path.stem)
        captured = candidate.get("captured_at")
        if available_by(cutoff, received_at=captured):
            candidates.append((datetime.fromisoformat(captured), path.stem, candidate))
    if not candidates:
        raise ValueError("该刊截点缺少商品归档")
    _, digest, payload = max(candidates)
    return digest, payload


def _inventory_history(record, series, unit, max_date):
    """The dated weekly release is never an inventory history."""
    if "release_source_bytes_b64" in record or record.get("unit") != unit:
        return None
    url = record.get("url")
    if not isinstance(url, str):
        return None
    try:
        source = urlsplit(url)
    except ValueError:
        return None
    if (source.scheme, source.netloc, source.path) != ("https", "api.eia.gov", f"/v2/seriesid/{series}"):
        return None
    return compute_seasonal_inventory_analytics(record.get("points") or [], max_date=max_date)


def load_commodity_archive(
    repo_root: Path,
    *,
    max_date: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any]:
    """Load the full `equity/state/non_equity_commodities/` CAS archive + institutions + retail.

    When `max_date` (ISO YYYY-MM-DD) is provided, strictly truncates all time series `<= max_date`.
    """
    repo = Path(repo_root).resolve()
    nec_dir = repo / "equity/state/non_equity_commodities"
    lock_ctx = state_read_lock(repo) if state_read_lock is not None else nullcontext()

    with lock_ctx:
        latest_path = nec_dir / "latest.json"
        if not latest_path.is_file():
            raise FileNotFoundError(f"Missing {latest_path}")
        ptr = json.loads(latest_path.read_text(encoding="utf-8"))
        sha, payload = select_commodity_archive(
            nec_dir, cutoff, pointer=ptr, reader=lambda digest: _read_cas_payload(nec_dir, digest),
        )
        institutions = _load_latest_subdir_json(
            nec_dir / "institutions", preferred_snapshot_sha=sha, cutoff=cutoff,
        )
        retail = _load_latest_subdir_json(nec_dir / "retail", cutoff=cutoff)

    def visible(record):
        return cutoff is None or available_by(cutoff, received_at=record.get("received_at"))

    # Truncate daily pairs if max_date set
    raw_daily = payload.get("daily") or {}
    daily: dict[str, Any] = {}
    for k, rec in raw_daily.items():
        if not isinstance(rec, dict):
            continue
        pairs = (rec.get("pairs") or []) if visible(rec) else []
        if max_date is not None:
            pairs = [p for p in pairs if isinstance(p, (list, tuple)) and len(p) >= 2 and str(p[0])[:10] <= max_date]
        daily[k] = {**rec, "pairs": pairs}

    indicators = [row for row in payload.get("indicators") or [] if visible(row) or row.get("issue")]
    ind_by_id = {str(ind.get("id")): ind for ind in indicators if isinstance(ind, dict)}
    cot_analytics = compute_cot_analytics(indicators, max_date=max_date)

    gas_inv_ind = ind_by_id.get("gas_inventory") or {}
    gas_inv = _inventory_history(gas_inv_ind, "NG.NW2_EPG0_SWO_R48_BCF.W", "十亿立方英尺", max_date)

    oil_inv_ind = ind_by_id.get("oil_inventory") or {}
    oil_inv = _inventory_history(oil_inv_ind, "PET.WCESTUS1.W", "千桶", max_date)
    oil_inv_issue = oil_inv_ind.get("issue")
    weekly_releases = {}
    for identifier, indicator in (("oil_inventory", oil_inv_ind), ("gas_inventory", gas_inv_ind)):
        release = eia_weekly_inventory.indicator_source(indicator, cutoff=cutoff)
        if release is not None and (max_date is None or release["observation_date"] <= max_date):
            weekly_releases[identifier] = release

    real_yield_map = archived_real_yield_points(ind_by_id.get("real_yield") or {}, max_date=max_date)
    # Fallback 1: non_equity_rates verified US Treasury 10Y TIPS curve (daily CSV archive)
    if len(real_yield_map) < 20:
        try:
            from scripts import non_equity_rates as _ner

            ner_obs = _ner.settlement_observations(repo, known_at=cutoff)
            tips_10y = (ner_obs.get("series") or {}).get("tips_10Y") or {}
            if isinstance(tips_10y, dict):
                for day, val in tips_10y.items():
                    d_str = str(day)[:10]
                    if max_date is not None and d_str > max_date:
                        continue
                    fv = _safe_float(val)
                    if fv is not None and d_str not in real_yield_map:
                        real_yield_map[d_str] = fv
        except Exception:
            pass
    # Fallback 2: core.json rate_DFII10 K-line archive
    if len(real_yield_map) < 20:
        core_path = repo / "equity" / "state" / "klines" / "core.json"
        if core_path.is_file():
            try:
                core_doc = json.loads(core_path.read_text(encoding="utf-8"))
                if cutoff is not None:
                    if shard_available_for_cutoff(
                        cutoff,
                        edition_id=core_doc.get("edition_id"),
                        generated_at=core_doc.get("generated_at_cst"),
                    ):
                        core_doc = filter_shard_document_at_cutoff(core_doc, cutoff)
                    else:
                        core_doc = {}
                dfii_bars = ((core_doc.get("series") or {}).get("rate_DFII10") or {}).get("bars") or []
                for bar in dfii_bars:
                    if isinstance(bar, (list, tuple)) and len(bar) >= 5:
                        d_str = str(bar[0])[:10]
                        if max_date is not None and d_str > max_date:
                            continue
                        fv = _safe_float(bar[4])
                        if fv is not None and d_str not in real_yield_map:
                            real_yield_map[d_str] = fv
            except (OSError, ValueError):
                pass
    real_yield_pts = sorted(real_yield_map.items(), key=lambda x: x[0])

    safe_reserves: dict[str, Any] | None = None
    gld_tonnes: dict[str, Any] | None = None
    gld_signals: list[tuple[str, bool]] = []
    if isinstance(institutions, dict):
        for row in institutions.get("rows") or []:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or "")
            if rid == "china_official_reserves":
                pts = row.get("points") or []
                if max_date is not None:
                    pts = [p for p in pts if isinstance(p, list) and len(p) >= 2 and str(p[0])[:10] <= max_date]
                safe_reserves = dict(row)
                safe_reserves["points"] = pts
                if pts:
                    safe_reserves["value"] = float(pts[-1][1])
                    safe_reserves["observed_on"] = str(pts[-1][0])[:10]
                    if len(pts) >= 2:
                        safe_reserves["change"] = round(float(pts[-1][1]) - float(pts[-2][1]), 2)
                    if len(pts) >= 13 and float(pts[-13][1]) > 0:
                        safe_reserves["yoy_pct"] = round((float(pts[-1][1]) / float(pts[-13][1]) - 1.0) * 100.0, 2)
            elif rid == "gld_tonnes":
                gld_tonnes = dict(row)
        for pair in institutions.get("gld_signals") or []:
            if isinstance(pair, list) and len(pair) >= 2:
                day = str(pair[0])[:10]
                if max_date is not None and day > max_date:
                    continue
                gld_signals.append((day, bool(pair[1])))
        gld_signals.sort(key=lambda x: x[0])

    shfe_curves = compute_shfe_curve_history([row for row in payload.get("shfe") or [] if visible(row)], max_date=max_date)
    shfe_warehouses = compute_shfe_warehouse_history([row for row in payload.get("stocks") or [] if visible(row)], max_date=max_date)

    wb_doc = payload.get("worldbank") or {}
    raw_wb = (wb_doc.get("series") or {}) if visible(wb_doc) else {}
    worldbank_series: dict[str, list[Any]] = {}
    for k, rows in raw_wb.items():
        if max_date is not None:
            worldbank_series[k] = [r for r in rows if isinstance(r, list) and len(r) >= 2 and str(r[0])[:10] <= max_date]
        else:
            worldbank_series[k] = list(rows)

    return {
        "archive_sha256": sha,
        "captured_at": payload.get("captured_at"),
        "daily": daily,
        "intraday": payload.get("intraday") or {},
        "shfe_curves": shfe_curves,
        "shfe_warehouses": shfe_warehouses,
        "cot": cot_analytics,
        "gas_inventory": gas_inv,
        "oil_inventory": oil_inv,
        "oil_inventory_issue": oil_inv_issue,
        "weekly_inventory_releases": weekly_releases,
        "real_yield_series": real_yield_pts,
        "worldbank": worldbank_series,
        "safe_reserves": safe_reserves,
        "gld_tonnes": gld_tonnes,
        "gld_signals": gld_signals,
        "retail_quotes": (retail or {}).get("rows") or [],
        "signed_gold": payload.get("signed_gold") or {},
    }


def stitch_benchmark_ohlcv(
    nec_pairs: Sequence[Sequence[Any]] | None,
    core_bars: Sequence[Sequence[Any]] | None,
    *,
    max_date: str | None = None,
    allow_nonpositive: bool = False,
    selected_origins: dict[str, str] | None = None,
    nonpositive_breaks: list[str] | None = None,
) -> list[list[Any]]:
    """Stitch 520-day close archive with 150-day OHLCV bars (core OHLCV overrides overlapping dates)."""
    merged: dict[str, list[Any]] = {}
    breaks = set()
    for row in nec_pairs or []:
        if not isinstance(row, (list, tuple)) or len(row) < 2:
            continue
        day = str(row[0])[:10]
        if max_date is not None and day > max_date:
            continue
        c = _safe_float(row[1])
        if c is None or not math.isfinite(c):
            continue
        if not allow_nonpositive and c <= 0:
            breaks.add(day)
            continue
        merged[day] = [day, c, c, c, c, 0]
        if selected_origins is not None:
            selected_origins[day] = "archive"

    for bar in core_bars or []:
        if not isinstance(bar, (list, tuple)) or len(bar) < 5:
            continue
        day = str(bar[0])[:10]
        if max_date is not None and day > max_date:
            continue
        o, h, l, c = (_safe_float(bar[i]) for i in range(1, 5))
        if None in (o, h, l, c):
            continue
        assert o is not None and h is not None and l is not None and c is not None
        if not allow_nonpositive and min(o, h, l, c) <= 0:
            breaks.add(day)
            continue
        vol = _safe_float(bar[5]) if len(bar) >= 6 else 0.0
        merged[day] = [day, o, max(h, o, c), min(l, o, c), c, vol if vol is not None else 0.0]
        if selected_origins is not None:
            selected_origins[day] = "core"

    last_break = max(breaks, default="")
    if nonpositive_breaks is not None:
        nonpositive_breaks.extend(sorted(breaks))
    return [merged[d] for d in sorted(merged) if d > last_break]


_SGE_BENCHMARKS = {"cmd_Au9999": "Au99.99", "cmd_AuTD": "Au(T+D)", "cmd_AgTD": "Ag(T+D)"}


def _benchmark_archive_point(archive, kid, record, day, cutoff):
    value = next((_safe_float(pair[1]) for pair in record.get("pairs") or []
                  if isinstance(pair, (list, tuple)) and len(pair) >= 2 and pair[0] == day), None)
    if value is None:
        return None
    point = {"value": value, "observed_on": day, "source": record.get("url"),
             "received_at": record.get("received_at"), "source_sha256": record.get("source_sha256"),
             "archive_sha256": archive.get("archive_sha256"), "archive_written_at": archive.get("captured_at")}
    try:
        receipt = datetime.fromisoformat(point["received_at"])
        captured = datetime.fromisoformat(point["archive_written_at"])
        url = urlsplit(point["source"])
        has_receipt = (
            not record.get("issue") and receipt <= captured and date.fromisoformat(day) <= receipt.date()
            and re.fullmatch(r"[0-9a-f]{64}", point["source_sha256"])
            and url.scheme == "https" and bool(url.hostname) and not url.username and not url.password
            and available_by(cutoff, received_at=receipt)
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        has_receipt = False
    point["known_by_cutoff"] = bool(has_receipt)
    point["official_exchange_receipt"] = bool(
        has_receipt and kid in _SGE_BENCHMARKS and url.hostname == "www.sge.com.cn"
        and url.path == "/graph/Dailyhq" and parse_qs(url.query).get("instid") == [_SGE_BENCHMARKS[kid]]
    )
    # This archive retains a normalized point and the source response digest.
    return point


def build_stitched_commodity_universe(
    repo_root: Path,
    *,
    core_klines: dict[str, Any] | None = None,
    include_live_fetch: bool = False,
    max_date: str | None = None,
    cutoff: str | None = None,
) -> dict[str, Any]:
    """Build the unified 520d+150d stitched benchmark universe + archive analytics + EIA fallback status."""
    repo = Path(repo_root).resolve()
    archive = load_commodity_archive(repo, max_date=max_date, cutoff=cutoff)
    if core_klines is None:
        core_path = repo / "equity/state/klines/core.json"
        lock_ctx = state_read_lock(repo) if state_read_lock is not None else nullcontext()
        with lock_ctx:
            core_klines = json.loads(core_path.read_text(encoding="utf-8")) if core_path.is_file() else {}

    if cutoff is None:
        bounded_core = core_klines or {}
    elif isinstance(core_klines, dict) and shard_available_for_cutoff(
        cutoff,
        edition_id=core_klines.get("edition_id"),
        generated_at=core_klines.get("generated_at_cst"),
    ):
        bounded_core = filter_shard_document_at_cutoff(core_klines, cutoff)
    else:
        bounded_core = {}
    core_series = bounded_core.get("series") or {}
    daily = archive["daily"]

    stitched_benchmarks: dict[str, list[list[Any]]] = {}
    stitch_stats: dict[str, dict[str, Any]] = {}
    selected_last = {}
    for kid in BENCHMARK_17_IDS:
        daily_record = daily.get(kid) or {}
        core_record = core_series.get(kid) or {}
        nec_pairs = daily_record.get("pairs") or []
        core_bars = core_record.get("bars") or []
        selected_origins = {}
        breaks = []
        bars = stitch_benchmark_ohlcv(nec_pairs, core_bars, max_date=max_date,
                                     selected_origins=selected_origins, nonpositive_breaks=breaks)
        stitched_benchmarks[kid] = bars
        if bars:
            day, value = bars[-1][0], bars[-1][4]
            basis = selected_origins[day]
            selected = {"basis": basis, "observed_on": day, "value": value}
            archive_point = _benchmark_archive_point(archive, kid, daily_record, day, cutoff)
            if basis == "core":
                selected["series_written_at"] = (core_klines or {}).get("generated_at_cst")
                selected["provider"] = core_record.get("provider")
                if archive_point:
                    selected["comparison_point"] = {**archive_point, "same_value": archive_point["value"] == value}
            elif archive_point:
                selected["selected_receipt"] = archive_point
            selected_last[kid] = selected
        else:
            selected_last[kid] = {"basis": "missing", "value": None}
        if breaks:
            selected_last[kid]["recent_nonpositive_barrier"] = breaks[-1]
        stitch_stats[kid] = {
            "total_bars": len(bars),
            "nec_close_bars": len(nec_pairs),
            "core_ohlcv_bars": len(core_bars),
            "start_date": bars[0][0] if bars else None,
            "end_date": bars[-1][0] if bars else None,
            "last_close": bars[-1][4] if bars else None,
        }

    aux_series: dict[str, list[list[Any]]] = {}
    for aux_id in ("cmd_XPD", "sge_pt", "sge_au100", "eia_gas"):
        pairs = (daily.get(aux_id) or {}).get("pairs") or []
        if pairs:
            aux_series[aux_id] = stitch_benchmark_ohlcv(pairs, None, max_date=max_date)

    eia_api_issues = {
        k: (daily.get(k) or {}).get("issue")
        for k in ("eia_wti", "eia_brent")
        if (daily.get(k) or {}).get("issue")
    }
    if archive.get("oil_inventory_issue"):
        eia_api_issues["oil_inventory"] = archive["oil_inventory_issue"]

    stale_cache: dict[str, Sequence[Sequence[Any]]] = {}
    if archive.get("oil_inventory") and archive["oil_inventory"].get("history"):
        stale_cache["crude_commercial"] = archive["oil_inventory"]["history"]

    eia_fallback = fetch_eia_wpsr_bundle(
        include_live_fetch=include_live_fetch and cutoff is None,
        stale_cache=stale_cache,
    )
    eia_fallback["archive_api_429_issues"] = eia_api_issues

    return {
        "archive": archive,
        "stitched_benchmarks": stitched_benchmarks,
        "stitch_stats": stitch_stats,
        "selected_last": selected_last,
        "aux_series": aux_series,
        "eia_fallback": eia_fallback,
    }
