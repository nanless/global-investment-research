"""Documented corrections to the reader view of already-sealed editions."""
from __future__ import annotations


def correct_report_html(slug: str, body: str) -> str:
    if slug != "hk-stock-2026-12-02-1800":
        return body
    changes = {
        "按 12 月 2 日 16:10 官收与同日 CFETS 港元中间价 0.85575 重算":
            "原稿按 12 月 2 日所录两地报价与当日港元中间价 0.85575 计算；截至 18:33，所引港交所当日日报尚待取得。以下为原稿估算",
        "沪深港交易所与中国外汇交易中心12月2日日终官表":
            "原稿所录报价与当日汇率。港交所日终原表在本期截点仍待补核",
        "买 H 股分红扣 20% 个税；对于高折价大行或红筹股（如中国移动 00941.HK、中国海油 00883.HK），扣 20% 个税后实际税后股息仍高于 A 股，红筹源头代扣另按每期派息公告核验。":
            "中国移动及中国海油的本期证据为香港登记股东分派口径。港股通实际分派金额及代扣凭证待核，两地实际到账股息的高低暂不能确定。",
        "直买 H 股仅扣 10% 预提税、香港本地红利股免税":
            '来源地预提取决于发行人、受益人身份及派息公告。内地税收居民还须按适用所得来源规则核算税款，符合条件的境外已缴税额可在限额内抵免。账户开在香港不能确定最终税负。<a href="https://12366.chinatax.gov.cn/bzds/081/081-5-9.html">税务总局境外所得政策</a>',
    }
    for original, corrected in changes.items():
        body = body.replace(original, corrected)
    return body
