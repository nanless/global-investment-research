"""Render dated gold corrections and the version of the execution rule used by a report."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from html import escape
import json
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

if not __package__:  # scripts/build_site.py invoked directly
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gold.edition_validation import BEIJING, NEW_YORK, _load_default_exceptions, vix_quote_status
from gold.entry_rules import rules_for_edition

ROOT = Path(__file__).resolve().parents[1]
REVIEW_EDITION = "2026-12-02_1800"
FIRST_PRINT = "https://github.com/nanless/global-investment-research/blob/50b6bb827fd64c17b1f7e315728ef0707fda6926/gold/"
MASTER_TITLE = "黄金跨世纪周期与2026-2030终审研究报告.md"
NY_FED = "https://www.newyorkfed.org/markets/reference-rates/additional-information-about-reference-rates"
LBMA = "https://www.lbma.org.uk/prices-and-data/about-lbma-dauly-auction-prices"
CBOE = "https://cdn.cboe.com/resources/indices/Volatility_Index_Methodology_Cboe_Volatility_Index.pdf#page=8"
SHFE = "https://www.shfe.com.cn/regulation/exchangerules/otherrules/202609/t20260914_833388.html"


def render_gold_rule_summary(edition_id: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_(?:0730|1130|1800)(?:_r\d+)?", edition_id):
        return ""
    rule = rules_for_edition(edition_id)
    items = "".join(f"<li>{escape(detail)}</li>" for detail in rule.descriptions())
    version = "2026 年 12 月 1 日早班起" if rule.vix_recovery_ceiling is not None else "2026 年 12 月 1 日早班以前"
    return (
        f'<details class="callout" data-gold-rule-version="{escape(rule.version)}">'
        f"<summary>黄金新增仓位的四项条件（{version}）</summary>"
        f"<p>四项都通过，才满足第一批新增仓位的条件。</p><ol>{items}</ol></details>"
    )


def loss_range(principal: Decimal, basis: Decimal, low: int, high: int) -> tuple[int, int]:
    if not principal.is_finite() or principal < 0 or not basis.is_finite() or basis <= 0 or not 0 < low <= high:
        raise ValueError("Invalid gold principal, reference price, or price interval")
    return tuple(int((principal * (1 - Decimal(price) / basis)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
                 for price in (high, low))


def reviewed_master_markdown(manuscript: str, snapshot: dict) -> str:
    """Correct the identified first-print examples for display while keeping the signed source."""
    edition = str(snapshot.get("edition_id", ""))
    if edition < REVIEW_EDITION:
        return manuscript
    conditions = rules_for_edition(edition).descriptions()
    manuscript = manuscript.replace("较近 20 天高点回落至 **≤ 2.72%**", conditions[0])
    manuscript = manuscript.replace("跌破 **30** 警戒线", conditions[2])
    manuscript = manuscript.replace("低于 **30** 亮第 3 盏灯", conditions[2].rstrip("。"))
    manuscript = re.sub(
        r"(\*\*黄灯侦察仓[^\n]*?\*\*：)① `DFII10` 较 20 日峰回落 [^\n]+?(?=\*\*硬止损护栏)",
        lambda m: m[1] + "".join(conditions), manuscript,
    )
    if "711–733 元/克" not in manuscript or "660–680 元/克" not in manuscript:
        return manuscript
    basis = Decimal(str(snapshot["sge_au9999_day_rmb"])).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    manuscript = re.sub(
        r"(10 万元人民币黄金账户真实盈亏体感)（基准：[^）]+元/克）",
        lambda m: f"{m[1]}（假设已持有 10 万元黄金，基准 {basis} 元/克）",
        manuscript,
    )
    for low, high, first_print in (
        (711, 733, "5,800 到 8,600"), (660, 680, "12,600 到 15,200"),
    ):
        smaller, larger = loss_range(Decimal(100_000), basis, low, high)
        manuscript = manuscript.replace(f"暂时浮亏 **{first_print} 元**", f"暂时浮亏 **{smaller:,} 到 {larger:,} 元**")
    return manuscript


def render_gold_master_review(snapshot: dict, manuscript: str = "") -> str:
    edition = str(snapshot.get("edition_id", ""))
    rule_html = render_gold_rule_summary(edition)
    has_reviewed_example = "711–733 元/克" in manuscript and "660–680 元/克" in manuscript
    if edition != REVIEW_EDITION and not has_reviewed_example:
        return rule_html
    # The first printing quotes the rounded whole-yuan domestic close in this example.
    basis = Decimal(str(snapshot["sge_au9999_day_rmb"])).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    intervals = ((711, 733), (660, 680))
    rows = []
    for low, high in intervals:
        smaller, larger = loss_range(Decimal(100_000), basis, low, high)
        rows.append(f"<tr><td>{low}–{high}</td><td>{smaller:,}–{larger:,}</td></tr>")
    return (
        '<aside class="callout callout-guard"><h2>12 月 2 日手册勘误</h2>'
        f"<p>假设已持有市值 10 万元的黄金，每克基准取整为 {basis} 元。价格变化后的账面亏损等于"
        "持仓市值乘以（1 减去目标克价除以基准克价）。金额四舍五入到元，未计交易费用。</p>"
        '<div class="table-wrap"><table class="data-table"><thead><tr><th>目标金价（元/克）</th><th>账面亏损（元）</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
        "<p>手册首发时列出的动态实际利率门槛和单次降息豁免均未进入本期四关裁决。"
        "恐慌指数较峰值回落时也要满足下列上限。</p>"
        + rule_html + f'<p><a href="{FIRST_PRINT}{MASTER_TITLE}">查看 12 月 2 日首发手册</a></p></aside>'
    )


def release_schedule(publication_date: date, review_at: datetime) -> dict:
    """Normal-session schedule for a specified *publication* date, never a quote or a release receipt."""
    if review_at.tzinfo is None:
        raise ValueError("Next review requires a timezone")
    london = ZoneInfo("Europe/London")
    def beijing(day, hour, minute, zone):
        return datetime.combine(day, time(hour, minute), zone).astimezone(BEIJING)
    free_at = beijing(publication_date + timedelta(days=1), 0, 0, london)
    return {
        "sofr_approx": beijing(publication_date, 8, 0, NEW_YORK),
        "effr_approx": beijing(publication_date, 9, 0, NEW_YORK),
        "lbma_am_auction": beijing(publication_date, 10, 30, london),
        "lbma_pm_auction": beijing(publication_date, 15, 0, london),
        "lbma_free_from": free_at,
        "free_window_at_review": review_at >= free_at,
    }


def snapshot_vix_status(gold: dict) -> dict | None:
    as_of = gold.get("as_of_short")
    if not as_of:
        return None
    dt = datetime.fromisoformat(as_of)
    observed = gold.get("vix_live_as_of")
    return vix_quote_status(dt, datetime.fromisoformat(observed) if observed else None,
                            gold.get("vix_live"), _load_default_exceptions())


def rank_changes(previous: dict, current: dict) -> tuple[int, int]:
    prior_gap = previous["CJ2"] - previous["CJ3"]
    current_gap = current["CJ2"] - current["CJ3"]
    return current_gap - prior_gap, current["CJ2_CHG"] - current["CJ3_CHG"]


def render_gold_daily_review(slug: str, body: str) -> str:
    match = re.fullmatch(r"gold-(\d{4}-\d{2}-\d{2})-(0730|1130|1800)(-r\d+)?", slug)
    if not match:
        return body
    edition = match[1] + "_" + match[2] + (match[3] or "").replace("-", "_")
    if edition != REVIEW_EDITION:
        return render_gold_rule_summary(edition) + body if edition > REVIEW_EDITION else body
    reviewed = json.loads((ROOT / "gold/reader_reviews" / f"{edition}.json").read_bytes())
    as_of = datetime.fromisoformat(reviewed["as_of"])
    next_review = datetime.fromisoformat(reviewed["next_review"])
    times = release_schedule(as_of.date(), next_review)
    prices = reviewed["shfe_au2702"]
    parity = Decimal(prices["international_parity_cny_per_g"])
    close = Decimal(prices["close_cny_per_g"])
    settle = Decimal(prices["settlement_cny_per_g"])
    previous, current = reviewed["shfe_rank_totals"]
    rank_rows = []
    for code in ("au2702", "ag2702"):
        gap_change, rank_change = rank_changes(previous[code], current[code])
        rank_rows.append(f"<tr><td>{code}</td><td>{gap_change:,}</td><td>{rank_change:,}</td></tr>")
    status = snapshot_vix_status({**reviewed, "as_of_short": reviewed["as_of"]})
    in_window = "处在" if status["in_session"] else "处于时段以外，请核对"
    free_note = "已到免费发布窗口，仍须实查。" if times["free_window_at_review"] else "早于免费窗口，继续待核。"
    return (
        '<aside class="callout callout-guard"><h2>12 月 2 日黄金晚报勘误</h2>'
        '<p>以下复核按首发截点解释数据口径。后文保留当时的研究记录。</p>'
        '<div class="table-wrap"><table class="data-table"><caption>沪金主力合约与国际折算价（北京时间，元/克）</caption><thead><tr>'
        '<th>15:00 收盘</th><th>当时列示的同分钟国际折算</th><th>同刻价差</th><th>全日成交量加权结算均价</th>'
        f'</tr></thead><tbody><tr><td>{close}</td><td>{parity}</td><td>+{close-parity:.2f}</td><td>{settle}</td></tr></tbody></table></div>'
        f'<p>首发报告未逐项列出 15:00 外盘金价和汇率的原始盘口，表中复算使用当时留存的折算额。日结算均价与收盘时点外盘相减得到 {settle-parity:.2f} 元/克，两个价格覆盖的时间不同。'
        f'<a href="{SHFE}">上期所结算价口径</a></p>'
        '<div class="table-wrap"><table class="data-table"><caption>上期所持仓排名变化（手）</caption><thead><tr><th>合约</th>'
        '<th>两日前二十多头与前二十空头余额差的变化</th><th>当日榜单两列持仓增减量之差</th>'
        f'</tr></thead><tbody>{"".join(rank_rows)}</tbody></table></div>'
        '<p>多头与空头分别排名，每天上榜会员可能变化。原表未列平仓时间、成本或盈亏，'
        '据此只能确认排名数据发生变化。'
        f'<a href="{escape(previous["source"], quote=True)}">12 月 1 日持仓表</a> · '
        f'<a href="{escape(current["source"], quote=True)}">12 月 2 日持仓表</a></p>'
        f'<p>截点北京时间 {as_of:%H:%M}（纽约 {as_of.astimezone(NEW_YORK):%H:%M}）{in_window}恐慌指数的发布时段。'
        f'本期未留存合格实时报价，报价年龄未知，四关采用已核实的前收。<a href="{CBOE}">Cboe 指数方法</a></p>'
        f'<p>按北京时间，隔夜担保融资利率（SOFR）通常约 {times["sofr_approx"]:%H:%M} 发布，'
        f'有效联邦基金利率（EFFR）约 {times["effr_approx"]:%H:%M} 发布。<a href="{NY_FED}">纽约联储发布时间</a></p>'
        f'<p>伦敦金早、午场分别于北京时间 {times["lbma_am_auction"]:%H:%M}、{times["lbma_pm_auction"]:%H:%M} 开拍。'
        '成交基准形成后可通过有授权的实时渠道核实。'
        f'免费官站通常自北京时间次日 {times["lbma_free_from"]:%H:%M} 公布。{next_review:%H:%M} 复核{free_note}'
        f'<a href="{LBMA}">伦敦金银市场协会公布安排</a></p></aside>'
        + render_gold_rule_summary(edition) + body
    )
