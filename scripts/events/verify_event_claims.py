"""Structured in-session event claim verifier (100% pure stdlib, Option A).

Replaces brittle cross-language keyword-regex matching (`news_materials.py:532`,
which required Chinese headlines/summaries verbatim inside English primary text)
with a deterministic verification layer for structured event claims emitted by
the in-session agent during Step 2A/2B:

  - Check publication, acquisition and verification clocks against the same cutoff
  - Primary-source domain allowlist for L1 claims vs explicit `L2_hint` tier
    (which automatically clamps `direction` to `"vol_only"`)
  - Cryptographic SHA-256 verification against archived primary source bytes in
    CAS / receipt registries for L1 claims
  - Cross-language verbatim excerpt verification: `verbatim_excerpt` (in the
    source's original language) is matched deterministically with normalized
    whitespace against the archived primary source text, while `summary_zh` is
    the Chinese reader-facing summary and is NEVER falsely matched against
    non-Chinese source bytes
  - Closed canonical mechanism tags, affected asset universe validation, and
    explicit falsification rules
  - Gold Tier-0 mutex enforcement imported directly from
    `scripts/gir_core/gold_authorization.py`
"""

from __future__ import annotations

from base64 import b64decode
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
import copy
from datetime import datetime, timedelta
import gzip
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from pathlib import Path
import re
import sys
from typing import Any
import unicodedata
from urllib.parse import urlsplit

if __package__ and "." in __package__:
    from ..gir_core import events as gir_events, news_materials
    from ..gir_core.cas import SHA256_HEX_RE, object_digest
    from ..gir_core.gold_authorization import (
        ASHARE_GOLD_LOCKED_STOCKS,
        GOLD_COMMODITY_IDS,
        GOLD_DOSSIER_KEYS as CORE_GOLD_DOSSIER_KEYS,
        GOLD_ETF_CODES,
        GOLD_EXTRA_DOSSIER_KEYS,
        GOLD_EXTRA_STOCK_CODES,
        GOLD_LOCKED_STOCK_CODES,
        gold_buy_authorized,
    )
    from ..gir_core.json_io import canonical_bytes
    from ..gir_core.pdf_text import open_pdf_bytes
    from ..gir_core.taxonomy import CHANNEL_IDS
    from ..gir_core.time_cst import CST, parse_iso_aware
    from ..source_links import is_https_source
else:
    _SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
    if _SCRIPTS_DIR not in sys.path:
        sys.path.insert(0, _SCRIPTS_DIR)
    from gir_core import events as gir_events, news_materials
    from gir_core.cas import SHA256_HEX_RE, object_digest
    from gir_core.gold_authorization import (
        ASHARE_GOLD_LOCKED_STOCKS,
        GOLD_COMMODITY_IDS,
        GOLD_DOSSIER_KEYS as CORE_GOLD_DOSSIER_KEYS,
        GOLD_ETF_CODES,
        GOLD_EXTRA_DOSSIER_KEYS,
        GOLD_EXTRA_STOCK_CODES,
        GOLD_LOCKED_STOCK_CODES,
        gold_buy_authorized,
    )
    from gir_core.json_io import canonical_bytes
    from gir_core.pdf_text import open_pdf_bytes
    from gir_core.taxonomy import CHANNEL_IDS
    from gir_core.time_cst import CST, parse_iso_aware
    from source_links import is_https_source


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EVENT_SOURCES_REL_DIR = Path("equity/state/event_sources")
EVENT_MATERIALS_REL_DIR = Path("equity/state/event_materials")
FROZEN_OBJECTS_REL_DIR = Path("equity/state/frozen_research/objects")
MAX_SOURCE_BYTES = 4 * 1024 * 1024
MIN_EXCERPT_NON_PUNCT_CHARS = 16
MIN_EXCERPT_WORD_TOKENS = 3
MIN_EXCERPT_CJK_CHARS = 8
MIN_FALSIFICATION_CHARS = 6

_WHITESPACE_RE = re.compile(r"\s+")
_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]")
_WORD_TOKEN_RE = re.compile(r"[^\W_]+(?:['’-][^\W_]+)*", re.UNICODE)
_FALSIFICATION_PLACEHOLDERS = frozenset({
    "n/a", "na", "none", "null", "tbd", "todo", "unknown", "-", "--",
    "无", "暂无", "待定", "待核", "未知", "略",
})

ALLOWED_SOURCE_TIERS: frozenset[str] = frozenset({"L1", "L2_hint"})
_ACCEPTED_SOURCE_TIER_ALIASES: dict[str, str] = {
    "L1": "L1",
    "L2_hint": "L2_hint",
    "L2": "L2_hint",
}

ALLOWED_MECHANISM_TAGS: frozenset[str] = frozenset({
    "monetary_policy",
    "fiscal_tax",
    "earnings_guidance",
    "capital_return_buyback",
    "dilution_offering",
    "regulatory_index_rebalance",
    "supply_shock_geopolitical",
    "liquidity_flow",
    "credit_default_risk",
})

ALLOWED_DIRECTIONS: frozenset[str] = frozenset({
    "bullish",
    "bearish",
    "vol_only",
    "neutral",
})

REJECTION_REASONS: frozenset[str] = frozenset({
    "lookahead_violation",
    "untrusted_domain",
    "sha256_mismatch",
    "excerpt_not_found_in_source",
    "invalid_mechanism_tag",
    "missing_falsification_rule",
    "duplicate_claim_id",
    "invalid_claim_object",
    "missing_claim_id",
    "invalid_published_at",
    "invalid_source_tier",
    "missing_summary_zh",
    "invalid_affected_assets",
    "unknown_affected_asset",
    "invalid_direction",
})

HARD_AUDIT_REJECTION_REASONS: frozenset[str] = frozenset({
    "lookahead_violation",
    "sha256_mismatch",
})

# Primary-source allowlist: official authorities, central banks, regulators,
# exchanges, statutory disclosure portals, index providers, and covered issuer IRs.
_AUTHORITY_AND_REGULATOR_DOMAINS: tuple[str, ...] = (
    "gov",
    "gov.cn",
    "nfra.gov.cn",
    "ndrc.gov.cn",
    "miit.gov.cn",
    "customs.gov.cn",
    "gov.hk",
    "gov.uk",
    "gov.au",
    "gov.sg",
    "govt.nz",
    "go.jp",
    "go.kr",
    "gov.tw",
    "gov.in",
    "nic.in",
    "gc.ca",
    "gouv.fr",
    "admin.ch",
    "europa.eu",
    "sfc.hk",
    "fca.org.uk",
    "bafin.de",
    "amf-france.org",
    "finma.ch",
    "fss.or.kr",
)

_CENTRAL_BANK_AND_MULTILATERAL_DOMAINS: tuple[str, ...] = (
    "federalreserve.gov",
    "newyorkfed.org",
    "stlouisfed.org",
    "atlantafed.org",
    "bostonfed.org",
    "chicagofed.org",
    "clevelandfed.org",
    "dallasfed.org",
    "frbsf.org",
    "kansascityfed.org",
    "minneapolisfed.org",
    "philadelphiafed.org",
    "richmondfed.org",
    "bankofengland.co.uk",
    "bankofcanada.ca",
    "boj.or.jp",
    "rba.gov.au",
    "rbnz.govt.nz",
    "snb.ch",
    "bundesbank.de",
    "banque-france.fr",
    "bancaditalia.it",
    "bde.es",
    "dnb.nl",
    "riksbank.se",
    "norges-bank.no",
    "bok.or.kr",
    "rbi.org.in",
    "rbidocs.rbi.org.in",
    "mas.gov.sg",
    "cbc.gov.tw",
    "bcb.gov.br",
    "banxico.org.mx",
    "bis.org",
    "imf.org",
    "worldbank.org",
    "oecd.org",
    "wto.org",
    "opec.org",
    "iea.org",
    "gold.org",
    "lbma.org.uk",
)

