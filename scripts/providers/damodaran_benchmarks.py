"""Pure-stdlib NYU Stern Damodaran authoritative valuation priors parser & snapshot builder.

Fetches and parses zero-key authoritative datasets published by Prof. Aswath Damodaran
(NYU Stern) using 100% Python 3.12+ standard library (`zipfile`, `xml.etree.ElementTree`,
`html.parser`, `hashlib`, `gir_core.http_transport`):
  1. Country Risk Premiums & ERPs (`ctrypremJuly26.xlsx`, fallback `ctryprem.xlsx`) —
     extracts mature-market ERP, US ERP, volatility multiplier, full country table, and
     dedicated focus entries for US, China, Hong Kong, Japan, and Taiwan.
  2. Eight 2026 97-industry HTML tables:
       - `wacc.html`    (Cost of Equity, Cost of Debt, Tax Rate, WACC)
       - `Betas.html`   (Levered/Unlevered Beta, Cash-Adjusted Unlevered Beta, D/E)
       - `EVA.html`     (ROE, COE, ROC, WACC, Equity EVA, BV of Capital)
       - `ratings.html` (Synthetic Credit Ratings & Default Spreads by Interest Coverage)
       - `vebitda.html` (EV/EBITDA, EV/EBIT, EV/EBIT(1-t), Positive-EBITDA vs All Firms)
       - `pedata.html`  (Current/Trailing/Forward PE, % Money-Losing, 5Y Growth, PEG)
       - `pbvdata.html` (PBV, ROE, EV/Invested Capital, ROIC)
       - `margin.html`  (Gross/Net/Operating Margins, EBITDA/Sales, R&D/Sales, **SBC/Sales**)

Automatically cleans Excel display overflows (`############`, `#N/A`, `#DIV/0!`, `NA`) into
`None` with explicit audit counters and embeds source URLs, fetch timestamps, and SHA-256
receipts into `equity/state/damodaran_priors.json`.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
import io
import json
import math
from pathlib import Path
import re
from typing import Any
import xml.etree.ElementTree as ET
import zipfile

try:
    from ..gir_core import http_transport
    from ..gir_core.time_cst import CST
except ImportError:  # pragma: no cover - direct script execution
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from gir_core import http_transport
    from gir_core.time_cst import CST

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT_PATH = REPO_ROOT / "equity/state/damodaran_priors.json"

DAMODARAN_CTRYPREM_URL = "https://pages.stern.nyu.edu/~adamodar/pc/datasets/ctrypremJuly26.xlsx"
DAMODARAN_CTRYPREM_FALLBACK_URL = "https://pages.stern.nyu.edu/~adamodar/pc/datasets/ctryprem.xlsx"

DAMODARAN_HTML_URLS: dict[str, str] = {
    "wacc": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/wacc.html",
    "betas": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/Betas.html",
    "eva": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/EVA.html",
    "ratings": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/ratings.html",
    "vebitda": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/vebitda.html",
    "pedata": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/pedata.html",
    "pbvdata": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/pbvdata.html",
    "margin": "https://pages.stern.nyu.edu/~adamodar/New_Home_Page/datafile/margin.html",
}

FOCUS_COUNTRY_MAP: dict[str, str] = {
    "United States": "US",
    "China": "CN",
    "Hong Kong": "HK",
    "Japan": "JP",
    "Taiwan": "TW",
}

_OVERFLOW_RE = re.compile(r"^#{3,}$")
_EXCEL_ERR_RE = re.compile(r"^#(?:N/A|DIV/0!|VALUE!|REF!|NAME\?|NUM!|NULL!)$", re.IGNORECASE)
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")
_XLSX_MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_XLSX_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


class _SimpleHTMLTableParser(HTMLParser):
    """Pure-stdlib HTML table extractor preserving empty cells."""

    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._cur_table: list[list[str]] | None = None
        self._cur_row: list[str] | None = None
        self._cur_cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t == "table":
            self._cur_table = []
        elif t == "tr" and self._cur_table is not None:
            self._cur_row = []
        elif t in ("td", "th") and self._cur_row is not None:
            self._cur_cell = []

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("td", "th") and self._cur_cell is not None and self._cur_row is not None:
            text = " ".join(unescape("".join(self._cur_cell)).replace("\xa0", " ").split())
            self._cur_row.append(text)
            self._cur_cell = None
        elif t == "tr" and self._cur_row is not None and self._cur_table is not None:
            if any(c for c in self._cur_row):
                self._cur_table.append(self._cur_row)
            self._cur_row = None
        elif t == "table" and self._cur_table is not None:
            if self._cur_table:
                self.tables.append(self._cur_table)
            self._cur_table = None

    def handle_data(self, data: str) -> None:
        if self._cur_cell is not None:
            self._cur_cell.append(data)


def _decode_text(raw: bytes | str) -> str:
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def clean_damodaran_number(
    raw: Any,
    *,
    is_pct_decimal: bool = False,
) -> tuple[float | None, bool]:
    """Parse a Damodaran table/XLSX numeric cell, cleaning `############` & Excel errors.

    Returns `(value_or_none, was_overflow_or_error)`.
    If `is_pct_decimal=True`, converts decimal ratios (e.g., `0.0442`) into percentage points (`4.42`).
    """
    if raw is None or isinstance(raw, bool):
        return None, False
    if isinstance(raw, (int, float)):
        f = float(raw)
        if not math.isfinite(f):
            return None, True
        return (round(f * 100.0, 4) if is_pct_decimal else round(f, 6)), False

    s = str(raw).strip().replace("\xa0", " ")
    if not s:
        return None, False
    if _OVERFLOW_RE.match(s) or _EXCEL_ERR_RE.match(s):
        return None, True
    if s.upper() in ("NA", "N/A", "NM", "N.M.", "-", "--", "—", "$ -", "$-"):
        return None, False

    neg = False
    cleaned = s.replace("$", "").replace(",", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        neg = True
        cleaned = cleaned[1:-1].strip()
    has_pct_sign = cleaned.endswith("%")
    if has_pct_sign:
        cleaned = cleaned[:-1].strip()
    if not cleaned or cleaned in ("-", "--"):
        return None, False
    try:
        val = float(cleaned)
    except ValueError:
        return None, False
    if not math.isfinite(val):
        return None, True
    if neg:
        val = -abs(val)
    if is_pct_decimal and not has_pct_sign:
        val *= 100.0
    return round(val, 4), False


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _read_xlsx_sheet_rows(xlsx_bytes: bytes, sheet_name_hint: str) -> tuple[str, list[list[str]]]:
    """Pure-stdlib `.xlsx` worksheet reader supporting sparse cell coordinates & sharedStrings."""
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        names = set(zf.namelist())
        ns = {"m": _XLSX_MAIN_NS}
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall("m:si", ns):
                shared_strings.append("".join(t.text or "" for t in si.findall(".//m:t", ns)))

        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rid_to_target: dict[str, str] = {}
        for rel in rels_root:
            rid = rel.attrib.get("Id")
            target = rel.attrib.get("Target")
            if rid and target:
                rid_to_target[rid] = target

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        chosen_name = ""
        chosen_target = ""
        hint_low = sheet_name_hint.strip().lower()
        for sh in wb_root.findall(".//m:sheet", ns):
            sname = sh.attrib.get("name", "")
            rid = sh.attrib.get(f"{{{_XLSX_REL_NS}}}id", "")
            target = rid_to_target.get(rid, "")
            if not target:
                continue
            full_target = target.lstrip("/")
            if not full_target.startswith("xl/"):
                full_target = f"xl/{full_target}"
            if sname.strip().lower() == hint_low:
                chosen_name, chosen_target = sname, full_target
                break
            if not chosen_target and hint_low in sname.strip().lower():
                chosen_name, chosen_target = sname, full_target

        if not chosen_target or chosen_target not in names:
            raise ValueError(f"Worksheet matching {sheet_name_hint!r} not found in XLSX archive")

        s_root = ET.fromstring(zf.read(chosen_target))
        rows: list[list[str]] = []
        for row_el in s_root.findall(".//m:sheetData/m:row", ns):
            row_map: dict[int, str] = {}
            max_col = -1
            seq_col = 0
            for c_el in row_el.findall("m:c", ns):
                ref = c_el.attrib.get("r", "")
                m_ref = _CELL_REF_RE.match(ref)
                if m_ref:
                    col_idx = _col_letters_to_index(m_ref.group(1))
                    seq_col = col_idx + 1
                else:
                    col_idx = seq_col
                    seq_col += 1
                cell_type = c_el.attrib.get("t", "")
                text_val = ""
                if cell_type == "inlineStr":
                    text_val = "".join(t.text or "" for t in c_el.findall(".//m:t", ns))
                else:
                    v_el = c_el.find("m:v", ns)
                    if v_el is not None and v_el.text is not None:
                        if cell_type == "s":
                            s_idx = int(v_el.text)
                            text_val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                        else:
                            text_val = v_el.text
                row_map[col_idx] = text_val.strip()
                if col_idx > max_col:
                    max_col = col_idx
            if max_col >= 0:
                rows.append([row_map.get(i, "") for i in range(max_col + 1)])
        return chosen_name, rows


def parse_ctryprem_xlsx(xlsx_bytes: bytes) -> dict[str, Any]:
    """Parse NYU Damodaran `ctrypremJuly26.xlsx` (`ERPs by country` sheet) using pure stdlib."""
    sheet_name, rows = _read_xlsx_sheet_rows(xlsx_bytes, "ERPs by country")
    mature_erp_pct: float | None = None
    us_erp_pct: float | None = None
    vol_multiplier: float | None = None
    update_note: str | None = None
    cleaned_overflows = 0

    def _first_numeric_in_row(r: list[str], *, is_pct_decimal: bool) -> tuple[float | None, int]:
        ov_cnt = 0
        for cell in r[1:]:
            if not cell:
                continue
            val, ov = clean_damodaran_number(cell, is_pct_decimal=is_pct_decimal)
            ov_cnt += int(ov)
            if val is not None:
                return val, ov_cnt
        return None, ov_cnt

    header_idx: int | None = None
    for idx, row in enumerate(rows[:25]):
        joined = " ".join(row)
        if idx < 10:
            if "Default spreads corrected" in joined or "Date of update" in joined:
                note_cells = [c for c in row if "Default spreads" in c or "update" in c.lower()]
                if note_cells:
                    update_note = " | ".join(note_cells)
            if "mature equity market" in joined.lower() and len(row) >= 2:
                val, ov = _first_numeric_in_row(row, is_pct_decimal=True)
                cleaned_overflows += ov
                if val is not None:
                    mature_erp_pct = val
            elif "risk premium for the us" in joined.lower() and len(row) >= 2:
                val, ov = _first_numeric_in_row(row, is_pct_decimal=True)
                cleaned_overflows += ov
                if val is not None:
                    us_erp_pct = val
            elif "multiplier to use on the default spread" in joined.lower() and len(row) >= 2:
                val, ov = _first_numeric_in_row(row, is_pct_decimal=False)
                cleaned_overflows += ov
                if val is not None:
                    vol_multiplier = val
        if row and row[0].strip().lower() == "country" and any("equity risk premium" in c.lower() for c in row):
            header_idx = idx
            break

    if header_idx is None:
        raise ValueError("Damodaran ctryprem XLSX missing 'Country' header row in 'ERPs by country'")

    countries: dict[str, dict[str, Any]] = {}
    for row in rows[header_idx + 1 :]:
        if len(row) < 6:
            continue
        country = row[0].strip()
        if not country or country.lower() in ("country", "average", "median"):
            continue
        region = row[1].strip() if len(row) > 1 else ""
        rating = row[2].strip() if len(row) > 2 else ""
        def_sp, ov1 = clean_damodaran_number(row[3], is_pct_decimal=True)
        tot_erp, ov2 = clean_damodaran_number(row[4], is_pct_decimal=True)
        crp, ov3 = clean_damodaran_number(row[5], is_pct_decimal=True)
        cds_sp, ov4 = clean_damodaran_number(row[6] if len(row) > 6 else None, is_pct_decimal=True)
        cds_erp, ov5 = clean_damodaran_number(row[7] if len(row) > 7 else None, is_pct_decimal=True)
        cds_crp, ov6 = clean_damodaran_number(row[8] if len(row) > 8 else None, is_pct_decimal=True)
        cleaned_overflows += int(ov1) + int(ov2) + int(ov3) + int(ov4) + int(ov5) + int(ov6)
        if tot_erp is None and crp is None and def_sp is None:
            continue
        countries[country] = {
            "country": country,
            "region": region or None,
            "moodys_rating": rating or None,
            "rating_default_spread_pct": def_sp,
            "total_erp_pct": tot_erp,
            "country_risk_premium_pct": crp,
            "cds_net_spread_pct": cds_sp,
            "cds_total_erp_pct": cds_erp,
            "cds_country_risk_premium_pct": cds_crp,
        }

    if not countries:
        raise ValueError("Damodaran ctryprem XLSX yielded zero country ERP rows")

    focus_markets: dict[str, dict[str, Any]] = {}
    for cname, iso2 in FOCUS_COUNTRY_MAP.items():
        if cname in countries:
            focus_markets[iso2] = dict(countries[cname])

    return {
        "sheet_name": sheet_name,
        "update_note": update_note,
        "mature_market_erp_pct": mature_erp_pct,
        "us_erp_pct": us_erp_pct,
        "equity_to_bond_vol_multiplier": vol_multiplier,
        "country_count": len(countries),
        "cleaned_overflow_cells": cleaned_overflows,
        "focus_markets": focus_markets,
        "countries": countries,
    }


def _extract_primary_html_table(html_payload: bytes | str) -> list[list[str]]:
    text = _decode_text(html_payload)
    parser = _SimpleHTMLTableParser()
    parser.feed(text)
    if not parser.tables:
        raise ValueError("Damodaran HTML page contains no parseable <table>")
    return max(parser.tables, key=len)


def _find_industry_header_row(rows: list[list[str]]) -> int:
    for idx, row in enumerate(rows[:10]):
        if row and "industry name" in row[0].lower():
            return idx
    raise ValueError("Damodaran industry HTML table missing 'Industry Name' header row")


def _parse_industry_table(
    html_payload: bytes | str,
    *,
    field_specs: tuple[tuple[int, str], ...],
    table_name: str,
) -> dict[str, Any]:
    rows = _extract_primary_html_table(html_payload)
    hdr_idx = _find_industry_header_row(rows)
    industries: dict[str, dict[str, Any]] = {}
    market_totals: dict[str, dict[str, Any]] = {}
    cleaned_overflows = 0

    for row in rows[hdr_idx + 1 :]:
        if len(row) < 2:
            continue
        name = row[0].strip()
        if not name or name.lower() == "industry name":
            continue
        firms_val, ov_f = clean_damodaran_number(row[1])
        cleaned_overflows += int(ov_f)
        rec: dict[str, Any] = {
            "industry": name,
            "num_firms": int(round(firms_val)) if firms_val is not None else None,
        }
        for col_idx, field_name in field_specs:
            raw_cell = row[col_idx] if col_idx < len(row) else None
            val, ov = clean_damodaran_number(raw_cell)
            cleaned_overflows += int(ov)
            rec[field_name] = val

        if name.lower().startswith("total market"):
            market_totals[name] = rec
        else:
            industries[name] = rec

    if not industries:
        raise ValueError(f"Damodaran {table_name} HTML table yielded zero industry rows")

    return {
        "table": table_name,
        "industry_count": len(industries),
        "total_rows_parsed": len(industries) + len(market_totals),
        "cleaned_overflow_cells": cleaned_overflows,
        "market_totals": market_totals,
        "industries": industries,
    }


def parse_wacc_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `wacc.html` industry Cost of Equity / Debt / WACC table."""
    return _parse_industry_table(
        html_payload,
        table_name="wacc",
        field_specs=(
            (2, "beta"),
            (3, "cost_of_equity_pct"),
            (4, "equity_weight_pct"),
            (5, "stock_std_dev_pct"),
            (6, "cost_of_debt_pct"),
            (7, "tax_rate_pct"),
            (8, "after_tax_cost_of_debt_pct"),
            (9, "debt_weight_pct"),
            (10, "wacc_pct"),
        ),
    )


