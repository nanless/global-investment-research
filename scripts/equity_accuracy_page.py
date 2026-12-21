"""Reader view of actual calls, point-in-time evidence and retrospective direction tests."""

from __future__ import annotations

import json

if __package__:
    from . import accuracy_table_assets
    from . import edition_research, equity_challenger_page, equity_factor_sources_page
    from . import (
        equity_breadth_trial,
        equity_stock_accuracy,
        equity_valuation_check,
        market_accuracy_audit,
        published_equity_accuracy,
        equity_forward_trial,
    )
    from .equity_research_page import (
        MARKETS,
        esc,
        fmt,
        link,
        stamp,
        table,
        _filters,
        _section,
    )
else:
    import accuracy_table_assets
    import edition_research, equity_challenger_page, equity_factor_sources_page
    import equity_breadth_trial, equity_stock_accuracy, equity_valuation_check, market_accuracy_audit, published_equity_accuracy, equity_forward_trial
    from equity_research_page import (
        MARKETS,
        esc,
        fmt,
        link,
        stamp,
        table,
        _filters,
        _section,
    )

TARGETS = {
    "absolute": "上涨",
    "excess": "跑赢本地宽基",
    "market": "跑赢本地宽基",
    "sector": "跑赢当前归属行业",
}
GROUPS = {"market_index": "大盘指数", "broad_sector": "宽行业", "shenwan": "申万一级"}


def pct(v):
    return fmt(v, "%")


def market(id_):
    return MARKETS[id_.replace("_", "-")]


def searchable_table(identifier, title, headings, items):
    return _filters(title, identifier) + accuracy_table_assets.render_table(identifier, headings, items)


def prices(root):
    snapshot = equity_valuation_check.read_snapshot(root)
    rows = equity_valuation_check.reviewed_rows(root, snapshot)
    verified = sum(r["price_status"] == "双源相符" for r in rows)
    documented = sum(bool(r["valuation_evidence_dates"]) for r in rows)
    bases = sum(r["fiscal_pe"] is not None for r in rows)
    documents = sum(bool(r["annual_eps"]) for r in rows)
    same = sum(r["archive_status"] == "同日相符" for r in rows)
    intro = (
        f'<p>北京时间 {stamp(snapshot["captured_at"])} 取得数据。{len(rows)} 只证券中有 {verified} 只的腾讯报价与雅虎财经'
        f"本地交易日收盘价相符。另按原报告自己的交易日比对，{same} 只与第二报价渠道相符。两家报价渠道可能使用同一上游。</p>"
        f"<p>既有记录中，有 {documented} 只股票的估值注明了带日期的来源。本轮另取得 {documents} 只的年度稀释每股收益，并复算了 {bases} 只的"
        "静态市盈率，分母为同币种、最近核实完整年度的稀释每股收益。非正盈利、缺原件或未解决拆股单列。"
        "滚动市盈率用最近四季，盈利预测用将来期间，三种口径不能互换。年度市盈率衡量已报盈利的价格，不回答股价将涨多少。</p>"
    )
    items = []
    for r in rows:
        basis = r["annual_eps"]
        source = (
            link(basis["source_url"], fmt(basis["value"], digits=3))
            + " · "
            + esc(basis["period_end"])
            if basis
            else esc(r.get("filing_issue", "待核年报"))
        )
        if basis and basis.get("fx_date"):
            source += (
                "<br>"
                + esc(basis["original_currency"])
                + " "
                + fmt(basis["original_value"], digits=3)
                + " × "
                + link(basis["fx_url"], fmt(basis["fx_rate"], digits=6))
                + "（"
                + esc(basis["fx_date"])
                + "）"
            )
        if basis:
            source += "<br>披露 " + esc(basis["filed"])
        if basis and basis.get("amendment_url"):
            source += " · " + link(basis["amendment_url"], "年报修订说明")
        if basis and basis.get("support_url"):
            source += " · " + link(basis["support_url"], "股份口径附注")
        if r.get("share_adjustment"):
            adj = r["share_adjustment"]
            source += (
                "<br>"
                + link(adj["source_url"], "公司行动公告")
                + " · "
                + esc(r["pe_status"])
            )
            if adj["can_adjust"]:
                source += " · 同股数每股约 " + fmt(
                    adj["adjusted_diluted_eps"], digits=4
                )
        p = (
            link(r["tencent_url"], fmt((r["tencent"] or {}).get("close")))
            + " / "
            + link(r["yahoo_url"], fmt(r["yahoo_closes"].get(r["goal"])))
        )
        items.append(
            (
                r["market"],
                (
                    esc(r["name"]) + " " + esc(r["code"]),
                    market(r["market"]),
                    esc(r["currency"]),
                    esc(r["goal"]),
                    p,
                    esc(r["price_status"]),
                    fmt(r["archive_close"]) + " · " + esc(r["archive_date"]),
                    esc(r["archive_status"]),
                    source,
                    (
                        ("约 " if r["pe_status"] == "按股本调整估算" else "")
                        + fmt(r["fiscal_pe"], " 倍")
                        if r["fiscal_pe"] is not None
                        else esc(r["pe_status"])
                    ),
                ),
            )
        )
    return _section(
        "price-check",
        "当前的收盘和估值能核到什么程度",
        intro
        + searchable_table(
            "checked-prices",
            "公司或代码",
            [
                "证券",
                "市场",
                "币种",
                "当地交易日",
                "腾讯 / 雅虎",
                "当日核对",
                "原稿同期行情底表",
                "按原交易日核对",
                "年度稀释每股收益及期末",
                "当前静态市盈率",
            ],
            items,
        ),
    )


