import unittest

from scripts.reader_edition_language import (
    clean_reader_html,
    current_rating_charts,
    strip_flagship_legacy_ratings,
)


class ReaderEditionLanguageTests(unittest.TestCase):
    def test_public_prose_is_cleaned_without_changing_sources_or_assets(self):
        evidence = (
            '<!-- 原刊证据 -->\n'
            '<script type="application/json">{"text":"原刊记录","url":"原档案"}</script>\n'
            '<style>.review::after { content: "原档案" }</style>\n'
        )
        rendered = clean_reader_html(
            evidence
            + '<p title="原档案参考" data-title="原刊" aria-label="原刊截点">原刊记录\n'
              '<a href="https://example.test/原刊" aria-description="原刊复盘">查看原刊</a></p>'
              '<svg><text>原刊估计</text></svg>'
        )
        self.assertEqual(
            rendered,
            evidence
            + '<p title="既有记录参考" data-title="原刊" aria-label="该期截点">当时记录\n'
              '<a href="https://example.test/原刊" aria-description="当时的复盘">查看当时的报告</a></p>'
              '<svg><text>当时估计</text></svg>',
        )
        self.assertEqual(clean_reader_html(rendered), rendered)

    def test_observation_and_filing_survive_while_archived_actions_do_not(self):
        handbook = (
            '| 公司（10 字白话业务） | 贵不贵与波动档 | 业绩与政策实况（1 句人话） | 普通人动作与安全锚 |\n'
            '| :--- | :---: | ---: | :--- |\n'
            '| 英伟达 `NVDA` | 🟡 低估 · 高波<br>9.1–10.7 倍预期 | 三季营收 1,158 亿美元 | 🔵 锁仓主攻<br>锚 $130–$140 |\n'
            '\n'
            '| 所属赛道 | 公司名称（代码） | 四色评级、税类与核心安全锚摘要 |\n'
            '| :--- | :--- | :--- |\n'
            '| 香港金融 | 测试股份 `01988` | 🟢 当下底座（11/27 盘前 38.10 折价配售先避短压）；港股通代扣资料 |\n'
            '\n'
            '| 政策法定分类 | 信用评级 |\n'
            '| :--- | :--- |\n'
            '| 投资级 | AA |\n'
            '<!-- CHART_A6 -->\n'
            '<!-- CHART_A7 -->\n'
            '<!-- CHART_H7 -->\n'
            '<!-- CHART_U7 -->\n'
            '| 账户现状 | 当下（红灯防守期）最稳妥做法 | 千万不能踩的坑 |\n'
            '| :--- | :--- | :--- |\n'
            '| 重仓科网 | 趁 11 月 25 日小米/哔哩哔哩反抽或 12 月 4 日恒生系列季检，'
            '清掉高危回避标的及 11/30 遭明晟剔除的成分 | 保留已披露交易事实 |\n'
            '> - **🔑 钥匙二（四色绝对隔离）**：旧的买卖指令。\n'
            '> 核对 16:06 不可撤单竞价及 6 只高危回避股。\n'
            '*注：每行均显式标明四色评级，“—”表示非核心锚或公网未披露核验值，严守零编造原则。*\n'
            '全池由 46 只扩容至 80 只（20 只 🟢 当下底座 / 33 只 🔵 未来主攻）；交易日为 11 月 24 日。\n'
        )
        projected = strip_flagship_legacy_ratings(handbook)
        self.assertEqual(projected.count("\n"), handbook.count("\n"))
        self.assertIn("估值记录 | 业绩与政策实况", projected)
        self.assertIn("9.1–10.7 倍预期 | 三季营收 1,158 亿美元", projected)
        self.assertIn("11/27 盘前 38.10 折价配售；港股通代扣资料", projected)
        self.assertIn("| 政策法定分类 | 信用评级 |\n| :--- | :--- |\n| 投资级 | AA |", projected)
        self.assertIn("<!-- CHART_A6 -->", projected)
        self.assertIn("<!-- CHART_A7 -->", projected)
        self.assertIn("11 月 30 日明晟成分调整及 12 月 4 日恒生系列季检", projected)
        self.assertIn("保留已披露交易事实", projected)
        self.assertIn("核对 16:06 不可撤单竞价。", projected)
        self.assertIn("每行列示同期公司观察。", projected)
        self.assertIn("全池由 46 只扩容至 80 只；交易日为 11 月 24 日。", projected)
        for legacy in ("🟡", "🟢", "🔵", "锁仓主攻", "先避短压", "旧的买卖指令", "$130–$140", "高危回避", "四色评级"):
            self.assertNotIn(legacy, projected)
        self.assertEqual(strip_flagship_legacy_ratings(projected), projected)

    def test_rating_chart_counts_only_selected_market_with_evidence(self):
        charts = {"<!-- CHART_A6 -->": "other figure", "<!-- CHART_A7 -->": "old figure"}
        rated = {"market": "a-share", "rating_status": "lower", "rating_day": "2026-12-03"}
        stocks = [
            rated,
            rated.copy(),
            {**rated, "rating_status": "higher"},
            {**rated, "rating_day": ""},
            {**rated, "market": "hk-stock"},
        ]
        result = current_rating_charts(charts, stocks, "a_share")
        output = result["<!-- CHART_A7 -->"]
        self.assertEqual(charts["<!-- CHART_A7 -->"], "old figure")
        self.assertEqual(result["<!-- CHART_A6 -->"], "other figure")
        self.assertIn("同一市场共 4 只股票", output)
        self.assertEqual(output.count('width="174.00"'), 1)
        self.assertEqual(output.count('width="87.00"'), 2)
        self.assertNotIn('width="0.00"', output)
        self.assertIn(">0 只</text>", output)
        self.assertIn("评级待核", output)

    def test_daily_historical_actions_keep_conditions_but_remove_standalone_badges(self):
        chart_label = '<text fill="#15803d">当下底座</text>'
        blob = '<script type="application/json">{"label":"当下底座","color":"#15803d"}</script>'
        html = (
            '<body data-doc-kind="daily">'
            '<table><tr class="row-g"><td><strong><span class="vmark vm-g">●</span>当下底座'
            '</strong><br/>11 月 27 日收 20.5 元；若低于 19 元先核公告。</td></tr></table>'
            '<p>收盘时仍处<span class="vmark vm-y">▲</span>分歧观察。</p>'
            '<svg>' + chart_label + '</svg>' + blob + '<!-- ' + chart_label + ' --></body>'
        )
        output = clean_reader_html(html)
        self.assertNotIn('class="row-g"', output)
        self.assertNotIn('class="vmark', output)
        self.assertIn("<td>11 月 27 日收 20.5 元；若低于 19 元先核公告。</td>", output)
        self.assertIn("<p>收盘时仍处分歧观察。</p>", output)
        self.assertIn('<svg><text fill="#475569">当时 A 组</text></svg>', output)
        self.assertIn(blob, output)
        self.assertIn("<!-- " + chart_label + " -->", output)
        self.assertEqual(clean_reader_html(output), output)
