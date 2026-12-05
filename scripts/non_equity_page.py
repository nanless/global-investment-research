"""黄金、商品、利率、汇率与个人投资产品的本地研究页。"""

from __future__ import annotations

if __package__:
    from . import (
        cross_market_factors,
        sovereign_interval_study,
        sovereign_forward_experiment,
        non_equity_credit as credit,
        non_equity_benchmarks as benchmarks,
        non_equity_commodities as commodities,
        non_equity_rates as rates,
        non_equity_products as products,
        non_equity_funds as funds,
        non_equity_forward as forward,
    )
    from .equity_research_page import esc, fmt, link, stamp, table, _section
    from .providers import convertible_call_history, reit_distributable_history
    from .reader_edition_language import reader_copy
else:
    import cross_market_factors, sovereign_interval_study, sovereign_forward_experiment
    import non_equity_credit as credit
    import non_equity_benchmarks as benchmarks
    import non_equity_commodities as commodities, non_equity_rates as rates, non_equity_products as products, non_equity_funds as funds, non_equity_forward as forward
    from equity_research_page import esc, fmt, link, stamp, table, _section
    from providers import convertible_call_history, reit_distributable_history
    from reader_edition_language import reader_copy
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
import json


def read_registered_comparison(root):
    path = root / "research/model-audits/registered-non-equity-2026-12-02/evidence.json"
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != "18dae331ad03bdcc9c04ec2f6e80b780332459561c62aa66797813364b2b8395":
        raise ValueError("固定非股登记样本与独立复核的摘要不符")
    return json.loads(raw)


def read_product_histories(root):
    providers = {"convertible": convertible_call_history, "reit": reit_distributable_history}
    return {name: provider.load(root) for name, provider in providers.items() if (root / provider.MANIFEST).is_file()}


def read_reports(root):
    rate_report = rates.load_verified(root)
    rate_report["sovereign_intervals"] = sovereign_interval_study.read_report(root, rate_report["captured_at"])
    return {
        "commodities": commodities.load_verified(root),
        "rates": rate_report,
        "registered_comparison": read_registered_comparison(root),
        "sovereign_experiment": sovereign_forward_experiment.report(root)
        if (root / sovereign_forward_experiment.DIRECTORY).is_dir() else None,
        "products": products.load_verified(root),
        "product_histories": read_product_histories(root),
        "funds": funds.load_verified(root),
        "forward": forward.load_verified(root),
        "rates_forward": rates.forward_results(root),
        "credit": credit.load_verified(root),
        "benchmarks": benchmarks.load_verified(root),
        "benchmark_forecasts": benchmarks.forward_results(root),
        "gold_current": json.loads((root / "gold/data_snapshot.json").read_bytes()),
    }


def number(v, unit="", digits=4):
    if v is None:
        return "待核"
    if isinstance(v, (float, int)):
        return (
            f"{v:,.{digits}f}".rstrip("0").rstrip(".") + unit
            if digits
            else f"{v:,.0f}" + unit
        )
    return esc(str(v)) + unit


def words(v):
    return esc(
        "；".join(str(x) for x in v) if isinstance(v, list) else str(v or "待核")
    )


def links(sources):
    return " · ".join(
        link(s.get("url"), s.get("label") or s.get("name") or "原始资料")
        for s in sources
    )


def expandable(label, content):
    return "<details><summary>" + esc(label) + "</summary>" + content + "</details>"


def filtered(identifier, caption, headings, records):
    rows = list(records)
    choices = sorted({group for group, cells in rows})
    opt = "".join(f'<option value="{esc(k)}">{esc(k)}</option>' for k in choices)
    controls = (
        f'<div class="factor-controls" data-filter-target="{identifier}"><label>类别 <select aria-label="选择类别"><option value="">全部</option>{opt}</select></label>'
        f'<label>{esc(caption)} <input type="search" aria-label="{esc(caption)}"></label><span role="status" aria-live="polite"></span></div>'
    )
    return (
        controls
        + '<div class="table-wrap accuracy-scroll"><table class="data-table" id="'
        + identifier
        + '"><thead><tr>'
        + "".join('<th scope="col">' + esc(h) + "</th>" for h in headings)
        + "</tr></thead><tbody>"
        + "".join(
            '<tr data-market="'
            + esc(group)
            + '">'
            + "".join("<td>" + v + "</td>" for v in cells)
            + "</tr>"
            for group, cells in rows
        )
        + "</tbody></table></div>"
    )


def instant(value):
    return (
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        .astimezone(funds.CST)
        .strftime("%Y-%m-%d %H:%M:%S")
    )


def live(data):
    rows = []
    for r in data["commodities"]["rows"]:
        q = r.get("intraday")
        if q:
            rows.append(
                (
                    esc(r["name"]),
                    number(q["value"], " " + r["unit"]),
                    instant(q["at"]),
                    instant(q["received_at"]),
                    link(q["url"], q["feed_name"]),
                )
            )
    for r in data["funds"]["rows"]:
        q = r.get("intraday")
        if q:
            rows.append(
                (
                    esc(r["name"]),
                    number(q["value"], " " + r["currency"]),
                    instant(q["at"]),
                    instant(
                        r["price"].get("received_at", data["funds"]["captured_at"])
                    ),
                    link(r["price"]["url"], "行情分发"),
                )
            )
    for row in data["rates"]["rows"]:
        if (
            row.get("source_timestamp")
            and "盘中" in row["quality"]
            and row["value"] is not None
        ):
            rows.append(
                (
                    esc(row["name"]),
                    number(row["value"], " " + row["unit"]),
                    instant(row["source_timestamp"]),
                    instant(row["received_at"]),
                    link(row["source_url"], row["quality"]),
                )
            )
    return _section(
        "intraday",
        "仍在交易的标的最近报了什么价",
        "<p>下表是带源端时间的盘中快照，两个时刻均已换算为北京时间。网页显示采集时的报价；分发延迟和买卖价差会影响实际可成交价格。</p>"
        + (
            table(["观察对象", "报价及单位", "报价时间", "本站收到", "来源"], rows)
            if rows
            else "<p>本次没有取得可区分报价时刻和收件时刻的盘中资料。</p>"
        ),
    )


def band(values):
    return (
        "样本不足"
        if not values
        else number(values[0], digits=4) + " 至 " + number(values[1], digits=4)
    )


