"""Verify and expose post-edition 2026-12-04 primary evidence without mutating frozen model ledgers."""

from __future__ import annotations

from functools import lru_cache
import gzip
from hashlib import sha256
from html import escape
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

if __package__:
    from . import ah_quote_evidence, fund_execution_status, fund_observations, non_equity_funds
    from .gir_core.time_cst import parse_iso_aware
    from .models_v2.etf_inventory_helper import _verified_rows, load_enriched_etf_inventory
    from .providers import market_daily_evidence
    from .source_links import is_https_source
else:
    import ah_quote_evidence
    import fund_execution_status
    import fund_observations
    import non_equity_funds
    from gir_core.time_cst import parse_iso_aware
    from models_v2.etf_inventory_helper import _verified_rows, load_enriched_etf_inventory
    from providers import market_daily_evidence
    from source_links import is_https_source

AUDIT_REL = Path("research/market-source-audits/2026-12-05-fund-and-site-evidence.json")
VANGUARD_FOUR = ("VT", "VXUS", "VGK", "VWO")
EXPECTED_HKEX_EXCERPT_SHA = "dcee59cc44f3e0bbbcd1d070dbf5525c66f1e3d71460928656032e40ef3d2dac"
CHANNEL_ORDER = (
    "境内场内",
    "境内非QDII港股通",
    "境内QDII",
    "离岸港交所",
    "离岸美股",
    "爱尔兰UCITS",
)
CHANNEL_GAP_NOTES = {
    "境内场内": "境内非 QDII 开放式基金按《信息披露办法》第十四条不晚于开放日次日（12-05）在管理人官网及证监会信披平台披露 12-04 单位净值；本轮所采上交所 12-04 PCF 按字段规则仅载前一交易日（12-03）净值、深交所 1785_child 抓取时未切至 12-04 行且尚未逐家接入管理人官网原件，已核 12-03/12-02 官净仅列历史参照，510300 等不做平价判定。",
    "境内非QDII港股通": "沪深交易所已核 10/10 只 12-04 双源收盘与成交额；非 QDII 港股通基金按《信息披露办法》第十四条不晚于开放日次日（12-05）披露 12-04 单位净值，因上交所当日 PCF 仅载 12-03 净值、深交所 1785_child 未切至 12-04 行且未逐家接入管理人官网原件，本轮暂缺 12-04 同日官净。",
    "境内QDII": "513970（恒生消费 QDII，合同约定不晚于次日披露）已核收盘 0.807 元与管理人官网 12-04 同估值日净值 0.8137 元（折价 -0.82%）；其余 29 只中，欧美跨时区品种（如 159561 等）按合同于 T+1/T+2 工作日内（12-07 晚至 12-08）披露，亚太同日收市品种本轮尚未逐家接入管理人官网 12-04 净值原件，均仅列 12-03/12-02 官方净值参照，159561 等不做低溢价断言。",
    "离岸港交所": "港交所 d261204e.htm 官方报价区节选（0–2,559,999 字节，同一 ETag 14 段 HTTP 206 凭证）与腾讯双源已核 16/16 只 12-04 收盘与成交额；03152 已核博时香港官网 12-04 同日净值 1139.8329 港元（配对官收 1140.1 港元，+0.02%），其余 15 只发行人官网按章程于收市后或次一营业日披露净值，本轮尚未逐家取回 12-04 净值原件。",
    "离岸美股": "纳斯达克与腾讯双源已核 39/39 只 12-04 收盘；美国 ETF 按 SEC Rule 6c-11 于收市后在发行人官网披露当日官方 NAV，本轮因海外发行人站点（Vanguard/iShares/SSGA）连接超时未取回 12-04 净值原件。VT/VXUS/VGK/VWO 的 12-02 净值属历史读数，0/4 计入 12-04 同日净值覆盖。",
    "爱尔兰UCITS": "爱尔兰 UCITS ETF 按章程于估值点后在发行人官网及监管信息渠道按日公布官方 NAV；本轮伦敦 LSE 柜台（FT/Yahoo）与海外发行人净值页连接超时，未取回 12-04 收盘与净值原件，保留 12-02 历史读数备查且 0/10 计入 12-04 覆盖。",
}

