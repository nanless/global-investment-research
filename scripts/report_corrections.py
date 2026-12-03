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
    from .gir_core.private_channels import TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state
    from .market_observations import moving_average
    from .reader_edition_language import reader_copy
else:
    from gir_core.private_channels import TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON, trust_management_state
    from market_observations import moving_average
    from reader_edition_language import reader_copy


_GOLD_NOTES = {
    "gold-2026-11-30-1800": [
        ("上金所收盘", "11 月 30 日，Au99.99 收于 784.93 元/克，延期金 Au(T+D) 收于 784.40 元/克，延期银 Ag(T+D) 收于 10,531 元/千克。原刊图比较两日收盘价，延期合约在交易所行情表的涨跌栏采用上一交易日结算价，两个百分比可以不同。",
         "上金所 11 月 27 日和 30 日完整行情", "https://www.sge.com.cn/sjzx/quotation_daily_new?end_date=2026-11-30&start_date=2026-11-27"),
        ("当日仓单", "原刊的仓单链接已失效。11 月 30 日上期所仓单日报列示，黄金指定交割金库共 119,892 千克，白银总计 1,224,070 千克。两项的单位均为千克。",
         "上期所 11 月 30 日仓单明细", "https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_20261130/ZH/all.html"),
    ],
    "gold-2026-11-28-1800": [
        ("紫金矿业回购", "原刊的公司公告入口已失效。港交所刊登的翌日披露表确认，11 月 27 日公司回购 600 万股 A 股，每股人民币 23.77 至 24.92 元，合计 147,222,881 元。该表核实的是回购交易，原刊另列的估值倍数需要其他来源。",
         "紫金矿业 11 月 27 日翌日披露表", "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1127/2026112700420.pdf"),
        ("也门外海事件", "原刊的新华社报道链接已失效。英国海事贸易行动办公室的警报记录了船长报告的事发时间和地点，即世界协调时 11 月 28 日 06:30、也门巴勒哈夫西南 64 海里。该时刻折合北京时间 14:30。",
         "英国海事贸易行动办公室第 225-26 号警报", "https://www.ukmto.org/-/media/ukmto/products/20261128-ukmto_warning_225_26.pdf"),
    ],
}

_MEAN_LEVEL_NOTE = [
    ("怎样读 200 周均线", "原稿把均线称为“成本线”。按每周最后一个交易日的收盘点位连续取 200 次算平均，得到的是指数在这段时期的平均位置。计算没有用到每位投资者的成交价、成交量或持仓，因此无法由这条线推算持仓成本或待售数量。",
     "澳大利亚证券交易所关于移动平均线的说明", "https://www.asx.com.au/content/dam/asx/investors/investment-tools-and-resources/online-courses/shares/shares-course-10.pdf"),
]

_MEAN_LEVEL_ISSUES = {
    "a-share-2026-11-24-0730", "a-share-2026-11-24-1800",
    "a-share-2026-11-25-0730", "a-share-2026-11-26-0730",
    "a-share-2026-11-25-1800", "a-share-2026-11-25-1800-r2",
    "a-share-2026-11-26-1800", "a-share-2026-11-26-1800-r2",
    "a-share-2026-11-27-0730", "a-share-2026-11-27-1130", "a-share-2026-11-27-1800",
    "a-share-2026-11-27-1800-r2", "a-share-flagship-2026_11",
}