def market_commodities(data):
    rows = []
    for r in data["rows"]:
        tests = (
            table(
                [
                    "以后几期",
                    "检验起点",
                    "方向命中 / 基准",
                    "概率误差 / 基准",
                    "误差改善近似95%区间",
                ],
                [
                    (
                        str(t["horizon"]),
                        str(t["n"]),
                        fmt(t["hit_pct"], "%") + " / " + fmt(t["baseline_hit_pct"], "%"),
                        fmt(t["model_brier"], digits=4)
                        + " / "
                        + fmt(t["baseline_brier"], digits=4),
                        band(t.get("paired_interval_95")),
                    )
                    for t in r["tests"]
                ],
            )
            if r["tests"]
            else '<p class="sec-sub">当前序列暂无满足起点要求的滚动检验样本。</p>'
        )
        candidate = r.get("candidate")
        if candidate:
            tests += f'<p>下一次同口径观察上行概率 {fmt(candidate["p_up"]*100,"%")}，历史频率 {fmt(candidate["p_baseline"]*100,"%")}。{esc(candidate["status"])}。</p>'
        for factor in r.get("driver_tests", []):
            tests += (
                "<p>"
                + link(factor["source"], factor["name"])
                + "。"
                + esc(factor["condition"])
                + f'。指标至少滞后 {factor["lag_days"]} 个自然日。</p>'
            )
            if factor["tests"]:
                tests += table(
                    [
                        "以后几期",
                        "有效起点",
                        "模型概率误差",
                        "历史频率误差",
                        "误差改善近似95%区间",
                    ],
                    [
                        (
                            str(t["horizon"]),
                            str(t["n"]),
                            fmt(t["model_brier"], digits=4),
                            fmt(t["baseline_brier"], digits=4),
                            band(t.get("paired_interval_95")),
                        )
                        for t in factor["tests"]
                    ],
                )
        rows.append(
            (
                r["family"],
                (
                    esc(r["name"]),
                    esc(r["basis"]),
                    number(r["value"], " " + r["unit"]),
                    esc(r["observed_on"] or "待核"),
                    esc(r["assessment"]),
                    words(r["drivers"]),
                    expandable(
                        "数据与检验",
                        tests
                        + "<p>"
                        + words(r["limitations"])
                        + "</p>"
                        + links(r["sources"]),
                    ),
                ),
            )
        )
    body = (
        "<p>现货、定盘价、指定月份的结算价、连续期货和月度均价各用自己的序列。商品期货的实物紧张程度要结合库存、交割地和近远月价差，"
        "持有基金还会受到展期和费用影响。表中的一期等于该来源的一次观测，月均序列的一期是一个月。</p>"
    )
    body += filtered(
        "commodity-results",
        "商品、合约或市场",
        [
            "对象",
            "价格口径",
            "最近数值",
            "观察日",
            "实际表现",
            "应核驱动",
            "方法、误差与来源",
        ],
        rows,
    )
    ind = data["indicators"]
    body += "<h3>仓位、库存与宏观观察</h3>" + table(
        ["指标", "观察日", "当期", "收到时间（北京）", "来源"],
        (
            (
                esc(x["name"]),
                esc(x.get("observed_on") or "待核"),
                number(x["value"], " " + x.get("unit", "")),
                stamp(x["received_at"]) if x.get("received_at") else "本次未取得",
                link(x["url"]),
            )
            for x in ind
        ),
    )
    review = data["gold_review"]
    body += (
        "<p>"
        + esc(data["method"])
        + "</p><h3>黄金和白银已发布判断的核验</h3><p>"
        + esc(review["edition"])
        + "，截至 "
        + esc(review["as_of"])
        + "（北京）。"
        + esc(reader_copy(review["explanation"]))
        + "</p>"
    )
    if review["case_checks"]:
        body += table(
            ["原判断", "可核对的结果", "仍需什么资料"],
            [
                (
                    expandable(c["name"], "<p>" + esc(c["claim"]) + "</p>"),
                    esc(c["result"]) + " " + link(c["source_url"]),
                    esc(c["limitation"]),
                )
                for c in review["case_checks"]
            ],
        )
    body += (
        "<p>"
        + esc(review["domestic_premium"]["formula"])
        + "。"
        + esc(review["domestic_premium"]["evidence"])
        + " "
        + esc(review["channel_note"])
        + "</p>"
    )
    institution = review["institutional"]
    body += "<h3>黄金 ETF 实物持仓与央行储备</h3>" + table(
        [
            "机构指标",
            "观察期",
            "实际持有量",
            "较前期",
            "较上年可比日",
            "公布或证据时点",
        ],
        [
            (
                link(row.get("url"), row.get("name") or row.get("id", "机构来源")),
                esc(row.get("observed_on") or "原值待核")
                + " · "
                + esc(row.get("frequency") or ""),
                number(row.get("value"), " " + str(row.get("unit") or "")),
                number(row.get("change"), " " + str(row.get("unit") or ""))
                + "（"
                + esc(row.get("previous_on") or "待核")
                + "）",
                number(row.get("yoy_change"), " " + str(row.get("unit") or ""))
                + "（"
                + esc(row.get("year_ago_on") or "待核")
                + "）",
                esc(row.get("release_date") or "发布时分待核")
                + " · "
                + (
                    instant(row.get("received_at"))
                    if row.get("received_at")
                    else "待核"
                )
                + " 收到",
            )
            for row in institution["rows"]
        ],
    )
    if institution.get("tests"):
        body += expandable(
            "实物持仓变化与国际金价的历史检验",
            "<p>"
            + esc(institution["rule"])
            + "</p>"
            + table(
                ["观察期限", "有效起点", "概率误差 / 基准", "改善近似95%区间"],
                [
                    (
                        str(t["horizon"]),
                        str(t["n"]),
                        number(t["model_brier"], digits=5)
                        + " / "
                        + number(t["baseline_brier"], digits=5),
                        band(t["paired_interval_95"]),
                    )
                    for t in institution["tests"]
                ],
            ),
        )
    retail = review["retail_evidence"]
    body += "<h3>银行黄金零售价的时间核验</h3>" + table(
        [
            "产品 / 地区",
            "对客售出 / 回购（元/克）",
            "报价原时刻（北京）",
            "本站收到（北京）",
            "证据状态",
        ],
        [
            (
                esc(x.get("name") or "银行渠道")
                + " · "
                + esc(x.get("scope") or x.get("issue") or "待核"),
                number(x.get("ask")) + " / " + number(x.get("bid")),
                (
                    instant(x.get("observed_at"))
                    if x.get("observed_at")
                    else "原文件未标时刻"
                ),
                (instant(x.get("received_at")) if x.get("received_at") else "待核"),
                link(x.get("url"), x.get("status") or "待核"),
            )
            for x in retail["rows"]
        ],
    )
    ledger = data["forward_trial"]
    body += "<h3>登记时已掌握了多少目标期行情</h3>" + table(
        ["观察窗口", "登记数", "已有后续读数"],
        [
            (esc(v["label"]), str(v["registered"]), str(v["settled"]))
            for v in ledger["by_window"].values()
        ],
    )
    body += "<p>" + esc(ledger["note"]) + "</p>"
    delayed_spot = []
    for row in ledger["rows"]:
        published = row.get("source_publication_date")
        if not published:
            continue
        unit = " " + commodities.DAILY[row["id"]][2]
        delayed_spot.append((
            esc(row["name"]),
            esc(row["origin_date"]) + " · " + number(row["origin_value"], unit),
            esc(row["outcome_on"]) + " · " + number(row["outcome_value"], unit),
            esc(instant(row["first_received_at"])),
            link(row["outcome_source"], f"美国能源信息署 {published} 日表"),
        ))
    if delayed_spot:
        body += expandable("查看滞后发布的能源现货读数", table(
            ("价目", "起点", "后续观察", "实收（北京）", "来源"), delayed_spot,
        ))
    return _section("commodities", "黄金与大宗商品", body)