_EXCHANGE_AND_DISCLOSURE_DOMAINS: tuple[str, ...] = (
    "sec.gov",
    "sse.com.cn",
    "szse.cn",
    "bse.cn",
    "cninfo.com.cn",
    "chinabond.com.cn",
    "chinamoney.com.cn",
    "cffex.com.cn",
    "shfe.com.cn",
    "dce.com.cn",
    "czce.com.cn",
    "ine.cn",
    "gfex.com.cn",
    "sge.com.cn",
    "csindex.com.cn",
    "cnindex.com.cn",
    "chinaclear.cn",
    "amac.org.cn",
    "sac.net.cn",
    "hkex.com.hk",
    "hkexnews.hk",
    "hsi.com.hk",
    "hkab.org.hk",
    "nyse.com",
    "nasdaq.com",
    "nasdaqtrader.com",
    "cboe.com",
    "cmegroup.com",
    "ice.com",
    "theice.com",
    "dtcc.com",
    "finra.org",
    "jpx.co.jp",
    "tdnet.info",
    "krx.co.kr",
    "twse.com.tw",
    "tpex.org.tw",
    "nseindia.com",
    "bseindia.com",
    "sgx.com",
    "asx.com.au",
    "londonstockexchange.com",
    "euronext.com",
    "deutsche-boerse.com",
    "six-group.com",
    "tmx.com",
    "msci.com",
    "spglobal.com",
    "ftserussell.com",
    "lseg.com",
    "stoxx.com",
    "ismworld.org",
    "swsresearch.com",
)

_ISSUER_AND_SPONSOR_DOMAINS: tuple[str, ...] = (
    "asml.com",
    "investor.asml.com",
    "investor.nvidia.com",
    "blogs.nvidia.com",
    "nvidianews.nvidia.com",
    "investor.salesforce.com",
    "investor.apple.com",
    "microsoft.com",
    "abc.xyz",
    "ir.aboutamazon.com",
    "investor.atmeta.com",
    "ir.tesla.com",
    "investor.tsmc.com",
    "pr.tsmc.com",
    "investor.broadcom.com",
    "investor.lilly.com",
    "berkshirehathaway.com",
    "jpmorganchase.com",
    "tencent.com",
    "alibabagroup.com",
    "ir.meituan.com",
    "ir.jd.com",
    "ir.xiaomi.com",
    "ir.baidu.com",
    "ir.netease.com",
    "bydglobal.com",
    "catl.com",
    "moutaichina.com",
    "pingan.com",
    "cmbchina.com",
    "zijinmining.com",
    "sdgold.com",
    "newmont.com",
    "fcx.com",
    "ishares.com",
    "blackrock.com",
    "vanguard.com",
    "ssga.com",
    "invesco.com",
    "spdrgoldshares.com",
    "chinaamc.com",
    "efunds.com.cn",
    "huaan.com.cn",
    "bosera.com",
    "gffunds.com.cn",
    "fullgoal.com.cn",
    "southernfund.com",
    "jsfund.cn",
    "csopasset.com",
    "hangsenginvestment.com",
)

PRIMARY_SOURCE_DOMAINS: frozenset[str] = frozenset(
    _AUTHORITY_AND_REGULATOR_DOMAINS
    + _CENTRAL_BANK_AND_MULTILATERAL_DOMAINS
    + _EXCHANGE_AND_DISCLOSURE_DOMAINS
    + _ISSUER_AND_SPONSOR_DOMAINS
)

KNOWN_MARKET_TAGS: frozenset[str] = frozenset({
    "a_share",
    "hk_stock",
    "us_stock",
    "rates_bonds_core",
    "gold",
    "non_us_global_satellite",
    "global",
})

CORE_BENCHMARK_IDS: frozenset[str] = frozenset({
    "cmd_AG0", "cmd_AU0", "cmd_AgTD", "cmd_Au9999", "cmd_AuTD", "cmd_CL",
    "cmd_CU0", "cmd_GC", "cmd_HG", "cmd_NG", "cmd_OIL", "cmd_SC0", "cmd_SI",
    "cmd_XAG", "cmd_XAU", "cmd_XPT",
    "crypto_BTC", "crypto_ETH",
    "fx_DXY", "fx_EURUSD", "fx_GBPUSD", "fx_USDCNH", "fx_USDCNY", "fx_USDHKD", "fx_USDJPY",
    "idx_932006", "idx_932047", "idx_DJI", "idx_FCHI", "idx_FTSE", "idx_GDAXI",
    "idx_HSAHP", "idx_HSCI", "idx_IXIC", "idx_KS11", "idx_N225", "idx_NDX",
    "idx_NSEI", "idx_RUT", "idx_SOX", "idx_SPX", "idx_SPXEW", "idx_STOXX50E",
    "idx_TOPIX", "idx_TWII", "idx_VIX", "idx_bj899050", "idx_hkHSCEI", "idx_hkHSI",
    "idx_hkHSTECH", "idx_sh000001", "idx_sh000016", "idx_sh000300", "idx_sh000510",
    "idx_sh000688", "idx_sh000832", "idx_sh000852", "idx_sh000905", "idx_sh000922",
    "idx_sz399001", "idx_sz399006",
    "rate_CN10Y", "rate_CN2Y", "rate_CN30Y", "rate_DFII10",
    "rate_US10Y", "rate_US2Y", "rate_US30Y",
})

GOLD_STOCK_CODES_ALL: frozenset[str] = (
    ASHARE_GOLD_LOCKED_STOCKS | GOLD_LOCKED_STOCK_CODES | GOLD_EXTRA_STOCK_CODES
)
GOLD_DOSSIER_KEYS_ALL: frozenset[str] = CORE_GOLD_DOSSIER_KEYS | GOLD_EXTRA_DOSSIER_KEYS

GOLD_ASSET_IDS: frozenset[str] = (
    GOLD_COMMODITY_IDS
    | GOLD_ETF_CODES
    | GOLD_STOCK_CODES_ALL
    | GOLD_DOSSIER_KEYS_ALL
)

CRYPTO_READONLY_IDS: frozenset[str] = frozenset({
    "crypto_BTC", "crypto_ETH", "BTC", "ETH", "BTC-USD", "ETH-USD",
})

_REPO_UNIVERSE_CACHE: frozenset[str] | None = None


def normalize_text_for_match(text: str) -> str:
    """Apply deterministic NFKC + whitespace-collapse normalization."""
    return _WHITESPACE_RE.sub(" ", unicodedata.normalize("NFKC", text)).strip()


def _has_meaningful_excerpt(norm_excerpt: str) -> bool:
    """Reject trivial, punctuation/symbol-only, or low-density verbatim excerpts.

    Requires either:
      - >= 8 CJK characters (for CJK text), OR
      - >= 16 normalized non-punctuation alphanumeric characters AND >= 3 word tokens.
    """
    if not norm_excerpt:
        return False
    non_punct_count = sum(1 for ch in norm_excerpt if unicodedata.category(ch)[0] in ("L", "N"))
    if non_punct_count == 0:
        return False
    cjk_count = len(_CJK_CHAR_RE.findall(norm_excerpt))
    if cjk_count >= MIN_EXCERPT_CJK_CHARS:
        return True
    if non_punct_count < MIN_EXCERPT_NON_PUNCT_CHARS:
        return False
    return len(_WORD_TOKEN_RE.findall(norm_excerpt)) >= MIN_EXCERPT_WORD_TOKENS


class _VisibleHTMLText(HTMLParser):
    """Extract reader-visible text from HTML without third-party parsers."""

    _HIDDEN_TAGS = frozenset({"head", "script", "style", "noscript", "template"})
    _BLOCK_TAGS = frozenset({
        "address", "article", "aside", "blockquote", "br", "caption", "dd", "div",
        "dl", "dt", "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5",
        "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre", "section",
        "table", "tbody", "td", "tfoot", "th", "thead", "tr", "ul",
    })

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._hidden: list[str] = []
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lower = tag.lower()
        if lower in self._HIDDEN_TAGS:
            self._hidden.append(lower)
        elif not self._hidden and lower in self._BLOCK_TAGS:
            self._parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        lower = tag.lower()
        if self._hidden and lower == self._hidden[-1]:
            self._hidden.pop()
        elif not self._hidden and lower in self._BLOCK_TAGS:
            self._parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._hidden and data:
            self._parts.append(data)

    def visible_text(self) -> str:
        return normalize_text_for_match("".join(self._parts))