def latest_market(quotes):
    items = []
    for r in quotes["rows"]:
        readings = r["checked"]
        if r["status"] == "match" and len(readings) == 2:
            prev, now = sorted(readings, key=lambda v: v["date"])
            move = 100 * (now["source_close"] / prev["source_close"] - 1)
            cells = (
                link(r["source_url"], r["name"] + " " + r["code"]),
                market(r["market"]),
                GROUPS.get(r["group"], "本地宽基"),
                esc(prev["date"]),
                fmt(prev["source_close"]),
                esc(now["date"]),
                fmt(now["source_close"]),
                fmt(move, "%", signed=True),
            )
        else:
            cells = (
                link(r["source_url"], r["name"] + " " + r["code"]),
                market(r["market"]),
                GROUPS.get(r["group"], "本地宽基"),
                "待核",
                "—",
                "待核",
                "—",
                "待核",
            )
        items.append((r["market"], cells))
    return _section(
        "latest-markets",
        "大盘上涨时，各行业涨跌多少",
        "<p>按各地最近两个可核收盘复算。美国宽行业用基金发行人公布的单位净值，美国现金指数另列。A 股的中证与申万分类覆盖范围各异。</p>"
        + searchable_table(
            "latest-markets-table",
            "指数或行业",
            [
                "对象",
                "市场",
                "分类",
                "上个交易日",
                "前值",
                "最近交易日",
                "收盘或净值",
                "单日涨跌",
            ],
            items,
        ),
    )


def market_tests(report, quotes):
    rows = report["rows"]
    signals = [
        r
        for r in rows
        if r.get("holm_p") is not None and r["holm_p"] < 0.05 and r["advantage_pp"] > 0
    ]
    intro = (
        f"<p>共 {len(rows)} 项。大盘使用各指数自身收益，行业分别检验上涨和跑赢当地宽基。中证宽行业与申万细行业采用各自分类。"
        "每个预测只用当时已到期的历史标签，训练至少 60 个标签；按过去 20 日强弱估计条件概率，并与同一段历史的无条件频率比较。"
        "平盘归入未上涨，预测概率恰为 50% 时，大盘及行业检验归入未上涨或未跑赢。这里的命中率和平均概率误差衡量不同问题。</p>"
        f"<p>按全部比较一起校正后，有 {len(signals)} 项在 5% 水平显示方向命中优势。样本不足或模型和基准很少分歧时，"
        "单个较高的命中率很难说明模型有用。表中“优势”是模型命中率减基准命中率，单位为百分点。</p>"
    )

    second = quotes["index_second_sources"]
    origin_count = sum(r["replayed_origins"] for r in second)
    changed = sum(r["changed_origin_outcomes_or_predictions"] for r in second)
    intro += (
        f'<p>再次获取最近两个交易日的 {len(quotes["rows"])} 条指数和行业序列。另用第二渠道核实四只指数，'
        f'{sum(r["expected_sessions"] for r in second)} 个收盘中 {sum(r["matches_at_two_decimals"] for r in second)} 个精确到小数点后两位一致。'
        f"替换数据源重算 {origin_count} 个预测起点，改变结果或信号 {changed} 个。</p>"
    )

    def cells(r):
        return (
            esc(r["name"] + " " + r["code"]),
            market(r["market"]),
            GROUPS[r["group"]],
            str(r["horizon"]) + " 日",
            TARGETS[r["target"]],
            str(r["n"]),
            pct(r["hit_rate_pct"]),
            pct(r["baseline_hit_rate_pct"]),
            fmt(r["advantage_pp"], signed=True),
            fmt(r["brier"], digits=4) + " / " + fmt(r["baseline_brier"], digits=4),
            esc(r["evidence"]),
            esc(r["start"] or "—") + " 至 " + esc(r["end"] or "—"),
        )

    return _section(
        "market-accuracy",
        "大盘与行业的方向命中率",
        intro
        + searchable_table(
            "market-tests",
            "指数、行业、期限或目标",
            [
                "对象",
                "市场",
                "分类",
                "期限",
                "目标",
                "测试时点",
                "命中率",
                "基准命中率",
                "优势",
                "概率误差 / 基准",
                "证据",
                "测试期间",
            ],
            ((r["market"], cells(r)) for r in rows),
        ),
    )