def parse_betas_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `Betas.html` industry levered/unlevered & cash-adjusted beta table."""
    return _parse_industry_table(
        html_payload,
        table_name="betas",
        field_specs=(
            (2, "beta"),
            (3, "de_ratio_pct"),
            (4, "effective_tax_rate_pct"),
            (5, "unlevered_beta"),
            (6, "cash_to_firm_value_pct"),
            (7, "unlevered_beta_corrected_for_cash"),
            (8, "hilo_risk"),
            (9, "equity_std_dev_pct"),
            (10, "operating_income_std_dev_10y_pct"),
        ),
    )


def parse_eva_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `EVA.html` industry ROE/COE/ROC/WACC & Economic Value Added table."""
    return _parse_industry_table(
        html_payload,
        table_name="eva",
        field_specs=(
            (2, "beta"),
            (3, "roe_pct"),
            (4, "cost_of_equity_pct"),
            (5, "roe_minus_coe_pct"),
            (6, "bv_equity_usd_m"),
            (7, "equity_eva_usd_m"),
            (8, "roc_pct"),
            (9, "cost_of_capital_pct"),
            (10, "roc_minus_wacc_pct"),
            (11, "bv_capital_usd_m"),
        ),
    )


def parse_vebitda_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `vebitda.html` EV/EBITDA & EV/EBIT multiples (positive EBITDA vs all firms)."""
    return _parse_industry_table(
        html_payload,
        table_name="vebitda",
        field_specs=(
            (2, "ev_ebitdard_positive"),
            (3, "ev_ebitda_positive"),
            (4, "ev_ebit_positive"),
            (5, "ev_ebit_after_tax_positive"),
            (6, "ev_ebitdard_all"),
            (7, "ev_ebitda_all"),
            (8, "ev_ebit_all"),
            (9, "ev_ebit_after_tax_all"),
        ),
    )


def parse_pedata_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `pedata.html` Current/Trailing/Forward PE, 5Y growth & PEG ratios."""
    return _parse_industry_table(
        html_payload,
        table_name="pedata",
        field_specs=(
            (2, "pct_money_losing_firms"),
            (3, "current_pe"),
            (4, "trailing_pe"),
            (5, "forward_pe"),
            (6, "agg_mkt_cap_to_ni_all"),
            (7, "agg_mkt_cap_to_ni_profitable"),
            (8, "expected_growth_5y_pct"),
            (9, "peg_ratio"),
        ),
    )