def extract_source_text(raw: bytes, *, media: str = "auto") -> str:
    """Decode archived primary source bytes (HTML, PDF, or UTF-8 text) cleanly."""
    if not isinstance(raw, bytes) or not raw:
        raise ValueError("Source bytes must be non-empty bytes.")
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError(f"Source bytes exceed maximum limit ({MAX_SOURCE_BYTES}).")
    mode = str(media or "auto").strip().lower()
    if mode == "pdf" or (mode == "auto" and raw.startswith(b"%PDF-")):
        if not raw.startswith(b"%PDF-"):
            raise ValueError("Declared PDF source does not start with %PDF-.")
        with open_pdf_bytes(raw) as pdf:
            return normalize_text_for_match(" ".join(page.get_text() for page in pdf))
    text = raw.decode("utf-8-sig", errors="replace")
    stripped = text.lstrip()
    looks_html = mode == "html" or (
        mode == "auto"
        and (
            stripped.startswith("<!")
            or re.match(r"^<(?:html|head|body|main|article|section|div|p|h[1-6]|table)\b", stripped, re.I) is not None
        )
    )
    if looks_html:
        parser = _VisibleHTMLText()
        parser.feed(text)
        parser.close()
        return parser.visible_text()
    return normalize_text_for_match(text)


def is_trusted_primary_domain(
    url: object,
    *,
    extra_trusted_domains: Collection[str] | None = None,
) -> bool:
    """Check whether `url` is a valid direct HTTPS URL on the L1 primary-source allowlist."""
    if not is_https_source(url, published_source=True, direct=True):
        return False
    assert isinstance(url, str)
    host = (urlsplit(url).hostname or "").lower()
    if not host:
        return False
    domains: set[str] = set(PRIMARY_SOURCE_DOMAINS)
    if extra_trusted_domains:
        for raw_domain in extra_trusted_domains:
            cleaned = str(raw_domain).strip().lower().lstrip(".").rstrip(".")
            if cleaned:
                domains.add(cleaned)
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _canonical_asset_core(asset_id: str) -> str:
    """Strip common universe prefixes (e.g. a-share:, etf_, stk_, fund:venue:) for matching."""
    raw = asset_id.strip()
    if raw.startswith("fund:") and raw.count(":") >= 2:
        raw = raw.split(":", 2)[2]
    elif ":" in raw:
        prefix, rest = raw.split(":", 1)
        if prefix.lower() in {"a-share", "hk-stock", "us-stock", "uk-stock", "global"}:
            raw = rest
    elif raw.startswith(("etf_", "stk_")):
        raw = raw[4:]
    return raw


def is_gold_asset(
    asset_id: object,
    *,
    extra_gold_assets: Collection[str] | None = None,
) -> bool:
    """Return True if `asset_id` targets spot/futures gold, gold ETFs, or gold-locked equities."""
    if not isinstance(asset_id, str) or not asset_id.strip():
        return False
    raw = asset_id.strip()
    upper = raw.upper()
    core = _canonical_asset_core(raw)
    core_upper = core.upper()

    gold_exact = {item.upper() for item in GOLD_ASSET_IDS}
    if extra_gold_assets:
        gold_exact.update(str(item).strip().upper() for item in extra_gold_assets if str(item).strip())

    if upper in gold_exact or core_upper in gold_exact:
        return True

    # Normalize 4-digit HK gold codes (e.g. 2899.HK -> 02899.HK, 2840.HK -> 02840.HK)
    m_hk = re.fullmatch(r"(\d{4,5})(?:\.HK)?", core_upper)
    if m_hk:
        padded = m_hk.group(1).zfill(5)
        if padded in gold_exact or f"{padded}.HK" in gold_exact:
            return True
    return False


def _is_crypto_asset(asset_id: str) -> bool:
    raw = asset_id.strip().upper()
    core = _canonical_asset_core(asset_id).upper()
    return raw in {c.upper() for c in CRYPTO_READONLY_IDS} or core in {c.upper() for c in CRYPTO_READONLY_IDS}


def _collect_state_universe(root: Path) -> set[str]:
    assets: set[str] = set()
    state_dir = root / "equity" / "state"

    dossiers_path = state_dir / "deep_dossiers.json"
    if dossiers_path.is_file():
        try:
            dd = json.loads(dossiers_path.read_text(encoding="utf-8"))
            dossiers = dd.get("dossiers") if isinstance(dd, dict) else None
            if isinstance(dossiers, dict):
                for dkey, entry in dossiers.items():
                    if isinstance(dkey, str) and dkey.strip():
                        assets.add(dkey.strip())
                        code = dkey.split(":", 1)[1].strip() if ":" in dkey else dkey.strip()
                        if code:
                            assets.add(code)
                            assets.add(f"stk_{code}")
                    if isinstance(entry, dict) and isinstance(entry.get("code"), str) and entry["code"].strip():
                        ec = entry["code"].strip()
                        assets.add(ec)
                        assets.add(f"stk_{ec}")
        except (OSError, ValueError, TypeError):
            pass

    etf_path = state_dir / "etf_universe.json"
    if etf_path.is_file():
        try:
            eu = json.loads(etf_path.read_text(encoding="utf-8"))
            etfs = eu.get("etfs") if isinstance(eu, dict) else None
            if isinstance(etfs, list):
                for item in etfs:
                    if not isinstance(item, dict):
                        continue
                    code = str(item.get("code", "")).strip()
                    if not code:
                        continue
                    assets.add(code)
                    assets.add(f"etf_{code}")
                    base = re.sub(r"\.(?:HK|L|SS|SZ|US)$", "", code.upper())
                    if base:
                        assets.add(base)
                        if base.isdigit() and len(base) == 4:
                            assets.add(base.zfill(5))
                    mkt = str(item.get("market", "")).strip()
                    if mkt:
                        assets.add(f"fund:{mkt}:{code}")
        except (OSError, ValueError, TypeError):
            pass

    manifest_path = state_dir / "klines" / "manifest.json"
    if manifest_path.is_file():
        try:
            mf = json.loads(manifest_path.read_text(encoding="utf-8"))
            catalog = mf.get("catalog") if isinstance(mf, dict) else None
            if isinstance(catalog, list):
                for row in catalog:
                    if not isinstance(row, dict):
                        continue
                    for fld in ("id", "code", "dossier_key"):
                        val = row.get(fld)
                        if isinstance(val, str) and val.strip():
                            assets.add(val.strip())
        except (OSError, ValueError, TypeError):
            pass

    return assets


def _base_asset_universe() -> set[str]:
    base: set[str] = set()
    base.update(KNOWN_MARKET_TAGS)
    base.update(CORE_BENCHMARK_IDS)
    base.update(GOLD_ASSET_IDS)
    base.update(f"channel:{cid}" for cid in CHANNEL_IDS)
    for code in GOLD_STOCK_CODES_ALL:
        base.add(f"stk_{code}")
    for code in GOLD_ETF_CODES:
        base.add(f"etf_{code}")
    return base


def load_known_asset_universe(
    repo_root: Path | None = None,
    *,
    extra_assets: Collection[str] | None = None,
) -> frozenset[str]:
    """Build the canonical known asset universe from core benchmarks, channels, ETFs, and dossiers."""
    global _REPO_UNIVERSE_CACHE
    canonical_root = REPO_ROOT.resolve()
    root = (repo_root or canonical_root).resolve()

    if _REPO_UNIVERSE_CACHE is None:
        base = _base_asset_universe()
        base.update(_collect_state_universe(canonical_root))
        _REPO_UNIVERSE_CACHE = frozenset(base)

    if root == canonical_root:
        universe = _REPO_UNIVERSE_CACHE
    else:
        local_assets = _base_asset_universe()
        local_assets.update(_collect_state_universe(root))
        if not (root / "equity" / "state" / "klines" / "manifest.json").is_file():
            local_assets.update(_REPO_UNIVERSE_CACHE)
        universe = frozenset(local_assets)

    if not extra_assets:
        return universe
    return universe | frozenset(str(a).strip() for a in extra_assets if str(a).strip())


def _parse_cutoff(cutoff_cst: str | datetime) -> datetime:
    if isinstance(cutoff_cst, datetime):
        if cutoff_cst.tzinfo is None or cutoff_cst.utcoffset() is None:
            raise ValueError("cutoff_cst datetime must be timezone-aware.")
        return cutoff_cst.astimezone(CST)
    if not isinstance(cutoff_cst, str) or len(cutoff_cst.strip()) <= 10:
        raise ValueError(f"cutoff_cst must be an ISO-8601 timestamp with timezone, got {cutoff_cst!r}.")
    return parse_iso_aware(cutoff_cst).astimezone(CST)


