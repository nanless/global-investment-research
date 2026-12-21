"""Validate full-year HK-listed ordinary-share earnings and quote-day currency translation.

The default check uses Python's standard library and the archived evidence.
check-documents optionally checks the PDF bytes and quoted lines using PyMuPDF.
"""

import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.http_transport import AccessionCAS, normalize_accession_key
    from .state_transaction import state_read_lock
else:
    from gir_core.http_transport import AccessionCAS, normalize_accession_key
    from state_transaction import state_read_lock

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = Path("equity/state/hk_annual_evidence")
ACCESSION_CAS_DIR = Path("equity/state/accession_cas")
UNITS = {
    "HKD": ("HKD", 1),
    "HKc": ("HKD", 100),
    "USD": ("USD", 1),
    "USc": ("USD", 100),
    "CNY": ("CNY", 1),
    "CNc": ("CNY", 100),
}
HEX = re.compile(r"[0-9a-f]{64}")
HKEX = "www1.hkexnews.hk"
# This manually reviewed extract was checked against the original HKEX pages.
# A new source/period/share class requires another reviewed extract, not a rolling FX refresh.
REVIEWED_DOCUMENTS = frozenset({"74128bd91cea6012e443b2a82a47877e7913bf9042ad2ef93126466e04922208"})
DOCUMENT_FIELDS = (
    "key", "period_end", "source_url", "source_query", "source_pdf_sha256", "filed", "filing_time", "page",
    "quote", "reported_number", "unit", "share_basis", "support_page", "support_quote",
)


def hkex_accession_key(news_id_or_url: str) -> str:
    """Build canonical `hkex:<news_id>` accession key from an HKEXnews PDF URL or ID."""
    raw = str(news_id_or_url or "").strip()
    m = re.search(r"/(\d{13})\.pdf(?:$|[?#])", raw, re.IGNORECASE)
    ident = m.group(1) if m else re.sub(r"[^A-Za-z0-9._-]+", "-", raw).strip("-")
    if not ident:
        raise ValueError("港交所公告编号无效")
    return normalize_accession_key(f"hkex:{ident}")


def archive_hkex_pdf_to_cas(
    root: Path | str,
    news_id_or_url: str,
    raw: bytes,
    *,
    url: str,
    metadata: dict | None = None,
) -> str:
    """Archive an HKEX annual filing PDF immutably into `AccessionCAS` under `hkex:<id>`."""
    cas = AccessionCAS(Path(root) / ACCESSION_CAS_DIR)
    key = hkex_accession_key(news_id_or_url)
    rec = cas.put_bytes(key, raw, url=url, metadata=metadata)
    return rec.accession_key


def load_hkex_pdf_from_cas(root: Path | str, news_id_or_url: str) -> bytes | None:
    """Load verified HKEX PDF bytes offline from `AccessionCAS`."""
    cas = AccessionCAS(Path(root) / ACCESSION_CAS_DIR)
    return cas.get_bytes(hkex_accession_key(news_id_or_url))


_HK_NUM_RE = r"[-−]?\s*\d{1,3}(?:,\d{3})*(?:\.\d+)?|\(\d{1,3}(?:,\d{3})*(?:\.\d+)?\)|[-−]?\s*\d+(?:\.\d+)?"
_HK_CCY_PREFIX_RE = (
    r"(HK\s*cents?|HKc|港仙|US\s*cents?|USc|美仙|"
    r"RMB\s*(?:cents?|fen)|CNc|人民幣分|人民币分|"
    r"HK\$|HKD|港元|港幣|港币|US\$|USD|美元|RMB|CNY|人民幣|人民币)"
)


def _parse_hk_metric_num(raw: str) -> float | None:
    s = str(raw or "").strip().replace(",", "").replace("−", "-")
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    try:
        val = float(s)
        return -val if neg else val
    except ValueError:
        return None