def parse_pbvdata_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `pbvdata.html` PBV, ROE, EV/Invested Capital & ROIC table."""
    return _parse_industry_table(
        html_payload,
        table_name="pbvdata",
        field_specs=(
            (2, "pbv"),
            (3, "roe_pct"),
            (4, "ev_invested_capital"),
            (5, "roic_pct"),
        ),
    )


def parse_margin_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `margin.html` industry margin structure including `sbc_sales_pct`."""
    return _parse_industry_table(
        html_payload,
        table_name="margin",
        field_specs=(
            (2, "gross_margin_pct"),
            (3, "net_margin_pct"),
            (4, "pretax_pre_sbc_op_margin_pct"),
            (5, "pretax_unadj_op_margin_pct"),
            (6, "aftertax_unadj_op_margin_pct"),
            (7, "pretax_lease_adj_margin_pct"),
            (8, "aftertax_lease_adj_margin_pct"),
            (9, "pretax_lease_rd_adj_margin_pct"),
            (10, "aftertax_lease_rd_adj_margin_pct"),
            (11, "ebitda_sales_pct"),
            (12, "ebitdasga_sales_pct"),
            (13, "ebitdard_sales_pct"),
            (14, "cogs_sales_pct"),
            (15, "rd_sales_pct"),
            (16, "sga_sales_pct"),
            (17, "sbc_sales_pct"),
            (18, "lease_expense_sales_pct"),
        ),
    )