def stock_tests(report):
    groups = report["groups"]
    ok = [r for r in groups if r["skill_pct"] is not None]
    better = sum(r["skill_pct"] > 0 for r in ok)
    local = report.get("market_closes", {})
    dates = "、".join(f"{name} {esc(local[market])}" for market, name in (
        ("a-share", "A 股"), ("hk-stock", "港股"), ("us-stock", "美股")) if market in local)
    dates = dates or esc(report["through"])
    info = (
        f'<p>以截至 {dates} 的行情回看本期 {len(report["stocks"])} 只证券，分别检验未来 1、5、20 个当地交易日'
        "上涨、跑赢大盘、跑赢当前归属行业的概率。先按股票计算同一预测时点的损失，再按日期平均。"
        "同一天的几百只股票受到共同消息影响，只计一个市场测试时点。概率误差是预测概率与实际 0 或 1 的平方差，越低越好。</p>"
        f"<p>在有结果的 {len(ok)} 组市场、期限、目标组合中，{better} 组的概率误差低于同股历史频率基准。"
        "股票池按今天的名单回看，退市和池外股票缺席。行业归属按实际登记日期另记；尚无足够的历史归属时，"
        "只能把相对行业结果读作事后研究。分红、拆股和两家报价渠道的调整方法也会影响结果。</p>"
    )
    one = [r for r in groups if r["horizon"] == 1 and r["target"] == "absolute"]
    info += table(
        [
            "市场",
            "1日独立时点",
            "模型方向命中",
            "基准方向命中",
            "概率误差改进",
            "另一来源改进",
        ],
        (
            (
                market(r["market"]),
                str(r["n_test"]),
                pct(r["hit_pct"]),
                pct(r["baseline_hit_pct"]),
                fmt(r["skill_pct"], "%", signed=True),
                fmt(r["alternate_skill_pct"], "%", signed=True),
            )
            for r in one
        ),
    )

    def detail(r):
        tests = r["tests"]
        sub = table(
            [
                "期限",
                "目标",
                "测试时点",
                "模型命中",
                "基准命中",
                "概率误差",
                "基准误差",
                "另一来源误差改进",
                "起止日",
            ],
            (
                (
                    str(v["horizon"]) + " 日",
                    TARGETS[v["target"]],
                    str(v["n_test"]),
                    pct(v["hit_pct"]),
                    pct(v["baseline_hit_pct"]),
                    fmt(v["brier"], digits=4),
                    fmt(v["baseline_brier"], digits=4),
                    fmt(v["alternate_skill_pct"], "%", signed=True),
                    (
                        (esc(v["start"]) + " 至 " + esc(v["end"]))
                        if v.get("start")
                        else "样本不足"
                    ),
                )
                for v in tests
            ),
        )
        return "<details><summary>查看各期限和基准</summary>" + sub + "</details>"

    def cells(r):
        d = next(
            v for v in r["tests"] if v["horizon"] == 1 and v["target"] == "absolute"
        )
        return (
            link(r["source_url"], r["name"] + " " + r["code"]),
            market(r["market"]),
            esc(r["sector"] or "待核"),
            str(r["history_n"]),
            str(d["n_test"]),
            pct(d["hit_pct"]),
            pct(d["baseline_hit_pct"]),
            detail(r),
        )

    info += searchable_table(
        "stock-tests",
        "公司、代码或行业",
        [
            "证券",
            "市场",
            "当前行业",
            "价格观察数",
            "1日测试时点",
            "1日命中",
            "1日基准",
            "该股全部检验",
        ],
        ((r["market"], cells(r)) for r in report["stocks"]),
    )
    return _section("stock-accuracy", "逐只股票的检验", info)


def breadth(rows):
    intro = (
        "<p>另试一条次日方向规则。按同市场其他样本股当天上涨家数是否过半，再按该股近 20 日是否跑赢当地宽基，组成四组。"
        "每组只用此前已到期的涨跌估计新概率，样本少时向该股历史频率收缩。剔除该股自身，至少有 30 只其他股票可观察才测试。"
        "下面三种方法在每行使用完全相同的交易日和标的，均按日期等权。雅虎的价格序列独立重新训练，覆盖日期可以不同。</p>"
    )
    body = table(
        [
            "市场",
            "行情",
            "独立日期",
            "历史频率误差",
            "个股趋势误差",
            "宽度及相对强弱误差",
            "新规则方向命中",
            "基准方向命中",
            "前半 / 后半误差改进",
        ],
        (
            (
                market(r["market"]),
                esc(r["source"]),
                str(r["n"]),
                fmt(r["mean"][0], digits=5),
                fmt(r["mean"][1], digits=5),
                fmt(r["mean"][2], digits=5),
                pct(r["mean"][5] * 100),
                pct(r["mean"][3] * 100),
                " / ".join(
                    fmt(v[0] - v[2], digits=5, signed=True)
                    for v in (r["first"], r["last"])
                ),
            )
            for r in rows
            if r["n"]
        ),
    )
    return _section(
        "breadth-test",
        "加入上涨家数能提高个股预测吗",
        intro
        + body
        + "<p>误差越小越好，改进为正表示新规则优于历史频率。这项检验沿用今天的股票池；结果属于历史研究。</p>",
    )