def _normalize_hk_currency_token(tok: str | None) -> tuple[str | None, float]:
    """Map an HKEX currency/cents token to `(canonical_unit, per_share_scale)`."""
    if not tok:
        return None, 1.0
    low = re.sub(r"\s+", " ", tok.strip()).lower()
    if low in ("hkc", "hk cent", "hk cents", "港仙"):
        return "HKc", 0.01
    if low in ("usc", "us cent", "us cents", "美仙"):
        return "USc", 0.01
    if low in ("cnc", "rmb fen", "rmb cent", "rmb cents", "人民幣分", "人民币分"):
        return "RMB_fen", 0.01
    if low in ("hk$", "hkd", "港元", "港幣", "港币"):
        return "HKD", 1.0
    if low in ("us$", "usd", "美元"):
        return "USD", 1.0
    if low in ("rmb", "cny", "人民幣", "人民币"):
        return "CNY", 1.0
    return None, 1.0


def _detect_hk_table_currency_and_scale(text: str) -> tuple[str | None, float]:
    """Detect statement-level currency (`HKD`/`USD`/`CNY`) and scale (`1.0`/`1e3`/`1e6`) from header/table context."""
    # Look for explicit header declarations like `HK$'000`, `US$ million`, `RMB in millions`, `港幣百萬元`, `人民幣千元`
    scale_patterns = (
        (
            r"(?:HK\$|HKD|Hong\s+Kong\s+dollars?|港幣|港元|港币)[^.\n]{0,20}?(?:'000,000|millions?|百萬|百万)",
            "HKD",
            1e6,
        ),
        (
            r"(?:US\$|USD|U\.?S\.?\s+dollars?|美元)[^.\n]{0,20}?(?:'000,000|millions?|百萬|百万)",
            "USD",
            1e6,
        ),
        (
            r"(?:RMB|CNY|Renminbi|人民幣|人民币)[^.\n]{0,20}?(?:'000,000|millions?|百萬|百万)",
            "CNY",
            1e6,
        ),
        (
            r"(?:HK\$|HKD|Hong\s+Kong\s+dollars?|港幣|港元|港币)[^.\n]{0,20}?(?:'000|thousands?|千元)",
            "HKD",
            1e3,
        ),
        (
            r"(?:US\$|USD|U\.?S\.?\s+dollars?|美元)[^.\n]{0,20}?(?:'000|thousands?|千元)",
            "USD",
            1e3,
        ),
        (
            r"(?:RMB|CNY|Renminbi|人民幣|人民币)[^.\n]{0,20}?(?:'000|thousands?|千元)",
            "CNY",
            1e3,
        ),
    )
    for pat, ccy, scale in scale_patterns:
        if re.search(pat, text, re.IGNORECASE):
            return ccy, scale

    # Standalone scale header without currency repeated on same phrase (e.g. `in millions` / `'000`)
    scale = 1.0
    if re.search(r"(?:in\s+millions?|'000,000|百萬元|百万元)", text, re.IGNORECASE):
        scale = 1e6
    elif re.search(r"(?:in\s+thousands?|'000|千元)", text, re.IGNORECASE):
        scale = 1e3

    # Currency fallback from header or inline mentions
    for pat, ccy in (
        (r"\b(?:HK\$|HKD|Hong\s+Kong\s+dollars?)\b|HK\$|港幣|港元|港币", "HKD"),
        (r"\b(?:US\$|USD|U\.?S\.?\s+dollars?)\b|US\$|美元", "USD"),
        (r"\b(?:RMB|CNY|Renminbi)\b|人民幣|人民币", "CNY"),
    ):
        if re.search(pat, text, re.IGNORECASE):
            return ccy, scale
    return None, scale


