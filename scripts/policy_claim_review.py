"""Reader correction to the December 2 evening US rates/earnings brief; the sealed source remains intact."""
from __future__ import annotations

from hashlib import sha256
from html import escape
import json


BRIEF_ID = "us_rates_oil96_premarket_ai_20261202e"
ORIGINAL_SHA256 = "ac3affa6328345f2adf225229cbc92fab52f78bade38e964897b358e6bb5db49"
ORIGINAL = "https://github.com/nanless/global-investment-research/blob/50b6bb827fd64c17b1f7e315728ef0707fda6926/equity/state/policy_calendar.json#L8-L29"
DISPLAY = {
    "attribution": "按 12 月 2 日晚报逐项复核 · 报价观察时刻为北京时间 17:00",
    "headline": "四家公司已发季报，美国就业、原油库存和两场财报有公告日程",
    "summary": "11 月 30 日美国十年期国债官方日值为 4.93%。四家公司披露了财报。原刊另列的盘前跌幅、油价、盘中利率和加息概率仍缺同刻报价凭据。",
}
IMPACT = "若航运受损，原油运输成本和通胀预期可能上升。需核对事故通告、实际通航量和带时刻的油价，及同期其他供需消息，才能将这次价格变动归因于海峡事件。"

# Each link establishes only the fact described beside it, never a different market price.
CLAIMS = (
    ("十年美债官方日值", "已核", "11 月 30 日为 4.93%，口径是十年期固定期限国债日收益率。", "联储 DGS10 当日原始数据", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd=2026-11-30&coed=2026-11-30"),
    ("十年美债盘中 5.064%", "报价待核", "12 月 2 日 17:00 的二级市场报价需标券种、报价方和时刻；联储日值无法核实这个盘口。", "", ""),
    ("布伦特原油突破 96.05 美元", "报价待核", "需核实 17:00 的交割月份、成交时间和价格。ICE 行情页按合约列价并注明延迟。", "ICE 合约报价口径", "https://www.ice.com/products/219/Brent-Crude-Futures/data"),
    ("水雷警报推升油价", "归因待核", "联合海事信息中心 11 月 29 日第 118 号通告记录航运风险，同时说明当时的油轮触雷说法尚未获官方确认。12 月 2 日的新警报及其价格影响仍待同日证据。", "联合海事信息中心第 118 号通告第 2B 节", "https://www.ukmto.org/-/media/ukmto/products/jmic_advisory_update_118_29-nov.pdf?rev=9e8df312c250498094ab3a215c73afdb"),
    ("纳斯达克 100 期货跌 0.97%", "报价待核", "需指明 17:00 的具体期货合约、价格及前一结算价，并用同一合约复算。", "", ""),
    ("迈威尔盘前跌 8.49%", "财报已核，跌幅待核", "12 月 1 日公司公布季度营收 31.55 亿美元。公司公告没有次日 04:00 美东时间的成交及比较基准。", "迈威尔提交美国证监会的财报", "https://www.sec.gov/Archives/edgar/data/1835632/000110465926133339/tm2630963d1_ex99-1.htm"),
    ("Credo 盘前跌 11.82%", "财报已核，跌幅待核", "12 月 1 日公司公布 2027 财年第二季度业绩。跌幅仍需同分钟股票报价和上一常规交易日收盘。", "Credo 季报公告", "https://investors.credosemi.com/news-events/news/news-details/2026/Credo-Technology-Group-Holding-Ltd-Reports-Second-Quarter-of-Fiscal-Year-2027-Financial-Results/default.aspx"),
    ("MongoDB 盘前跌 10.86%", "财报已核，跌幅待核", "12 月 1 日公司的 8-K 确认已发布截至 10 月 31 日的季度业绩。盘前跌幅仍待同刻成交和前收。", "MongoDB 向美国证监会提交的 8-K", "https://www.sec.gov/Archives/edgar/data/1441816/000162828026076462/mdb-20261201.htm"),
    ("Okta 盘前跌 9.07%", "财报已核，跌幅待核", "公司季度营收为 8.34 亿美元。该公告核实财报内容，盘前股价需另取交易记录。", "Okta 季报公告", "https://investor.okta.com/news-and-events/news-releases/news-details/2026/Okta-Announces-Third-Quarter-Fiscal-Year-2027-Financial-Results/default.aspx"),
    ("联储加息 25 基点概率 93%–94%", "概率待核", "需取得截至 17:00 对应会议的 FedWatch 历史快照或同刻联邦基金期货输入。CME 指南解释概率的计算办法。", "CME FedWatch 方法", "https://www.cmegroup.com/articles/2023/understanding-the-cme-group-fedwatch-tool-methodology.html"),
    ("ADP 私营就业", "日程已核", "ADP 在 11 月 4 日预告纽约时间 12 月 2 日 08:15 发布，即北京时间 21:15。", "ADP 上期报告所列下次发布时间", "https://mediacenter.adp.com/2026-11-04-ADP-National-Employment-Report-Private-Sector-Employment-Increased-by-86%2C000-Jobs-in-October"),
    ("美国原油库存", "日程已核", "EIA 周报常规时刻为周三美东 10:30。12 月 2 日未列入例外，换算为北京时间 23:30。", "EIA 周报及假期发布时间表", "https://www.eia.gov/petroleum/supply/weekly/schedule.php"),
    ("赛富时财报", "日程已核", "11 月 10 日公司预告在美东 12 月 2 日常规收盘后发布业绩，即北京时间 12 月 3 日清晨。", "赛富时发布预告", "https://investor.salesforce.com/news/news-details/2026/Salesforce-Announces-Date-of-Third-Quarter-Fiscal-2027-Earnings-Release-and-Webcast/default.aspx"),
    ("Snowflake 财报", "日程已核", "11 月 2 日公司预告在美东 12 月 2 日收盘后发布，电话会定在美国太平洋时间 14:00，即北京时间次日 06:00。", "Snowflake 发布预告", "https://www.snowflake.com/en/news/press-releases/fy27-q3-earnings-date-announcement/"),
)


def applies(brief):
    if brief.get("id") != BRIEF_ID:
        return False
    raw = json.dumps(brief, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256(raw).hexdigest() == ORIGINAL_SHA256


def details(brief):
    if not applies(brief):
        return ""
    rows = []
    for title, status, evidence, source_name, source_url in CLAIMS:
        link = f' <a href="{escape(source_url, quote=True)}">{escape(source_name)}</a>' if source_url else ""
        rows.append(f"<li><strong>{escape(title)}（{escape(status)}）</strong>。{escape(evidence)}{link}</li>")
    return (
        '<details class="pcal-brief-row"><summary>逐项查看事实、日程和待核报价</summary>'
        '<p>原刊报价观察时刻为北京时间 12 月 2 日 17:00，即美东 04:00。'
        '以下为事后核对记录，日程按当时已公布的安排列示。首发所列的 VIX 历史日线仅覆盖波动率。</p>'
        f'<ul>{"".join(rows)}</ul><p><a href="{ORIGINAL}">查阅未改动的首发简报</a></p></details>'
    )