def quotation(value):
    # The source URLs retain the original Markdown and line numbers.
    return (
        value.replace("**", "").replace("`", "").replace("<br>", " ").removeprefix("- ")
        .translate(str.maketrans("", "", "🟢🔵🟡🔴"))
    )


_HISTORICAL_GROUP_LABELS = {
    "底座": "当时 A 组",
    "未来主攻": "当时 B 组",
    "分歧观察": "当时 C 组",
    "高危回避": "当时 D 组",
}


def case_result(case):
    r = case["result"]
    if "actual_pct" in r:
        return f'原记 {pct(r["reported_pct"])}，实收 {fmt(r["previous_close"])} → {fmt(r["close"])} 美元，实变 {fmt(r["actual_pct"], "%", signed=True, digits=4)}'
    if "actual_close" in r:
        return f'原记 {fmt(r["reported_close"])}，核得 {fmt(r["actual_close"])} 美元'
    if "placing_price" in r:
        return f'配售 {fmt(r["placing_price"])}，日低 {fmt(r["low"])}，收 {fmt(r["close"])} 港元'
    if "dividend_gap_filled_pct" in r:
        return f'除净参考 {fmt(r["reference"])}，日低 {fmt(r["low"])}，收 {fmt(r["close"])} 港元，填息 {pct(r["dividend_gap_filled_pct"])}'
    if "reported_cny_100m" in r:
        return f'预期 {fmt(r["quoted_estimate_cny_100m"])} 亿元，披露 {fmt(r["reported_cny_100m"])} 亿元，差 {fmt(r["actual_minus_estimate_pct"], "%", signed=True)}'
    names = {
        "000993": "中证信息技术",
        "000985": "中证全指",
        "00011.01": "恒综能源",
        "00011.00": "恒生综合",
        "00011.08": "恒综金融",
        "00011.10": "恒综资讯科技",
        "00011.02": "恒综原材料",
    }
    return "，".join(
        esc(names.get(k, k)) + " " + fmt(v["change_pct"], "%", signed=True)
        for k, v in r.items()
        if isinstance(v, dict) and "change_pct" in v
    )