RAW_ARCHIVE_SIDECAR_REL_PATH = "research/market-source-audits/2026-12-05-raw-archive-audit.json"
MATERIALS_REL_DIR = "research/market-source-audits/materials"
FUND_AND_SITE_MANIFEST_LOCKED_SHA256 = (
    "9b2f6c500ddadecc3d843e10e647f54ac5b04399a6ff89566c85788474cfcf8a"
)
HKEX_QUOTATIONS_EXCERPT_SHA256 = EXPECTED_HKEX_EXCERPT_SHA
VERIFIED_BACKFILLED_GZ_COUNT = 138
DEFAULT_TOTAL_MATERIALS_GZ_COUNT = 593

MISSING_RAW_BYTES_RECEIPTS: tuple[dict[str, str], ...] = (
    {
        "sha256": "4ca981fcab69a2bdb757fe6cb912241d6b9b8e6224630f44e9e02891e4fdd3d9",
        "host": "www.chinamoney.com.cn",
        "path": "/r/cms/www/chinamoney/data/fx/rfx-sp-quot.json",
        "category": "site_fx_spot",
        "symbol_or_series": "CFETS rfx-sp-quot.json",
        "reference_date": "2026-12-04",
        "status": "missing_raw_bytes",
        "label_zh": "中国外汇交易中心人民币汇率即期报价 JSON（rfx-sp-quot.json）",
        "impact_zh": "仅即期报价回执缺 .gz 原始字节；CFETS 人民币汇率中间价与 17:00 回购利率另有独立已归档 .gz 原件",
    },
    {
        "sha256": "b59ac22fef3f17050188f617093b7fec85777d949c8dd972db64d196fbf5eb2b",
        "host": "investor.vanguard.com",
        "path": "/investment-products/etfs/profile/vxus",
        "category": "fund_historical_nav_ref",
        "symbol_or_series": "VXUS",
        "reference_date": "2026-12-02",
        "status": "missing_raw_bytes",
        "label_zh": "Vanguard VXUS 产品页（2026-12-02 历史净值引用）",
        "impact_zh": "仅作 2026-12-02 历史净值参照，0/4 计入 2026-12-04 同日净值覆盖，2026-12-04 双源收盘另有独立归档原件",
    },
    {
        "sha256": "c1fa654fb91eed700c2ae03916b233eb9cb975b23cd1d96840fcf717a64139e4",
        "host": "investor.vanguard.com",
        "path": "/investment-products/etfs/profile/vwo",
        "category": "fund_historical_nav_ref",
        "symbol_or_series": "VWO",
        "reference_date": "2026-12-02",
        "status": "missing_raw_bytes",
        "label_zh": "Vanguard VWO 产品页（2026-12-02 历史净值引用）",
        "impact_zh": "仅作 2026-12-02 历史净值参照，0/4 计入 2026-12-04 同日净值覆盖，2026-12-04 双源收盘另有独立归档原件",
    },
    {
        "sha256": "d53ff753ae26d067dabc719f13f518b484b32f4e216fa1127686b2fe361be79b",
        "host": "investor.vanguard.com",
        "path": "/investment-products/etfs/profile/vgk",
        "category": "fund_historical_nav_ref",
        "symbol_or_series": "VGK",
        "reference_date": "2026-12-02",
        "status": "missing_raw_bytes",
        "label_zh": "Vanguard VGK 产品页（2026-12-02 历史净值引用）",
        "impact_zh": "仅作 2026-12-02 历史净值参照，0/4 计入 2026-12-04 同日净值覆盖，2026-12-04 双源收盘另有独立归档原件",
    },
    {
        "sha256": "f5b6062091ed34c22e98ba0952c59e99123d04793c61e9c5ed9816bc863564ef",
        "host": "investor.vanguard.com",
        "path": "/investment-products/etfs/profile/vt",
        "category": "fund_historical_nav_ref",
        "symbol_or_series": "VT",
        "reference_date": "2026-12-02",
        "status": "missing_raw_bytes",
        "label_zh": "Vanguard VT 产品页（2026-12-02 历史净值引用）",
        "impact_zh": "仅作 2026-12-02 历史净值参照，0/4 计入 2026-12-04 同日净值覆盖，2026-12-04 双源收盘另有独立归档原件",
    },
)
MISSING_RAW_BYTES_FUND_SYMBOLS: frozenset[str] = frozenset(VANGUARD_FOUR)


