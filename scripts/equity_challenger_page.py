"""Reader-facing challenger results for markets, industries and individual stocks."""

from __future__ import annotations

import json
from pathlib import Path

if __package__:
    from . import accuracy_table_assets, equity_trial_clock
    from .equity_research_page import (
        MARKETS,
        _filters,
        _section,
        esc,
        fmt,
        link,
        stamp,
        table,
    )
else:
    import accuracy_table_assets
    import equity_trial_clock
    from equity_research_page import (
        MARKETS,
        _filters,
        _section,
        esc,
        fmt,
        link,
        stamp,
        table,
    )

REGIONS = {
    **MARKETS,
    "jp-stock": "日本",
    "kr-stock": "韩国",
    "tw-stock": "中国台湾",
    "de-stock": "德国",
    "fr-stock": "法国",
    "euro-stock": "欧元区",
    "uk-stock": "英国",
    "in-stock": "印度",
}
TARGETS = {"absolute": "自身上涨", "market": "跑赢本市", "excess": "跑赢本市"}


def prob(value):
    return "无结论" if value is None else fmt(100 * value, "%", digits=1)


def loss(value):
    return "样本不足" if value is None else fmt(value, digits=5)


def limits(bounds, digits=4, unit=""):
    if bounds is None or len(bounds) != 2 or None in bounds:
        return "样本不足"
    return f"{fmt(bounds[0], unit, signed=True, digits=digits)} 至 {fmt(bounds[1], unit, signed=True, digits=digits)}"


def lookup(target, label, headings, rows):
    return _filters(label, target) + accuracy_table_assets.render_table(target, headings, rows)


def detail(title, html):
    return f"<details><summary>{esc(title)}</summary>{html}</details>"