def claims(report, quote_check):
    s, f = report["scorecard_summary"], report["focus_summary"]
    intro = (
        f'<p>固定历史样本截至北京时间 {stamp(report["as_of"])}。<a href="scorecard.html#publication-timing">查看当期滚动复核</a>。记分卡 {s["total"]} 条中 {s["due"]} 条到达原文节点，{s["pending"]} 条尚待验证。已到期的记录中，'
        f'{s["before_first_component"]} 条可以证明在首个核验事项之前公开，{s["partly_elapsed"]} 条公开时已有部分事项发生，'
        f'{s["after_deadline"]} 条最早可核的公开凭证在验真节点之后。公开时刻按成功部署时间换算为北京时间。</p>'
        f'<p>当时的复盘共计分 {s["editorial_scored"]} 笔，其中全兑现 {s["full"]} 笔，部分兑现 {s["partial"]} 笔。'
        f'合并两类得到 {pct(s["editorial_including_partial_pct"])}，当中还包含交易纪律和条件事件。'
        "逐日股价方向的命中率须另行登记和检验。</p>"
    )
    intro += table(
        ["市场", "对象", "原判断及最早可核公开时间（北京）", "核对结果", "解释及依据"],
        (
            (
                market(c["market"]),
                esc(c["name"]),
                link(c["source"]["source_url"], quotation(c["quote"]))
                + " · "
                + stamp(c["source"]["available_by"]),
                case_result(c),
                esc(c["interpretation"])
                + " "
                + " · ".join(
                    link(url, "来源" + str(i))
                    for i, url in enumerate(c["primary_urls"], 1)
                ),
            )
            for c in report["case_checks"]
        ),
    )
    intro += (
        "<details><summary>查看全部记分卡原句及公开凭证</summary>"
        + table(
            [
                "市场",
                "原句",
                "判断类型",
                "当时的复盘",
                "原验真节点（北京）",
                "可核公开时间（北京）",
                "发布时间与事件先后",
            ],
            (
                (
                    esc(r["market"]),
                    link(r["source"]["source_url"], quotation(r["claim"])),
                    esc(r["kind"]),
                    esc(r["label"].strip("*")),
                    esc(r["deadline"]),
                    (
                        link(
                            r["first_evidence"]["deployment_url"],
                            stamp(r["first_evidence"]["available_by"]),
                        )
                        if r["first_evidence"]
                        else "待核"
                    ),
                    esc(r["public_timing"]),
                )
                for r in report["scorecard"]
            ),
        )
        + "</details>"
    )
    intro += (
        f'<h3>当时分组与事后表现</h3><p>核过 {f["market_sessions"]} 个市场交易日，其中 {f["matched_market_sessions"]} 个'
        f'有可在开盘前读到的分组并能比较，涉及 {f["dates"]} 个日期、{f["stocks"]} 只股票、{f["usable"]} 个股次。'
        f'同市场同日等权比较，当时 A 组跑赢当时 D 组 {f["base_outperformed"]} 次，平均收益差 {fmt(f["equal_weight_mean_spread_pp"], signed=True)} 个百分点。'
        "涨跌按开盘到收盘算，盘中振幅按当日高低价差除以开盘价计算。</p>"
    )
    intro += table(
        ["当时分组", "股次", "上涨 / 下跌 / 平盘", "平均开盘至收盘", "平均盘中振幅"],
        (
            (
                esc(_HISTORICAL_GROUP_LABELS.get(k, k)),
                str(v["n"]),
                f'{v["up"]} / {v["down"]} / {v["flat"]}',
                pct(v["mean_open_close_pct"]),
                pct(v["mean_range_pct"]),
            )
            for k, v in f["groups"].items()
        ),
    )
    q = quote_check["summary"]
    alt = q["alternate_group_means"]
    intro += (
        f'<p>另用未复权的开、高、低、收复算 {q["matched"]} 个股次，涨跌方向改变 {q["sign_changes"]} 个。'
        f'该口径下当时 D 组与当时 A 组的平均振幅分别为 {pct(alt["高危回避"]["range_pct"])}、{pct(alt["底座"]["range_pct"])}。'
        f'同市场同日两组的平均收益差（A 组减 D 组）为 {fmt(q["alternate_mean_spread_pp"],signed=True)} 个百分点。除息前的复权历史会改变日内分母。</p>'
    )
    return _section("claims", "已发表的判断经得起复核吗", intro)


def forward(report):
    items = []
    for e in report["rows"]:
        settled = e["settlement"]
        result = "等待同口径收盘"
        if settled:
            result = esc(settled["status"])
            if settled["status"] == "已结算":
                unit = "点" if e["kind"] != "stock" else {"a-share": "元", "hk-stock": "港元", "us-stock": "美元"}[e["market"]]
                result += (
                    f' · {esc(e["target_date"])} 收 {fmt(settled["observed_close"])} {unit}'
                    f' · 概率误差 {fmt(settled["brier"], digits=4)} / 基准 {fmt(settled["baseline_brier"], digits=4)}'
                )
            if settled.get("settled_at"):
                result += f'<div class="sec-sub">结算记录 · 北京时间 {stamp(settled["settled_at"])}</div>'
            urls = settled.get("source_urls") or ()
            if urls:
                result += '<div>' + " · ".join(link(url, f"终值出处 {index}") for index, url in enumerate(urls, 1)) + '</div>'
            else:
                result += '<div class="sec-sub">终值出处待核</div>'
        items.append(
            (
                e["market"],
                (
                    link(e["source_urls"][0], e["name"])
                    + " "
                    + esc(e["key"].split(":")[-1]),
                    market(e["market"]),
                    {"stock": "个股", "sector": "宽行业", "market": "指数或基准"}[
                        e["kind"]
                    ],
                    esc(e["target_date"]),
                    esc(e["base_date"]) + " · " + fmt(e["base_close"])
                    + '<div>' + " · ".join(link(url, f"起点出处 {index}") for index, url in enumerate(e["source_urls"], 1))
                    + '</div>',
                    esc(e["signal_date"]),
                    pct(100 * e["p_up"]),
                    pct(100 * e["p_baseline"]),
                    str(e["n_train"]),
                    result,
                ),
            )
        )
    info = (
        f'<p>内部事前试验已登记 {report["n_registered"]} 条，已取得结算凭证 {report["n_resolved"]} 条，'
        f'其中可计分 {report["n_scored"]} 条。每条均在目标交易日常规盘开盘前登记，训练仅使用当时已到期的结果。'
        "股价使用挂牌币种未复权收盘，平盘归入未上涨，遇拆合股单列。概率与同股或同指数的历史上涨频率比较。</p>"
    )
    info += table(
        ["市场", "登记时间（北京）", "基准当地日", "目标当地日", "已登记 / 已有结果"],
        (
            (
                market(b["market"]),
                stamp(b["registered_at"]),
                esc(b["base_date"]),
                esc(b["target_date"]),
                f'{sum(b["counts"].values())} / {b["resolved"]}',
            )
            for b in report["batches"]
        ),
    )
    if report["excluded"]:
        info += (
            "<p>未达到登记条件的对象包括"
            + "、".join(
                esc(e["name"]) + "（" + esc(e["reason"]) + "）"
                for e in report["excluded"][:30]
            )
            + "。</p>"
        )
    info += searchable_table(
        "forward-tests",
        "公司、指数、行业或代码",
        [
            "对象",
            "市场",
            "类型",
            "目标交易日",
            "起点日期与收盘",
            "信号日期",
            "模型上涨概率",
            "基准上涨概率",
            "已到期训练样本",
            "结算",
        ],
        items,
    )
    return _section("forward", "下一交易日的事前登记与结算", info)


