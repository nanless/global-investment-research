"""Dated reader corrections with primary sources; retain original edition records."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from functools import lru_cache
from html import escape
import json
import re
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.correction_registry import CORRECTIONS_DIR, load_correction_manifest
    from .gir_core.private_channels import TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state
    from .gir_core.time_cst import EDITION_ID_RE
    from .market_observations import moving_average
    from .reader_edition_language import reader_copy
else:
    from gir_core.correction_registry import CORRECTIONS_DIR, load_correction_manifest
    from gir_core.private_channels import TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state
    from gir_core.time_cst import EDITION_ID_RE
    from market_observations import moving_average
    from reader_edition_language import reader_copy


_ROOT = Path(__file__).resolve().parents[1]
_CORRECTIONS_ROOT = _ROOT / CORRECTIONS_DIR
_STATE = _ROOT / "equity/state"

_PAYLOAD: dict | None = None
_GOLD_NOTES: dict[str, list[tuple[str, str, str, str]]] = {}
_MEAN_LEVEL_NOTE: list[tuple[str, str, str, str]] = []
_MEAN_LEVEL_ISSUES: set[str] = set()
_CHANNEL_NOTES: dict[str, list[tuple[str, str, str, str]]] = {}
_A1_CLOSES: dict[str, str] = {}
_A1_ARCHIVE: Path = (
    _STATE / "market_observations_history/8362c17de91fe7ebf87b39876465b5e207fe0cc90a51876dbae383d2d46c606c.json"
)
_FIRST_PUBLICATIONS_REL: str = "research/baselines/4be3076/first-publications.json"
_FLAGSHIP_202611: dict[str, str] = {}
_DEAD_CITATIONS: dict[str, dict[str, tuple[str, str | None]]] = {}
_PHRASES: dict[str, dict[str, str]] = {}
_PRIVATE_FUND_SOURCES: tuple[tuple[str, str], ...] = ()
_TRUST_SOURCES: tuple[tuple[str, str], ...] = ()
_NEW_TRUST_SOURCE: tuple[str, str] = ("", "")


def _hydrate_payload(payload: dict) -> dict:
    global _PAYLOAD, _GOLD_NOTES, _MEAN_LEVEL_NOTE, _MEAN_LEVEL_ISSUES, _CHANNEL_NOTES
    global _A1_CLOSES, _A1_ARCHIVE, _FIRST_PUBLICATIONS_REL, _FLAGSHIP_202611
    global _DEAD_CITATIONS, _PHRASES, _PRIVATE_FUND_SOURCES, _TRUST_SOURCES, _NEW_TRUST_SOURCE

    gold_notes = {slug: [tuple(row) for row in rows] for slug, rows in payload["gold_notes"].items()}
    mean_level_note = [tuple(row) for row in payload["mean_level_note"]]
    mean_level_issues = set(payload["mean_level_issues"])
    channel_notes = {cid: [tuple(row) for row in rows] for cid, rows in payload["channel_notes"].items()}
    a1_closes = dict(payload["a1_closes"])
    a1_archive = _ROOT / payload["a1_archive_rel"]
    first_publications_rel = str(payload["first_publications_rel"])
    flagship_202611 = dict(payload["flagship_202611"])
    dead_citations = {
        slug: {url: (pair[0], pair[1]) for url, pair in mapping.items()}
        for slug, mapping in payload["dead_citations"].items()
    }
    phrases = {cid: dict(mapping) for cid, mapping in payload["phrases"].items()}
    private_fund_sources = tuple((str(row[0]), str(row[1])) for row in payload["private_fund_sources"])
    trust_sources = tuple((str(row[0]), str(row[1])) for row in payload["trust_sources"])
    new_trust_source = (str(payload["new_trust_source"][0]), str(payload["new_trust_source"][1]))

    _GOLD_NOTES = gold_notes
    _MEAN_LEVEL_NOTE = mean_level_note
    _MEAN_LEVEL_ISSUES = mean_level_issues
    _CHANNEL_NOTES = channel_notes
    _A1_CLOSES = a1_closes
    _A1_ARCHIVE = a1_archive
    _FIRST_PUBLICATIONS_REL = first_publications_rel
    _FLAGSHIP_202611 = flagship_202611
    _DEAD_CITATIONS = dead_citations
    _PHRASES = phrases
    _PRIVATE_FUND_SOURCES = private_fund_sources
    _TRUST_SOURCES = trust_sources
    _NEW_TRUST_SOURCE = new_trust_source
    _PAYLOAD = payload
    return payload


def _require_payload() -> dict:
    if _PAYLOAD is None:
        return _hydrate_payload(load_correction_manifest("report_corrections", repo_root=_ROOT)["payload"])
    return _PAYLOAD


def _is_real_repo(root: Path) -> bool:
    return (root / "AGENTS.md").is_file() or (root / ".git").exists()


if _is_real_repo(_ROOT) or _CORRECTIONS_ROOT.exists() or _CORRECTIONS_ROOT.is_symlink():
    _require_payload()


def _source_note(notes, review_date="2026 年 11 月 30 日至 12 月 1 日"):
    if not notes:
        return ""
    paragraphs = "".join(
        f'<p><strong>{escape(subject)}。</strong>{escape(reader_copy(detail))} '
        f'<a href="{escape(url, quote=True)}">{escape(title)}</a></p>'
        for subject, detail, title, url in notes
    )
    return f'<aside class="callout callout-guard"><h2>来源复核（{review_date}）</h2>{paragraphs}</aside>'


# These three charts used fixed decision thresholds in fields labelled as rolling averages.
# Rebuild each with the archived CSI daily prices available for the completed weeks.
def _weekly_levels(quotes, through):
    levels = []
    for field in ("csi300_200w", "sse_200w"):
        row = quotes[field]
        past = {**row, "series": [entry for entry in row["series"] if entry[0] <= through]}
        levels.append(moving_average(past, "weekly", through))
    return levels


@lru_cache(maxsize=3)
def _reviewed_weekly_levels(through):
    _require_payload()
    return _weekly_levels(json.loads(_A1_ARCHIVE.read_bytes())["moving_averages"], through)


def _is_frozen_202611_ashare_flagship(meta) -> bool:
    return (
        isinstance(meta, dict)
        and not meta.get("edition_id")
        and meta.get("benchmark_time") == "2026年11月25日 13:30（北京时间）"
    )


def a1_requires_edition_history(meta):
    if _is_frozen_202611_ashare_flagship(meta):
        return False
    return (str(meta.get("edition_id") or "") >= "2026-12-01_0730"
            or str(meta.get("period_slug") or "") >= "2026_12")


def a1_weekly_review(meta):
    _require_payload()
    through = _A1_CLOSES.get(meta.get("edition_id"))
    if _is_frozen_202611_ashare_flagship(meta):
        through = "2026-11-25"
    if through:
        return _reviewed_weekly_levels(through)
    if not a1_requires_edition_history(meta) or not meta.get("edition_id") or not meta.get("as_of_cst"):
        return None
    stamp = datetime.fromisoformat(meta["as_of_cst"])
    if stamp.tzinfo is None:
        return None
    local = stamp.astimezone(ZoneInfo("Asia/Shanghai"))
    last_close = local.date() - timedelta(days=int(local.time() < time(15)))
    # Immutable edition snapshots have digest filenames. Off-cycle observations
    # must never fill another edition's plot, even for the same economic date.
    paths = [_STATE / "market_observations.json", *sorted(
        (_STATE / "market_observations_history").glob("[0-9a-f]" * 64 + ".json")
    )]
    for path in paths:
        if not path.is_file():
            continue
        snap = json.loads(path.read_bytes())
        if snap.get("edition_id") != meta["edition_id"] or snap.get("as_of_cst") != meta["as_of_cst"]:
            continue
        quotes = snap.get("moving_averages", {})
        expected = snap.get("markets", {}).get("a_share", {}).get("expected_date")
        if not expected or not all(quotes.get(key, {}).get("series") and
                   quotes[key].get("observation_date") == quotes[key]["series"][-1][0] == expected <= last_close.isoformat()
                   for key in ("csi300_200w", "sse_200w")):
            continue
        try:
            return _weekly_levels(quotes, last_close.isoformat())
        except ValueError:
            continue
    return None


def read_benchmark_quote_reviews(root: Path, state: dict) -> dict:
    """Read edition-specific post-publication checks for the displayed market snapshot."""
    edition = state.get("edition_id", "")
    if not isinstance(edition, str) or not EDITION_ID_RE.fullmatch(edition):
        return {}
    path = root / "equity/state/benchmark_quote_reviews" / (edition + ".json")
    if not path.is_file():
        return {}
    payload = json.loads(path.read_bytes())
    if payload["edition_id"] != edition or payload["as_of_cst"] != state.get("as_of_cst"):
        return {}
    cutoff = datetime.fromisoformat(payload["as_of_cst"])
    for symbol, row in payload["quotes"].items():
        published = datetime.fromisoformat(row["published_at"])
        retrieved = datetime.fromisoformat(row["retrieved_at"])
        if (not published <= cutoff < retrieved or published.date().isoformat() != row["observation_date"]
                or row["previous_value"] <= 0
                or round((row["value"] / row["previous_value"] - 1) * 100, 2) != row["change_pct"]
                or not row["source_url"].startswith("https://")):
            raise ValueError(f"Invalid dated benchmark review for {symbol} in {edition}")
    return payload["quotes"]


def report_source_note(slug: str) -> str:
    _require_payload()
    if slug in _MEAN_LEVEL_ISSUES:
        return _source_note(_MEAN_LEVEL_NOTE)
    return _source_note(_GOLD_NOTES.get(slug))


_CITATION = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>.*?</a>', re.I | re.S)


def correct_report_labels(slug: str, body: str) -> str:
    _require_payload()
    is_legacy_ashare_flagship = slug.startswith("a-share-flagship-") and (
        "2026年11月25日" in body or slug == "a-share-flagship-2026_11"
    )
    if is_legacy_ashare_flagship:
        for old, new in _FLAGSHIP_202611.items():
            body = body.replace(old, new)
    if slug in _MEAN_LEVEL_ISSUES or is_legacy_ashare_flagship:
        body = re.sub(r"(?:过去\s*)?(?:4\s*年(?:平均)?|200\s*周)成本线", "当时的观察线", body)
        body = re.sub(r"200\s*周(?:均)?线(?=\s*[（(]?\s*(?:4,?025|3,?427)(?![\d.]))", "当时的观察线", body)
        body = body.replace("压成本线下", "低于当时的观察线")
    return body


def correct_report_html(slug: str, body: str) -> str:
    _require_payload()
    body = correct_report_labels(slug, body)
    replacements = _DEAD_CITATIONS.get(slug)
    if replacements:
        def replace_link(match):
            if match[1] not in replacements:
                return match[0]
            label, target = replacements[match[1]]
            if not target:
                return f"<span>{escape(label)}</span>"
            return f'<a href="{escape(target, quote=True)}">{escape(label)}</a>'
        body = _CITATION.sub(replace_link, body)
    if __package__:
        from . import equity_edition_corrections, gold_reader_review
    else:
        import equity_edition_corrections, gold_reader_review
    body = equity_edition_corrections.correct_report_html(slug, body)
    body = gold_reader_review.render_gold_daily_review(slug, body)
    return original_publication_note(slug) + report_source_note(slug) + body


@lru_cache(maxsize=1)
def first_publications():
    _require_payload()
    catalog = _ROOT / _FIRST_PUBLICATIONS_REL
    return json.loads(catalog.read_bytes())


def original_publication_note(slug):
    data = first_publications()
    record = data["manuscripts"].get(slug)
    if record is None:
        return ""
    commit = record["commit"]
    proof = data["deployments"][commit]
    url = "https://github.com/nanless/global-investment-research/blob/" + commit + "/" + quote(record["path"])
    when = datetime.fromisoformat(proof["public_at"].replace("Z", "+00:00")).astimezone(ZoneInfo("Asia/Shanghai"))
    revised = "2026 年 12 月 2 日" if slug.endswith("2026-12-02-1800") else "2026 年 11 月 30 日至 12 月 1 日"
    return (f'<aside class="callout"><strong>校订展示版</strong><p>本页保留下列来源复核与口径更正。'
            f'复核版本日期为{revised}。<a href="{url}">查首发提交的逐字原稿</a>，'
            f'<a href="{escape(proof["proof"], quote=True)}">可核实的首次部署</a>为北京时间 '
            f'{when:%Y-%m-%d %H:%M:%S}。</p></aside>')


def channel_source_note(channel_id: str) -> str:
    _require_payload()
    if channel_id == "c_reits":
        return _source_note(_CHANNEL_NOTES[channel_id], "2026 年 12 月 3 日")
    return _source_note(_CHANNEL_NOTES.get(channel_id))


# Correct only the affected phrases. Future edits to other parts of these fields survive.
def _correct_value(value, replacements):
    if isinstance(value, dict):
        return {k: _correct_value(v, replacements) for k, v in value.items()}
    if isinstance(value, list):
        return [_correct_value(v, replacements) for v in value]
    if isinstance(value, str):
        for old, new in replacements.items():
            value = value.replace(old, new)
    return value


def private_channel_view(ch: dict, as_of: str | None) -> dict:
    _require_payload()
    try:
        rule_state = trust_management_state(date.fromisoformat(as_of))
    except (TypeError, ValueError):
        rule_state = trust_management_state(None)
    trust_sources = list(_TRUST_SOURCES)
    trust_rules = [
        "标品信托按实际产品类别和信托文件核准资格、投资经历与最低认购额。银发〔2018〕106 号第五条的"
        "自然人参考要求为 2 年以上投资经历，并满足家庭金融净资产 300 万元、家庭金融资产 500 万元或"
        "近 3 年本人年均收入 40 万元之一。具体产品仍须核对适用标准和合同。",
        "仅凭登记信息无法确定当期净值、费用、退出或风险匹配。开放式和封闭式产品分别按合同确认赎回、转让和清算条件。",
        ("旧集合资金信托专门规则自新办法施行时废止。存量产品按新办法过渡要求核合同。"
         if rule_state == "effective" else
         "集合资金信托专门规则在适用时一并核对。资格确认须以具体产品的法律和合同材料为准。"),
    ]
    if rule_state in {"announced", "effective"}:
        effective = TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON.isoformat()
        status = "自" if rule_state == "effective" else "已公布，将于"
        trust_rules.append(
            f"《资产管理信托管理办法》{status} {effective} 施行。该办法第八条按风险类别规定最低金额，"
            "包括固定收益类 30 万元、混合类 40 万元、权益与商品及金融衍生品类 100 万元。"
            "本期产品实际认购门槛仍待核。"
        )
        trust_sources.append(_NEW_TRUST_SOURCE)
    return {
        **ch,
        "badge": "两类资格分别核实",
        "short_threshold": "资格与产品条款待核",
        "status_tag": "产品资料待核",
        "status_tone": "red",
        "beginner_one_liner": "私募证券基金与标品信托均需分别确认适当性。本期缺可核产品条款。",
        "today_alert": "基金备案和信托登记可核身份，当前合同、费用、净值与退出安排须另核。",
        "summary": "本期两类渠道均缺可核的单只产品和投资者适当性材料。可查两套规则及尽调项目。",
        "yield_range": "单只产品可核净值与现金流待补",
        "risk_level": "按合同和适当性评估确定",
        "min_threshold": ("私募证券基金的自然人通常须金融资产至少 300 万元或最近 3 年个人年均收入至少 50 万元，"
                          "并具备相应风险识别与承担能力、单只基金投资不少于 100 万元。标品信托按产品类别及适用规则核查。"),
        "liquidity": "基金开放日、份额锁定和退出与信托的开放、转让、到期清算分别按合同核对。",
        "tax_summary": "管理、托管、业绩报酬及退出费用按有效合同确认，本期无可核费率。",
        "beginner_explainer": {
            "what_it_is": "私募证券基金由基金管理人运作。标品信托由信托公司管理，按合同投资标准化资产。",
            "how_it_earns": "收益取决于底层资产、策略和扣费。核算要用对应份额的净值和回款。",
            "worst_case": "本金额可能亏损，急需资金时也可能赶不上开放日或无法按期退出。",
        },
        "how_to_buy_steps": [
            {"step": "核查资格", "detail": "私募证券基金向募集机构核资格和适当性。标品信托由信托机构或其合法代销方另行审核。"},
            {"step": "核对合同版本", "detail": "查募集或登记身份、当前合同、净值日期和披露出处，再核费用、杠杆和集中度。"},
            {"step": "核对退出安排", "detail": "分别核入场后的封闭期、下一开放日、赎回到账、转让限制和清算。"},
        ],
        "beginner_picks": [],
        "beginner_avoids": ["避开拼单代持、公开推介非公开产品、口头保本和非合同指定的收款账户。"],
        "beginner_faq": [
            {"q": "私募证券基金的冷静期等于持有锁定期吗？",
             "a": "冷静期和回访适用私募基金募集规则。适用中基协现行运作指引的私募证券基金可依合同安排份额锁定或短期赎回费。标品信托按信托文件和适用规则核查。"},
        ],
        "key_metrics": [
            {"label": "私募证券基金", "value": "适当性、有效合同、净值与退出资料待核"},
            {"label": "标品信托", "value": "适当性、信托文件、净值与退出资料待核"},
        ],
        "products": [],
        "rules_and_redlines": [
            "金融监管总局《信托公司管理办法》自 2026 年 1 月 1 日施行，管理办法有独立的适用范围。",
            "金融监管总局《金融机构产品适当性管理办法》自 2026 年 2 月 1 日施行，涵盖资产管理信托，"
            "规定普通投资者风险承受能力评估结果原则上有效 12 个月。超期或投资者报告情形变化时，销售或交易前须重新评估。",
            "私募基金募集适当性按中基协募集规则办理。适用该规则时，评估一般最长 3 年，超期再次推介须重新评估，"
            "同一只已持有基金超过 3 年有例外。",
            "证监会私募基金信息披露办法与金融监管总局资管产品信息披露办法均自 2026 年 9 月 1 日施行，各查对应规则与产品文件。",
            *trust_rules,
        ],
        "tax_sources": [{"label": label, "url": url} for label, url in (*_PRIVATE_FUND_SOURCES, *trust_sources)],
        "fit_for": "适当性须按所选份额或信托产品核实。",
        "avoid_if": "近期要用款、无法承受亏损或产品证据不全时，先完成资格和退出核查。",
        "related_etf_codes": [],
    }


def _private_allocation_view(template: dict) -> dict:
    if template.get("id") != "tpl_hnw":
        return template
    slices = [
        {**row, "channel": "待核的资金份额", "vehicles": "本期未配置。私募证券基金与标品信托的可执行产品资料待核。"}
        if "私募" in row.get("channel", "") or "标品信托" in row.get("channel", "") else row
        for row in template.get("slices", [])
    ]
    return {
        **template,
        "name": "方案三：跨境与多策略示例（零黄金新仓）",
        "audience": "跨境资格、私募与标品信托的合格投资者身份均须分别核查。",
        "target_yield": "整体收益待核",
        "slices": slices,
    }


def correct_channel_catalog(catalog: dict) -> dict:
    _require_payload()
    if not isinstance(catalog.get("channels"), list):
        return catalog
    channels = []
    for ch in catalog["channels"]:
        cid = ch.get("id") if isinstance(ch, dict) else None
        if cid == "private_funds_trust":
            ch = private_channel_view(ch, catalog.get("as_of_date"))
        elif cid in _PHRASES:
            ch = _correct_value(ch, _PHRASES[cid])
        channels.append(ch)
    corrected = {**catalog, "channels": channels}
    if isinstance(catalog.get("allocation_templates"), list):
        corrected["allocation_templates"] = [
            _private_allocation_view(item) if isinstance(item, dict) else item
            for item in catalog["allocation_templates"]
        ]
    return corrected