def tested_overview(markets, sectors, stocks):
    indexes = markets["rows"]
    sector_tests = [t for g in sectors["groups"] for t in g["tests"]]
    group_tests = stocks["groups"]
    qualified_market = sum(r["direction"]["n"] >= 80 for r in indexes)
    qualified_sector = sum(
        all(
            t["uncertainty"][k] is not None
            for k in ("gain_vs_baseline_ci", "gain_vs_legacy_ci")
        )
        for t in sector_tests
    )
    qualified_stock = sum(
        all(
            r[k] is not None
            for k in ("neutral_interval_95", "baseline_interval_95", "interval_95")
        )
        for r in group_tests
    )
    good_market = sum(
        r["direction"]["evidence"].startswith("历史检验通过") for r in indexes
    )
    good_sector = sum(
        all(
            (t["uncertainty"][k] or [0])[0] > 0
            for k in ("gain_vs_baseline_ci", "gain_vs_legacy_ci")
        )
        for t in sector_tests
    )
    good_stock = sum(
        (r["neutral_interval_95"] or [0])[0] > 0
        and (r["baseline_interval_95"] or [0])[0] > 0
        and (r["interval_95"] or [0])[0] > 0
        for r in group_tests
    )
    above_old = sum(
        r["new_brier"] is not None and r["new_brier"] < r["old_brier"]
        for r in group_tests
    )
    above_half = sum(
        r["new_brier"] is not None and r["new_brier"] < 0.25 for r in group_tests
    )

    def fraction(n, total):
        return f"<strong>{n} / {total}</strong>"

    def evidence(n, valid, total):
        note = f"，另有 {total - valid} 组日期不足" if total > valid else ""
        return fraction(n, valid) + note

    def bars(label, scores):
        candidates = [r for r in scores if all(v is not None for v in r)]
        if not candidates:
            return f"<div><h4>{esc(label)}</h4><p>样本不足</p></div>"
        width = len(candidates)
        cells = []
        for pos, name in enumerate(("旧规则", "历史频率", "固定50%"), 1):
            wins = sum(r[0] < r[pos] for r in candidates)
            cells.append(
                f'<li><span>胜{name}</span><meter min="0" max="{width}" value="{wins}" aria-label="{label}误差低于{name}的比例">{wins}/{width}</meter> '
                + fraction(wins, width)
                + "</li>"
            )
        return f"<div><h4>{esc(label)}</h4><ul>" + "".join(cells) + "</ul></div>"

    header = (
        "<p>看准大盘、选对行业和判断一只股票涨跌，是三道不同的问题。"
        "同一只股票可能下跌，同时因为跌得比指数少而跑赢大盘。"
        "下表用已经走完的行情，逐次模拟站在当时收盘能作出的判断。</p>"
    )
    header += table(
        ["要回答的问题", "检验对象", "历史上获得支持", "怎样判定"],
        [
            (
                "明天大盘会上涨吗",
                f"{len(indexes)} 个股指或跟踪基金",
                evidence(good_market, qualified_market, len(indexes)),
                "须同时胜过旧规则、历史上涨频率和固定 50%，并校正多次检验。",
            ),
            (
                "行业会涨、会跑赢吗",
                f"{len(sector_tests)} 组行业分类、期限与目标",
                evidence(good_sector, qualified_sector, len(sector_tests)),
                "同日行业先平均，两项对照的误差改善区间都需高于零。",
            ),
            (
                "个股会涨、会跑赢吗",
                f"{len(group_tests)} 组市场、期限与目标",
                evidence(good_stock, qualified_stock, len(group_tests)),
                "同日个股先平均，同时比较旧规则、个股历史频率和固定一半概率。日期区间尚未校正多次比较。",
            ),
        ],
    )
    header += '<figure class="candidate-comparison"><figcaption>新规则的平均概率误差在哪些组合更低</figcaption><div class="candidate-bar-groups">'
    header += "".join(
        [
            bars(
                "大盘",
                [
                    (
                        r["direction"].get("new_brier"),
                        r["direction"].get("old_brier"),
                        r["direction"].get("baseline_brier"),
                        0.25,
                    )
                    for r in indexes
                ],
            ),
            bars(
                "行业",
                [
                    (r["brier"], r["legacy_brier"], r["baseline_brier"], 0.25)
                    for r in sector_tests
                ],
            ),
            bars(
                "个股",
                [
                    (r["new_brier"], r["old_brier"], r["base_brier"], 0.25)
                    for r in group_tests
                ],
            ),
        ],
    )
    header += (
        "</div></figure><p>分子是平均误差更小的组合数，分母是能比较的组合数。条的长短表示占比。"
        "多个组合可以用同一天的行情，独立日期数须看各层明细。单看误差略低，还不能确认以后有优势。</p>"
    )
    header += (
        f"<p>个股有 {above_old}/{len(group_tests)} 组降低了旧规则的概率误差。改用每次都给 50% 的简单方法作对照，"
        f"只有 {above_half}/{len(group_tests)} 组误差更小。概率误差按布里尔分数计算，越小越好。"
        "例如预测上涨概率为 60%，如果上涨，这次误差为 (1−0.60)²＝0.16。如果持平或下跌，误差为 0.60²＝0.36。"
        "每次都报 50% 的误差恒为 0.25。</p>"
    )
    nav = [
        ("candidate-markets", "大盘和海外市场"),
        ("candidate-sectors", "查询行业"),
        ("candidate-stocks", "查询个股"),
        ("candidate-sources", "哪些资料进入了判断"),
        ("candidate-trials", "开盘前登记与结算"),
    ]
    return _section(
        "challengers",
        "哪些新方法经得起检验",
        header
        + '<nav class="factor-links" aria-label="新方法检验">'
        + "".join(
            f'<a href="#{tag}" class="btn btn-sm">{title}</a>' for tag, title in nav
        )
        + "</nav>",
    )