_CHANNEL_NOTES = {
    "reverse_repo": [
        ("逆回购计息", "实际占款天数取决于首次与到期资金交收日期。普通周和节假日可能不同。用成交年利率乘实际天数，再扣佣金，才能比较各期限到手的利息。",
         "上交所关于实际占款天数的计算示例", "https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20170519_4313753.shtml"),
    ],
    "tax_advantaged_accounts": [
        ("参加资格", "在境内参加城镇职工或城乡居民基本养老保险的劳动者均可自愿参加。收入和税档影响节税金额，个人还需考虑何时能取用这笔钱。",
         "五部门关于全面实施个人养老金制度的通知", "https://fgk.chinatax.gov.cn/zcfgk/c100013/c5236500/content.html"),
        ("税款怎么算", "每人每年实缴最多 12,000 元可据实税前扣除。领取时对领取额单独按 3% 计税。缴费前后的实际应纳税额之差，才是缴费当年的节税额。",
         "财政部、税务总局个人养老金税收公告", "https://app.www.gov.cn/govdata/gov/202412/13/522679/articleNew.html"),
    ],
    "c_reits": [
        ("发展改革部门推荐", "2024 年常态化发行后，国家发展改革委在本部门推荐环节取消项目未来收益率要求。",
         "国家发展改革委关于常态化发行的答记者问", "https://gbdy.ndrc.gov.cn/gbdyzcjd/202407/t20240726_1392009.html"),
        ("沪深交易所发行上市审核", "自 2025 年 12 月 31 日起，两所审核指引按项目收入来源区分。以租赁为主的项目，预计未来两年每年的净现金流分派率原则上须达到评估基准日 10 年期国债收益率加 150 个基点（1.5 个百分点）。以收费为主的项目，基金整个存续期的内部收益率原则上须达到同一基准加 300 个基点。",
         "上交所审核关注事项指引第 20 条", "https://www.sse.com.cn/lawandrules/sselawsrules2025/reits/c/c_20251231_10803742.shtml"),
        ("深交所适用同一口径", "两所采用相同的项目收益审核基准，上市后的持有人收益按每份实收分派、自己的成交价格和费用另算。",
         "深交所审核关注事项指引第 20 条", "https://docs.static.szse.cn/www/lawrules/rule/reits/W020251231639254490563.pdf#page=10"),
        ("收费期限实例", "浙商沪杭甬 REIT（508001）的基金合同期限为 20 年，初始杭徽高速的昌昱段收费期至 2029 年 12 月 25 日，汪昌段与留汪段至 2031 年 12 月 25 日。按 2026 年 6 月资料，在不扩募的情况下，预计收费权到期后提前终止。",
         "508001 基金产品资料概要", "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-06-05/508001_20260605_DFKV.pdf#page=2"),
        ("合同终止与清算", "508001 的项目路产及用地按协议移交。基金清算另行估值、变现，付清清算费用、税款和基金债务后，剩余财产按份额比例分配。个人可用每份分派、买入价、费用和期末回款估算持有回报。",
         "508001 招募说明书第 27 章", "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-06-06/508001_20250606_LBE8.pdf#page=349"),
        ("508001 的三种收益口径", "2025 年报告列示每份可供分配 0.7985 元，年内实际支付每份 0.8396 元，后者包含一次按 2024 年底基准计算的分派。报告列示的当期现金流分派率为 14.13%，按年末收盘价和剩余现金流估算的内部收益率为 2.25%。",
         "508001 的 2025 年年度报告第 7 至 9 页", "https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-03-31/508001_20260331_AW50.pdf#page=7"),
    ],
}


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
_A1_CLOSES = {
    "2026-11-27_1800_r2": "2026-11-27",
    "2026-11-30_1800": "2026-11-30",
}
_STATE = Path(__file__).resolve().parents[1] / "equity/state"
_A1_ARCHIVE = _STATE / "market_observations_history/8362c17de91fe7ebf87b39876465b5e207fe0cc90a51876dbae383d2d46c606c.json"


def _weekly_levels(quotes, through):
    levels = []
    for field in ("csi300_200w", "sse_200w"):
        row = quotes[field]
        past = {**row, "series": [entry for entry in row["series"] if entry[0] <= through]}
        levels.append(moving_average(past, "weekly", through))
    return levels


@lru_cache(maxsize=3)
def _reviewed_weekly_levels(through):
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
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_(0730|1130|1800)(?:_r\d+)?", edition):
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
    if slug in _MEAN_LEVEL_ISSUES:
        return _source_note(_MEAN_LEVEL_NOTE)
    return _source_note(_GOLD_NOTES.get(slug))


_FLAGSHIP_202611 = {
    "个税边际税率 20% 以上顶格薅养老金（终值增厚 21%–76%），0%/3% 档禁买。":
        '符合基本养老保险参保条件者可自愿参加。当年能省多少税取决于扣除前后的应纳税额，还需考虑领取税及资金锁定时间。'
        '<a href="https://fgk.chinatax.gov.cn/zcfgk/c100013/c5236500/content.html">参加条件</a> · '
        '<a href="https://app.www.gov.cn/govdata/gov/202412/13/522679/articleNew.html">税款计算办法</a>',
    "2026 公募费改自 适用份额": "根据 2026 年公募基金销售费用新规，适用份额",
    "周四做 1 天计 3 天息、长假倒数第 2 交易日吃满假息；严禁节前最后一日借出。":
        '普通周周四的一天期通常计三天息。节前按两次资金交收日期核实天数，比较成交年利率和佣金后的净收益。'
        '<a href="https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20170519_4313753.shtml">上交所计息示例</a>',
    "5Y 选储蓄国债 1.70% 碾压大行存单；多数国有与主流大行禁止大额存单二次转让，二手接盘单绝不可提前支取（否则实亏本金）。":
        "样本中的五年期储蓄国债票面年利率为 1.70%。与存单比较时还要看可购额度、提前兑取利息、存单的转让条款和成交价格。",
    "2026 人民币升值近 8%，MRF 锁汇胜未锁美元债；":
        "人民币升值会降低未对冲美元资产折回人民币的价值。比较两只基金还要核对债券价格、期限、对冲成本和费用。",
    "生死红线：产权类看净营运收入，高速等特许经营权到期归零含还本须看中债内部收益率。":
        "产权类看净营运收入与出租率。经营权有期限，分派可能包含本金，须按合同核对到期移交、清算和剩余现金流。",
    "过去 4 年全市场买该指数的平均成本": "最近 200 个完整交易周末收盘点位的算术平均值",
    "压在线下时上方全是解套抛压，放量站稳才代表趋势真正转强。": "用来观察指数相对历史均值的位置，单凭这项指标无法估算待售数量。",
    "沪深 300 压在 4,025 点（4 年成本线）下方，站稳前追高易遇解套盘": "当日午盘沪深 300 低于预设的 4,025 点观察线",
    "沪深 300 仍压在 200 周均线（4,025 点）下方约 100 点，上方累积多年解套筹码，放量站稳前不具备全面加仓条件。":
        "沪深 300 午盘约为 3,925 点，较当时的 4,025 点观察线低约 100 点。图 1 另列当时已走完的 200 个交易周收盘均值。",
    "4,025 点成本线": "4,025 点观察线",
    "4 年成本线": "当时的观察线",
    "解套抛压尚未消化。": "该观察线仍未达到。",
    "未站稳成本线": "低于当时的观察线",
}