def latest_edition_note(root, market_key, state):
    """Only present evidence for the same edition in its current daily reader view."""
    edition = state["edition_id"]
    if edition[:15] < edition_research.CHALLENGERS_FROM:
        return ""
    folder = root / "equity/state"
    indices = json.loads((folder / "market_challenger.json").read_bytes())
    companies = json.loads((folder / "stock_challenger.json").read_bytes())
    if indices["cutoff"] != state["as_of_cst"] or companies["edition_id"] != edition:
        raise ValueError("日报所需的预测检验与行情截点或期号不符")
    rows = [r for r in indices["rows"] if r["market"] == market_key]
    tested = [r for r in rows if r["direction"]["n"]]
    supported = sum(r["direction"]["evidence"].startswith("历史检验通过") for r in tested)
    groups = [g for g in companies["groups"] if g["market"] == market_key]
    better = sum(g["new_brier"] < 0.25 for g in groups if g["new_brier"] is not None)
    measurable = sum(g["new_brier"] is not None for g in groups)
    return (
        '<aside class="callout"><strong>本市场的方向判断有多少依据</strong>'
        f'<p>截至北京时间 {stamp(indices["cutoff"])}，本市 {len(tested)} 个有历史检验的股指或跟踪基金中，'
        f'有 {supported} 个的次日方法通过了与旧规则、历史上涨频率及固定 50% 的比较。'
        f'按期限和目标分组，个股有 {better}/{measurable} 组的历史概率误差低于固定报 50%。'
        '这些结果来自过去行情。当班实际发出的判断，要等对应期限收盘后才能评分。</p>'
        '<a href="../equity-accuracy.html#challengers">查看同一标的的对照、样本数和到期成绩</a></aside>'
    )


def render(root, *, assets_dir=None):
    with accuracy_table_assets.publishing_to(assets_dir):
        return _render(root)