def _extract_value_from_hk_line(
    tail: str,
    *,
    is_percent: bool = False,
    is_per_share: bool = False,
) -> tuple[float | None, str | None, float]:
    """Extract the first true financial value from a table line remainder, skipping Note column integers."""
    line = tail.split("\n", 1)[0].strip()
    if not line:
        return None, None, 1.0

    # Strip leading colon/punctuation and optional explicit `Note 4` / `附註 4` column
    line = re.sub(r"^[\s:：]+", "", line)
    line = re.sub(
        r"^(?:Notes?|附註|附注)\s*\d{1,3}(?:\([a-z0-9]+\)|[a-z])?\s+",
        "",
        line,
        flags=re.IGNORECASE,
    )

    if is_percent:
        m_pct = re.search(r"(" + _HK_NUM_RE + r")\s*%", line)
        if m_pct:
            return _parse_hk_metric_num(m_pct.group(1)), None, 1.0
        return None, None, 1.0

    # Skip bare Note column integer (e.g. `4  123,456` or `(4)  123,456` or `12(a)  45,678`
    # or `15  HK$ 1.75`) whenever followed on the same line by a true financial value.
    note_skip = re.match(
        r"^(?:\(\d{1,2}\)|\d{1,2}(?:\([a-z0-9]+\)|[a-z])?)\s+(?=(?:" + _HK_CCY_PREFIX_RE + r"\s*)?(?:" + _HK_NUM_RE + r"))",
        line,
        re.IGNORECASE,
    )
    if note_skip:
        candidate_rest = line[note_skip.end() :]
        # Only skip when the leading token is a bare Note integer AND the next token is a financial amount
        # (has currency symbol, comma, decimal, >=3 digits, or is a per-share amount with explicit unit/decimal).
        first_tok = line[: note_skip.end()].strip()
        is_bare_note = bool(re.fullmatch(r"\(?\d{1,2}(?:\([a-z0-9]+\)|[a-z])?\)?", first_tok, re.IGNORECASE))
        next_has_ccy = bool(re.match(_HK_CCY_PREFIX_RE, candidate_rest, re.IGNORECASE))
        m_next_num = re.match(r"(?:" + _HK_CCY_PREFIX_RE + r"\s*)?(" + _HK_NUM_RE + r")", candidate_rest, re.IGNORECASE)
        next_num_str = m_next_num.group(2) if m_next_num else ""
        next_looks_financial = (
            next_has_ccy
            or "," in next_num_str
            or "." in next_num_str
            or len(re.sub(r"\D", "", next_num_str)) >= 3
            or (is_per_share and bool(re.search(_HK_CCY_PREFIX_RE, candidate_rest, re.IGNORECASE)))
        )
        if is_bare_note and next_looks_financial:
            line = candidate_rest

    # Prefix currency/cents unit + number (e.g. `US$ 38,500.5`, `HKc 161.8`)
    m_pref = re.match(
        r"^(?:" + _HK_CCY_PREFIX_RE + r")?\s*(" + _HK_NUM_RE + r")(?:\s*(" + _HK_CCY_PREFIX_RE + r"))?",
        line,
        re.IGNORECASE,
    )
    if not m_pref:
        return None, None, 1.0
    val = _parse_hk_metric_num(m_pref.group(2))
    if val is None:
        return None, None, 1.0
    unit_tok = m_pref.group(1) or m_pref.group(3)
    unit_norm, scale = _normalize_hk_currency_token(unit_tok)
    return val, unit_norm, scale