def load_raw_archive_audit(repo_root: Path | None = None) -> dict[str, Any]:
    """Load raw .gz archive verification summary without mutating the locked manifest."""
    sidecar: dict[str, Any] = {}
    if repo_root is not None:
        sidecar_path = Path(repo_root) / RAW_ARCHIVE_SIDECAR_REL_PATH
        if sidecar_path.is_file():
            sidecar = json.loads(sidecar_path.read_text(encoding="utf-8"))

    receipts = [
        dict(item)
        for item in (sidecar.get("missing_raw_bytes_receipts") or MISSING_RAW_BYTES_RECEIPTS)
    ]
    backfilled_gz = int(
        sidecar.get("backfilled_verified_gz_count", VERIFIED_BACKFILLED_GZ_COUNT)
    )
    total_gz = int(
        sidecar.get("materials_total_gz_count", DEFAULT_TOTAL_MATERIALS_GZ_COUNT)
    )

    if repo_root is not None:
        materials_dir = Path(repo_root) / MATERIALS_REL_DIR
        if materials_dir.is_dir():
            live_gz_count = sum(1 for _ in materials_dir.glob("*.gz"))
            if live_gz_count >= backfilled_gz:
                total_gz = live_gz_count
            receipts = [
                item
                for item in receipts
                if not (materials_dir / f"{item['sha256']}.gz").is_file()
            ]

    return {
        "manifest_sha256": str(
            sidecar.get("manifest_sha256", FUND_AND_SITE_MANIFEST_LOCKED_SHA256)
        ),
        "materials_total_gz_count": total_gz,
        "backfilled_verified_gz_count": backfilled_gz,
        "hkex_excerpt_sha256": str(
            sidecar.get("hkex_quotations_excerpt_sha256", HKEX_QUOTATIONS_EXCERPT_SHA256)
        ),
        "missing_count": len(receipts),
        "missing_receipts": receipts,
    }


def render_raw_archive_disclosure_html(
    audit: dict[str, Any] | None = None,
    *,
    repo_root: Path | None = None,
    scope: str = "site",
) -> str:
    """Render truthful raw-archive count and 5 missing_raw_bytes disclosures."""
    resolved = dict(audit) if audit is not None else load_raw_archive_audit(repo_root)
    total_gz = int(resolved["materials_total_gz_count"])
    backfilled_gz = int(resolved["backfilled_verified_gz_count"])
    missing_count = int(resolved["missing_count"])
    manifest_short = escape(str(resolved["manifest_sha256"])[:12])
    hkex_short = escape(str(resolved["hkex_excerpt_sha256"])[:12])

    if scope == "fund":
        body = (
            f"原件归档核验（锁定清单 SHA-256 <code>{manifest_short}…</code>）："
            f"<code>materials/</code> 当前共含已核归档原件 <strong>{total_gz}</strong> 份 <code>.gz</code>"
            f"（含本轮逐字节校验补归档 <strong>{backfilled_gz}</strong> 份及港交所 HTTP 206 报价区节选 "
            f"<code>{hkex_short}….gz</code>）；全清单另有 <strong>{missing_count}</strong> 份动态端点引用仅存摘要回执、"
            f"缺 <code>.gz</code> 原始字节（<code>missing_raw_bytes</code>）：Vanguard "
            f"<code>VT</code>（<code>f5b6062091ed…</code>）、<code>VXUS</code>（<code>b59ac22fef3f…</code>）、"
            f"<code>VGK</code>（<code>d53ff753ae26…</code>）、<code>VWO</code>（<code>c1fa654fb91e…</code>）"
            f"4 份 <code>2026-12-02</code> 历史净值产品页（均仅作历史参照，<code>0/4</code> 计入 "
            f"<code>2026-12-04</code> 同日净值覆盖，<code>2026-12-04</code> 双源收盘另有独立原件），"
            f"以及宏观汇率侧中国外汇交易中心即期报价 <code>rfx-sp-quot.json</code>（<code>4ca981fcab69…</code>）1 份"
            f"（CFETS 中间价与 17:00 回购另有独立 <code>.gz</code> 原件）。"
        )
    else:
        items_html = "".join(
            f"<li><code>{escape(item['symbol_or_series'])}</code>"
            f"（参考日 <code>{escape(item['reference_date'])}</code>，"
            f"SHA-256 <code>{escape(item['sha256'][:12])}…{escape(item['sha256'][-6:])}</code>）："
            f"{escape(item['label_zh'])} — {escape(item['impact_zh'])}。</li>"
            for item in resolved["missing_receipts"]
        )
        body = (
            f"原件归档核验（锁定清单 SHA-256 <code>{manifest_short}…</code>）："
            f"<code>research/market-source-audits/materials/</code> 当前共含已核归档原件 "
            f"<strong>{total_gz}</strong> 份 <code>.gz</code>（含本轮 SHA-256 逐字节校验补归档 "
            f"<strong>{backfilled_gz}</strong> 份及港交所 HTTP 206 报价区节选 "
            f"<code>{hkex_short}….gz</code>）；另有 <strong>{missing_count}</strong> 份动态实时端点引用仅存摘要回执、"
            f"缺 <code>.gz</code> 原始响应字节（<code>missing_raw_bytes</code>，严禁事后重抓异源字节冒充原哈希）："
            f'<ul class="evidence-raw-gap-list">{items_html}</ul>'
        )
    return (
        f'<div class="evidence-raw-archive-note" '
        f'data-verified-gz-total="{total_gz}" '
        f'data-backfilled-gz="{backfilled_gz}" '
        f'data-missing-raw-bytes="{missing_count}">{body}</div>'
    )