def sovereign_intervals(report):
    if not report:
        return ""
    rows = []
    for series in report["rows"]:
        for key, title in (("empirical", "历史变动基准"), ("scaled", "近期波动调整")):
            result = series[key] or {}
            span = (f"{series['first_origin']} 至 {series['last_settlement']}"
                    if series["n"] else "可用历史不足")
            rows.append((esc(series["name"]), title, esc(span), str(series["n"]),
                         number(result.get("coverage_pct"), "%", 1),
                         number(result.get("mean_width_bp"), digits=2),
                         number(result.get("mean_interval_score_bp"), digits=2)))
    paired = [r for r in report["rows"] if r["scaled"] and r["empirical"]]
    wins = sum(r["scaled"]["mean_interval_score_bp"] < r["empirical"]["mean_interval_score_bp"] for r in paired)
    comparison = (
        f"<p>这份历史版本中，{len(paired)} 组可比较期限有 {wins} 组在波动调整后取得更低的区间分数。</p>"
        if paired else "<p>目前尚无满足观察期要求的成对结果。</p>"
    )
    direction = [
        (esc(row["name"]), " / ".join(key.rsplit("_", 1)[1][:-1] + " 年" for key in row["series"]),
         esc(row["first_target"] + " 至 " + row["last_target"]), str(row["shared_windows"]),
         number(row["model_rmse_bp"]), number(row["baseline_rmse_bp"]), str(row["model_better_days"]))
        for row in report.get("directional_reconstruction") or []
    ]
    direction_html = (
        '<h3 id="sovereign-drift-reconstruction">国债下一次观测的变动重建</h3>'
        '<p>复用原登记的过去五次观察平均变动，与同起点的水平不变基准比较。'
        '每个市场组只保留各期限起点日和下一观察日都一致的窗口。'
        '同日先将各期限平方误差等权平均，再按日期平均并开平方。'
        '源数据取已收取的历史版本重建，当时的逐日首发版本和收件时刻待核。</p>'
        + table(("市场组", "期限", "目标日", "共同目标日数", "模型误差（基点）", "基准误差（基点）", "模型误差较低的日期数"), direction)
    ) if direction else ""
    return (
        '<h3 id="sovereign-intervals">国债收益率未来五次观察的区间检验</h3>'
        '<p>比较同一批起点上两种 80% 区间。基准取此前 20 个已结束的五期变动的第 10 和第 90 百分位。'
        '另一种方法先按各起点之前 20 次单期变动的均方根调整尺度，再按本次波动折回基点。'
        '每五次观察检验一次，区间宽度与越界距离均以基点计。分数为区间宽度加十倍越界距离，越低越好。</p>'
        + comparison
        + table(("国债", "区间方法", "首个起点至末次结算", "不重叠区间数", "实际覆盖率", "平均宽度", "平均区间分数"), rows)
        + '<p>使用北京时间 ' + esc(instant(report["captured_at"])) + ' 已收取的历史版本重建。'
        '当年的首次公布值可能不同。多个期限常在同一天结算，样本数按期限各列。'
        '收益率变动的区间成绩不能直接折算为扣除成本后的债券收益。</p>'
        + direction_html
        + expandable("历史曲线与原件凭证", table(("原始数据", "实收（北京）", "原件 SHA-256"), [
            (link(src["url"], "中债收益率曲线" if src["id"].startswith("cn_") else
                  "美国财政部实际收益率曲线" if src["id"].startswith("tips_") else "美国财政部名义收益率曲线"),
             esc(instant(src["received_at"])), "<code>" + esc(src["sha256"]) + "</code>")
            for src in report["sources"]]))
    )


def market_rates(data):
    rows = []
    for r in data["rows"]:
        method = esc(r["method"]) + "<p>" + esc(r["availability"]) + "</p>"
        for t in r["tests"]:
            method += f'<p>{esc(t["method"])}，{t["n"]} 个检验时点。平均绝对误差 {number(t["model_mae"])}，水平不变基准 {number(t["baseline_mae"])}，单位为{esc(t["unit"])}。</p>'
        method += "<p>" + esc(r["assessment"]) + "</p>"
        observed = r.get("driver_observations", [])
        if observed:
            method += table(
                ["相关驱动", "已核数值", "观察日"],
                [
                    (
                        link(d["source_url"], d["name"]),
                        number(d["value"], " " + d["unit"]),
                        esc(d["observed_on"]),
                    )
                    for d in observed
                ],
            )
        forecast = r.get("forecast")
        proj = "资料不足或口径不适用"
        if forecast:
            proj = f'{esc(forecast["target_date"] or "下一有效观察日")}，模型 {number(forecast["model_change"]," "+forecast["unit"])}，基准 {number(forecast["baseline_change"]," "+forecast["unit"])}'
        rows.append(
            (
                r["group"],
                (
                    esc(r["name"]),
                    number(r["value"], " " + r["unit"]),
                    esc(r["observed_on"] or "待核"),
                    esc(r["quality"]),
                    words(r["drivers"]),
                    proj,
                    expandable(
                        "来源与误差",
                        method
                        + link(r["source_url"], "原始数据")
                        + " · "
                        + link(r.get("method_url"), "方法说明"),
                    ),
                ),
            )
        )
    return _section(
        "rates",
        "利率、现金与汇率",
        "<p>基点是一个百分点的百分之一。债券收益率变动有期限和信用含义，债券价格还受久期、票息和凸性影响。汇率按报价方向列示，参考中间价、日终价、银行买卖价分开核对。下一次变化与零变化基准同表比较。</p>"
        + filtered(
            "rates-results",
            "币种、期限或利率",
            [
                "观察对象",
                "最近值",
                "观察日",
                "资料状态",
                "主要驱动",
                "下一观察变化",
                "依据与检验",
            ],
            rows,
        ) + sovereign_intervals(data.get("sovereign_intervals")),
    )


def fund_source_links(row):
    docs = [row["price"], row["alternate"]] + [
        source for source in row["nav"] if source["name"] != "基金历史净值分发"
    ]
    readable = []
    for source in docs:
        if source.get("url") == "https://markets.ft.com/data/chartapi/series":
            # The captured URL accepts a JSON POST. The tearsheet opens the same London USD listing.
            url = "https://markets.ft.com/data/etfs/tearsheet/historical?s=" + row["code"] + ":LSE:USD"
            source = {**source, "url": url}
        readable.append(source)
    evidence = links(readable)
    fees = row["fee_sources"]
    if fees:
        latest = max(fees, key=lambda source: source.get("as_of", ""))
        evidence += " · " + link(latest["source_url"], "费用依据")
    return evidence


