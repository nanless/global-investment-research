"""Render dated gold corrections and the version of the execution rule used by a report."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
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
GOLD_RALLY_SLUG = "gold-2026-12-03-1800"
GOLD_RALLY_REVIEWED_TEXT_SHA256 = "e35319fa1014e4c565a632912c7f563e0c0302ad7b21f8c4161222def63e53f4"
FIRST_PRINT = "https://github.com/nanless/global-investment-research/blob/50b6bb827fd64c17b1f7e315728ef0707fda6926/gold/"
MASTER_TITLE = "黄金跨世纪周期与2026-2030终审研究报告.md"
NY_FED = "https://www.newyorkfed.org/markets/reference-rates/additional-information-about-reference-rates"
LBMA = "https://www.lbma.org.uk/prices-and-data/about-lbma-dauly-auction-prices"
CBOE = "https://cdn.cboe.com/resources/indices/Volatility_Index_Methodology_Cboe_Volatility_Index.pdf#page=8"
SHFE = "https://www.shfe.com.cn/regulation/exchangerules/otherrules/202609/t20260914_833388.html"

_RALLY_LEAD = """\
**最符合当时行情的解释是避险需求走强，美元回落也可能放大了金价涨幅。** 美国政府机构和八家科技公司分别呼吁加快升级加密系统。路透在北京时间 15:36 已报道加密资产遭到抛售，交易者担心相关技术会威胁加密资产的安全。美国政府机构当时评估，近期技术进展尚未构成即时、广泛的威胁。[美国政府联合声明](https://www.whitehouse.gov/wp-content/uploads/2026/12/Encryption-Statement.pdf) · [八家科技公司联署](https://openai.com/index/joint-statement-post-quantum-cryptography/) · [路透报道](https://www.streetinsider.com/Reuters/Crypto%2Bprices%2Bsink%2Bas%2BUS%2Btech%2Bcompanies%2Bsound%2Bquantum-security%2Balarm/27430181.html)

北京时间 17:33 至 18:03，国际现货黄金从 3,663.04 涨至 3,715.90 美元/盎司，半小时上涨 1.44%。同一窗口，现货白银涨 1.69%，纳指期货跌 0.65%，美元指数跌 0.17%。17:33 至 17:57，比特币跌 4.83%。金银上涨与风险资产回落同步，公开报价尚无法确认卖出比特币的资金具体去了哪里。分钟行情于当晚 22:48 至 22:54 核对。[跨市场分钟报价](../research/2026-12-03-gold-1800-intraday-news.html)

21:12，现货金一度报 3,775.21 美元/盎司。21:30，美国劳工部才公布初请失业救济人数，从前一周修订后的 19.1 万人降至 18.1 万人。金价第一段拉升比初请数据早三个多小时。国内金银日盘也收涨。[美国劳工部公告](https://www.dol.gov/sites/dolgov/files/OPA/newsreleases/ui-claims/20261749.pdf)

**对黄金估值的影响首先体现在市场价格。** 按当期已收资料重算，模型结构参考值是 3,846.33 美元/盎司。按这个参考值计算，现货金每盎司的价差从急涨前约 183 美元缩到晚报截点约 82 美元。此时综合估值为中性。加密安全消息提供了短线避险需求的解释。上调结构参考值还需要实际利率持续走低或中长期购金需求变化的证据。买金四关当时通过一项，新增黄金投资为 0 元。

**这条新闻怎样影响后续判断？** 如果纽约完整收盘守住首轮急涨的终点，美元继续走低，实际利率随后回落，涨势延续的证据会增强。若美元和实际利率上行、金价跌回急涨起点附近，避险需求消退的解释会更有说服力。两种情况都用下一交易日的独立行情检验。晚报所用的 5 日模型区间起于 12 月 2 日完整收盘。分钟行情用于提出上述条件，数字预测需要登记后再用未来价格检验。

12 月 4 日 11:33 查到的完整日线显示，12 月 3 日现货金收于 3,733.27 美元/盎司，较同源前收涨约 1.99%。当天美元指数日线从 104.84 升至 105.04，财政部十年实际利率从 2.91% 升至 2.95%。黄金保留了大部分涨幅，但前面半小时的美元走弱在收盘时已经反转。美元回落可以解释急涨早段的一部分，后续归因还要看黄金资金流及其他风险资产是否继续分化。[现货金同源日线](https://stock2.finance.sina.com.cn/futures/api/jsonp.php/x/GlobalFuturesService.getGlobalFuturesDailyKLine?symbol=XAU) · [美元指数日线](https://query1.finance.yahoo.com/v8/finance/chart/DX-Y.NYB?range=5d&interval=1d) · [财政部实际利率官表](https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rate-archives/par-real-yield-curve-rates-2026.csv)

**同一消息对金银和科技股的含义各有依据。** 白银跟涨，工业需求也会左右它此后的走势。美股科技板块短线要看风险溢价，盈利估值要等管理层披露投入和合同。12 月 4 日核对了三未信安的风险提示公告，公司称抗量子密码产品尚未形成规模化收入，短期对营收和利润贡献有限。股价上涨提高了需要兑现的盈利预期，此时上调盈利预测还要有订单和收入证据。[三未信安风险提示公告](https://static.cninfo.com.cn/finalpage/2026-12-04/1225706908.PDF#page=2)"""


def reviewed_daily_markdown(slug: str, manuscript: str) -> str:
    """Update the published lead for this edition while retaining the signed manuscript."""
    if slug != GOLD_RALLY_SLUG:
        return manuscript
    changes = (
        ("国内金银收涨，买金仍亮红灯", "现货金为何半小时涨 1.44%"),
        ("国内金银日盘上涨，纽约现货金上一个完整收盘仍未越过同表前高。",
         "国际现货金半小时涨 1.44%。加密资产与纳指期货下跌，美元回落，走势与避险需求走强相符。"),
        ("第一部分｜先看盘面，再看家庭账户", "第一部分｜现货黄金为什么急涨"),
        ("国内金银日盘收涨。今晚两条信号是国内现货反弹和美债实际利率上行，"
         "两条噪音是把晚间报价当作纽约日收、把异时价格当作实时溢价。"
         "买金四关只有一关过线，新增黄金投资仍为 0 元。", _RALLY_LEAD),
    )
    normalized = json.dumps(changes, ensure_ascii=False, separators=(",", ":")).encode()
    if sha256(normalized).hexdigest() != GOLD_RALLY_REVIEWED_TEXT_SHA256:
        raise ValueError("12 月 3 日黄金行情说明的正文与独立复核版本不符")
    for source, replacement in changes:
        if manuscript.count(source) != 1:
            raise ValueError("12 月 3 日黄金行情说明对应的待更正内容不唯一")
        manuscript = manuscript.replace(source, replacement, 1)
    return manuscript


def render_gold_rule_summary(edition_id: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}_(?:0730|1130|1800)(?:_r\d+)?", edition_id):
        return ""
    rule = rules_for_edition(edition_id)
    items = "".join(f"<li>{escape(detail)}</li>" for detail in rule.descriptions())
    version = "2026 年 12 月 1 日早班起" if rule.vix_recovery_ceiling is not None else "2026 年 12 月 1 日早班以前"
    return (
        f'<details class="callout" data-gold-rule-version="{escape(rule.version)}">'
        f"<summary>黄金右侧加仓的四项条件（{version}）</summary>"
        f"<p>右侧追涨须同时通过四项条件。左侧实物底仓另按当期授权和上限执行。</p><ol>{items}</ol></details>"
    )


def loss_range(principal: Decimal, basis: Decimal, low: int, high: int) -> tuple[int, int]:
    if not principal.is_finite() or principal < 0 or not basis.is_finite() or basis <= 0 or not 0 < low <= high:
        raise ValueError("Invalid gold principal, reference price, or price interval")
    return tuple(int((principal * (1 - Decimal(price) / basis)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
                 for price in (high, low))


_MASTER_ORDER = re.compile(
    r"空仓或轻仓者仅限(?:在)?\s*左侧实物黄金底仓上限\s*(\d+(?:\.\d+)?)\s*%"
    r"\s*内分\s*\d+\s*批限价承接低费实物黄金\s*ETF"
)


def historical_master_prose(text: str) -> str:
    """Retire execution instructions in an older baseline, including embedded card text."""
    text = _MASTER_ORDER.sub(r"基准日的实物底仓示例为\1%，该额度已到期", text)
    text = re.sub(
        r"(\d+万元)家庭资产的底仓上限为([\d,]+元)，已持部分先扣除",
        r"按当时的比例，\1家庭资产对应\2，仅供复盘", text,
    )
    text = re.sub(r"当前(?=过[一二三四零]关|\s*\d/4|实测状态|追涨、杠杆)", "基准日", text)
    return text.replace("买金红绿灯：", "基准日买金红绿灯：")


def master_as_of_notice(snapshot: dict) -> str:
    label = escape(str(snapshot.get("as_of_short") or "上期"))
    return (
        f'<aside class="callout callout-guard"><strong>长期研究基准为 {label}。</strong>'
        '下文的灯号、金额与分批示例只用于回顾当时条件。'
        '<a href="../daily/gold-latest.html">查看最新黄金日报与有效条件</a></aside>'
    )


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
    for low, high in ((711, 733), (660, 680)):
        smaller, larger = loss_range(Decimal(100_000), basis, low, high)
        manuscript = re.sub(
            rf"({low}–{high} 元/克[^\n]*?暂时浮亏 \*\*)[\d,]+ 到 [\d,]+( 元\*\*)",
            lambda m, s=smaller, l=larger: f"{m[1]}{s:,} 到 {l:,}{m[2]}",
            manuscript,
            count=1,
        )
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