def extract_hk_financial_metrics(text: str) -> dict[str, object]:
    """Extract structured HKEX annual filing metrics (`revenue`, `net_income`, `ocf`, `roe_pct`, `bvps`,
    `dps`, `embedded_value_per_share`) with currency (`HKD`/`USD`/`CNY`), table scale (`1.0`/`1e3`/`1e6`),
    per-share cents (`HKc`/`USc`/`RMB_fen`), and Note-column integer filtering.

    Pure stdlib bilingual (EN/ZH-HK) table-line parser; omits absent fields without guessing.
    """
    norm = str(text or "")
    metrics: dict[str, object] = {}
    per_share_units: dict[str, str] = {}
    per_share_scales: dict[str, float] = {}
    observed_line_ccys: list[str] = []

    def _match_line(
        label_pattern: str,
        *,
        is_percent: bool = False,
        is_per_share: bool = False,
    ) -> tuple[float | None, str | None, float]:
        for m in re.finditer(label_pattern, norm, re.IGNORECASE):
            val, unit, scale = _extract_value_from_hk_line(
                norm[m.end() :],
                is_percent=is_percent,
                is_per_share=is_per_share,
            )
            if val is not None:
                return val, unit, scale
        return None, None, 1.0

    rev, rev_u, _ = _match_line(
        r"(?:Total\s+revenue|Revenue|Turnover|營業額|營業收入|收入總額|收益)",
    )
    if rev is not None:
        metrics["revenue"] = rev
        if rev_u in ("HKD", "USD", "CNY"):
            observed_line_ccys.append(rev_u)

    ni, ni_u, _ = _match_line(
        r"(?:Profit\s+attributable\s+to\s+(?:equity\s+holders|shareholders|owners)(?:\s+of\s+the\s+Company)?|本公司(?:擁有人|股東)應佔(?:溢利|淨利潤|利潤)|歸屬於母公司股東的淨利潤)",
    )
    if ni is not None:
        metrics["net_income"] = ni
        if ni_u in ("HKD", "USD", "CNY"):
            observed_line_ccys.append(ni_u)

    ocf, ocf_u, _ = _match_line(
        r"(?:Net\s+cash\s+(?:generated\s+from|from|used\s+in)\s+operating\s+activities|經營活動(?:所得|產生之|產生的)現金(?:流量)?淨額)",
    )
    if ocf is not None:
        metrics["ocf"] = ocf
        if ocf_u in ("HKD", "USD", "CNY"):
            observed_line_ccys.append(ocf_u)

    roe, _, _ = _match_line(
        r"(?:Return\s+on\s+(?:average\s+)?(?:shareholders['’]?\s+)?equity|ROE|股本回報率|加權平均淨資產收益率)",
        is_percent=True,
    )
    if roe is not None:
        metrics["roe_pct"] = roe

    bvps, bvps_u, bvps_s = _match_line(
        r"(?:Net\s+asset\s+value\s+per\s+share|Book\s+value\s+per\s+share|每股(?:資產)?淨值|每股淨資產)",
        is_per_share=True,
    )
    if bvps is not None:
        metrics["bvps"] = bvps
        if bvps_u:
            per_share_units["bvps"] = bvps_u
            per_share_scales["bvps"] = bvps_s

    dps, dps_u, dps_s = _match_line(
        r"(?:Total\s+dividends?\s+per\s+share|Dividends?\s+per\s+share|Full[- ]year\s+dividend\s+per\s+share|每股(?:全年)?(?:股息|派息))",
        is_per_share=True,
    )
    if dps is not None:
        metrics["dps"] = dps
        if dps_u:
            per_share_units["dps"] = dps_u
            per_share_scales["dps"] = dps_s

    ev_ps, ev_u, ev_s = _match_line(
        r"(?:Embedded\s+value\s+per\s+share|EV\s+per\s+share|每股內含價值|每股内含价值)",
        is_per_share=True,
    )
    if ev_ps is not None:
        metrics["embedded_value_per_share"] = ev_ps
        if ev_u:
            per_share_units["embedded_value_per_share"] = ev_u
            per_share_scales["embedded_value_per_share"] = ev_s

    if metrics:
        hdr_ccy, unit_scale = _detect_hk_table_currency_and_scale(norm)
        resolved_ccy = observed_line_ccys[0] if observed_line_ccys else hdr_ccy
        if resolved_ccy:
            metrics["currency"] = resolved_ccy
        metrics["unit_scale"] = unit_scale
        if per_share_units:
            metrics["per_share_units"] = per_share_units
            metrics["per_share_scales"] = per_share_scales

    return metrics


def read_bundle_with_digest(root):
    root = Path(root)
    with state_read_lock(root):
        folder = root / DIRECTORY
        digest = json.loads((folder / "latest.json").read_bytes())["sha256"]
        if not HEX.fullmatch(digest):
            raise ValueError("年报凭证索引失效")
        raw = (folder / (digest + ".json")).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("年报凭证摘要不符")
        return digest, json.loads(raw)


def read_bundle(root):
    return read_bundle_with_digest(root)[1]


def reported_eps(number, unit):
    if (
        not re.fullmatch(r"(?:\d+(?:\.\d+)?|\(\d+(?:\.\d+)?\))", number)
        or unit not in UNITS
    ):
        raise ValueError("每股盈利符号或计量单位不符")
    currency, denom = UNITS[unit]
    amount = Decimal(number.strip("()")) / denom
    return currency, (-amount if number.startswith("(") else amount)