def fund_rows(data):
    rows = []
    for r in data["rows"]:
        t = r["test"]
        details = f'<p>{esc(r["drivers"])}。原目录的费用标签为 {esc(r["fee"])}；费用的定义和生效期见对应基金文件。</p>'
        if r["asset_class"] == "gold":
            details += "<p>国际定盘、当地交易所收盘和基金估值可能使用不同的时刻。日终偏离不能衡量同刻可执行的套利空间。金矿公司的股票基金还受到股票交易时段影响。</p>"
        if r["code"] == "GLD":
            details += "<p>发行人将纽约 10:30 对应的正式净值、纽约 16:15 指示价值与同刻买卖中间价分别公布。下表的同刻偏离可以与本页收盘相对正式净值偏离方向相反。</p>"
        if r.get("cash_basis_note"):
            details += "<p>" + esc(r["cash_basis_note"]) + "。</p>"
        details += f'<p>净值与有成交收盘同日配对后，历史滚动检验 {t["n"]} 次。过去 20 个连续交易日收盘相对正式净值的偏离中位数用于预测下一次偏离，'
        details += f'平均绝对误差 {fmt(t["mae"],digits=4)}，沿用当前溢价的误差 {fmt(t["base_mae"],digits=4)} 个百分点。</p>'
        if t.get("gain_interval"):
            lo, hi = t["gain_interval"]
            details += f"<p>误差改善的近似 95% 区间为 {number(lo,digits=4)} 至 {number(hi,digits=4)} 个百分点，采用五阶自相关修正。多只基金一起检验时还会受共同市场波动影响。</p>"
        for receipt in r["nav"]:
            if receipt.get("retained_from"):
                details += (
                    "<p>"
                    + esc(receipt["name"])
                    + " 本次读取失败，沿用 "
                    + instant(receipt["received_at"])
                    + " 收到的凭证。净值保留发行人的原估值日。</p>"
                )
        if r["conflicts"]:
            details += "<p>相同日期的净值来源有分歧，已从计算中剔除。</p>"
        if r["metrics"]:
            details += table(
                ["发行人指标", "数值", "各自观察日"],
                (
                    (esc(m["label"]), number(m["value"], m["unit"]), esc(m["day"]))
                    for m in r["metrics"]
                ),
            )
        for metric in r["metrics"]:
            if metric["label"] == "有效久期":
                impact = -metric["value"] * 0.50
                details += f'<p>以 {esc(metric["day"])} 的有效久期估算，收益率曲线平行上移 50 基点，价格的一阶变动约 {fmt(impact,"%",signed=True)}。反向平移的估算符号相反。此情景略去凸性、期间票息、信用利差另行变动和交易费用。</p>'
        details += fund_source_links(r)
        latest_nav = number(r["last_nav"]) + " · " + esc(r["nav_day"] or "待核")
        rows.append(
            (
                r["exposure"],
                (
                    esc(r["code"]) + " " + esc(r["name"]),
                    esc(r["exposure"]),
                    esc(r["currency"]) + " · " + esc(r["goal"]),
                    number(r["close"]),
                    esc(r["quality"]),
                    latest_nav,
                    fmt(r["premium_pct"], "%", signed=True, digits=3),
                    expandable("驱动、费用与实测", details),
                ),
            )
        )
    return _section(
        "funds",
        "逐只基金的市价、净值与折溢价",
        f"<p>目录内共有 {len(rows)} 只黄金相关、债券、现金、商品、可转债和房地产证券基金。"
        "经济敞口单独核实：金矿股票承担企业经营风险，浮息国债持有票据，上市房地产证券拥有股票风险。场内收盘与净值同日同币、收盘双源相符后才计算偏离。净值采用的定价时刻可能早于交易所收盘。前交易日净值保留原日期。</p>"
        + filtered(
            "fund-results",
            "基金代码、名称或持仓",
            [
                "证券",
                "实际敞口",
                "币种及目标日",
                "收盘",
                "核价",
                "最近已取单位净值 · 日期",
                "收盘相对同日净值偏离",
                "详细证据",
            ],
            rows,
        ),
    )


def channel_summary(row, prefix=""):
    first = (row.get("checks") or [None])[0]
    fact = ""
    if first:
        fact = f'<p>{esc(first["name"])} {number(first["value"]," "+str(first["unit"]))} · {esc(first["as_of"])}。</p>'
    return (
        '<aside class="factor-section"><h3>本次产品核验</h3><p>'
        + words(row["assessment"])
        + "</p>"
        + fact
        + f'<a href="{prefix}non-equity-research.html#product-{esc(row["id"])}">查看现金流、适用条件与原始依据 →</a></aside>'
    )


def product_rows(data):
    body = "<p>产品层按合同、净值、现金流或公告计算。活期牌价、定存到期现金、理财与基金净值、保险退保现金价值、可转债转股价值和 REITs 分配各自有适用期限。</p>"
    body += (
        '<nav aria-label="按产品选择" class="factor-links">'
        + "".join(
            '<a href="#product-' + esc(r["id"]) + '">' + esc(r["name"]) + "</a>"
            for r in data["rows"]
        )
        + "</nav>"
    )
    for r in data["rows"]:
        check_rows = list(r.get("checks") or [])
        checks = (
            table(
                ["已核事项", "实算或观察值", "适用时点", "计算与限制"],
                [
                    (
                        esc(c["name"]),
                        number(c["value"], " " + str(c["unit"])),
                        esc(c["as_of"]),
                        words(c["detail"]),
                    )
                    for c in check_rows
                ],
            )
            if check_rows
            else ""
        )
        body += (
            f'<section id="product-{esc(r["id"])}"><h3>{esc(r["name"])}</h3><p>{words(r["assessment"])}</p>'
            + checks
        )
        body += (
            expandable(
                "驱动、公式、成本和缺口",
                "<p>"
                + words(r["drivers"])
                + "。</p><p>"
                + words(r["method"])
                + "。"
                + words(r["formula"])
                + "。</p><p>适用期限 "
                + words(r["horizon"])
                + "。成本及限制 "
                + words(r["costs"])
                + "。</p><p>尚待核实 "
                + words(r["missing"])
                + "。</p>"
                + links(r["sources"]),
            )
            + "</section>"
        )
    body += "<h3>场外基金的下一次单位收益或净值变化</h3>"
    body += table(
        [
            "产品",
            "样本期",
            "检验次数",
            "模型 / 基准平均绝对误差",
            "平均误差改善的近似95%区间",
        ],
        [
            (
                esc(t["name"]),
                esc(t["start"]) + " 至 " + esc(t["end"]),
                str(t["n"]),
                number(t["mae"], digits=5)
                + " / "
                + number(t["baseline_mae"], " " + t["unit"], digits=5),
                number(t["gain_interval"][0], digits=5)
                + " 至 "
                + number(t["gain_interval"][1], " " + t["unit"], digits=5),
            )
            for t in data["trials"]
        ],
    )
    body += (
        "<p>误差改善按基准减模型计算。区间跨过零时，样本同时容许模型改善和变差。"
        + words(data["limits"])
        + "</p>"
    )
    body += table(
        ["场外基金代码", "登记时间（北京）", "目标", "预测 / 基准", "状态"],
        [
            (
                esc(r["code"]),
                instant(r["registered_at"]),
                esc(r["target"]),
                number(r["prediction"], digits=5)
                + " / "
                + number(r["baseline"], " " + r["unit"], digits=5),
                (
                    (
                        "实际 "
                        + number(r["actual"], digits=5)
                        + "，模型 / 基准误差 "
                        + number(r["error"], digits=5)
                        + " / "
                        + number(r["baseline_error"], " " + r["unit"], digits=5)
                        + "，"
                        + instant(r["settled_at"])
                        + " 收到"
                    )
                    if r["settled_at"]
                    else "待下一估值日公布"
                ),
            )
            for r in data["forward"]
        ],
    )
    return _section("products", "个人投资渠道及产品现金流", body)