def _parse_claim_timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str) or len(raw.strip()) <= 10:
        return None
    try:
        dt = parse_iso_aware(raw)
    except ValueError:
        return None
    if dt.utcoffset() is None:
        return None
    return dt.astimezone(CST)


def _verify_and_extract_entry(
    entry: Any,
    expected_sha256: str,
    *,
    source_url: str | None = None,
) -> tuple[str | None, str | None]:
    """Cryptographically verify raw/packet bytes against `expected_sha256` and extract text."""
    if entry is None:
        return None, "sha256_mismatch"

    if isinstance(entry, bytes):
        if sha256(entry).hexdigest() != expected_sha256:
            return None, "sha256_mismatch"
        try:
            return extract_source_text(entry), None
        except (ValueError, OSError, RuntimeError):
            return None, "sha256_mismatch"

    if isinstance(entry, str):
        raw = entry.encode("utf-8")
        if sha256(raw).hexdigest() != expected_sha256:
            return None, "sha256_mismatch"
        try:
            return extract_source_text(raw), None
        except (ValueError, OSError, RuntimeError):
            return None, "sha256_mismatch"

    if isinstance(entry, Mapping):
        # 1. Existing news_materials packet format: {schema_version, receipt, media, body_b64}
        if "body_b64" in entry and isinstance(entry.get("receipt"), Mapping):
            receipt = entry["receipt"]
            media = str(entry.get("media") or "auto")
            body_b64 = entry.get("body_b64")
            if not isinstance(body_b64, str):
                return None, "sha256_mismatch"
            try:
                raw = b64decode(body_b64, validate=True)
            except (ValueError, TypeError):
                return None, "sha256_mismatch"
            raw_sha = sha256(raw).hexdigest()
            rec_sha = receipt.get("source_sha256")
            rec_len = receipt.get("byte_length")
            if rec_sha != raw_sha or (rec_len is not None and (type(rec_len) is not int or rec_len != len(raw))):
                return None, "sha256_mismatch"
            packet_sha = sha256(canonical_bytes(dict(entry))).hexdigest()
            if expected_sha256 not in {raw_sha, packet_sha}:
                return None, "sha256_mismatch"
            rec_url = receipt.get("url")
            if source_url and (not isinstance(rec_url, str) or not rec_url.strip() or rec_url.strip() != source_url.strip()):
                return None, "sha256_mismatch"
            try:
                return extract_source_text(raw, media=media), None
            except (ValueError, OSError, RuntimeError):
                return None, "sha256_mismatch"

        # 2. Direct source dict: {raw/bytes/body_b64/text, media?, url?/source_url?}
        rec_url = entry.get("url") or entry.get("source_url")
        if source_url:
            if isinstance(rec_url, str) and rec_url.strip():
                if rec_url.strip() != source_url.strip():
                    return None, "sha256_mismatch"
            elif "schema_version" in entry and "body_b64" in entry:
                return None, "sha256_mismatch"
        media = str(entry.get("media") or "auto")
        raw_bytes: bytes | None = None
        if isinstance(entry.get("raw"), bytes):
            raw_bytes = entry["raw"]
        elif isinstance(entry.get("bytes"), bytes):
            raw_bytes = entry["bytes"]
        elif isinstance(entry.get("body_b64"), str):
            try:
                raw_bytes = b64decode(entry["body_b64"], validate=True)
            except (ValueError, TypeError):
                return None, "sha256_mismatch"
        elif isinstance(entry.get("text"), str):
            raw_bytes = entry["text"].encode("utf-8")
            if media == "auto":
                media = "text"
        if raw_bytes is None:
            return None, "sha256_mismatch"
        if sha256(raw_bytes).hexdigest() != expected_sha256:
            return None, "sha256_mismatch"
        try:
            return extract_source_text(raw_bytes, media=media), None
        except (ValueError, OSError, RuntimeError):
            return None, "sha256_mismatch"

    return None, "sha256_mismatch"