_DEAD_CITATIONS = {
    "gold-2026-11-30-1800": {
        "https://www.shfe.com.cn/data/tradedata/future/dailydata/dailystock20261130.dat":
            ("上期所 11 月 30 日仓单明细（已复核）", _GOLD_NOTES["gold-2026-11-30-1800"][1][3]),
    },
    "gold-2026-11-28-1800": {
        "https://www.zjky.cn/investor/announcement/a.html":
            ("紫金矿业 11 月 27 日翌日披露表（已复核）", _GOLD_NOTES["gold-2026-11-28-1800"][0][3]),
        "https://english.news.cn/20261128/cd1c1b1c31274070be291a27e7f9a2b5/c.html":
            ("新华社原报道链接已失效，可核对同段的英国海事警报原件", None),
    },
}

_CITATION = re.compile(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>.*?</a>', re.I | re.S)


def correct_report_labels(slug: str, body: str) -> str:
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
    catalog = Path(__file__).resolve().parents[1] / "research/baselines/4be3076/first-publications.json"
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
    if channel_id == "c_reits":
        return _source_note(_CHANNEL_NOTES[channel_id], "2026 年 12 月 3 日")
    return _source_note(_CHANNEL_NOTES.get(channel_id))


# Correct only the affected phrases. Future edits to other parts of these fields survive.
_PHRASES = {
    "reverse_repo": {
        "随时能取的活钱池，周四逆回购配短融基金稳吃息": "逆回购按实际占款天数计息，短债基金净值也会波动。",
        "2026-12-30（周三）吃满元旦假期息": "节前核对实际占款天数、到账安排和佣金",
        "逆回购以国债质押": "交易所逆回购以符合条件的债券质押",
        "卡准周四与元旦节前": "核对资金交收日期",
        "周四1天期计3天息，2026-12-30（周三）1天期吃满元旦息，周五转入511360。": "查看券商列示的计息天数、可用日和可取日，再按当时的报价、佣金和用钱日期挑选期限。",
        "周四与12月30日节前最划算": "成交前比较各期限的实际占款天数和扣费后利息",
        "周四做1天期最划算": "以成交年利率、实际占款天数及佣金核算利息",
        "周四逆回购计3天息+周五泊入511360": "普通周周四的一天期逆回购通常计三天息，节假日前后以交收日历为准",
    },
    "tax_advantaged_accounts": {
        "20%+税档首选·0%至3%档禁买": "各税档均可按参保资格参加，扣税效果因人而异",
        "高税档年享1.2万税前扣除额度与五折费率，按个人税档节税增厚。": "每年缴费最多 1.2 万元可据实税前扣除。实际少缴多少税，要看扣除前后的应纳税额。",
        "0%与3%档禁买；10%档仅距退休15年内划算；20%及以上档年底前顶格缴满1.2万元。": "先算当年能省多少税，再考虑领取时的税款、产品费用、收益和资金锁定时间，决定是否缴费及缴多少。",
        "0%/3%档误存遭领取3%倒扣": "当年少缴的税款可能很少，领取时仍按领取额缴税",
        "0%档倒亏-3%、3%档零净利，绝不为开户礼锁1.2万元白交领取税。": "当年应纳税额低，扣除可能省不了多少税。比较产品费用、预期收益和用钱时间，再决定是否缴费。",
        "（距退休15年内划算）": "",
        "，0%/3%档禁买。": "。示例假设账户内外投资税前收益和费用相同，未考虑资金锁定成本。",
        "个税边际税率20%及以上工薪族，及距退休15年内的10%税档储蓄者。": "有基本养老保险、可长期留存资金并愿意自行选择养老产品的人。",
        "个税在0%或3%档（倒亏或零净利），或资金短期需灵活支取者。": "短期要动用资金，或当年节税较少且难以承担账户长期封闭的人。",
        "按(边际税率-3%)/(1-边际税率)：": "假设扣除落在同一税档，账户内外的税前投资回报和费用相同，以相同的税后投入比较，税制带来的终值差异为（边际税率减 3%）除以（1 减边际税率）。各档举例，",
    },
    "c_reits": {
        "产权净分派>=3.8%｜经营权真实年化>=5%": "产权类看实际分派，经营权类还要看剩余期限和整体现金流",
        "（监管底线净分派>=3.8%）": "（核查可供分配金额和出租率）",
        "（底线净分派>=3.8%）": "（核查运营成本和实际分派）",
        "底线净分派>=3.8%": "按市场价格和可供分配金额估算分派率",
        "必看中债真实年化收益率>=5%": "结合买入价、剩余期限及现金流测算内部收益率",
        "中债真实年化内部收益率>=5%": "核对买入价、剩余期限及现金流假设",
        "中债真实年化>=5%": "按买入价格和剩余现金流估算收益率",
        "到期无偿移交净值归零": "到期移交和清算回款按项目合同核对",
        "无股票户与新手首选，一键分散百只资产避薄量滑点": "场外跟踪同一指数的份额示例，选择时核对费率、跟踪偏离与持有期限",
        "高分派混有还本，必看中债真实年化内部收益率（IRR）": "部分分派在经济上可能相当于收回买入成本。用买入价、各期分派与期末回款估算内部收益率",
        "高分派混有还本": "部分分派在经济上可能相当于收回买入成本",
        "到期归零的特许经营权": "有到期期限的特许经营权",
        "特许经营权到期归零": "特许经营权有期限",
        "到期无偿移交归零的高速": "有到期移交条款的高速项目",
        "一线住宅净租售比1.42%": "住宅净租金率按具体住房估算",
        "仅约1.42%（低于10年期国债）": "原例按 1.42% 估算，实际因房屋和持有成本而异",
        "净租售比仅约1.42%": "示例假设净租售比为1.42%",
        "扣费后净租售比仅1.42%": "示例假设扣费后净租售比为1.42%",
        "效率远逊优质不动产信托": "比较两者还要考虑杠杆、分派波动和变现成本",
        "优质公募不动产信托免分红税且效率远胜杠杆买房": "比较两者还要考虑税费、杠杆、分派波动和变现成本",
        "几百元当商业物业包租公，现金流效率明显高于贷款买房。": "通过基金间接投资不动产，持有人可能获得分派，也要承担基金价格下跌的风险。",
        "对比500万一线住宅1.42%净租售比与3.05%商贷倒挂更高效": "可以和同一时期、扣除税费及维修支出的住宅租金回报比较",
    },
}


def _correct_value(value, replacements):
    if isinstance(value, dict):
        return {k: _correct_value(v, replacements) for k, v in value.items()}
    if isinstance(value, list):
        return [_correct_value(v, replacements) for v in value]
    if isinstance(value, str):
        for old, new in replacements.items():
            value = value.replace(old, new)
    return value


_PRIVATE_FUND_SOURCES = (
    ("国务院《私募投资基金监督管理条例》", "https://xzfg.moj.gov.cn/mobile/law/detail?LawID=1673"),
    ("证监会私募暂行办法第十二条", "https://www.csrc.gov.cn/csrc/c106256/c1653981/content.shtml"),
    ("证监会私募信息披露办法", "https://www.csrc.gov.cn/csrc/c101953/c7616837/content.shtml"),
    ("基金业协会私募募集规则", "https://www.amac.org.cn/fwdt/wyb/jgdjhcpbeian/zcglcpba/xgzc/201912/t20191222_19878.html"),
    ("基金业协会私募证券基金运作指引", "https://www.amac.org.cn/xwfb/xhyw/202404/t20240430_25508.html"),
)
_TRUST_SOURCES = (
    ("银发〔2018〕106 号第五条", "https://www.safe.gov.cn/safe/2018/0427/12512.html"),
    ("集合资金信托计划管理办法（2009 年修订）", "https://www.moj.gov.cn/pub/sfbgw/flfggz/flfggzbmgz/201004/t20100428_144798.html"),
    ("金融监管总局信托公司管理办法", "https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1225642"),
    ("金融监管总局产品适当性管理办法", "https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1217183"),
    ("金融监管总局资管产品信息披露办法", "https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1239473"),
)
_NEW_TRUST_SOURCE = ("金融监管总局资产管理信托办法", "https://www.nfra.gov.cn/cn/view/pages/rulesDetail.html?docId=1277241")


def private_channel_view(ch: dict, as_of: str | None) -> dict:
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