def fund_result(outcome):
    if not outcome:
        return "等待同日收盘与正式净值"
    proof = outcome.get("evidence") or {}
    return (
        "实际偏离 "
        + fmt(outcome["realized_premium_pct"], "%", signed=True, digits=3)
        + "。模型 / 基准绝对误差 "
        + fmt(outcome["absolute_error_pp"], digits=3)
        + " / "
        + fmt(outcome["baseline_error_pp"], " 个百分点", digits=3)
        + " "
        + " · ".join(
            link(item["url"], item["publisher"])
            for kind in ("close", "nav")
            for item in proof.get(kind, [])
        )
    )


def gold_premium_trial(result):
    if not result or not result["dates"]:
        return ""
    # GitHub Pages success receipts for the original registrations, before the target cash opens.
    publications = {
        ("us-stock/2026-11-30.json", "57efb582e7382aab269a79e1cd67379dcd19c268db69a6a090b6f11fefdb247a"):
            ("a136c5bf91f691c7a3f7a6736125d625e60a16f7", 8167327984, "11 月 30 日 21:37:36"),
        ("a-share/2026-12-01.json", "57efb582e7382aab269a79e1cd67379dcd19c268db69a6a090b6f11fefdb247a"):
            ("a136c5bf91f691c7a3f7a6736125d625e60a16f7", 8167327984, "11 月 30 日 21:37:36"),
        ("us-stock/2026-12-02.json", "00cc915e93f717f9ffa867b1cb4da80c07c57b6f1f97f744d9b1eb2a2be0efcd"):
            ("089746cd403125489aaa8a1713815638813190de", 8219427190, "12 月 2 日 15:25:23"),
    }

    def evidence(path, digest):
        repo = "nanless/global-investment-research"
        record = publications.get(("/".join(path.split("/")[-2:]), digest))
        base = f"https://github.com/{repo}/blob/{record[0] if record else 'main'}/"
        links = link(base + path, "首发登记") + " · " + link(base + "equity/state/non_equity_funds/" + digest + ".json", "冻结输入")
        if record:
            links += "<br>" + link(f"https://api.github.com/repos/{repo}/deployments/{record[1]}/statuses",
                                    "页面发布（北京）" + record[2])
        return links
    day_rows = [
        (esc(row["target_day"]), esc("、".join(row["codes"])), str(row["registered"]), str(row["settled"]),
         fmt(row["model_mae_pp"], digits=3), fmt(row["baseline_mae_pp"], digits=3),
         "<br>".join(evidence(path, digest) for path, digest in row["receipts"]))
        for row in result["dates"]
    ]
    return (
        '<h3 id="gold-fund-premium-trial">实物黄金基金的次日收盘溢价</h3>'
        f'<p>此表独立更新，最近纳入的登记或结算回执为北京时间 {esc(datetime.fromisoformat(result["last_receipt"]).astimezone(funds.CST).strftime("%Y-%m-%d %H:%M:%S"))}。'
        f'模型取连续 {funds.WINDOW} 个交易日收盘溢价的中位数，基准沿用最近一日溢价。'
        '预测及基准值在目标常规交易时段前已登记。此处事后按登记时的基金敞口分组，金矿股票另列。'
        '两份独立来源的收盘价一致，且取得同日、同币种正式净值后，才能核对实际溢价。</p>'
        + table(("交易所当地目标日", "基金", "已登记", "已有结果", "模型绝对误差（百分点）",
                 "基准绝对误差（百分点）", "复核依据"), day_rows)
        + f'<p>同日各基金先等权平均。该日全组有结果后，每个目标日再等权计一次。'
        f'已完整核对 {result["complete_days"]} 个不同目标日，模型平均误差 '
        f'{fmt(result["model_mae_pp"], digits=3)} 个百分点，基准 {fmt(result["baseline_mae_pp"], digits=3)} 个百分点。'
        '同日产品共用黄金行情，相邻日期也可能相关。此处衡量报价偏离的误差，未模拟交易、佣金或滑点，'
        '现有结果仅供跟踪。每笔登记值、结算值和来源见下表。</p>'
    )


def trials(data):
    rows = data["rows"]
    return _section(
        "forward",
        "场内基金的收盘与净值偏离预测",
        f'<p>已在目标常规交易时段开始前登记 {len(rows)} 项，{data["settled"]} 项取得结算凭据。'
        "预测目标是下一交易日的收盘价相对当日单位净值溢价；误差按百分点计算。美股可能已有盘前报价。模型和沿用起点溢价的基准同时封存。单日多只基金的结果可能高度相关。</p>"
        + gold_premium_trial(data.get("physical_gold"))
        + table(
            [
                "证券",
                "登记时间（北京）",
                "起点",
                "目标日",
                "预测偏离",
                "基准偏离",
                "到期偏离 / 模型及基准误差",
            ],
            (
                (
                    esc(r["code"]) + " " + esc(r["name"]),
                    stamp(r["registered_at"]),
                    esc(r["base_day"]),
                    esc(r["target_day"]),
                    fmt(r["model_premium_pct"], "%", signed=True, digits=3),
                    fmt(r["baseline_premium_pct"], "%", signed=True, digits=3),
                    fund_result(r["outcome"]),
                )
                for r in rows
            ),
        ),
    )