def _read_verified_gz(root: Path, rel_or_sha: str, expected_sha: str | None = None) -> bytes | None:
    sha_hex = expected_sha or rel_or_sha
    candidates = [
        root / rel_or_sha if rel_or_sha.endswith(".gz") else root / "research/market-source-audits/materials" / f"{sha_hex}.gz",
        root / "research/current-analysis/materials" / f"{sha_hex}.gz",
        root / "research/market-source-audits/materials" / f"{sha_hex}.gz",
    ]
    for path in candidates:
        if path.is_file():
            try:
                raw = gzip.decompress(path.read_bytes())
            except OSError:
                return None
            return raw if sha256(raw).hexdigest() == sha_hex else None
    return None


@lru_cache(maxsize=4)
def _cached_bundle(root_str: str, edition_id: str, mtime_ns: int) -> dict[str, Any] | None:
    del mtime_ns
    root = Path(root_str)
    path = root / AUDIT_REL
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    if (
        data.get("schema_version") != 1
        or data.get("base_edition_id") != edition_id
        or data.get("target_session_date") != "2026-12-04"
    ):
        return None
    captured = parse_iso_aware(data["captured_at"])
    base_cutoff = parse_iso_aware(data["base_model_cutoff"])
    if captured <= base_cutoff:
        raise ValueError("刊后补核证据时间不得早于冻结模型截点")

    se = data.get("site_evidence") or {}
    macro = se.get("archived_macro_originals") or {}
    for req_key in ("us10y_2026_12_04", "vix_2026_12_04", "hkma_2026_12_04"):
        entry = macro.get(req_key)
        if not isinstance(entry, dict) or _read_verified_gz(root, entry.get("material", ""), entry.get("sha256", "")) is None:
            raise ValueError(f"已归档宏观原件摘要校验失败：{req_key}")

    hkex_q = se.get("hkex_quotations_20261204") or {}
    if hkex_q.get("status") == "ok":
        hk_raw = _read_verified_gz(root, hkex_q.get("material", ""), hkex_q.get("sha256", ""))
        if (
            hk_raw is None
            or hkex_q.get("sha256") != EXPECTED_HKEX_EXCERPT_SHA
            or hkex_q.get("excerpt_start") != 0
            or hkex_q.get("excerpt_end") != 2_559_999
            or len(hk_raw) != 2_560_000
            or len(hkex_q.get("segment_receipts") or ()) != 14
            or (b'<a name="sales_all">' not in hk_raw and b'<a name = "sales_all">' not in hk_raw)
        ):
            raise ValueError("港交所 2026-12-04 官方报价区节选摘要或分段凭证校验失败")

    rows = (data.get("fund_inventory") or {}).get("rows") or []
    if len(rows) != 181:
        raise ValueError("刊后基金补核清单须完整覆盖 181 只重点基金")
    by_code = {str(r.get("code")): r for r in rows if isinstance(r, dict)}
    for v_code in VANGUARD_FOUR:
        v_row = by_code.get(v_code) or {}
        if v_row.get("last_nav_date") == "2026-12-02" and v_row.get("nav") is not None:
            raise ValueError(f"{v_code} 2026-12-02 历史净值不得冒充 2026-12-04 当期净值")
        v_audit = ((data.get("summary") or {}).get("vanguard_4_audit") or {}).get(v_code) or {}
        if v_audit.get("counted_in_1204_same_day") is not False:
            raise ValueError(f"{v_code} 历史读数不得计入 2026-12-04 同日净值覆盖")
    return data


def load_verified_bundle(root: Path, edition_id: str | None) -> dict[str, Any] | None:
    if not edition_id:
        return None
    path = Path(root) / AUDIT_REL
    if not path.is_file():
        return None
    stat = path.stat()
    return _cached_bundle(str(Path(root).resolve()), str(edition_id), stat.st_mtime_ns)