def check_fx(fx, goal):
    observation = datetime.fromisoformat(fx["observed_at"])
    if observation.tzinfo is None:
        raise ValueError("汇率时点缺少时区")
    observation = observation.astimezone(ZoneInfo("Asia/Hong_Kong"))
    if fx.get("retrieved_at"):
        retrieved = datetime.fromisoformat(fx["retrieved_at"])
        if retrieved.tzinfo is None or retrieved < observation:
            raise ValueError("人民币中间价收件时刻早于官方公布时刻")
    if (
        fx["date"] != goal
        or observation.date().isoformat() != goal
        or observation.hour >= 16
        or fx["source_url"]
        != f"https://www.chinamoney.com.cn/r/cms/www/chinamoney/data/fx/ccpr-notice{goal}.json"
        or not HEX.fullmatch(fx["source_sha256"])
    ):
        raise ValueError("人民币中间价的日期、出处或观察时刻不符")
    usd = Decimal(fx["cny_per_usd"])
    hkd = Decimal(fx["cny_per_hkd"])
    if (
        min(usd, hkd) <= 0
        or f"1美元对人民币{usd}元，1港元对人民币{hkd}元" != fx["source_excerpt"]
    ):
        raise ValueError("人民币中间价的方向或原文不符")
    return {"HKD": Decimal(1), "CNY": Decimal(1) / hkd, "USD": usd / hkd}


def materialize(bundle):
    if bundle["schema"] != 1:
        raise ValueError("年报凭证版本异常")
    goal = bundle["goal"]
    quote_day = date.fromisoformat(goal)
    rates = check_fx(bundle["fx"], goal)
    rows = {}
    seen = set()
    for r in bundle["rows"]:
        key = r["key"]
        if key in seen or not re.fullmatch(r"hk-stock:\d{5}\.HK", key):
            raise ValueError("港股代码重复或格式异常")
        seen.add(key)
        if r.get("exclusion"):
            continue
        period_end = date.fromisoformat(r["period_end"])
        filed = date.fromisoformat(r["filed"])
        source = urlsplit(r["source_url"])
        filing_time = datetime.fromisoformat(r["filing_time"])
        if (
            filing_time.tzinfo is None
            or filing_time.astimezone(ZoneInfo("Asia/Hong_Kong")).date() != filed
        ):
            raise ValueError("披露时刻与交易所日期不符")
        if (
            source.scheme != "https"
            or source.hostname != HKEX
            or not re.fullmatch(
                r"/listedco/listconews/sehk/\d{4}/\d{4}/\d{13}\.pdf", source.path
            )
            or not HEX.fullmatch(r["source_pdf_sha256"])
            or r["page"] < 1
            or not (period_end < filed < quote_day)
            or (quote_day - period_end).days > 465
        ):
            raise ValueError("全年披露的出处、日期或页码异常")
        if (
            r["share_basis"]
            not in (
                "普通股每股法定摊薄盈利",
                "发行人明确无潜在普通股，基本EPS等于摊薄等值",
            )
            or r["reported_number"] not in r["quote"]
        ):
            raise ValueError("普通股EPS原数或口径缺失")
        if "等值" in r["share_basis"] and (
            r.get("support_page", 0) < 1
            or r.get("support_quote")
            != "there were no potential ordinary shares in issue"
        ):
            raise ValueError("摊薄等值缺发行人直接说明")
        action = r["action_check"]
        if (
            action["first_date"] > r["period_end"]
            or action["last_date"] != goal
            or any(r["period_end"] < item[0] <= goal for item in action["splits"])
        ):
            raise ValueError("报告期后股本拆合记录需要复核")
        currency, value = reported_eps(r["reported_number"], r["unit"])
        fx = bundle["fx"]
        use_fx = currency != "HKD"
        entry = {
            "value": float(round(value * rates[currency], 8)),
            "currency": "HKD",
            "original_value": float(value),
            "original_currency": currency,
            "fx_rate": float(rates[currency]),
            "fx_date": fx["date"] if use_fx else None,
            "fx_url": fx["source_url"] if use_fx else None,
            "fx_observed_at": fx["observed_at"] if use_fx else None,
            "period_end": r["period_end"],
            "filed": r["filed"],
            "filed_at": r["filing_time"],
            "source_url": f"{r['source_url']}#page={r['page']}",
            "source_pdf_sha256": r["source_pdf_sha256"],
            "quote": r["quote"],
            "reported_unit": r["unit"],
            "share_basis": r["share_basis"],
            "action_checked_through": goal,
            "action_source": action["source_url"],
            "review_note": r["review_note"],
            "support_url": f"{r['source_url']}#page={r['support_page']}"
            if r.get("support_page")
            else None,
        }
        if isinstance(r.get("financial_metrics"), dict) and r["financial_metrics"]:
            entry["financial_metrics"] = dict(r["financial_metrics"])
        rows[key] = entry
    return rows