def findings(data):
    funds_data = data["funds"]["rows"]
    matched = sum(r["premium_pct"] is not None for r in funds_data)
    tested = [r["test"] for r in funds_data if r["test"]["n"]]
    stable = sum(
        len(t["half_improvements"]) == 2 and min(t["half_improvements"]) > 0
        for t in tested
    )
    factors = [
        t
        for r in data["commodities"]["rows"]
        for f in r.get("driver_tests", [])
        for t in f["tests"]
        if t["horizon"] == 1 and t["n"]
    ]
    win = sum(t["model_brier"] < t["baseline_brier"] for t in factors)
    rate_tests = [t for r in data["rates"]["rows"] for t in r["tests"] if t.get("n")]
    better = sum(t["model_rmse"] < t["baseline_rmse"] for t in rate_tests)
    price_checks = [
        t
        for r in data["commodities"]["rows"]
        for t in r["tests"]
        if t["horizon"] == 1 and t["n"]
    ]
    positive = sum(
        bool(t["paired_interval_95"]) and t["paired_interval_95"][0] > 0
        for t in price_checks + factors
    )
    return (
        "<h2>这批数据支持怎样的判断</h2><p>"
        f"{len(funds_data)} 只场内基金中，{matched} 只取得同日市价和净值，可计算收盘相对同日净值的偏离。{len(tested)} 只有足够历史配对做滚动检验。"
        f"过去溢价中位数在前后两段都比沿用最近溢价更接近实际的有 {stable} 只。这个检验只衡量收盘相对正式净值的偏离误差。</p><p>"
        f"{len(factors)} 项单一商品驱动对下一观察的实测中，{win} 项概率误差低于自身历史上涨频率。"
        f"加入价格和期限结构模型后，{len(price_checks)+len(factors)} 项比较中，改善幅度的近似 95% 区间下界为正的有 {positive} 项。"
        f"{len(rate_tests)} 项利率和汇率历史试算中，{better} 项的均方根误差低于维持原值。"
        "同市场、同日期的数据彼此相关，单个模型的微小领先尚需以后独立检验。</p>"
    )


def credit_spreads(data):
    rows = []
    for row in data["rows"]:
        test = row.get("test")
        evidence = link(row["source_url"], "来源") + " " + esc(row["method"])
        if test:
            evidence += f'<p>历史起点 {test["n"]} 个。模型 / 沿用原值的平均绝对误差为 {number(test["mae"])} / {number(test["baseline_mae"])} 个基点。改善的近似 95% 区间为 {band(test["gain_interval"])}。</p>'
        rows.append(
            (
                esc(row["name"]),
                esc(row["observed_on"] or "待核"),
                number(row["value"], " " + row["unit"]),
                esc(row["assessment"]),
                expandable("口径及历史误差", evidence),
            )
        )
    monthly = data["us_monthly_tests"]
    monthly_html = table(
        ["美国月度序列", "历史起点", "模型 / 维持原值平均绝对误差（基点）"],
        [
            (
                esc(x["name"]),
                str(x["n"]),
                number(x["mae"]) + " / " + number(x["baseline_mae"]),
            )
            for x in monthly
        ],
    )
    trials = data["forward"]
    ledger = table(
        ["期限", "登记时间（北京）", "起点日", "预测 / 基准（基点）", "结算"],
        [
            (
                esc(r["id"]),
                instant(r["registered_at"]),
                esc(r["origin"]),
                number(r["prediction"]) + " / " + number(r["baseline"]),
                number(r.get("actual"), " 基点") if r["settled_at"] else "待下一估值日",
            )
            for r in trials
        ],
    )
    return _section(
        "credit",
        "借款人承担多少信用利差",
        "<p>同样期限的信用债和国债收益率之差反映市场为信用和流动性等风险要求的额外补偿。美国基金的期权调整利差与中国两条到期收益率曲线之差分别展示。</p>"
        + table(["曲线或组合", "观察日", "数值", "解释", "证据"], rows)
        + "<p>"
        + words(data["limits"])
        + "</p>"
        + expandable("美国月度信用指标的修订历史回算", monthly_html)
        + expandable("核对信用利差的次估值日登记", ledger),
    )


def market_benchmarks(data, trials):
    rows = []
    for r in data["rows"]:
        hist = table(
            ["期限", "有效起点", "模型 / 基准均方根误差（对数基点）"],
            [
                (
                    str(t["horizon"]),
                    str(t["n"]),
                    number(t["model_rmse"]) + " / " + number(t["baseline_rmse"]),
                )
                for t in r["tests"]
            ],
        )
        forecast = r.get("forecast")
        temporal = (
            (
                esc(forecast["target_date"])
                + " 预测 "
                + number(forecast["model_change"])
                + " 对数基点，基准 "
                + number(forecast["baseline_change"])
            )
            if forecast
            else "待下一观察"
        )
        rows.append(
            (
                esc(r["name"]) + " " + esc(r["code"]),
                number(r["value"]) + " 点 · " + esc(r["observed_on"]),
                fmt(r["daily_change_pct"], "%", signed=True, digits=3),
                esc(r["method"]),
                temporal,
                expandable(
                    "原始资料与历史误差",
                    link(r["source_url"], "中证行情")
                    + " · "
                    + link(r["method_url"], "编制方案")
                    + hist,
                ),
            )
        )
    cmp = data["comparison"]
    archive = table(
        ["对象", "目标日", "首份后续观察"],
        [
            (
                esc(r["name"]),
                esc(r["forecast"]["target_date"]),
                (
                    esc(r["settlement"]["status"])
                    + " "
                    + number(r["settlement"].get("actual_change"))
                    if r["settlement"]
                    else "待官方公布"
                ),
            )
            for r in trials["rows"]
        ],
    )
    return _section(
        "benchmarks",
        "境内 REITs 与可转债指数",
        "<p>"
        + esc(cmp["interpretation"])
        + "</p>"
        + table(
            ["指数", "收盘及日期", "较上次变化", "指数怎样计算", "下一观察", "复核"],
            rows,
        )
        + expandable("查看指数首发记录", archive),
    )


def rate_forecasts(result):
    rows = result["rows"]
    full = result["by_window"]["full_session"]
    partial = result["by_window"]["nowcast"]
    intro = (
        '<h3 id="rate-target-day-scores">利率和汇率按目标日比较</h3>'
        f'<p>目标交易日开始前登记 {full["registered"]} 项，已计分 {full["scored"]} 项，'
        f'覆盖 {full["scored_target_days"]} 个日期。盘中估计登记 {partial["registered"]} 项，'
        f'已计分 {partial["scored"]} 项，覆盖 {partial["scored_target_days"]} 个日期。'
        '同一市场多个期限可能共同受当天消息影响。表中每组日期只出现一行，'
        '美国名义和实际利率分列，同日仍是同一个美国交易日。'
        '这些结果用于描述当日误差。后续检验继续与水平不变基准比较。</p>'
    )
    labels = {"full_session": "完整交易日前瞻", "nowcast": "盘中估计"}
    score_table = table(
        ("目标日", "市场组", "登记窗口", "登记 / 已计分", "待结算", "结算后未计分", "模型误差", "水平不变误差", "单位"),
        [
            (esc(row["target_date"]), esc(row["market"]), labels[row["window"]],
             f'{row["registered"]} / {row["scored"]}', str(row["pending"]), str(row["excluded"]),
             number(row["model_rmse"]), number(row["baseline_rmse"]), esc(row["unit"]))
            for row in result["score_by_target_day"]
        ],
    )
    return intro + score_table + '<h3>逐项登记与首份后续观测</h3>' + table(
        [
            "观察项",
            "登记时刻（北京）",
            "目标日及观察窗口",
            "预测 / 基准变动",
            "首份后续观测",
        ],
        [
            (
                esc(r["name"]),
                instant(r["registered_at"]),
                esc(r["forecast"]["target_date"])
                + " · "
                + esc(r["forecast_window"]["label"]),
                number(r["forecast"]["model_change"])
                + " / "
                + number(r["forecast"]["baseline_change"], " " + r["forecast"]["unit"]),
                (
                    "等候后续公布"
                    if not r["settlement"]
                    else esc(r["settlement"]["status"])
                    + " "
                    + (
                        number(
                            r["settlement"]["actual_change"],
                            " " + r["forecast"]["unit"],
                        )
                        if r["settlement"]["actual_change"] is not None
                        else esc(r["settlement"].get("reason", ""))
                    )
                    + " "
                    + link(r["settlement"]["source_url"], "结算依据")
                ),
            )
            for r in rows
        ],
    )