def market_panel(data, funding):
    rows = []
    names = {r["id"]: r["name"] for r in data["rows"] + data["context"]}
    for r in data["rows"]:
        cur, d, risk = r["current"], r["direction"], r["risk"]
        external = "、".join(
            f"{esc(names.get(k, k))}（{esc(v['date'])}）"
            for k, v in cur.get("observed_external", {}).items()
        )
        b = cur.get("peer_breadth") or {}
        dd_val = cur.get("drawdown_252d_pct")
        dd_txt = (
            f"自近一年高点回撤 {fmt(dd_val, '%')}"
            if dd_val is not None
            else "近一年高点回撤因连续样本未满252日暂不计算"
        )
        peer_n = b.get("peers_available", 0)
        peer_txt = (
            f"本市可比指数中 {b.get('up', 0)} 个上涨，共观察 {peer_n} 个。指数成分可能重叠。"
            if peer_n > 0
            else "本市暂未接入其他同日可比宽基指数。"
        )
        more = (
            f"<p>{esc(r['price_basis'])}。回撤按最近最多252个交易日里的最高收盘衡量。"
            f"近20日涨跌为 {fmt(cur.get('return_20d_pct'), '%', signed=True)}，{dd_txt}。"
            f"{peer_txt}</p>"
            f"<p>起点收盘时已知的境外或波动资料有{external or '待补'}。</p>"
            f"<p>同日比较 {d['n']} 次，覆盖 {esc(d.get('first_origin') or '待核')} 至 {esc(d.get('last_origin') or '待核')}。"
            f"新规则、只用本地信息、旧规则、历史上涨频率的误差依次为 {loss(d.get('new_brier'))}、{loss(d.get('local_only_brier'))}、"
            f"{loss(d.get('old_brier'))}、{loss(d.get('baseline_brier'))}。新规则方向命中率 {fmt(d.get('hit_pct'), '%')}。</p>"
            f"<p>五日波动调整区间 {limits(cur.get('adaptive_5d_range_pct'), 2, '%')}，历史区间 {limits(cur.get('baseline_5d_range_pct'), 2, '%')}。"
            f"过去 {risk.get('n', 0)} 个不重叠窗口，两者分别覆盖 {fmt(risk.get('coverage_pct'), '%')} 和 {fmt(risk.get('baseline_coverage_pct'), '%')} 的实际结果。"
            f"区间评分分别为 {loss(risk.get('interval_score'))} 和 {loss(risk.get('baseline_interval_score'))}，评分会同时惩罚区间过宽和超出边界。{esc(risk['evidence'])}。</p>"
        )
        rows.append(
            [
                esc(REGIONS[r["market"]]),
                link(r["source_url"], r["name"]),
                esc(r.get("as_of") or "待核"),
                fmt(cur.get("close")),
                prob(cur.get("up_probability")),
                limits(cur.get("next_5d_range_pct"), 2, "%"),
                esc(cur.get("signal_status") or r["status"]),
                detail("价格、对照与海外时点", more),
            ]
        )
    content = (
        "<p>下一日方向和未来五日的波动范围分别检验。区间的目标是容纳大约八成五日结果，边界以本币收盘涨跌幅表示。"
        "请同时看本地交易日、采用的区间和过去的实际覆盖率。</p>"
    )
    content += table(
        [
            "市场",
            "指数或基金和行情出处",
            "行情日",
            "收盘",
            "次日上涨试验概率",
            "采用的五日范围",
            "方向证据",
            "展开",
        ],
        rows,
    )
    if data["context"]:
        content += (
            "<p>转债、波动或估值参照另列为观察项，包括"
            + "、".join(link(r["source_url"], r["name"]) for r in data["context"])
            + "。</p>"
        )
    rows = []
    won = 0
    for market, q in funding["rows"].items():
        valid = q.get("brier") is not None and q.get("price_brier") is not None
        won += bool(valid and q["brier"] < q["price_brier"])
        rows.append(
            [
                esc(REGIONS[market.replace("_", "-")]),
                link(q["source"], q["funding_name"]),
                esc(q.get("signal_date") or "待核"),
                str(q["samples"]),
                loss(q.get("price_brier")),
                loss(q.get("brier")),
                loss(q.get("base_brier")),
            ]
        )
    content += f"<h3>资金条件能否改善次日判断</h3><p>先看价格，再加入观察日最少早两个日历日的资金指标。历史数据按本次取得的版本重算，仍可能含有后来的修订。三地指标反映的资金条件不同。这次有 {won}/{len(rows)} 个市场的误差低于只看价格。</p>"
    content += table(
        [
            "市场",
            "资金指标与出处",
            "最近入模日期",
            "可比次数",
            "只看价格",
            "加入资金",
            "历史频率",
        ],
        rows,
    )
    return _section("candidate-markets", "大盘方向、海外影响与五日范围", content)