def load_verified(root=ROOT, as_of=None):
    """Return direct keyed EPS dictionaries; date changes require fresh FX and action checks."""
    digest, bundle = read_bundle_with_digest(root)
    require_reviewed_extractions(root, bundle, digest)
    records = materialize(bundle)
    if as_of is not None and str(as_of) != bundle["goal"]:
        return {}
    return records


def reviewed_document_path(root, bundle, digest):
    review_digest = bundle.get("last_document_review_sha256", digest)
    if review_digest not in REVIEWED_DOCUMENTS:
        raise ValueError("香港年报缺独立审核的原文抽取版本")
    return Path(root) / DIRECTORY / f"{review_digest}.json"


def require_reviewed_extractions(root, bundle, digest):
    """The routine date/FX refresh cannot change the audited annual statement extraction."""
    path = reviewed_document_path(root, bundle, digest)
    original = path.read_bytes()
    if hashlib.sha256(original).hexdigest() != path.stem:
        raise ValueError("香港年报人工核稿原件摘要不符")
    source = json.loads(original)
    previous_at = datetime.fromisoformat(source["captured_at"])
    received_at = datetime.fromisoformat(bundle["captured_at"])
    if (previous_at.utcoffset() is None or received_at.utcoffset() is None or previous_at > received_at
            or bundle["goal"] < source["goal"]):
        raise ValueError("香港年报所用核稿版本晚于收件或交易日")
    approved_rows = {row["key"]: row for row in source["rows"]}
    for row in bundle["rows"]:
        if row.get("exclusion"):
            continue
        approved = approved_rows.get(row["key"])
        if (not approved or approved.get("exclusion")
                or any(row.get(key) != approved.get(key) for key in DOCUMENT_FIELDS)):
            raise ValueError(f"港股 {row['key']} 的财年、单位或原文提取与人工核稿不一致")
        if "financial_metrics" in row or "financial_metrics" in approved:
            row_fm = row.get("financial_metrics")
            app_fm = approved.get("financial_metrics")
            if row_fm != app_fm or (row_fm is not None and not isinstance(row_fm, dict)):
                raise ValueError(f"港股 {row['key']} 的财务指标提取与人工核稿不一致")
        if row.get("new_filings"):
            raise ValueError(f"港股 {row['key']} 有更新年度披露，须先复核原文")
        if digest != path.stem or bundle["goal"] != source["goal"]:
            _check_refreshed_source_scope(row, approved, source["goal"], bundle["goal"])
    return path


def _check_refreshed_source_scope(row, approved, base_day, quote_day):
    if __package__:
        from . import equity_valuation_check, hk_annual_refresh
    else:
        import equity_valuation_check
        import hk_annual_refresh
    code = int(approved["key"].split(":")[1].split(".")[0])
    start = date.fromisoformat(approved["period_end"]) - timedelta(days=14)
    scope = equity_valuation_check.yahoo_url(f"{code:04d}.HK", quote_day, start)
    action = row["action_check"]
    if (action.get("source_url") not in (scope, scope.replace("events=div%2Csplits", "events=splits"))
            or not HEX.fullmatch(str(action.get("source_sha256") or "")) or action["source_sha256"] == "0" * 64
            or not start <= date.fromisoformat(action["first_date"]) <= date.fromisoformat(approved["period_end"])
            or action.get("last_date") != quote_day):
        raise ValueError(f"港股 {row['key']} 的股本行动凭证范围或版本不符")
    expected, _, _ = hk_annual_refresh.annual_notice_urls(approved, base_day, quote_day)
    proofs = row.get("filing_rechecks") or ()
    if ([proof.get("url") for proof in proofs] != expected
            or any(not HEX.fullmatch(str(proof.get("sha256") or "")) or proof["sha256"] == "0" * 64 for proof in proofs)):
        raise ValueError(f"港股 {row['key']} 的年度公告复核范围或凭证不符")