def _cash_amount(value, places=2):
    return f"{Decimal(value):,.{places}f}"


def _document_row(source, stage, detail, page):
    return (
        stage, esc(source["disclosed_date"]), instant(source["received_at"]),
        detail, link(f'{source["url"]}#page={page}', "原始披露"),
    )


def _convertible_history(case):
    sources = {item["id"]: item for item in case["sources"]}
    view = []
    if source := sources.get("conversion-revision"):
        fields = source["facts"]
        view.append(_document_row(source, "转股价修订",
            f'{esc(fields["effective_date"])} 起每股由 {_cash_amount(fields["old_price_cny"])} 调整为 '
            f'{_cash_amount(fields["new_price_cny"])} 元。', 1))
    if source := sources.get("call-decision"):
        view.append(_document_row(source, "决定提前赎回", "本份决定未披露执行日程和单张金额。", 1))
    if source := sources.get("call-terms"):
        fields = source["facts"]
        tax_source = link(f'{source["url"]}#page=3', "个人利息代扣依据")
        net_source = link(f'{source["url"]}#page=4', "公告净额")
        view.append(_document_row(source, "执行条款",
            f'最后交易 {esc(fields["last_trade_date"])}，自 {esc(fields["trade_suspend_date"])} 停止交易。'
            f'最后转股 {esc(fields["last_conversion_date"])}，'
            f'赎回登记 {esc(fields["record_date"])}，计划付款 {esc(fields["scheduled_payment_date"])}。'
            f'税前 {_cash_amount(fields["gross_cny_per_bond"], 4)} 元/张，'
            f'按公告适用个人代扣口径为 {_cash_amount(fields["individual_net_cny_per_bond_in_notice"], 4)} 元/张。'
            + tax_source + " · " + net_source, 1))
    if source := sources.get("completion"):
        fields = source["facts"]
        view.append(_document_row(source, "发行人披露兑付",
            f'{esc(fields["payment_date"])} 付款，{fields["redeemed_bonds"]:,} 张，'
            f'含息总额 {_cash_amount(fields["reported_gross_cash_total_cny"])} 元。', 1))
    heading = '<h3 id="convertible-call-example">旗滨转债 113047 的转股、交易与赎回</h3>'
    boundaries = (
        '<p>仅当时登记在册的剩余债券适用强赎条款。实际兑付为发行人披露的总额，券商个人到账和费用待核。'
    )
    if "completion" not in sources:
        boundaries += '当前资料尚缺实际兑付结果。'
    elif "call-terms" in sources and "annual-confirmation" in sources:
        result = sources["completion"]
        original = link(f'{result["url"]}#page=3', "兑付结果正文")
        annual = link(f'{sources["annual-confirmation"]["url"]}#page=95', "年报")
        boundaries += (
            f'{original} 将停止交易写为 {esc(result["facts"]["conflicting_trade_suspend_date"])}。'
            f'{annual} 支持执行公告日程。'
        )
    return heading + table(("阶段", "公告日", "项目收件（北京时间）", "已核口径", "来源"), view) + boundaries + "</p>"


def _reit_history(case):
    sources = {source["id"]: source for source in case["sources"]}
    rows = {row["id"]: row for row in case["records"]}
    heading = '<h3 id="reit-distributable-example">中金联东科创 REIT 508003 的可供分配金额</h3>'
    first = rows.get("initial-2025")
    actual = rows.get("actual-2025")
    view = []
    for row, label, page in ((first, "首发测算", 320), (actual, "年报实际", 9)):
        if row:
            details = (
                f'{esc(row["period_start"])} 至 {esc(row["period_end"])}，'
                f'{_cash_amount(row["amount_cny"])} 元，{row["fund_units"]:,} 份。'
            )
            view.append(_document_row(sources[row["source_id"]], label, details, page))
    metrics = reit_distributable_history.compare(first, actual) if first and actual else None
    if metrics:
        annual = sources[actual["source_id"]]
        note = (
            f'同一公历年、人民币和份额口径下，每份首发测算约 {_cash_amount(metrics["estimate_cny_per_unit"], 5)} 元，'
            f'年报实际约 {_cash_amount(metrics["actual_cny_per_unit"], 5)} 元，'
            f'金额相差 {_cash_amount(metrics["amount_gap_cny"])} 元，完成度 {esc(metrics["completion_pct"])}%。'
            + link(f'{annual["url"]}#page=10', "年报对照") + '。'
        )
    else:
        note = '同期间、币种或份额口径的估算和实际资料尚待核，完成度留空。'
    paid = rows.get("paid-calendar-2025")
    prior = rows.get("paid-from-2024")
    if paid and prior:
        annual = sources[paid["source_id"]]
        note += (
            f'年内实际分配 {_cash_amount(paid["amount_cny"])} 元，其中来自上期的现金 '
            f'{_cash_amount(prior["amount_cny"])} 元。份额持有人实收和费用待核。'
            + link(f'{annual["url"]}#page=28', "实际分配注释") + '。'
        )
    paid_from_period, remaining = rows.get("paid-from-2025"), rows.get("remaining-2025")
    if paid_from_period and remaining:
        note += (
            f'2025 年产生的可供分配金额中，报告年度已分配 {_cash_amount(paid_from_period["amount_cny"])} 元，'
            f'期末尚余 {_cash_amount(remaining["amount_cny"])} 元。'
        )
    first_2024, actual_2024 = rows.get("initial-2024"), rows.get("actual-2024")
    if first_2024 and actual_2024 and first_2024["period_start"] != actual_2024["period_start"]:
        note += '2024 年的估算设定与实际存续起点不同，完成度留空。'
    return heading + table(("口径", "公告日", "项目收件（北京时间）", "期间、金额与份额", "来源"), view) + '<p>' + note + '</p>'


def historical_product_cases(histories):
    body = (
        '<p>公告日、条款日期或收益期间，以及项目收到原件的时间分别列示。'
        '这些原件在相关期间结束后补收，研究资格为历史复核，项目事前检验不计分。</p>'
    )
    if case := histories.get("convertible"):
        body += _convertible_history(case)
    if case := histories.get("reit"):
        body += _reit_history(case)
    return _section("historical-product-cashflow", "产品条款与现金流案例", body)