def sector_panel(data, history):
    rows = []
    for g in data["groups"]:
        market = g["market"].replace("_", "-")
        for s in g["sectors"]:
            pred = []
            for f in s["forecasts"]:
                pred.append(
                    [
                        str(f["horizon"]),
                        TARGETS[f["target"]],
                        prob(f.get("probability")),
                        prob(f.get("legacy_probability")),
                        prob(f.get("baseline_probability")),
                        str(f["n_origins"]),
                        loss(f["brier"]),
                        loss(f["legacy_brier"]),
                        loss(f["baseline_brier"]),
                    ]
                )
            features = "、".join(
                esc(data["features"].get(k, k)) for k in s["features_used"]
            )
            proof = (
                "<p>实际纳入的资料包括"
                + (features or "待补")
                + "。本组基准为"
                + esc(g["benchmark"])
                + "。"
                + " ".join(esc(x) for x in s["drivers"])
                + "</p>"
            )
            proof += table(
                [
                    "交易日数",
                    "目标",
                    "新规则",
                    "旧规则",
                    "历史频率",
                    "可比起点",
                    "新误差",
                    "旧误差",
                    "频率误差",
                ],
                pred,
            )
            rows.append(
                (
                    market,
                    [
                        esc(MARKETS[market]),
                        esc(g["name"]),
                        link(s["source_url"], s["name"]) + " " + esc(s["code"]),
                        esc(s.get("as_of") or "待核"),
                        fmt(s.get("day_change_pct"), "%", signed=True),
                        fmt(s.get("relative_20d_pct"), "个百分点", signed=True),
                        detail("三个期限、两种目标", proof),
                    ],
                )
            )
    content = (
        "<p>先选市场，输入行业名或代码。展开可看未来 1、5、20 个交易日自身上涨和跑赢宽基的试验概率，以及各自过去的误差。"
        "申万和中证的行业分类分别比较。每一行的历史成绩只描述这个行业。</p>"
    )
    content += lookup(
        "candidate-sector-lookup",
        "行业名或代码",
        [
            "市场",
            "分类",
            "行业与出处",
            "收盘日",
            "单日涨跌",
            "近20日相对基准",
            "预测与实测",
        ],
        rows,
    )
    summary = []
    for g in data["groups"]:
        for t in g["tests"]:
            summary.append(
                [
                    esc(g["name"]),
                    str(t["horizon"]),
                    TARGETS[t["target"]],
                    str(t["n_origins"]),
                    loss(t["brier"]),
                    loss(t["baseline_brier"]),
                    limits(t["uncertainty"]["gain_vs_baseline_ci"], 5),
                    esc(t["uncertainty"]["status"]),
                ]
            )
    content += detail(
        "查看各分类的配对实测和误差改善区间",
        table(
            [
                "分类",
                "交易日数",
                "目标",
                "日期数",
                "新误差",
                "频率误差",
                "比频率改善的区间",
                "结论",
            ],
            summary,
        ),
    )
    hs = []
    for t in history["tests"]:
        hs.append(
            [
                esc(t["period"]),
                str(t["horizon"]),
                TARGETS[t["target"]],
                str(t["n_origins"]),
                loss(t["brier"]),
                loss(t["legacy_brier"]),
                loss(t["baseline_brier"]),
                esc(t["uncertainty"]["status"]),
            ]
        )
    content += (
        f"<h3>行业遇到金融危机和疫情时怎样</h3><p>{esc(history['from'])} 至 {esc(history['through'])}，"
        f"美国 {history['n_sectors']} 个按行业分类的研究组合覆盖 {history['n_sessions']} 个交易日，包含金融危机、疫情及随后利率上升的年份。"
        f"{esc(history['basis'])} {esc(history['limitation'])}</p>"
    )
    content += detail(
        "查看全期与三个六年时段的结果",
        table(
            [
                "时段",
                "交易日数",
                "目标",
                "日期数",
                "新误差",
                "旧误差",
                "频率误差",
                "结论",
            ],
            hs,
        ),
    )
    content += (
        "<p>"
        + " · ".join(
            link(u, n)
            for u, n in zip(
                history["source_docs"], ("行业组合构造", "历史研究数据", "利率原始资料")
            )
        )
        + "</p>"
    )
    return _section("candidate-sectors", f"查询 {len(rows)} 个行业篮子", content)


def stock_probability(value, origins):
    if value is None:
        return f"无结论（自身 {origins} 个可比起点）"
    if origins == 0:
        return detail(
            "该股尚无同期限历史检验",
            "<p>自身 0 个可比起点。本次试验估计为 " + prob(value)
            + "。是否在开盘前登记，见本页前瞻记录。</p>",
        )
    return prob(value) + f"<br><small>自身 {origins} 个可比起点</small>"