def parse_ratings_html(html_payload: bytes | str) -> dict[str, Any]:
    """Parse Damodaran `ratings.html` synthetic credit rating & default spread lookup tables."""
    rows = _extract_primary_html_table(html_payload)
    large_non_fin: list[dict[str, Any]] = []
    financial_or_small: list[dict[str, Any]] = []
    cleaned_overflows = 0

    for row in rows:
        if len(row) < 4:
            continue
        lo_l, ov1 = clean_damodaran_number(row[0])
        hi_l, ov2 = clean_damodaran_number(row[1])
        rating_l = row[2].strip()
        sp_l, ov3 = clean_damodaran_number(row[3])
        cleaned_overflows += int(ov1) + int(ov2) + int(ov3)
        if lo_l is not None and hi_l is not None and rating_l and sp_l is not None:
            large_non_fin.append({
                "icr_gt": lo_l,
                "icr_lte": hi_l,
                "rating": rating_l,
                "default_spread_pct": sp_l,
            })

        if len(row) >= 9:
            lo_r, ov4 = clean_damodaran_number(row[5])
            hi_r, ov5 = clean_damodaran_number(row[6])
            rating_r = row[7].strip()
            sp_r, ov6 = clean_damodaran_number(row[8])
            cleaned_overflows += int(ov4) + int(ov5) + int(ov6)
            if lo_r is not None and hi_r is not None and rating_r and sp_r is not None:
                financial_or_small.append({
                    "icr_gt": lo_r,
                    "icr_lte": hi_r,
                    "rating": rating_r,
                    "default_spread_pct": sp_r,
                })

    if not large_non_fin:
        raise ValueError("Damodaran ratings.html yielded zero synthetic rating bands")

    return {
        "table": "ratings",
        "cleaned_overflow_cells": cleaned_overflows,
        "large_non_financial": large_non_fin,
        "financial_services": financial_or_small,
    }