def render_murphy_calibration_svg(murphy, *, width=540, height=310):
    """Render an inline SVG reliability / calibration curve for Murphy (1973) Brier decomposition."""
    pad_l, pad_r, pad_t, pad_b = 64, 28, 34, 54
    plot_w = width - pad_l - pad_r
    plot_h = height - pad_t - pad_b

    def sx(p):
        return pad_l + max(0.0, min(1.0, float(p))) * plot_w

    def sy(o):
        return pad_t + (1.0 - max(0.0, min(1.0, float(o)))) * plot_h

    parts = [
        f'<svg class="calibration-svg" viewBox="0 0 {width} {height}" width="{width}" height="{height}" '
        'role="img" aria-label="概率预测校准曲线图" '
        'style="max-width:100%;height:auto;display:block;margin:12px 0;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px">',
        "<title>概率预测校准曲线与 45 度理想校准参考线</title>",
    ]

    # Grid lines and axis ticks at 0%, 25%, 50%, 75%, 100%
    for tick in (0.0, 0.25, 0.50, 0.75, 1.0):
        tx = sx(tick)
        ty = sy(tick)
        lbl = f"{int(tick * 100)}%"
        parts.append(
            f'<line x1="{pad_l:.1f}" y1="{ty:.1f}" x2="{pad_l + plot_w:.1f}" y2="{ty:.1f}" '
            'stroke="#e2e8f0" stroke-width="1"/>'
        )
        parts.append(
            f'<line x1="{tx:.1f}" y1="{pad_t:.1f}" x2="{tx:.1f}" y2="{pad_t + plot_h:.1f}" '
            'stroke="#f1f5f9" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{pad_l - 8:.1f}" y="{ty + 4:.1f}" text-anchor="end" '
            f'font-size="11" fill="#475569">{lbl}</text>'
        )
        parts.append(
            f'<text x="{tx:.1f}" y="{pad_t + plot_h + 18:.1f}" text-anchor="middle" '
            f'font-size="11" fill="#475569">{lbl}</text>'
        )

    # Axes border
    parts.append(
        f'<rect x="{pad_l}" y="{pad_t}" width="{plot_w}" height="{plot_h}" '
        'fill="none" stroke="#94a3b8" stroke-width="1"/>'
    )

    # Perfect 45-degree calibration line
    parts.append(
        f'<line x1="{sx(0):.1f}" y1="{sy(0):.1f}" x2="{sx(1):.1f}" y2="{sy(1):.1f}" '
        'stroke="#94a3b8" stroke-width="1.5" stroke-dasharray="5,4"/>'
    )

    curve = murphy.get("calibration_curve") or []
    max_cnt = max((int(b["count"]) for b in curve), default=1)
    if len(curve) >= 2:
        pts = " ".join(f'{sx(b["mean_forecast_prob"]):.1f},{sy(b["observed_freq"]):.1f}' for b in curve)
        parts.append(
            f'<polyline points="{pts}" fill="none" stroke="#2563eb" stroke-width="2.2"/>'
        )

    for b in curve:
        cx = sx(b["mean_forecast_prob"])
        cy = sy(b["observed_freq"])
        r = 4.5 + 4.5 * (int(b["count"]) / max(1, max_cnt))
        parts.append(
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" '
            'fill="#2563eb" fill-opacity="0.82" stroke="#ffffff" stroke-width="1.5"/>'
        )

    # Chart title & axis captions (well separated from plot frame)
    parts.append(
        f'<text x="{pad_l:.1f}" y="20" font-size="12" font-weight="600" fill="#0f172a">'
        '校准曲线（虚线为理想校准，圆点越大样本越多）</text>'
    )
    parts.append(
        f'<text x="{pad_l + plot_w / 2:.1f}" y="{height - 10:.1f}" text-anchor="middle" '
        'font-size="11" fill="#334155">模型预测上涨概率</text>'
    )
    parts.append(
        f'<text x="16" y="{pad_t + plot_h / 2:.1f}" text-anchor="middle" '
        f'font-size="11" fill="#334155" transform="rotate(-90 16 {pad_t + plot_h / 2:.1f})">实际发生频率</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def murphy_calibration_section(root, saved_audit):
    """Render Murphy (1973) Brier 3-way decomposition, inline calibration SVG, and hit-rate x payoff."""
    inputs = market_accuracy_audit.read_inputs(root, saved_audit)
    samples = market_accuracy_audit.collect_calibration_samples(
        inputs, horizon=1, target="absolute", groups=("market_index", "broad_sector")
    )
    if not samples:
        return ""
    probs = [s["probability"] for s in samples]
    outcomes = [s["positive"] for s in samples]
    returns_pct = [s["realized_pct"] for s in samples]
    murphy = market_accuracy_audit.murphy_brier_decomposition(probs, outcomes, n_bins=5)
    # Signed directional payoff: if model called up (p > 0.5), long return; else flat/short comparison on raw realization
    payoff = market_accuracy_audit.hit_rate_payoff_matrix(outcomes, returns_pct)
    call_hits = [(p > 0.5) == bool(o) for p, o in zip(probs, outcomes)]
    call_rets = [r if p > 0.5 else -r for p, r in zip(probs, returns_pct)]
    dir_payoff = market_accuracy_audit.hit_rate_payoff_matrix(call_hits, call_rets)

    intro = (
        f'<p>基于冻结历史行情复算的 {murphy["n"]} 个次日大盘与宽行业预测起点，'
        "按 Murphy (1973) 恒等式将概率误差拆解为「可靠性误差 − 分辨率 + 基础不确定性」："
        "可靠性误差越低说明预测概率越贴近真实频率；分辨率越高说明高概率与低概率区间能有效拉开差异。</p>"
    )
    svg_html = render_murphy_calibration_svg(murphy)

    decomp_table = table(
        ["分解项", "数值", "含义说明"],
        (
            ("分箱布莱尔评分 (Brier)", fmt(murphy["brier_score"], digits=6), "等于 可靠性误差 − 分辨率 + 基础不确定性（越低越好）"),
            ("可靠性误差 (Reliability)", fmt(murphy["reliability"], digits=6), "预测概率与同箱真实发生频率的偏差平方均值（越接近 0 越准）"),
            ("分辨率 (Resolution)", fmt(murphy["resolution"], digits=6), "各概率箱真实频率偏离基准上涨率的区分能力（越高越好）"),
            ("基础不确定性 (Uncertainty)", fmt(murphy["uncertainty"], digits=6), "样本基准上涨率自身的固有方差 p̄(1 − p̄)"),
            ("原始逐点布莱尔评分", fmt(murphy["raw_brier_score"], digits=6), "未分箱逐样本平方误差均值"),
            ("布莱尔技巧分 (BSS)", fmt(murphy["brier_skill_score"] * 100.0, "%", signed=True), "相对基准频率的误差改进比例（>0 表示优于基准）"),
        ),
    )

    bin_rows = [
        (
            f'{int(b["lower"] * 100)}%–{int(b["upper"] * 100)}%',
            str(b["count"]),
            pct(b["mean_forecast_prob"] * 100.0) if b["mean_forecast_prob"] is not None else "—",
            pct(b["observed_freq"] * 100.0) if b["observed_freq"] is not None else "—",
            fmt(b["calibration_gap"] * 100.0, "pp", signed=True) if b["calibration_gap"] is not None else "—",
        )
        for b in murphy["bins"]
    ]
    bins_table = (
        "<details><summary>查看分箱校准明细（5 档概率区间）</summary>"
        + table(["预测概率区间", "样本数", "箱内平均预测概率", "实际发生频率", "校准偏差"], bin_rows)
        + "</details>"
    )

    payoff_table = table(
        ["统计口径", "样本数", "胜率", "平均盈利", "平均亏损", "盈亏比", "单次期望收益"],
        (
            (
                "标的次日自然涨跌",
                str(payoff["n"]),
                pct(payoff["win_rate_pct"]),
                fmt(payoff["avg_win_pct"], "%", signed=True),
                fmt(payoff["avg_loss_pct"], "%", signed=True),
                fmt(payoff["payoff_ratio"], digits=2) if payoff["payoff_ratio"] is not None else "—",
                fmt(payoff["expectancy_pct"], "%", signed=True),
            ),
            (
                "模型方向信号（多空对照，未扣费）",
                str(dir_payoff["n"]),
                pct(dir_payoff["win_rate_pct"]),
                fmt(dir_payoff["avg_win_pct"], "%", signed=True),
                fmt(dir_payoff["avg_loss_pct"], "%", signed=True),
                fmt(dir_payoff["payoff_ratio"], digits=2) if dir_payoff["payoff_ratio"] is not None else "—",
                fmt(dir_payoff["expectancy_pct"], "%", signed=True),
            ),
        ),
    )

    return _section(
        "murphy-calibration",
        "概率校准曲线、布莱尔三项拆解与胜率盈亏比",
        intro + svg_html + decomp_table + bins_table + "<h3>胜率与盈亏比矩阵</h3>" + payoff_table,
    )


def _render(root):
    indices = market_accuracy_audit.verify_saved_audit(root)
    stocks = equity_stock_accuracy.verify_saved(root)
    quotes = market_accuracy_audit.verify_saved_quotes(root)
    group_count = sum(r["skill_pct"] is not None for r in stocks["groups"])
    better = sum(
        r["skill_pct"] is not None and r["skill_pct"] > 0 for r in stocks["groups"]
    )
    parts = [
        '<article class="factor-page"><h1>股市、行业与个股的判断有多准</h1>',
        "<p>先看一次预测有没有胜过简单做法，再查你关心的指数、行业或公司。表中把最近收盘、历史重算和真正提前登记的结果分开列出。</p>",
        '<nav aria-label="准确度检验栏目" class="factor-links">',
    ]
    targets = (
        ("realtime-eval", "实时风险锥与压力指数"),
        ("global-all-asset-panel", "全球全资产因果估值"),
        ("ashare-causal-panel", "A股全景传导引擎"),
        ("challengers", "新旧方法实测"), ("candidate-markets", "各地股指与五日区间"),
        ("candidate-sectors", "查行业"), ("candidate-stocks", "查公司"),
        ("candidate-trials", "查事前登记"), ("driver-sources", "查影响因素与出处"),
        ("cross-market-transmission", "跨市传导与全标的模型"),
        ("latest-markets", "大盘与板块现状"),
        ("price-check", "当前报价与估值"),
        ("murphy-calibration", "校准曲线与盈亏比"),
        ("market-accuracy", "逐指数与行业"),
        ("stock-accuracy", "逐只股票"),
        ("breadth-test", "市场宽度试验"),
        ("claims", "原稿判断"),
        ("forward", "下一交易日登记"),
    )
    parts += [
        "".join(f'<a class="btn btn-sm" href="#{k}">{v}</a>' for k, v in targets)
        + "</nav>",
        equity_challenger_page.render(root),
        equity_factor_sources_page.render(root),
        f"<h2>原方法的历次检验</h2><p>逐股历史检验中，{group_count} 组市场、期限与目标组合有 {better} 组的概率误差优于该股既往频率。</p>",
        latest_market(quotes),
        prices(root),
        murphy_calibration_section(root, indices),
        market_tests(indices, quotes),
        stock_tests(stocks),
        breadth(equity_breadth_trial.run(root)),
        claims(
            published_equity_accuracy.load_verified(root),
            published_equity_accuracy.load_quote_check(root),
        ),
        forward(equity_forward_trial.verify_saved(root)),
    ]
    parts.append("</article>")
    return "".join(parts)