def stock_panel(data):
    rows = []
    forecasts = 0
    for r in data["stocks"]:
        a = r["assessment"]
        stats = {(s["horizon"], s["target"]): s for s in r["tests"]}
        tests = []
        for f in r["forecasts"]:
            s = stats[(f["horizon"], f["target"])]
            n_origins = s["n_dates"] or 0
            tests.append(
                [
                    str(f["horizon"]),
                    TARGETS[f["target"]],
                    stock_probability(f["probability"], n_origins),
                    stock_probability(f["old_probability"], n_origins),
                    stock_probability(f["baseline_probability"], n_origins),
                    str(s["n_dates"] or 0),
                    loss(s["new_brier"]),
                    loss(s["old_brier"]),
                    loss(s["base_brier"]),
                ]
            )
        forecasts += any(f["probability"] is not None for f in r["forecasts"])
        more = "<p>" + esc(a["summary"]) + "</p>"
        more += table(
            [
                "交易日数",
                "目标",
                "新概率",
                "旧概率",
                "历史频率",
                "可比起点",
                "新误差",
                "旧误差",
                "频率误差",
            ],
            tests,
        )
        if a["disclosure_status"] == "checked" and a["documents"]:
            more += (
                "<ul>"
                + "".join(
                    "<li>"
                    + esc(doc["at"])
                    + " "
                    + link(doc["url"], doc["title"])
                    + "</li>"
                    for doc in a["documents"]
                )
                + "</ul>"
            )
        refs = [
            link(r["price_source"], "历史股价"),
            link(r["benchmark_source"], r["benchmark"]),
        ]
        labels = ["腾讯挂牌股价", "雅虎挂牌股价", "财报原文"]
        refs.extend(
            link(url, labels[i] if i < len(labels) else "盈利或币种核对原件")
            for i, url in enumerate(a["source_urls"])
        )
        if a["disclosure_indexes"]:
            index_url = a["disclosure_indexes"][0]
            if index_url == "https://www.szse.cn/api/disc/announcement/annList":
                index_url = "https://www.szse.cn/www/disclosure/listed/notice/index.html"
            elif index_url.startswith("https://www1.hkexnews.hk/search/titleSearchServlet.do?"):
                # A frozen search can span several daily responses. The first one only covers the first day.
                index_url = "https://www1.hkexnews.hk/search/titlesearch.xhtml?lang=zh"
            refs.append(link(index_url, "官方公告索引"))
        more += "<p>" + " · ".join(refs) + "</p>"
        code = r["key"].split(":", 1)[-1]
        rows.append(
            (
                r["market"],
                [
                    esc(MARKETS[r["market"]]),
                    esc(r["name"]) + " " + esc(code),
                    esc(r["sector"] or "待核"),
                    esc(r["price_day"] or "暂无同日收盘"),
                    fmt(a.get("earnings_yield_pct"), "%"),
                    fmt(a.get("peer_median_yield_pct"), "%"),
                    detail("盈利、公告及六项试验", more),
                ],
            )
        )
    n = len(rows)
    earning = sum(
        r["assessment"]["earnings_yield_pct"] is not None for r in data["stocks"]
    )
    relative = sum(
        r["assessment"]["peer_median_yield_pct"] is not None for r in data["stocks"]
    )
    window = data["disclosure_window"]
    content = (
        f"<p>{n} 只股票中，{forecasts} 只有足够的连续历史可计算三个期限。"
        f"{earning} 只可用已核全年每股盈利除以挂牌价，{relative} 只至少找到三家同市场、同业且口径可比的其他公司。"
        "这里的每百元按挂牌地计算，分别指人民币、港元或美元。盈利收益率越高，每百元股价对应的历史利润越多，仍需结合负债、现金流和未来业务变化判断。</p>"
    )
    if all(window):
        content += f"<p>公告核查窗口为北京时间 {stamp(window[0])} 至 {stamp(window[1])}。逐股展开可查披露标题和原文。</p>"
    content += lookup(
        "candidate-stock-lookup",
        "股票名称、代码或行业",
        ["市场", "股票", "行业", "股价日期", "盈利收益率", "同业中位数", "预测与实测"],
        rows,
    )
    scores = []
    for g in data["groups"]:
        alt = g["source_sensitivity"]["alternate"]
        scores.append(
            [
                esc(MARKETS[g["market"]]),
                str(g["horizon"]),
                TARGETS[g["target"]],
                str(g["n_dates"]),
                loss(g["new_brier"]),
                loss(g["old_brier"]),
                loss(g["base_brier"]),
                loss(g["shrink_only_brier"]),
                limits(g["neutral_interval_95"], 5),
                limits(g["financial_interval_95"], 5),
                loss(alt["new_brier"]),
            ]
        )
    content += detail(
        "查看各市场与期限、盈利贡献和第二份行情的实测",
        "<p>误差改善区间高于零才支持改进。单纯收缩是把个股历史频率和 50% 各取一半。盈利贡献在确实纳入盈利时，比较同一时点使用或去掉盈利资料的结果。独立行情用雅虎复权价重新训练并核算，与主源有共同报价的日期才可配对。</p>"
        + table(
            [
                "市场",
                "交易日数",
                "目标",
                "日期数",
                "新误差",
                "旧误差",
                "频率误差",
                "单纯收缩误差",
                "相对50%的改善区间",
                "盈利贡献区间",
                "第二行情新误差",
            ],
            scores,
        ),
    )
    return _section(
        "candidate-stocks", f"查询 {n} 只股票的盈利、公告和试验概率", content
    )