def lookup_synthetic_rating(
    interest_coverage: float,
    ratings_data: dict[str, Any],
    *,
    is_financial: bool = False,
) -> dict[str, Any] | None:
    """Map an interest coverage ratio to Damodaran synthetic credit rating & default spread."""
    bands = ratings_data.get("financial_services" if is_financial else "large_non_financial") or []
    for band in bands:
        if band["icr_gt"] < interest_coverage <= band["icr_lte"]:
            return dict(band)
    if bands:
        if interest_coverage <= bands[0]["icr_gt"]:
            return dict(bands[0])
        if interest_coverage > bands[-1]["icr_lte"]:
            return dict(bands[-1])
    return None


_HTML_PARSERS: dict[str, Any] = {
    "wacc": parse_wacc_html,
    "betas": parse_betas_html,
    "eva": parse_eva_html,
    "ratings": parse_ratings_html,
    "vebitda": parse_vebitda_html,
    "pedata": parse_pedata_html,
    "pbvdata": parse_pbvdata_html,
    "margin": parse_margin_html,
}


def assemble_damodaran_priors_snapshot(
    *,
    country_erp: dict[str, Any],
    parsed_tables: dict[str, dict[str, Any]],
    source_receipts: dict[str, dict[str, Any]],
    fetched_at_utc: str | None = None,
) -> dict[str, Any]:
    """Merge country ERPs, synthetic ratings, and 7 industry HTML tables into canonical snapshot."""
    now_utc = (
        datetime.fromisoformat(fetched_at_utc)
        if fetched_at_utc
        else datetime.now(timezone.utc)
    )
    merged_industries: dict[str, dict[str, Any]] = {}
    market_totals: dict[str, dict[str, Any]] = {}
    overflow_total = int(country_erp.get("cleaned_overflow_cells") or 0)

    for tbl_key, tbl_data in parsed_tables.items():
        overflow_total += int(tbl_data.get("cleaned_overflow_cells") or 0)
        if tbl_key == "ratings":
            continue
        for ind_name, row in (tbl_data.get("industries") or {}).items():
            entry = merged_industries.setdefault(ind_name, {"industry": ind_name})
            if entry.get("num_firms") is None and row.get("num_firms") is not None:
                entry["num_firms"] = row["num_firms"]
            entry[tbl_key] = {
                k: v for k, v in row.items() if k not in ("industry", "num_firms")
            }
        for tot_name, row in (tbl_data.get("market_totals") or {}).items():
            t_entry = market_totals.setdefault(tot_name, {"industry": tot_name})
            t_entry[tbl_key] = {k: v for k, v in row.items() if k != "industry"}

    # Convenience top-level shortcuts per industry for downstream valuation engines
    for entry in merged_industries.values():
        wacc_d = entry.get("wacc") or {}
        beta_d = entry.get("betas") or {}
        eva_d = entry.get("eva") or {}
        ve_d = entry.get("vebitda") or {}
        pe_d = entry.get("pedata") or {}
        pbv_d = entry.get("pbvdata") or {}
        mgn_d = entry.get("margin") or {}
        entry["summary"] = {
            "wacc_pct": wacc_d.get("wacc_pct"),
            "cost_of_equity_pct": wacc_d.get("cost_of_equity_pct"),
            "beta": wacc_d.get("beta") if wacc_d.get("beta") is not None else beta_d.get("beta"),
            "unlevered_beta": beta_d.get("unlevered_beta"),
            "unlevered_beta_cash_adj": beta_d.get("unlevered_beta_corrected_for_cash"),
            "roe_pct": pbv_d.get("roe_pct") if pbv_d.get("roe_pct") is not None else eva_d.get("roe_pct"),
            "roic_pct": pbv_d.get("roic_pct") if pbv_d.get("roic_pct") is not None else eva_d.get("roc_pct"),
            "ev_ebitda_positive": ve_d.get("ev_ebitda_positive"),
            "forward_pe": pe_d.get("forward_pe"),
            "pbv": pbv_d.get("pbv"),
            "gross_margin_pct": mgn_d.get("gross_margin_pct"),
            "net_margin_pct": mgn_d.get("net_margin_pct"),
            "ebitda_sales_pct": mgn_d.get("ebitda_sales_pct"),
            "sbc_sales_pct": mgn_d.get("sbc_sales_pct"),
        }

    payload: dict[str, Any] = {
        "schema_version": "damodaran_priors_v1",
        "provider": "nyu_stern_damodaran",
        "tier": "L1_authoritative_benchmark",
        "fetched_at_utc": now_utc.isoformat(),
        "fetched_at_cst": now_utc.astimezone(CST).isoformat(),
        "cleaned_overflow_cells_total": overflow_total,
        "sources": source_receipts,
        "country_erp": {
            "sheet_name": country_erp.get("sheet_name"),
            "update_note": country_erp.get("update_note"),
            "mature_market_erp_pct": country_erp.get("mature_market_erp_pct"),
            "us_erp_pct": country_erp.get("us_erp_pct"),
            "equity_to_bond_vol_multiplier": country_erp.get("equity_to_bond_vol_multiplier"),
            "country_count": country_erp.get("country_count"),
            "focus_markets": country_erp.get("focus_markets") or {},
            "countries": country_erp.get("countries") or {},
        },
        "synthetic_ratings": parsed_tables.get("ratings") or {},
        "industry_count": len(merged_industries),
        "market_totals": market_totals,
        "industries": dict(sorted(merged_industries.items())),
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload["snapshot_sha256"] = sha256(canonical).hexdigest()
    return payload


def fetch_damodaran_priors_live(*, timeout: int = 25) -> dict[str, Any]:
    """Live-fetch Damodaran `ctrypremJuly26.xlsx` + 8 HTML tables via `gir_core.http_transport`."""
    receipts: dict[str, dict[str, Any]] = {}

    # 1. Country ERP XLSX (primary July 2026 release with canonical fallback)
    xlsx_raw: bytes | None = None
    last_exc: Exception | None = None
    for url in (DAMODARAN_CTRYPREM_URL, DAMODARAN_CTRYPREM_FALLBACK_URL):
        try:
            raw, rec = http_transport.fetch_with_receipt(url, timeout=timeout)
            xlsx_raw = raw
            receipts["ctryprem_xlsx"] = rec.as_dict()
            break
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
    if xlsx_raw is None:
        raise RuntimeError(f"Failed to fetch Damodaran country ERP workbook: {last_exc}") from last_exc

    country_erp = parse_ctryprem_xlsx(xlsx_raw)

    # 2. Eight 97-industry & synthetic rating HTML tables
    parsed_tables: dict[str, dict[str, Any]] = {}
    for key, url in DAMODARAN_HTML_URLS.items():
        raw, rec = http_transport.fetch_with_receipt(url, timeout=timeout)
        receipts[key] = rec.as_dict()
        parsed_tables[key] = _HTML_PARSERS[key](raw)

    return assemble_damodaran_priors_snapshot(
        country_erp=country_erp,
        parsed_tables=parsed_tables,
        source_receipts=receipts,
    )


def fetch_and_save_damodaran_priors(
    out_path: Path | str = DEFAULT_OUT_PATH,
    *,
    timeout: int = 25,
) -> dict[str, Any]:
    """Fetch live Damodaran datasets and atomically persist `damodaran_priors.json`."""
    snapshot = fetch_damodaran_priors_live(timeout=timeout)
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")
    tmp_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp_path.replace(target)
    return snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch NYU Damodaran valuation priors into JSON.")
    parser.add_argument("--out", default=str(DEFAULT_OUT_PATH), help="Output JSON path")
    parser.add_argument("--timeout", type=int, default=25, help="Per-request HTTP timeout (seconds)")
    args = parser.parse_args(argv)
    snap = fetch_and_save_damodaran_priors(args.out, timeout=args.timeout)
    print(
        json.dumps(
            {
                "ok": True,
                "out": str(args.out),
                "fetched_at_cst": snap["fetched_at_cst"],
                "country_count": snap["country_erp"]["country_count"],
                "focus_markets": sorted(snap["country_erp"]["focus_markets"].keys()),
                "industry_count": snap["industry_count"],
                "cleaned_overflow_cells_total": snap["cleaned_overflow_cells_total"],
                "snapshot_sha256": snap["snapshot_sha256"],
            },
            ensure_ascii=False,
        )
    )
    return 0


__all__ = [
    "DAMODARAN_CTRYPREM_FALLBACK_URL",
    "DAMODARAN_CTRYPREM_URL",
    "DAMODARAN_HTML_URLS",
    "DEFAULT_OUT_PATH",
    "FOCUS_COUNTRY_MAP",
    "assemble_damodaran_priors_snapshot",
    "clean_damodaran_number",
    "fetch_and_save_damodaran_priors",
    "fetch_damodaran_priors_live",
    "lookup_synthetic_rating",
    "parse_betas_html",
    "parse_ctryprem_xlsx",
    "parse_eva_html",
    "parse_margin_html",
    "parse_pbvdata_html",
    "parse_pedata_html",
    "parse_ratings_html",
    "parse_vebitda_html",
    "parse_wacc_html",
]

if __name__ == "__main__":
    raise SystemExit(main())