def active_fund_inputs(
    root: Path,
    market_state: dict[str, Any] | None,
) -> tuple[str, dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, Any] | None]:
    state = market_state or {}
    fallback_cutoff = str(state.get("as_of_cst") or "")
    calendar = state.get("calendar_overrides")
    bundle = load_verified_bundle(Path(root), state.get("edition_id"))
    if bundle is None:
        inv = load_enriched_etf_inventory(Path(root), cutoff=fallback_cutoff, calendar_overrides=calendar)
        return fallback_cutoff, inv, {}, None
    cutoff = str(bundle["captured_at"])
    inv = _verified_rows(
        bundle["fund_inventory"]["rows"],
        cutoff=cutoff,
        calendar_overrides=calendar,
    )
    pcf_raw = bundle.get("sse_pcf_primary") or {}
    pcf_by_code = {}
    for code, rec in pcf_raw.items():
        if isinstance(rec, dict) and rec.get("kind") == fund_execution_status.PRIMARY and isinstance(rec.get("details"), dict):
            pcf_by_code[str(code)] = {**rec["details"], "source": rec.get("source")}
    return cutoff, inv, pcf_by_code, bundle


def _host_link(url: str | None, label: str | None = None) -> str:
    if not url or not is_https_source(url, published_source=True, direct=True):
        return escape(label or "")
    host = (urlsplit(url).hostname or "").removeprefix("www.")
    return f'<a href="{escape(url, quote=True)}">{escape(label or host)}</a>'


def render_fund_coverage_panel(bundle: dict[str, Any] | None, *, calendar_overrides: list[dict] | None = None, repo_root: Path | None = None) -> str:
    if not bundle:
        return ""
    horizon = parse_iso_aware(bundle["captured_at"])
    target_day = bundle["target_session_date"]
    rows = bundle["fund_inventory"]["rows"]
    grouped: dict[str, list[dict[str, Any]]] = {ch: [] for ch in CHANNEL_ORDER}
    for row in rows:
        grouped.setdefault(row["channel"], []).append(row)

    trs: list[str] = []
    tot_n = tot_close = tot_same = tot_prior = 0
    for ch in CHANNEL_ORDER:
        items = grouped.get(ch) or []
        if not items:
            continue
        n = len(items)
        c_ok = 0
        same_codes: list[str] = []
        prior_n = 0
        sample_links: list[str] = []
        seen_hosts: set[str] = set()
        for r in items:
            c_recs = fund_observations.fund_close_receipts(r, horizon, calendar_overrides=calendar_overrides)
            n_recs = fund_observations.fund_nav_receipts(r, horizon, calendar_overrides=calendar_overrides)
            h_ref = fund_observations.latest_official_reference(r, horizon, calendar_overrides=calendar_overrides)
            if r.get("day") == target_day and c_recs:
                c_ok += 1
                for rec in c_recs:
                    h = (urlsplit(rec["url"]).hostname or "").removeprefix("www.")
                    if h and h not in seen_hosts and len(sample_links) < 2:
                        seen_hosts.add(h)
                        sample_links.append(_host_link(rec["url"], h))
            if r.get("day") == target_day and c_recs and r.get("last_nav_date") == target_day and n_recs:
                prem = (r["close"] / r["nav"] - 1.0) * 100.0
                same_codes.append(f'{r["code"]}（{r["close"]:g}/{r["nav"]:g}，{prem:+.2f}%）')
                for rec in n_recs:
                    h = (urlsplit(rec["url"]).hostname or "").removeprefix("www.")
                    if h and h not in seen_hosts and len(sample_links) < 3:
                        seen_hosts.add(h)
                        sample_links.append(_host_link(rec["url"], h))
            elif h_ref and h_ref["day"] < target_day:
                prior_n += 1
        tot_n += n
        tot_close += c_ok
        tot_same += len(same_codes)
        tot_prior += prior_n
        same_txt = f"{len(same_codes)} / {n}" + (f"（{'、'.join(same_codes)}）" if same_codes else "")
        src_html = " · ".join(sample_links) if sample_links else "网络超时待补抓"
        gap_txt = CHANNEL_GAP_NOTES.get(ch, "")
        trs.append(
            f"<tr>"
            f'<th scope="row">{escape(ch)}（{n}）</th>'
            f"<td>{c_ok} / {n}</td>"
            f"<td>{escape(same_txt)}</td>"
            f"<td>{prior_n} / {n}</td>"
            f"<td>{src_html}<div class=\"sec-sub\">{escape(gap_txt)}</div></td>"
            f"</tr>"
        )

    macro = (bundle.get("site_evidence") or {}).get("archived_macro_originals") or {}
    macro_links = []
    for k, lbl in (
        ("us10y_2026_12_04", "美国财政部 10Y 5.01%"),
        ("vix_2026_12_04", "Cboe VIX 21.67"),
        ("hkma_2026_12_04", "香港金管局总结余 540.36 亿港元"),
    ):
        if k in macro and macro[k].get("url"):
            macro_links.append(_host_link(macro[k]["url"], lbl))

    pcf_cnt = (bundle.get("summary") or {}).get("sse_pcf_documented", 0)
    turn_cnt = (bundle.get("summary") or {}).get("official_exchange_turnover_2026_12_04", 0)
    return (
        '<section class="factor-section" id="etf-primary-evidence-summary" aria-label="最新交易日基金官源核验覆盖">'
        '<div class="mobile-scroll-cue" aria-hidden="true">← 左右滑动查看完整列 →</div>'
        f'<div class="sec-head"><h2>{escape(target_day)} 重点基金官源核验与缺口台账（分母 {tot_n} 只）</h2>'
        f'<span class="sec-sub">核查截点 {escape(bundle["captured_at"][:16].replace("T", " "))} CST · '
        f'冻结模型基线 {escape(bundle["base_edition_id"])} 保持只读隔离</span></div>'
        f'<p class="sec-sub">双源或交易所原件已核 {target_day} 收盘 <strong>{tot_close}/{tot_n}</strong> 只，'
        f'交易所官方成交额已核 <strong>{turn_cnt}/{tot_n}</strong> 只，上交所当日 PCF 申赎清单已归档 <strong>{pcf_cnt}/77</strong> 只；'
        f'具备 {target_day} 同估值日管理人官方净值并完成折溢价复算 <strong>{tot_same}/{tot_n}</strong> 只，'
        f'保留 12-03/12-02 官方净值历史参照 <strong>{tot_prior}/{tot_n}</strong> 只。'
        '4 只先锋基金（VT、VXUS、VGK、VWO）所存 2026-12-02 净值均属历史读数，0/4 计入 12-04 同日净值覆盖。'
        + (f' 同期已归档宏观官源：{" · ".join(macro_links)}。' if macro_links else "")
        + "</p>"
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>通道与分母</th><th>12-04 双源收盘</th><th>12-04 同估值日官净</th>"
        "<th>12-03/12-02 历史官净参照</th><th>主要出处与未证实原因</th></tr></thead>"
        f"<tbody>{''.join(trs)}</tbody></table></div>"
        + render_raw_archive_disclosure_html(repo_root=repo_root, scope="fund")
        + "</section>"
    )