def source_panel(markets, sectors, stocks):
    content = table(
        ["层级", "进入当前试验的资料", "现有判断的缺口"],
        [
            (
                "大盘",
                "本地收盘方向、20日趋势、近期波动、按当地收盘时间匹配的境外股市和波动指数。资金指标另做三地对照。",
                "A股的政策和机构实际成交、港股配售和南向持仓、美股盈利预期与期权对冲，都缺逐日可追溯的完整历史。",
            ),
            (
                "行业",
                "行业自身和同组涨跌排名、当日上涨行业占比、此前的本地利率。申万另有估值和换手。海外行业按本地分类单独检验。",
                "半导体订单、药品审批、地产销售、银行净息差等经营指标要查行业和公司原件。目前各行业的可得频率及历史覆盖不同。",
            ),
            (
                "个股",
                "本市走势、个股中期相对强弱、上一个交易日的相对涨跌，以及披露时间可核的每股盈利。交易基准按当地日历逐日对齐。",
                "同业估值和本期公告用于理解当前公司状况。完整历史的盈利预期修订、订单质量、管理层指引和退市样本仍缺。",
            ),
            (
                "新闻与传言",
                "海外收盘数据按交易所时区比较。单条政策和公司消息的实际发布时间、原文及影响对象需要逐项核实。",
                "社区帖子和转述可作为核查线索。无法验证首发时间、内容真伪及当时可见范围的材料，缺少量化打分依据。",
            ),
        ],
    )
    content += (
        "<p>境外市场也有各自的风险来源。日本需关注日元及央行政策，韩国和中国台湾需关注芯片出口，"
        "欧洲的能源成本与印度的油价、境内资金都可能改变涨跌。当前跨市场价格只能覆盖其中的一部分。</p>"
    )
    method = []
    sector_limits = (
        sectors["limits"]
        if isinstance(sectors["limits"], list)
        else [sectors["limits"]]
    )
    for name, group in (
        ("大盘", markets["method"].values()),
        ("行业", [sectors["method"], sectors["uncertainty_method"], *sector_limits]),
        ("个股", stocks["method_steps"] + stocks["limits"]),
    ):
        method.append(
            "<h4>" + name + "</h4>" + "".join("<p>" + esc(s) + "</p>" for s in group)
        )
    content += detail("查看逐层计算方法和适用范围", "".join(method))
    rows = []
    for category, source in (("大盘", markets), ("行业", sectors), ("个股", stocks)):
        for s in source["sources"]:
            rows.append(
                [
                    category,
                    link(s["url"], s.get("label") or s["name"]),
                    esc(s.get("use") or "用于核对数据口径或提出待检验的假设。"),
                ]
            )
    content += detail(
        "查看原始机构资料和方法研究", table(["层级", "出处", "用途"], rows)
    )
    return _section("candidate-sources", "资料怎样进入判断，还有哪些缺口", content)


def trial_market_label(row):
    market = row["market"]
    label = esc(REGIONS.get(market, market))
    if market == "us-stock":
        window = row.get("us_issue_window", equity_trial_clock.US_CLOCK_REGULAR)
        label += "（" + esc(equity_trial_clock.US_CLOCK_LABELS[window]) + "）"
    return label