def select_verified_bundle(root, quote_day, cutoff):
    """Select a materialized bundle with this trading day's currency and true capture."""
    if not quote_day or cutoff is None or cutoff.utcoffset() is None:
        return None, {}, {}
    folder = Path(root) / DIRECTORY
    selected = None
    for path in folder.glob("*.json"):
        if not HEX.fullmatch(path.stem):
            continue
        try:
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != path.stem:
                continue
            bundle = json.loads(raw)
            received = datetime.fromisoformat(bundle["captured_at"])
            fx_received = datetime.fromisoformat(bundle["fx"]["retrieved_at"])
            if (bundle["goal"] != quote_day or received.utcoffset() is None or fx_received.utcoffset() is None
                    or not fx_received <= received <= cutoff):
                continue
            require_reviewed_extractions(root, bundle, path.stem)
            rows = materialize(bundle)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
            continue
        if selected is None or (received, path.name) > selected[:2]:
            selected = received, path.name, path, bundle, rows
    return selected[2:] if selected else (None, {}, {})


def check_documents(bundle, cache_dir=None, *, cas_root=None):
    """Compare the saved whole-document digest, and the selected line on its original PDF page."""
    import pymupdf

    cas = AccessionCAS(cas_root) if cas_root is not None else None

    def check(row):
        if "source_pdf_sha256" not in row:
            return 0
        code = row["key"].split(":")[1].split(".")[0]
        acc_key = hkex_accession_key(row["source_url"]) if cas is not None else None
        if cache_dir:
            data = (Path(cache_dir) / (code + ".pdf")).read_bytes()
        elif cas is not None and acc_key is not None and cas.exists(acc_key):
            data = cas.require(acc_key).raw_bytes
        else:
            req = Request(row["source_url"], headers={"User-Agent": "Mozilla/5.0"})
            with urlopen(req, timeout=40) as response:
                data = response.read()
        if hashlib.sha256(data).hexdigest() != row["source_pdf_sha256"]:
            raise ValueError(f"{code} 发行人PDF有修订，需另行复查")
        if cas is not None and acc_key is not None and not cas.exists(acc_key):
            cas.put_bytes(
                acc_key,
                data,
                url=row["source_url"],
                metadata={"key": row["key"], "period_end": row.get("period_end")},
            )
        if "page" in row:
            with pymupdf.open(stream=data, filetype="pdf") as doc:
                page = doc[row["page"] - 1].get_text("text", sort=True)
                if row.get("support_page"):
                    note = doc[row["support_page"] - 1].get_text("text", sort=True)
                    if row["support_quote"] not in " ".join(note.split()):
                        raise ValueError(f"{code} 无潜在普通股说明与原页不符")
            if row["quote"] not in [
                " ".join(line.split()) for line in page.splitlines()
            ]:
                raise ValueError(f"{code} 原页未找到封存的EPS行")
        return 1

    # PyMuPDF is not thread safe. Open and check one PDF at a time.
    return sum(check(row) for row in bundle["rows"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", nargs="?", default="check", choices=["check", "check-documents", "refresh"]
    )
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--quote-date", type=date.fromisoformat, help="香港已收盘的交易日")
    args = parser.parse_args()
    if (args.command == "refresh") != bool(args.quote_date):
        parser.error("refresh 需要 --quote-date，其他模式读取已存资料")
    if args.command == "refresh":
        if __package__:
            from . import hk_annual_refresh
        else:
            import hk_annual_refresh
        bundle = hk_annual_refresh.refresh(args.root, args.quote_date.isoformat())
    else:
        digest, bundle = read_bundle_with_digest(args.root)
        require_reviewed_extractions(args.root, bundle, digest)
    rows = materialize(bundle)
    result = {
        "quote_date": bundle["goal"],
        "total": len(bundle["rows"]),
        "covered": len(rows),
        "positive": sum(r["value"] > 0 for r in rows.values()),
        "currency": dict(Counter(r["original_currency"] for r in rows.values())),
        "gaps": {
            r["key"]: r["exclusion"] for r in bundle["rows"] if r.get("exclusion")
        },
    }
    if args.command == "check-documents":
        result["originals_checked"] = check_documents(bundle, args.cache_dir)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