class CasSourceStore:
    """Content-addressed source lookup across repo CAS directories and in-memory overlays."""

    def __init__(
        self,
        repo_root: Path | None = None,
        *,
        search_dirs: Sequence[Path] | None = None,
        overlay: Mapping[str, Any] | None = None,
        material_packets: Mapping[Path, bytes] | None = None,
    ) -> None:
        self.repo_root = (repo_root or REPO_ROOT).resolve()
        if search_dirs is not None:
            self.search_dirs = tuple(Path(p).resolve() for p in search_dirs)
        else:
            self.search_dirs = (
                self.repo_root / EVENT_SOURCES_REL_DIR,
                self.repo_root / EVENT_MATERIALS_REL_DIR,
                self.repo_root / FROZEN_OBJECTS_REL_DIR,
            )
        self.overlay: dict[str, Any] = dict(overlay) if overlay else {}
        self._packet_index: dict[str, dict[str, Any]] = {}
        self._material_scan_done = False

        if material_packets:
            for path, raw_packet in material_packets.items():
                p = Path(path)
                payload = self._safe_gunzip(raw_packet) if p.name.endswith(".json.gz") else raw_packet
                if payload is not None:
                    self._index_packet_bytes(payload, fallback_sha=object_digest(p))

    @staticmethod
    def _safe_gunzip(data: bytes) -> bytes | None:
        try:
            with gzip.GzipFile(fileobj=BytesIO(data), mode="rb") as gz:
                raw = gz.read(2 * MAX_SOURCE_BYTES + 1)
        except (OSError, EOFError, ValueError):
            return None
        if len(raw) > 2 * MAX_SOURCE_BYTES:
            return None
        return raw

    def _index_packet_bytes(self, raw_packet: bytes, *, fallback_sha: str | None = None) -> None:
        try:
            doc = json.loads(raw_packet.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(doc, dict) or "body_b64" not in doc or not isinstance(doc.get("receipt"), dict):
            return
        packet_sha = sha256(raw_packet).hexdigest()
        self._packet_index[packet_sha] = doc
        if fallback_sha and SHA256_HEX_RE.fullmatch(fallback_sha) and fallback_sha == packet_sha:
            self._packet_index[fallback_sha] = doc
        src_sha = doc["receipt"].get("source_sha256")
        if isinstance(src_sha, str) and SHA256_HEX_RE.fullmatch(src_sha):
            previous = self._packet_index.get(src_sha)
            old = _parse_claim_timestamp(previous["receipt"].get("received_at")) if previous else None
            new = _parse_claim_timestamp(doc["receipt"].get("received_at"))
            if not old or (new and new < old):
                self._packet_index[src_sha] = doc

    def _safe_read_file(self, path: Path, base_dir: Path) -> bytes | None:
        try:
            if path.is_symlink():
                return None
            base_resolved = base_dir.resolve()
            cur = path.parent
            while cur != base_dir and cur != cur.parent:
                if cur.is_symlink():
                    return None
                cur = cur.parent
            resolved = path.resolve()
            if not resolved.is_relative_to(base_resolved) or not resolved.is_file():
                return None
            if resolved.stat().st_size > 2 * MAX_SOURCE_BYTES:
                return None
            return resolved.read_bytes()
        except OSError:
            return None

    def _scan_material_packets(self) -> None:
        if self._material_scan_done:
            return
        self._material_scan_done = True
        for directory in self.search_dirs:
            if not directory.is_dir():
                continue
            candidates: list[Path] = []
            for pattern in ("*.json", "*.json.gz", "??/*.json", "??/*.json.gz"):
                candidates.extend(sorted(directory.glob(pattern)))
            for candidate in candidates:
                digest = object_digest(candidate)
                if not digest:
                    continue
                disk_bytes = self._safe_read_file(candidate, directory)
                if disk_bytes is None:
                    continue
                if candidate.name.endswith(".json.gz"):
                    raw = self._safe_gunzip(disk_bytes)
                    if raw is None:
                        continue
                else:
                    raw = disk_bytes
                if sha256(raw).hexdigest() != digest:
                    continue
                self._index_packet_bytes(raw, fallback_sha=digest)

    def _find_on_disk(self, sha256_hex: str) -> Any:
        suffixes = (".json", ".json.gz", ".html", ".htm", ".txt", ".pdf", ".bin")
        shard = sha256_hex[:2] if len(sha256_hex) >= 2 else ""
        for directory in self.search_dirs:
            if not directory.is_dir():
                continue
            dirs_to_check: list[Path] = [directory]
            if shard:
                shard_dir = directory / shard
                if shard_dir.is_dir() and not shard_dir.is_symlink():
                    dirs_to_check.append(shard_dir)
            for target_dir in dirs_to_check:
                for suffix in suffixes:
                    candidate = target_dir / f"{sha256_hex}{suffix}"
                    if not candidate.exists():
                        continue
                    disk_bytes = self._safe_read_file(candidate, directory)
                    if disk_bytes is None:
                        continue
                    if suffix == ".json.gz":
                        raw = self._safe_gunzip(disk_bytes)
                        if raw is None:
                            continue
                    else:
                        raw = disk_bytes
                    if suffix in (".json", ".json.gz"):
                        try:
                            doc = json.loads(raw.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            return raw
                        if isinstance(doc, dict):
                            if "body_b64" in doc and isinstance(doc.get("receipt"), dict):
                                return doc
                            if sha256(raw).hexdigest() == sha256_hex:
                                return raw
                            if "body_b64" in doc or "text" in doc or "raw" in doc:
                                return doc
                        return raw
                    media = "html" if suffix in (".html", ".htm") else "pdf" if suffix == ".pdf" else "auto"
                    return {"raw": raw, "media": media}
        # Fallback: scan news_materials envelopes indexed by receipt.source_sha256
        self._scan_material_packets()
        if sha256_hex in self._packet_index:
            return self._packet_index[sha256_hex]
        return None

    def contains(self, sha256_hex: str, *, source_url: str | None = None) -> bool:
        if sha256_hex in self.overlay or (source_url and source_url in self.overlay):
            return True
        if sha256_hex in self._packet_index:
            return True
        return self._find_on_disk(sha256_hex) is not None

    def entry(self, sha256_hex: str, source_url: str | None = None) -> Any:
        if sha256_hex in self.overlay:
            return self.overlay[sha256_hex]
        if source_url and source_url in self.overlay:
            return self.overlay[source_url]
        if sha256_hex in self._packet_index:
            return self._packet_index[sha256_hex]
        return self._find_on_disk(sha256_hex)

    def resolve(
        self,
        sha256_hex: str,
        *,
        source_url: str | None = None,
    ) -> tuple[str | None, str | None, bool]:
        return _resolve_from_store(self, sha256_hex, source_url=source_url)


def _resolve_from_store(
    source_store: Any,
    sha256_hex: str,
    *,
    source_url: str | None = None,
    receipt: dict | None = None,
) -> tuple[str | None, str | None, bool]:
    """Verify the same bytes whose receipt is used for point-in-time eligibility."""
    if isinstance(source_store, Path):
        source_store = CasSourceStore(search_dirs=(source_store,))
    if isinstance(source_store, CasSourceStore):
        entry = source_store.entry(sha256_hex, source_url)
    elif isinstance(source_store, Mapping):
        entry = source_store.get(sha256_hex, source_store.get(source_url) if source_url else None)
    elif callable(source_store):
        entry = source_store(sha256_hex)
    else:
        entry = None
    if entry is None:
        return None, "sha256_mismatch", False
    text, err = _verify_and_extract_entry(entry, sha256_hex, source_url=source_url)
    if (not err and receipt is not None and isinstance(entry, Mapping)
            and "body_b64" in entry and isinstance(entry.get("receipt"), Mapping)):
        receipt.update(entry["receipt"])
        receipt["_packet_sha256"] = sha256(canonical_bytes(dict(entry))).hexdigest()
        pkt_ver = entry.get("schema_version", 1)
        if type(pkt_ver) is int and pkt_ver in (1, 2):
            receipt["_packet_schema_version"] = pkt_ver
    return text, err, True


def _validate_falsification_rule(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = normalize_text_for_match(value)
    if len(cleaned) < MIN_FALSIFICATION_CHARS or cleaned.casefold() in _FALSIFICATION_PLACEHOLDERS:
        return None
    return cleaned


def verify_event_claims(
    claims: Sequence[Mapping[str, Any]],
    *,
    cutoff_cst: str | datetime,
    source_store: Any = None,
    allow_unverified_store: bool = False,
    gold_new_buy_blocked: bool = False,
    known_assets: Collection[str] | None = None,
    repo_root: Path | None = None,
    extra_trusted_domains: Collection[str] | None = None,
    extra_gold_assets: Collection[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Verify structured in-session event claims deterministically.

    Returns `(verified_claims, rejected_claims, summary)`.
    """
    cutoff_dt = _parse_cutoff(cutoff_cst)
    if not isinstance(claims, Sequence) or isinstance(claims, (str, bytes)):
        raise ValueError("claims must be a sequence of claim objects.")

    universe = (
        frozenset(str(a).strip() for a in known_assets if str(a).strip())
        if known_assets is not None
        else load_known_asset_universe(repo_root)
    )
    universe_upper = {item.upper() for item in universe}

    verified_claims: list[dict[str, Any]] = []
    rejected_claims: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    reason_counter: Counter[str] = Counter()

    for idx, raw_claim in enumerate(claims):
        if not isinstance(raw_claim, Mapping):
            reason = "invalid_claim_object"
            reason_counter[reason] += 1
            rejected_claims.append({
                "claim_id": f"claim[{idx}]",
                "index": idx,
                "reasons": [reason],
                "details": [f"claims[{idx}] must be a JSON object."],
                "claim": copy.deepcopy(raw_claim),
            })
            continue

        reasons: list[str] = []
        details: list[str] = []

        def reject(code: str, detail: str) -> None:
            if code not in reasons:
                reasons.append(code)
            details.append(detail)

        # 1. claim_id (required, non-empty, unique)
        raw_id = raw_claim.get("claim_id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            claim_id = f"claim[{idx}]"
            reject("missing_claim_id", "claim_id must be a non-empty string.")
        else:
            claim_id = raw_id.strip()
            if claim_id in seen_ids:
                reject("duplicate_claim_id", f"Duplicate claim_id {claim_id!r}.")
            else:
                seen_ids.add(claim_id)

        # 2. published_at_cst (strict anti-lookahead <= cutoff_cst)
        raw_pub = raw_claim.get("published_at_cst")
        pub_dt = _parse_claim_timestamp(raw_pub)
        if pub_dt is None:
            reject(
                "invalid_published_at",
                f"published_at_cst must be an ISO-8601 timestamp with timezone, got {raw_pub!r}.",
            )
        elif pub_dt > cutoff_dt:
            reject(
                "lookahead_violation",
                f"published_at_cst ({pub_dt.isoformat()}) > cutoff_cst ({cutoff_dt.isoformat()}).",
            )

        # 3. source_tier (default L1; L2_hint forces vol_only)
        raw_tier = raw_claim.get("source_tier")
        if raw_tier is None:
            source_tier = "L1"
        elif isinstance(raw_tier, str) and raw_tier.strip() in _ACCEPTED_SOURCE_TIER_ALIASES:
            source_tier = _ACCEPTED_SOURCE_TIER_ALIASES[raw_tier.strip()]
        else:
            source_tier = "L1"
            reject(
                "invalid_source_tier",
                f"source_tier must be one of {sorted(ALLOWED_SOURCE_TIERS)}, got {raw_tier!r}.",
            )

        # 4. source_url (domain allowlist for L1; strict public HTTPS for L2_hint)
        raw_url = raw_claim.get("source_url")
        source_url = raw_url.strip() if isinstance(raw_url, str) else ""
        if source_tier == "L1":
            if not is_trusted_primary_domain(source_url, extra_trusted_domains=extra_trusted_domains):
                reject(
                    "untrusted_domain",
                    f"L1 source_url {raw_url!r} is not an allowed primary official/exchange/issuer HTTPS source.",
                )
        else:
            if not is_https_source(source_url, published_source=True, direct=True):
                reject(
                    "untrusted_domain",
                    f"L2_hint source_url {raw_url!r} must be a valid direct public HTTPS URL.",
                )

        # 5. source_accession_sha256 & verbatim_excerpt (NEVER match summary_zh against source text!)
        raw_sha = raw_claim.get("source_accession_sha256")
        sha_str = raw_sha.strip() if isinstance(raw_sha, str) else ""
        raw_excerpt = raw_claim.get("verbatim_excerpt")
        norm_excerpt = normalize_text_for_match(raw_excerpt) if isinstance(raw_excerpt, str) else ""

        receipt: dict[str, Any] = {}
        source_bytes_verified = False
        excerpt_verified = False
        excerpt_meaningful = _has_meaningful_excerpt(norm_excerpt)

        if source_tier == "L1":
            sha_format_ok = bool(SHA256_HEX_RE.fullmatch(sha_str))
            if not sha_format_ok:
                reject(
                    "sha256_mismatch",
                    f"L1 claim requires exact 64-hex lowercase source_accession_sha256, got {raw_sha!r}.",
                )
            if not excerpt_meaningful:
                reject(
                    "excerpt_not_found_in_source",
                    (
                        "verbatim_excerpt must be a meaningful original-language excerpt "
                        f"(>= {MIN_EXCERPT_NON_PUNCT_CHARS} non-punctuation chars & >= {MIN_EXCERPT_WORD_TOKENS} words, "
                        f"or >= {MIN_EXCERPT_CJK_CHARS} CJK chars)."
                    ),
                )
            if source_store is None:
                if not allow_unverified_store:
                    reject(
                        "sha256_mismatch",
                        "L1 claim verification failed closed: source_store is required to verify archived primary bytes.",
                    )
            elif sha_format_ok:
                extracted_text, err_reason, _ = _resolve_from_store(
                    source_store, sha_str, source_url=source_url or None, receipt=receipt,
                )
                if err_reason is not None or extracted_text is None:
                    reject(
                        "sha256_mismatch",
                        f"Archived primary source bytes missing or SHA-256 mismatch for {sha_str}.",
                    )
                else:
                    source_bytes_verified = True
                    if excerpt_meaningful:
                        if norm_excerpt in extracted_text:
                            excerpt_verified = True
                        else:
                            reject(
                                "excerpt_not_found_in_source",
                                "Normalized verbatim_excerpt was not found in verified archived primary source text.",
                            )
        else:
            # L2_hint: SHA-256 is optional; if supplied, validate format and verify if archived.
            if sha_str:
                if not SHA256_HEX_RE.fullmatch(sha_str):
                    reject(
                        "sha256_mismatch",
                        f"source_accession_sha256 must be 64 lowercase hex chars when supplied, got {raw_sha!r}.",
                    )
                elif source_store is not None:
                    extracted_text, err_reason, found = _resolve_from_store(
                        source_store, sha_str, source_url=source_url or None, receipt=receipt,
                    )
                    if found:
                        if err_reason is not None or extracted_text is None:
                            reject(
                                "sha256_mismatch",
                                f"Archived L2 source SHA-256 mismatch for {sha_str}.",
                            )
                        else:
                            source_bytes_verified = True
                            if norm_excerpt:
                                if excerpt_meaningful and norm_excerpt in extracted_text:
                                    excerpt_verified = True
                                else:
                                    reject(
                                        "excerpt_not_found_in_source",
                                        "Normalized verbatim_excerpt failed content-density check or was not found in archived L2 source text.",
                                    )

        # 6. summary_zh (Chinese reader summary; NEVER matched against primary source bytes!)
        raw_summary = raw_claim.get("summary_zh")
        summary_zh = raw_summary.strip() if isinstance(raw_summary, str) else ""
        if not summary_zh:
            reject("missing_summary_zh", "summary_zh must be a non-empty reader-facing Chinese summary.")

        # 7. affected_assets (non-empty list of canonical asset IDs / market tags)
        raw_assets = raw_claim.get("affected_assets")
        cleaned_assets: list[str] = []
        if not isinstance(raw_assets, list) or not raw_assets:
            reject("invalid_affected_assets", "affected_assets must be a non-empty list of canonical asset IDs.")
        else:
            unknown_assets: list[str] = []
            for asset in raw_assets:
                if not isinstance(asset, str) or not asset.strip():
                    reject("invalid_affected_assets", "affected_assets elements must be non-empty strings.")
                    continue
                aid = asset.strip()
                if aid not in cleaned_assets:
                    cleaned_assets.append(aid)
                if aid not in universe and aid.upper() not in universe_upper:
                    unknown_assets.append(aid)
            if unknown_assets:
                reject(
                    "unknown_affected_asset",
                    f"Unknown asset ID(s) in affected_assets: {unknown_assets}.",
                )

        # 8. mechanism_tag (closed canonical enum)
        raw_mech = raw_claim.get("mechanism_tag")
        mech = raw_mech.strip() if isinstance(raw_mech, str) else ""
        if mech not in ALLOWED_MECHANISM_TAGS:
            reject(
                "invalid_mechanism_tag",
                f"mechanism_tag {raw_mech!r} not in allowed enum {sorted(ALLOWED_MECHANISM_TAGS)}.",
            )

        # The declaration cannot move a late receipt earlier. Raw byte stores can
        # prove excerpt integrity, but without a receipt they cannot support direction.
        received = _parse_claim_timestamp(receipt.get("received_at"))
        clocks = [pub_dt] if pub_dt else []
        if receipt:
            if (not received or type(receipt.get("byte_length")) is not int
                    or (pub_dt and received < pub_dt)):
                reject("invalid_published_at", "Archived receipt is incomplete or predates publication.")
            elif received > cutoff_dt:
                reject("lookahead_violation", "Archived receipt arrived after the cutoff.")
            else:
                clocks.append(received)
        for field in ("known_at", "known_at_cst", "received_at", "verified_at", "retrieved_at", "available_at"):
            if field not in raw_claim:
                continue
            moment = _parse_claim_timestamp(raw_claim[field])
            if (not moment or (pub_dt and moment < pub_dt)
                    or (received and field == "received_at" and moment != received)
                    or (received and field in {"known_at", "known_at_cst", "verified_at"} and moment < received)):
                reject("invalid_published_at", f"{field} missing timezone or inconsistent with the primary receipt.")
            elif moment > cutoff_dt:
                reject("lookahead_violation", f"{field} is later than cutoff_cst.")
            else:
                clocks.append(moment)

        # 9. direction (closed enum; L2_hint automatically clamped to vol_only)
        raw_dir = raw_claim.get("direction")
        orig_direction = raw_dir.strip() if isinstance(raw_dir, str) else ""
        if orig_direction not in ALLOWED_DIRECTIONS:
            reject(
                "invalid_direction",
                f"direction {raw_dir!r} not in allowed enum {sorted(ALLOWED_DIRECTIONS)}.",
            )
            effective_direction = "vol_only"
            direction_clamped = False
        elif source_tier != "L1" or not received:
            effective_direction = "vol_only"
            direction_clamped = orig_direction != "vol_only"
        else:
            effective_direction = orig_direction
            direction_clamped = False

        # 10. falsification_rule (explicit falsifiable condition)
        falsification = _validate_falsification_rule(raw_claim.get("falsification_rule"))
        if falsification is None:
            reject(
                "missing_falsification_rule",
                "falsification_rule must state a concrete falsifiable condition.",
            )

        if reasons:
            for code in reasons:
                reason_counter[code] += 1
            rejected_claims.append({
                "claim_id": claim_id,
                "index": idx,
                "reasons": reasons,
                "details": details,
                "claim": copy.deepcopy(dict(raw_claim)),
            })
            continue

        # 11. Gold Tier-0 mutex enforcement & PBOC Doc 42 read-only crypto guard
        assert pub_dt is not None and falsification is not None
        gold_matches = [
            aid for aid in cleaned_assets if is_gold_asset(aid, extra_gold_assets=extra_gold_assets)
        ]
        targets_gold = bool(gold_matches)
        is_bullish_intent = orig_direction == "bullish" or effective_direction == "bullish"
        gold_mutex_clamped = bool(gold_new_buy_blocked and targets_gold and is_bullish_intent)

        crypto_matches = [aid for aid in cleaned_assets if _is_crypto_asset(aid)]
        crypto_clamped = bool(crypto_matches and is_bullish_intent)

        action_allowed = bool(source_tier == "L1" and received and not (gold_mutex_clamped or crypto_clamped))

        if source_tier == "L1":
            if source_bytes_verified and excerpt_verified:
                verification_status = "verified"
            elif allow_unverified_store and source_store is None:
                verification_status = "schema_only_unverified"
            else:
                reject(
                    "sha256_mismatch",
                    "L1 claim cannot be marked verified without cryptographic source_bytes_verified and excerpt_verified.",
                )
                for code in reasons:
                    reason_counter[code] += 1
                rejected_claims.append({
                    "claim_id": claim_id,
                    "index": idx,
                    "reasons": reasons,
                    "details": details,
                    "claim": copy.deepcopy(dict(raw_claim)),
                })
                continue
        else:
            verification_status = "verified"

        pub_iso = (
            pub_dt.isoformat(timespec="seconds")
            if pub_dt.microsecond == 0
            else pub_dt.isoformat()
        )
        verified_entry: dict[str, Any] = {
            "claim_id": claim_id,
            "published_at_cst": pub_iso,
            "received_at": received.isoformat() if received else None,
            "known_at": max(clocks).isoformat() if received else None,
            "receipt_verified": bool(received),
            "source_tier": source_tier,
            "source_url": source_url,
            "source_accession_sha256": sha_str or None,
            "verbatim_excerpt": raw_excerpt.strip() if isinstance(raw_excerpt, str) else "",
            "summary_zh": summary_zh,
            "affected_assets": cleaned_assets,
            "mechanism_tag": mech,
            "direction": effective_direction,
            "original_direction": orig_direction,
            "direction_clamped": direction_clamped,
            "falsification_rule": falsification,
            "source_bytes_verified": source_bytes_verified,
            "excerpt_verified": excerpt_verified,
            "targets_gold_asset": targets_gold,
            "gold_assets_matched": gold_matches,
            "gold_mutex_clamped": gold_mutex_clamped,
            "action_allowed": action_allowed,
            "verification_status": verification_status,
        }
        if isinstance(receipt.get("_packet_sha256"), str):
            verified_entry["receipt_packet_sha256"] = receipt["_packet_sha256"]
        if receipt.get("_packet_schema_version") in (1, 2):
            verified_entry["receipt_schema_version"] = receipt["_packet_schema_version"]
        for passthrough in ("headline", "exposures", "effect", "affected_markets", "source_kind", "revision", "status"):
            if passthrough in raw_claim and raw_claim[passthrough] is not None:
                verified_entry[passthrough] = copy.deepcopy(raw_claim[passthrough])
        if gold_mutex_clamped:
            verified_entry["gold_mutex_note"] = (
                "黄金红灯停期互斥门控生效：禁止对涉金标的发出主动新买指令。"
            )
        if crypto_clamped:
            verified_entry["crypto_readonly_clamped"] = True
            verified_entry["crypto_compliance_note"] = (
                "遵照银发〔2026〕42号，虚拟货币仅作只读流动性温度计，配置比例严格为 0%。"
            )
        verified_claims.append(verified_entry)

    hard_failures = [
        {
            "claim_id": item["claim_id"],
            "reasons": [r for r in item["reasons"] if r in HARD_AUDIT_REJECTION_REASONS],
        }
        for item in rejected_claims
        if any(r in HARD_AUDIT_REJECTION_REASONS for r in item["reasons"])
    ]

    summary: dict[str, Any] = {
        "schema_version": 1,
        "cutoff_cst": (
            cutoff_dt.isoformat(timespec="seconds")
            if cutoff_dt.microsecond == 0
            else cutoff_dt.isoformat()
        ),
        "total_claims": len(claims),
        "verified_count": len(verified_claims),
        "rejected_count": len(rejected_claims),
        "l1_verified_count": sum(
            1
            for c in verified_claims
            if c["source_tier"] == "L1" and c["verification_status"] == "verified"
        ),
        "l2_hint_verified_count": sum(1 for c in verified_claims if c["source_tier"] != "L1"),
        "l2_clamped_count": sum(c["direction_clamped"] for c in verified_claims if c["source_tier"] != "L1"),
        "missing_receipt_count": sum(not c["receipt_verified"] for c in verified_claims if c["source_tier"] == "L1"),
        "gold_new_buy_blocked": bool(gold_new_buy_blocked),
        "gold_mutex_clamped_count": sum(1 for c in verified_claims if c["gold_mutex_clamped"]),
        "source_store_provided": source_store is not None,
        "allow_unverified_store": bool(allow_unverified_store),
        "rejection_reason_counts": dict(sorted(reason_counter.items())),
        "hard_failures": hard_failures,
    }
    return verified_claims, rejected_claims, summary


def _infer_event_source_kind(source_url: str, preferred: object = None) -> str | None:
    candidates: list[str] = []
    if isinstance(preferred, str) and preferred in ("exchange", "authority", "issuer"):
        candidates.append(preferred)
    for kind in ("exchange", "authority", "issuer"):
        if kind not in candidates:
            candidates.append(kind)
    for kind in candidates:
        if gir_events.event_source_valid(source_url, kind):
            return kind
    return None


_A_SHARE_CODE_RE = re.compile(
    r"^(?:SH|SZ|BJ)?(?:60\d{4}|00\d{4}|30\d{4}|688\d{3}|689\d{3}|51\d{4}|56\d{4}|58\d{4}|159\d{3}|16\d{4}|8\d{5}|4\d{5}|92\d{4}|399\d{3})$"
    r"|^\d{6}\.(?:SS|SZ|SH|BJ)$"
)
_HK_CODE_RE = re.compile(r"^\d{4,5}\.HK$")
_US_TICKER_RE = re.compile(r"^[A-Z]{1,5}(?:\.[AB])?$")
_NON_US_EXCHANGE_SUFFIX_RE = re.compile(r"^[A-Z0-9]+\.(?:L|T|DE|PA|KS|TW)$")
_A_SHARE_INDICES = frozenset({
    "CSI300", "CSI500", "CSI1000", "CSIA500", "SSE", "SZSE",
    "SH000001", "SH000300", "SZ399001", "SZ399006", "SH000688",
})
_HK_INDICES = frozenset({
    "HSI", "HSTECH", "HSCEI", "HSCI", "HSAHP", "HKHSI", "HKHSTECH", "HKHSCEI",
})
_US_INDICES = frozenset({
    "SPX", "NDX", "IXIC", "DJI", "RUT", "SOX", "SPXEW", "VIX", "SPY", "QQQ", "IWM", "DIA",
})
_NON_US_INDICES = frozenset({
    "N225", "TOPX", "TOPIX", "GDAXI", "FCHI", "FTSE", "STOXX50E", "TWII", "KS11", "NSEI", "BSESN",
})
_RATES_SYMBOLS = frozenset({
    "CN2Y", "CN10Y", "CN30Y", "US2Y", "US10Y", "US30Y", "DFII10", "T10YIE", "GC001", "DR001", "EFFR", "SOFR",
})
_NON_US_EQUITY_SHORT_TOKENS = frozenset({
    "DXY", "BTC", "ETH", "OIL", "WTI", "BRENT", "CL", "HG", "NG", "SI", "XAG", "XPT", "XPD",
})


def _infer_market_from_asset(raw_asset: str) -> str | None:
    asset = raw_asset.strip()
    if not asset:
        return None
    if asset in KNOWN_MARKET_TAGS:
        return asset
    if is_gold_asset(asset):
        return "gold"
    if asset.startswith(("a-share:", "fund:a-share:")):
        return "a_share"
    if asset.startswith(("hk-stock:", "fund:hk-stock:")):
        return "hk_stock"
    if asset.startswith(("us-stock:", "fund:us-stock:")):
        return "us_stock"
    if asset.startswith(("rate_", "bond_")):
        return "rates_bonds_core"
    if asset.startswith(("fx_", "cmd_", "crypto_", "channel:")):
        return None

    core = _canonical_asset_core(asset)
    if core.startswith("idx_"):
        core = core[4:]
    upper = core.upper()
    if is_gold_asset(core):
        return "gold"
    if upper in _RATES_SYMBOLS:
        return "rates_bonds_core"
    if _HK_CODE_RE.fullmatch(upper) or upper in _HK_INDICES:
        return "hk_stock"
    if _A_SHARE_CODE_RE.fullmatch(upper) or upper in _A_SHARE_INDICES:
        return "a_share"
    if upper in _NON_US_INDICES or _NON_US_EXCHANGE_SUFFIX_RE.fullmatch(upper):
        return "non_us_global_satellite"
    if upper in _US_INDICES:
        return "us_stock"
    if _US_TICKER_RE.fullmatch(core) and upper not in _NON_US_EQUITY_SHORT_TOKENS:
        return "us_stock"
    return None


def _infer_affected_markets(claim: Mapping[str, Any]) -> list[str]:
    explicit = claim.get("affected_markets")
    if isinstance(explicit, list) and explicit and all(isinstance(m, str) and m.strip() for m in explicit):
        return [m.strip() for m in explicit]
    markets: list[str] = []
    candidates: list[str] = [
        a for a in (claim.get("affected_assets") or ()) if isinstance(a, str) and a.strip()
    ]
    for exp in claim.get("exposures") or ():
        if isinstance(exp, Mapping):
            inst = exp.get("instrument_id")
            if isinstance(inst, str) and inst.strip():
                candidates.append(inst.strip())
    for raw_asset in candidates:
        tag = _infer_market_from_asset(raw_asset)
        if tag and tag not in markets:
            markets.append(tag)
    return markets or ["global"]


def _derive_default_effect(claim: Mapping[str, Any], pub_dt: datetime, exposures: list[dict[str, Any]]) -> dict[str, Any]:
    mech = str(claim.get("mechanism_tag") or "").strip()
    start_iso = pub_dt.isoformat(timespec="seconds") if pub_dt.microsecond == 0 else pub_dt.isoformat()
    max_horizon = max((int(e["horizon_sessions"]) for e in exposures if isinstance(e.get("horizon_sessions"), int)), default=5)
    if mech in ("monetary_policy", "fiscal_tax"):
        return {"kind": "policy", "effective_at": start_iso, "expires_at": None}
    if mech == "earnings_guidance":
        days = min(max(max_horizon + 2, 5), 14)
        return {"kind": "earnings_guidance", "effective_at": start_iso, "expires_at": (pub_dt + timedelta(days=days)).isoformat(timespec="seconds")}
    if mech == "regulatory_index_rebalance":
        days = min(max(max_horizon + 2, 5), 14)
        return {"kind": "index_rebalance", "effective_at": start_iso, "expires_at": (pub_dt + timedelta(days=days)).isoformat(timespec="seconds")}
    if mech in ("supply_shock_geopolitical", "credit_default_risk"):
        days = min(max(max_horizon, 3), 7)
        return {"kind": "shock", "effective_at": start_iso, "expires_at": (pub_dt + timedelta(days=days)).isoformat(timespec="seconds")}
    days = min(max(max_horizon, 3), 7)
    return {"kind": "macro_surprise", "effective_at": start_iso, "expires_at": (pub_dt + timedelta(days=days)).isoformat(timespec="seconds")}


def _detect_material_schema_version(
    claim: Mapping[str, Any],
    receipt_sha: str,
    *,
    repo_root: Path | None = None,
) -> int:
    if repo_root is not None:
        root = Path(repo_root).resolve()
        if (root / EVENT_SOURCES_REL_DIR / receipt_sha[:2] / f"{receipt_sha}.json.gz").is_file():
            return 2
        if (root / EVENT_MATERIALS_REL_DIR / f"{receipt_sha}.json").is_file():
            return 1
    declared = claim.get("receipt_schema_version")
    if type(declared) is int and declared in (1, 2):
        return declared
    if (REPO_ROOT / EVENT_SOURCES_REL_DIR / receipt_sha[:2] / f"{receipt_sha}.json.gz").is_file():
        return 2
    if (REPO_ROOT / EVENT_MATERIALS_REL_DIR / f"{receipt_sha}.json").is_file():
        return 1
    return 1


def claim_to_event_record(
    claim: Mapping[str, Any],
    *,
    cutoff_cst: str | datetime,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    """Project a verified L1 receipt-backed claim with explicit exposures/effect into a canonical
    `policy_calendar.json:event_records[]` entry (`verification_mode="cross_lingual_v2"`).

    Returns `None` when the claim is not eligible (non-L1, missing receipt, lacks explicit
    exposures/effect, lookahead violation, or fails canonical event_record validation).
    """
    if not isinstance(claim, Mapping):
        return None
    if (
        claim.get("source_tier") != "L1"
        or claim.get("receipt_verified") is not True
        or claim.get("verification_status") != "verified"
    ):
        return None

    has_exposures = isinstance(claim.get("exposures"), list) and len(claim["exposures"]) > 0
    has_effect = isinstance(claim.get("effect"), Mapping)
    if not has_exposures and not has_effect:
        return None

    cutoff_dt = _parse_cutoff(cutoff_cst)
    pub_dt = _parse_claim_timestamp(claim.get("published_at_cst"))
    rec_dt = _parse_claim_timestamp(claim.get("received_at"))
    if pub_dt is None or rec_dt is None or rec_dt < pub_dt or rec_dt > cutoff_dt:
        return None

    source_url = str(claim.get("source_url") or "").strip()
    source_kind = _infer_event_source_kind(source_url, preferred=claim.get("source_kind"))
    if source_kind is None:
        return None

    receipt_sha = str(
        claim.get("receipt_packet_sha256")
        or claim.get("receipt_sha256")
        or claim.get("source_accession_sha256")
        or ""
    ).strip()
    if not SHA256_HEX_RE.fullmatch(receipt_sha):
        return None

    quote = str(claim.get("verbatim_excerpt") or "").strip()
    summary = str(claim.get("summary_zh") or "").strip()
    claim_id = str(claim.get("claim_id") or "").strip()
    if not claim_id or not summary or not _has_meaningful_excerpt(normalize_text_for_match(quote)):
        return None

    raw_headline = claim.get("headline")
    headline = raw_headline.strip() if isinstance(raw_headline, str) and raw_headline.strip() else summary[:120]

    clamped_assets = bool(claim.get("gold_mutex_clamped") or claim.get("crypto_readonly_clamped") or not claim.get("action_allowed", True))
    exposures: list[dict[str, Any]] = []
    if has_exposures:
        for exp in claim["exposures"]:
            if not isinstance(exp, Mapping):
                return None
            exp_copy = copy.deepcopy(dict(exp))
            inst = str(exp_copy.get("instrument_id") or "")
            if clamped_assets and exp_copy.get("direction") == "up" and (is_gold_asset(inst) or _is_crypto_asset(inst)):
                exp_copy["direction"] = "uncertain"
            exposures.append(exp_copy)

    if has_effect:
        effect = copy.deepcopy(dict(claim["effect"]))
    else:
        effect = _derive_default_effect(claim, pub_dt, exposures)
    if news_materials.effect_error(effect):
        return None

    known_dt = _parse_claim_timestamp(claim.get("known_at")) or rec_dt
    verified_dt = min(max(known_dt, rec_dt), cutoff_dt)
    status_raw = str(claim.get("status") or "confirmed").strip().lower()
    if status_raw not in ("confirmed", "effective"):
        status_raw = "confirmed"
    revision = claim.get("revision", 1)
    if type(revision) is not int or revision < 1:
        revision = 1

    material_schema_version = _detect_material_schema_version(claim, receipt_sha, repo_root=repo_root)
    record: dict[str, Any] = {
        "event_id": claim_id,
        "revision": revision,
        "headline": headline,
        "summary": summary,
        "date_cst": pub_dt.astimezone(CST).date().isoformat(),
        "status": status_raw,
        "source_kind": source_kind,
        "source_url": source_url,
        "published_at": claim["published_at_cst"],
        "received_at": claim["received_at"],
        "affected_markets": _infer_affected_markets(claim),
        "exposures": exposures,
        "effect": effect,
        "verification_mode": "cross_lingual_v2",
        "material": {
            "schema_version": material_schema_version,
            "verified_at": verified_dt.isoformat(),
            "documents": [
                {
                    "role": "primary",
                    "receipt_sha256": receipt_sha,
                    "quote": quote,
                }
            ],
        },
    }
    record["material"]["binding_sha256"] = news_materials.binding_sha256(record, record["material"])
    if gir_events.event_record_error(record):
        return None
    return record


__all__ = [
    "ALLOWED_DIRECTIONS",
    "ALLOWED_MECHANISM_TAGS",
    "ALLOWED_SOURCE_TIERS",
    "CasSourceStore",
    "GOLD_ASSET_IDS",
    "HARD_AUDIT_REJECTION_REASONS",
    "KNOWN_MARKET_TAGS",
    "PRIMARY_SOURCE_DOMAINS",
    "REJECTION_REASONS",
    "claim_to_event_record",
    "extract_source_text",
    "gold_buy_authorized",
    "is_gold_asset",
    "is_trusted_primary_domain",
    "load_known_asset_universe",
    "normalize_text_for_match",
    "verify_event_claims",
]