def registered_comparison(report):
    windows = {
        "full_session": "完整交易日", "full_period": "完整观察期", "nowcast": "盘中估计",
        "before_venue_open": "常规开市前登记", "next_valuation": "下一估值日",
        "intraday": "盘中估计", "partial_month": "目标月份已开始", "delayed_publication": "滞后公布",
    }
    metrics = {"rmse": "均方根误差", "absolute": "平均绝对误差", "brier": "布里尔分数"}
    names = {"a-share": "境内场内基金", "us-stock": "美国上市基金"}
    full, partial, pending = [], [], []
    for group in report["summary"]:
        name = names.get(group["group"], group["group"])
        window = windows[group["window"]]
        if group["pending"]:
            pending.append((esc(name), window, str(group["pending"])))
        for day in group["score_by_target_day"]:
            cells = (esc(name), window, esc(day["day"]), str(day["n"]),
                     metrics[group["metric"]], esc(group["unit"]),
                     number(day["candidate"], digits=5), number(day["baseline"], digits=5))
            if group["full_window_scored"]:
                full.append(cells)
            else:
                partial.append(cells)
    headings = ("对象", "登记窗口", "目标日", "同日记录数", "误差指标", "单位", "模型", "原定基准")
    settled = sum(g["settled"] for g in report["summary"])
    waiting = sum(g["pending"] for g in report["summary"])
    body = (
        f'<p>固定样本为 2026 年 12 月 2 日晚班。六份账本共登记 {report["row_count"]} 项，'
        f'{settled} 项有终值，{waiting} 项待结算。每项沿用首发时写下的模型、目标和基准。'
        '每行只含一个目标日，该日各笔等权计算。误差越低越好。</p>'
        '<h3>完整窗口及下一估值日</h3><p>各个已有结果的组都只有一个目标日。多个期限或基金可能共同受当天行情影响。'
        '美国上市基金在常规开市前登记，当时可能已有盘前交易。</p>' + table(headings, full)
        + '<h3>盘中估计</h3><p>外汇参考记录已在窗口内登记。商品的 64 项盘中记录计入盘中核对，完整窗口成绩仍待终值。</p>'
        + table(headings, partial)
        + expandable("尚待结算的登记", table(("对象", "登记窗口", "待结项数"), pending))
        + '<p>不同误差单位和窗口分别观察。单个目标日不能检验跨期稳定性，预测误差也不能直接折算为投资收益。'
        + link("https://github.com/nanless/global-investment-research/tree/4aceaacfe06f98be67746c009e20c42a969583c6/research/model-audits/registered-non-equity-2026-12-02",
               "逐组原表与回放方法") + '</p>'
    )
    return _section("registered-comparison", "六份非股前瞻账本与原定基准", body)


def sovereign_experiment_section(result):
    metrics = result["statistics"]
    methods = ("unchanged", "five_changes", "curve_slope")
    body = (
        '<p>同日起点登记 2 年、10 年和 30 年三个期限，共用下一次正式观察作为目标。'
        '表内误差在三份正式终值齐备后按日期等权计算，单位为基点。'
        '新闻增量仍缺已核的事前预期及期限暴露配对。</p>'
        + table(("目标日", "状态", "水平不变误差", "过去五次均值误差", "期限斜率误差"), (
            (esc(row["target_date"]), esc(row["status"]),
             *(number(row.get("mean_error_bp", {}).get(method), digits=5) for method in methods))
            for row in result["dates"]
        ))
        + f'<p>纳入统计 {metrics["complete_days"]} 个完整目标日。'
        + f'{esc(metrics["status"])}。试验用于收益率误差比较。</p>'
        + '<p>' + link(
            "https://github.com/nanless/global-investment-research/tree/main/research/model-audits/cn-sovereign-forward-v1",
            "登记原件与统计方案",
        ) + '</p>'
    )
    return _section("sovereign-experiment", "中国国债三期限前瞻对照", body)


def render(data, *, historical=False):
    c, r, p, fwd = data["commodities"], data["rates"], data["products"], data["funds"]
    histories = data.get("product_histories")
    history_link = [("historical-product-cashflow", "历史产品案例")] if histories else []
    experiment = data.get("sovereign_experiment")
    experiment_link = [("sovereign-experiment", "国债前瞻对照")] if experiment else []
    heading = "h2" if historical else "h1"
    text = f'<article class="factor-page"><{heading}>非股票资产评价与预测</{heading}>'
    text += (
        "<p>盘中报价、交易所结算、参考汇率、基金净值和合同现金流的发布时间不同。下列各项都保留自己的观察日，"
        "也列出哪些判断已有历史误差、哪些还要等到期验证。</p>"
    )
    text += (
        '<nav class="factor-links" aria-label="非股票研究栏目">'
        + "".join(
            f'<a class="btn btn-sm" href="#{i}">{label}</a>'
            for i, label in [
                ("intraday", "盘中报价"),
                ("commodities", "黄金与商品"),
                ("rates", "利率与汇率"),
                ("credit", "信用利差"),
                ("benchmarks", "REITs 与转债"),
                ("funds", "逐只基金"),
                ("channel-regulations", "制度与税费新规"),
                ("products", "个人投资产品"),
                *history_link,
                ("forward", "事前登记"),
                ("registered-comparison", "六账本固定样本"),
                *experiment_link,
            ]
        )
        + "</nav>"
    )
    text += table(
        ["资料", "本次取数完成（北京时间）", "覆盖"],
        [
            (name, stamp(v["captured_at"]), str(len(v["rows"])) + " 项")
            for name, v in (
                ("商品价格序列", c),
                ("利率和汇率观察", r),
                ("场内基金", fwd),
                ("个人渠道和打新", p),
                ("信用利差", data["credit"]),
                ("REITs 与转债基准", data["benchmarks"]),
            )
        ],
    )
    snapshot = data["gold_current"]
    if (
        snapshot.get("new_buy_allowed") is False
        or snapshot.get("tier_code") == "Tier 0"
    ):
        text += f'<p>黄金 {esc(snapshot["edition_id"])} 的行动为红灯。盘中报价和模型结果只用于观察。</p>'
    text += "<p>门户对比特币的配置为 0%，仅观察其流动性指标。</p>" + findings(data)
    return (
        text
        + live(data)
        + market_commodities(c)
        + market_rates(r)
        + rate_forecasts(data["rates_forward"])
        + credit_spreads(data["credit"])
        + market_benchmarks(data["benchmarks"], data["benchmark_forecasts"])
        + fund_rows(fwd)
        + cross_market_factors.render_channel_regulatory_matrix()
        + product_rows(p)
        + (historical_product_cases(histories) if histories else "")
        + trials(data["forward"])
        + registered_comparison(data["registered_comparison"])
        + (sovereign_experiment_section(experiment) if experiment else "")
        + "</article>"
    )