def trial_panel(data, registrations, cutoff):
    if data is None:
        return _section(
            "candidate-trials",
            "开盘前登记与到期结算",
            "<p>当前还没有可读取的登记摘要。</p>",
        )
    pending = data["issued"] - data["scored"] - data["excluded"]
    content = (
        f"<p>截至北京时间 {stamp(data['checked_at'])}，大盘、行业、个股及资金试验共在各自登记时限前留存了 {data['issued']} 条，"
        f"已到期并可评分 {data['scored']} 条，因行情或口径问题排除 {data['excluded']} 条，待结算 {pending} 条。"
        "一条登记对应一个标的、一个目标和一个期限。计分时先平均同日各标的的结果，再对各个日期等权平均。</p>"
    )
    scored_origins = max((g["distinct_scored_origins"] for g in data["groups"]), default=0)
    if scored_origins:
        content += f"<p>各组最多有 {scored_origins} 个已评分起始日。同一交易日的多只标的共享市场行情，各条记录不能分别计作独立样本。</p>"
    if any(g["market"] == "us-stock" for g in data["groups"]):
        content += (
            "<p>美股常规开盘前登记使用纽约当地 09:30 口径。严格口径须早于下一交易日前一晚 20:00，"
            "参照 Blue Ocean 夜盘的开市时段。两类登记分别计分。20:00 是研究截点，"
            "具体证券能否夜盘交易、实际成交价和成交成本需逐项核实。"
            + link(equity_trial_clock.BLUE_OCEAN_HOURS, "夜盘交易时段原文") + "。</p>"
        )
    times = sorted(
        {stamp(json.loads(p.read_bytes())["issued_at"]) for p in registrations}
    )
    if times:
        period = times[0] if len(times) == 1 else times[0] + " 至 " + times[-1]
        content += (
            f"<p>权益刊的资料截点为北京时间 {stamp(cutoff)}。本地实际登记时间为 {period}。"
            "报告在网页上首次对外可见的时间须由发布凭证核实。</p>"
        )
    if not data["scored"]:
        content += "<p><strong>当前没有可用的前瞻命中率。</strong>以后只有事先留存且到期的预测，才能检验新规则真实发出后的表现。</p>"
    rows = []
    risks = []
    modern = any("non_overlapping_scored_origins" in g for g in data["groups"])
    date_headers = ["已评分起始日"] + (["已评分目标日", "不重叠起始日"] if modern else [])
    for g in data["groups"]:
        version = g.get("method_version")
        method = {
            "funding": "资金条件与价格",
            "market": "本地与海外市场",
            "sector": "行业表现和利率",
            "stock": "个股价格和盈利",
        }.get(g["layer"], "研究方法")
        vlabel = (
            detail(method, "<p>" + esc(version) + "</p>") if version else esc(method)
        )
        dates = [str(g["distinct_scored_origins"])]
        if modern:
            dates.extend(str(g.get(key, "待核")) for key in ("distinct_scored_targets", "non_overlapping_scored_origins"))
        if g["target"] == "interval":
            risks.append(
                [
                    trial_market_label(g),
                    vlabel,
                    str(g["horizon"]),
                    str(g["issued"]),
                    str(g["scored"]),
                    *dates,
                    loss(g.get("interval_score")),
                    loss(g.get("baseline_interval_score")),
                    fmt(g.get("coverage_pct"), "%"),
                    fmt(g.get("baseline_coverage_pct"), "%"),
                ]
            )
            continue
        val = g["brier"]
        rows.append(
            [
                {
                    "stock": "个股",
                    "sector": "行业",
                    "market": "大盘",
                    "funding": "资金条件",
                }.get(g["layer"], esc(g["layer"])),
                trial_market_label(g),
                str(g["horizon"]),
                TARGETS[g["target"]],
                vlabel,
                str(g["issued"]),
                str(g["scored"]),
                *dates,
                loss(val[0]),
                loss(val[1]),
                loss(val[2]),
            ]
        )
    if rows:
        content += detail(
            "查看逐市场登记和实际成绩",
            table(
                [
                    "层级",
                    "市场",
                    "交易日数",
                    "目标",
                    "方法版本",
                    "登记条数",
                    "已评分",
                    *date_headers,
                    "新误差",
                    "旧误差",
                    "频率误差",
                ],
                rows,
            ),
        )
    if risks:
        content += detail(
            "查看风险区间登记与到期覆盖",
            "<p>区间采用区间评分和覆盖率。评分越小越好，覆盖率是到期实际涨跌幅落在登记上下界内的比例。</p>"
            + table(
                [
                    "市场",
                    "方法版本",
                    "交易日数",
                    "登记条数",
                    "已评分",
                    *date_headers,
                    "新范围评分",
                    "历史范围评分",
                    "新范围覆盖率",
                    "历史范围覆盖率",
                ],
                risks,
            ),
        )
    news_trial = data.get("stock_news_trial") or {}
    news_groups = news_trial.get("groups", [])
    if news_trial.get("attached_rows"):
        content += (f"<p>公告对照已单独登记 {news_trial['attached_rows']} 项比较，最近一次在北京时间 "
                    f"{stamp(news_trial['last_attachment_at'])}。这些比较与原有个股判断配对，每条原预测只计一次。"
                    "表中的登记时间取自本地首存，网页首次公开时间另凭上线记录核实。</p>")
        archive_url = "https://github.com/nanless/global-investment-research/blob/main/equity/state/challenger_trials/news_registrations/"
        content += detail("逐批核对首发概率和原始依据", table(["市场", "收盘日期", "登记时间（北京时间）", "截止（北京时间）", "比较项"], [
            [trial_market_label(r), esc(r["origin"]), esc(stamp(r["issued_at"])),
             esc(stamp(r["latest_issue"])), link(archive_url + r["digest"] + ".json", str(r["rows"]) + " 项")]
            for r in news_trial["attachments"]
        ]))
    if news_groups:
        content += "<h3>公告能否改善个股的涨跌判断</h3><p>同一预测日期先对各股取平均，再剔除持有期重叠的日期。一日只观察概率误差。五日试验用登记后下一交易日收盘模拟建仓，扣除费用与滑点；有公告的留出日期和各项改善达到预登记门槛，才列为前瞻已验证。</p>"
        if news_trial.get("strict_us_protocol"):
            content += ("<p>严格美股公告试验有单独预登记的一日与五日两组检验。"
                        "原有公告试验按首发时的六条分组规则复算，各自保留留出样本。</p>")
        fixed = any(g.get("protocol_version") for g in news_groups)
        if fixed:
            content += "<p>固定目标日方案从登记中确定留出期。日期缺值仍占原位置。表中留出日同时列出已评分和原计划数。</p>"
        content += table(["市场", *(["公告试验版本"] if fixed else []), "持有交易日", "登记", "待结算", "不重叠已评分日期",
                          "已评分 / 计划留出日" if fixed else "留出已评分日期",
                          "有公告的结果", "技术", "加财务", "加公告", "加意外", "乱序对照", "反向对照", "结论"], [
            [trial_market_label(g), *([esc(g.get("protocol_version", "首发方案"))] if fixed else []),
             str(g["horizon"]), str(g["issued_rows"]), str(g["pending_rows"]), str(g["independent_dates"]),
             (f'{g["holdout_dates"]} / {g.get("planned_holdout_dates", "待核")}' if fixed else str(g["holdout_dates"])),
             str(g["event_matched_outcomes"]),
             *[loss(g["mean_brier"][k]) for k in ("price", "price_and_earnings", "news", "news_and_surprise", "shuffled", "reversed")],
             esc(g["status"])] for g in news_groups])
    else:
        content += "<p>个股公告的增量试验还没有可结算的独立预测日，暂不能核实公告是否改善判断。</p>"
    if data.get("late_in_current_run"):
        later = "、".join(
            esc(REGIONS.get(m, m)) + " " + str(n) + " 条"
            for m, n in data["late_in_current_run"].items()
        )
        content += f"<p>本次核查时已过当地登记时限的候选判断共涉及{later}，这些候选没有补记为事前成绩。</p>"
    return _section("candidate-trials", "开盘前登记与到期结算", content)


def render(root):
    folder = Path(root) / "equity/state"

    def load(name):
        return json.loads((folder / name).read_bytes())

    markets = load("market_challenger.json")
    sectors = load("sector_challenger.json")
    stocks = load("stock_challenger.json")
    trial = "challenger_trials/summary.json"
    trial_data = load(trial) if (folder / trial).exists() else None
    if trial_data is not None and (folder / "challenger_trials/news_registrations").is_dir():
        if __package__:
            from .stock_news_supplement import report as news_report
        else:
            from stock_news_supplement import report as news_report
        trial_data["stock_news_trial"] = news_report(Path(root), verify=False)
    return "".join(
        (
            tested_overview(markets, sectors, stocks),
            market_panel(markets, load("equity_funding_study.json")),
            sector_panel(sectors, load("sector_challenger_history.json")),
            stock_panel(stocks),
            source_panel(markets, sectors, stocks),
            trial_panel(
                trial_data,
                (folder / "challenger_trials/registrations").glob("*.json"),
                load("market_state.json")["as_of_cst"],
            ),
        )
    )