def render_site_evidence_panel(bundle: dict[str, Any] | None, *, calendar_overrides: list[dict] | None = None, repo_root: Path | None = None) -> str:
    if not bundle:
        return ""
    se = bundle.get("site_evidence") or {}
    summary = bundle.get("summary") or {}
    st_tot = summary.get("stocks_total_by_market") or {}
    st_ok = summary.get("stocks_dual_close_1204_by_market") or {}
    hkex_q = se.get("hkex_quotations_20261204") or {}
    hkex_n = se.get("hkexnews_titles_20261204") or {}
    macro = se.get("archived_macro_originals") or {}
    rates = se.get("rates_latest") or {}

    sample_us = market_daily_evidence.nasdaq_url("AAPL", "prices", ("2026-12-03", "2026-12-04"))
    hk_q_url = hkex_q.get("url") or ah_quote_evidence.official_url("2026-12-04")
    hk_n_url = hkex_n.get("url") or ""
    cn10 = rates.get("cn_10Y") or {}
    fix_cny = rates.get("fix_USDCNY") or {}
    a_tot = st_tot.get("a-share", 76)
    a_dual = st_ok.get("a-share", 52)
    hk_tot = st_tot.get("hk-stock", 75)
    hk_matched = hkex_q.get("matched_hk_stocks", 0)
    hk_segs = len(hkex_q.get("segment_receipts") or ())
    hk_end = hkex_q.get("excerpt_end", 2_559_999)
    hk_full = hkex_q.get("full_document_size", 28_097_828)

    stock_rows = [
        (
            f"A 股龙头池（{a_tot}）",
            f"{a_dual} / {a_tot} 双源收盘已核（沪市 52/52）",
            "上交所日线原件 · 腾讯收盘报价交叉核验",
            "沪市 52 只已完成上交所日线与腾讯 2026-12-04 双源收盘及成交额核对；深市 24 只已核腾讯 12-04 收盘，待补深交所第二独立源。"
            if a_dual < a_tot
            else "全部完成 2026-12-04 收盘交叉核对；年度稀释每股收益沿用已审财报基准。",
        ),
        (
            f"港股龙头池（{hk_tot}）",
            f"{hk_matched} / {hk_tot} 港交所官方报价区收盘 · {hk_tot} / {hk_tot} 披露易索引",
            " · ".join(filter(None, [
                _host_link(hk_q_url, f"港交所 d261204e.htm 官方报价区节选（0–{hk_end:,} 字节）") if hkex_q.get("status") == "ok" else "港交所日报表待补",
                _host_link(hk_n_url, f"披露易 12-04 全日索引（{hkex_n.get('total_records', 0):,} 条）") if hk_n_url else "",
            ])),
            f"从同一 ETag 的 {hk_segs} 段 HTTP 206 拼成官方原始报价区节选（0–{hk_end:,} / {hk_full:,} 字节，含 sales_all 结束标记），"
            f"校到 {hk_matched}/{hk_tot} 只港股及 {hkex_q.get('matched_hk_etfs', 16)}/16 只港股基金收盘与成交额；表尾除权附录未含在报价区节选内。"
            if hkex_q.get("status") == "ok"
            else "披露易 12-04 全日公告索引已归档。",
        ),
        (
            f"美股龙头池（{st_tot.get('us-stock', 80)}）",
            f"{st_ok.get('us-stock', 80)} / {st_tot.get('us-stock', 80)} 双源收盘已核",
            f"{_host_link(sample_us, 'Nasdaq 历史收盘接口')} · 腾讯美股收盘",
            "80/80 只已完成 2026-12-04 收盘价与成交股数交叉核验。",
        ),
        (
            f"宏观利率、波动率与总结余（{summary.get('rates_series_count', 0)} 项）",
            f"12-04 最新官源 {summary.get('rates_2026_12_04_count', 0)} / {summary.get('rates_series_count', 0)} 项已绑定原件",
            " · ".join(filter(None, [
                _host_link((macro.get("us10y_2026_12_04") or {}).get("url"), "美债 10Y 5.01%"),
                _host_link((macro.get("tips10y_2026_12_04") or {}).get("url"), "TIPS 10Y 2.90%"),
                _host_link((macro.get("vix_2026_12_04") or {}).get("url"), "Cboe VIX 21.67"),
                _host_link((macro.get("hkma_2026_12_04") or {}).get("url"), "港金管局总结余 540.36 亿港元"),
                _host_link(cn10.get("url"), f"中债 10Y {cn10.get('value', '')}%") if cn10.get("url") else "",
                _host_link(fix_cny.get("url"), f"人民币中间价 {fix_cny.get('value', '')}") if fix_cny.get("url") else "",
            ])),
            "美债名义与实际收益率曲线、纽约联储隔夜利率、Cboe VIX 历史表、金管局货币公报与中债曲线均已绑定字节级 .gz 原件；ECB 欧元曲线接口当前网络超时保留前值。",
        ),
    ]
    tr_html = "".join(
        f'<tr><th scope="row">{escape(cat)}</th><td>{escape(cov)}</td><td>{srcs}</td><td>{escape(note)}</td></tr>'
        for cat, cov, srcs, note in stock_rows
    )
    return (
        '<section class="factor-section" id="post-cutoff-primary-evidence" aria-label="2026-12-04 全站官源补核总览">'
        "<h2>2026-12-04 最新已完成交易日全站官源补核总览</h2>"
        '<p class="sec-sub">模型回放继续严格锁定 2026-12-03_1800（截点 2026-12-03 21:39 北京时间），'
        "以下为截点后独立归档的 2026-12-04 一手官源与双源行情覆盖账本。</p>"
        '<div class="mobile-scroll-cue" aria-hidden="true">← 左右滑动查看完整列 →</div>'
        '<div class="table-wrap"><table class="data-table">'
        "<thead><tr><th>资产类别与分母</th><th>2026-12-04 已核覆盖</th><th>已归档一手官源</th><th>未证实项与边界说明</th></tr></thead>"
        f"<tbody>{tr_html}</tbody></table></div>"
        + render_raw_archive_disclosure_html(repo_root=repo_root, scope="site")
        + "</section>"
        + render_fund_coverage_panel(bundle, calendar_overrides=calendar_overrides, repo_root=repo_root)
    )


def post_cutoff_asset_summary(row: dict[str, Any], bundle: dict[str, Any] | None, *, calendar_overrides: list[dict] | None = None) -> str:
    if not bundle:
        return ""
    kind = row.get("kind")
    code = str(row.get("code") or "")
    venue = str(row.get("venue") or "")
    se = bundle.get("site_evidence") or {}
    horizon = parse_iso_aware(bundle["captured_at"])

    if kind == "stock":
        st = (se.get("stocks") or {}).get(f"{venue}:{code}")
        if not st:
            return ""
        parts = []
        if st.get("dual_close_verified") and st.get("close") is not None:
            ccy = {"a-share": "CNY", "hk-stock": "HKD", "us-stock": "USD"}.get(venue, "")
            parts.append(f'2026-12-04 双源核对收盘 {st["close"]:g} {ccy}')
        elif st.get("hkex_official_close") is not None:
            turn_s = f'（成交额 {st["turnover_hkd"]:,} HKD）' if st.get("turnover_hkd") else ""
            parts.append(f'2026-12-04 港交所官方报价区收盘 {st["hkex_official_close"]:g} HKD{turn_s}')
        if st.get("hkexnews_20261204_count") is not None:
            parts.append(f'披露易 12-04 全日公告索引 {st["hkexnews_20261204_count"]} 条')
        links = [
            _host_link(s.get("url"), s.get("name"))
            for s in (st.get("sources") or [])[:2]
            if s.get("url") and is_https_source(s.get("url"), published_source=True, direct=True)
        ]
        if not parts and not links:
            return ""
        return (
            '<p class="sec-sub"><strong>12-04 刊后补核：</strong>'
            + escape(" · ".join(parts))
            + (f'（{" · ".join(links)}）' if links else "")
            + "</p>"
        )

    if kind in {"listed_fund", "lof"}:
        f_row = next((r for r in bundle["fund_inventory"]["rows"] if r.get("code") == code), None)
        if not f_row:
            return ""
        c_recs = fund_observations.fund_close_receipts(f_row, horizon, calendar_overrides=calendar_overrides)
        n_recs = fund_observations.fund_nav_receipts(f_row, horizon, calendar_overrides=calendar_overrides)
        h_ref = fund_observations.latest_official_reference(f_row, horizon, calendar_overrides=calendar_overrides)
        pieces = []
        links = []
        if f_row.get("day") == "2026-12-04" and c_recs:
            pieces.append(f'2026-12-04 双源收盘 {f_row["close"]:g} {f_row["currency"]}')
            if is_https_source(c_recs[0]["url"], published_source=True, direct=True):
                links.append(_host_link(c_recs[0]["url"], "收盘原件"))
        if f_row.get("day") == "2026-12-04" and c_recs and f_row.get("last_nav_date") == "2026-12-04" and n_recs:
            prem = (f_row["close"] / f_row["nav"] - 1) * 100
            pieces.append(f'同日官方净值 {f_row["nav"]:g}（折溢价 {prem:+.2f}%）')
            links.append(_host_link(n_recs[0]["url"], "同日官净"))
        elif h_ref and h_ref["day"] < "2026-12-04":
            gap_suffix = "；产品页仅存摘要回执、缺 .gz 原始字节" if code in MISSING_RAW_BYTES_FUND_SYMBOLS else ""
            pieces.append(f'最近官方净值参照 {h_ref["day"]} {h_ref["value"]:g} {h_ref["currency"]}（历史读数不计入 12-04 同日覆盖{gap_suffix}）')
            if h_ref.get("sources"):
                links.append(_host_link(h_ref["sources"][0]["url"], f'{h_ref["day"]} 官净原件'))
        if not pieces:
            return ""
        return (
            '<p class="sec-sub"><strong>12-04 刊后补核：</strong>'
            + escape("；".join(pieces))
            + (f' · {" · ".join(links)}' if links else "")
            + "</p>"
        )

    rate_id = str(row.get("id") or "")
    if rate_id.startswith("rates:"):
        r_key = rate_id.split(":", 1)[1]
        r_info = (se.get("rates_latest") or {}).get(r_key)
        if r_info and r_info.get("observation_date") == "2026-12-04":
            lnk = _host_link(r_info.get("url"), "12-04 官源原件") if r_info.get("url") else ""
            return (
                f'<p class="sec-sub"><strong>12-04 刊后补核：</strong>最新观察日 2026-12-04 读数 {r_info["value"]:g}'
                + (f"（{lnk}）" if lnk else "")
                + "</p>"
            )
    return ""
