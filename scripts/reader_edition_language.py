"""Display dated evidence without reintroducing superseded ratings."""

from html.parser import HTMLParser
import re


_PHRASES = {
    "当期原刊固定版": "本期固定链接",
    "历史原刊留痕": "历史发布记录",
    "原刊档案": "该期报告",
    "原刊截点": "该期截点",
    "原刊基准时点": "报告基准时点",
    "原刊基准": "报告基准",
    "原刊快照": "同期快照",
    "原刊观察线": "当时的观察线",
    "原刊观察": "报告观察",
    "原刊假设": "当时假设",
    "原刊列示": "当时列示",
    "原刊记录": "当时记录",
    "原刊估计": "当时估计",
    "原刊估算": "当时估算",
    "原刊复盘": "当时的复盘",
    "原刊计分": "当时的计分",
    "原刊标签": "当时的标签",
    "原刊当时": "当时的报告",
    "当时的原刊": "当时的报告",
    "原刊": "当时的报告",
    "原档案": "既有记录",
    "源档案": "资料来源",
}
_VISIBLE_ATTRIBUTES = {"alt", "aria-description", "aria-label", "placeholder", "title"}
_ATTRIBUTES = re.compile(r"""(?P<name>[\w:.-]+)\s*=\s*(?P<value>"[^"]*"|'[^']*'|[^\s>]+)""")
_INERT_ELEMENTS = {"script", "style"}
_DAILY_BODY = re.compile(r'<body\b[^>]*\bdata-doc-kind="daily"')
_PRESERVED_HTML = re.compile(r"<(?P<tag>script|style)\b[^>]*>.*?</(?P=tag)>|<!--.*?-->", re.I | re.S)
_PAST_BADGE = re.compile(
    r'<span class="vmark vm-[gbyr]">[●◆▲×]</span>'
    r'(?:<span class="vtag vt-lock">锁</span>)?'
    r'(?=\s*(?:当下底座|未来主攻|分歧观察|高危回避))'
)
_RATING_STANDALONE = re.compile(
    r'<strong>\s*(?:当下底座|未来主攻|分歧观察|高危回避)\s*</strong>(?:<br\s*/?>)?'
)
_RATING_ROW = re.compile(r'<tr class="row-[gbyr]"(?P<body>>.*?)</tr>', re.S)
_RATING_SVG_LABEL = re.compile(
    r'<text(?P<attributes>\s[^>]*)>(?P<label>当下底座|未来主攻|分歧观察|高危回避)</text>'
)
_DAILY_HISTORICAL_GROUPS = {
    "当下底座": "当时 A 组",
    "未来主攻": "当时 B 组",
    "分歧观察": "当时 C 组",
    "高危回避": "当时 D 组",
}


def reader_copy(text: str) -> str:
    for previous, current in _PHRASES.items():
        text = text.replace(previous, current)
    return text


def _reader_attribute(match: re.Match[str]) -> str:
    if match["name"].lower() not in _VISIBLE_ATTRIBUTES:
        return match[0]
    value_start = match.start("value") - match.start()
    return match[0][:value_start] + reader_copy(match["value"])


class _ReaderCopy(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=False)
        self.line_offsets = [0, *(match.end() for match in re.finditer("\n", html))]
        self.inert = False
        self.replacements = []

    def _record(self, original: str, replacement: str) -> None:
        if original != replacement:
            line, column = self.getpos()
            start = self.line_offsets[line - 1] + column
            self.replacements.append((start, start + len(original), replacement))

    def handle_starttag(self, tag, attrs):
        self.inert = tag in _INERT_ELEMENTS
        original = self.get_starttag_text()
        self._record(original, _ATTRIBUTES.sub(_reader_attribute, original))

    def handle_endtag(self, tag):
        if tag in _INERT_ELEMENTS:
            self.inert = False

    def handle_data(self, data):
        if not self.inert:
            self._record(data, reader_copy(data))


def _remove_daily_rating_badges(fragment: str) -> str:
    def uncolor_row(match: re.Match[str]) -> str:
        return "<tr" + match["body"] + "</tr>" if _PAST_BADGE.search(match["body"]) else match[0]

    def neutral_label(match: re.Match[str]) -> str:
        attributes = re.sub(r'fill="#[0-9A-Fa-f]{6}"', 'fill="#475569"', match["attributes"])
        return "<text" + attributes + ">" + _DAILY_HISTORICAL_GROUPS[match["label"]] + "</text>"

    fragment = _RATING_ROW.sub(uncolor_row, fragment)
    fragment = _PAST_BADGE.sub("", fragment)
    fragment = _RATING_STANDALONE.sub("", fragment)
    return _RATING_SVG_LABEL.sub(neutral_label, fragment)


def clean_reader_html(html: str) -> str:
    """Clean display copy on generated pages while preserving evidence and markup."""
    if _DAILY_BODY.search(html):
        pieces = []
        end = 0
        for preserved in _PRESERVED_HTML.finditer(html):
            pieces.extend((_remove_daily_rating_badges(html[end:preserved.start()]), preserved[0]))
            end = preserved.end()
        pieces.append(_remove_daily_rating_badges(html[end:]))
        html = "".join(pieces)
    if not any(phrase in html for phrase in ("原刊", "原档案", "源档案")):
        return html
    parser = _ReaderCopy(html)
    parser.feed(html)
    parser.close()
    output = []
    cursor = 0
    for start, end, replacement in parser.replacements:
        output.extend((html[cursor:start], replacement))
        cursor = end
    output.append(html[cursor:])
    return "".join(output)


_A_SHARE_SUMMARY = "四色评级、2026Q3 核心财报与重磅事件摘要"
_HK_SUMMARY = "四色评级、税类与核心安全锚摘要"
_US_SUMMARY = "预期市盈率与定位"
_US_SUMMARY_EVIDENCE = "核心财务/政策锚点与安全锚（严低于现价）"
_HK_DETAILS = "贵不贵、税类与波动"
_US_DETAILS = "贵不贵与波动档"
_A_SHARE_RISKS = "风险与安全锚（均低于现价）"
_STRATEGY_AND_FUNDS = "操作边界与低费替身"
_LEGACY_SECTOR_HEADERS = {"阵营与状态", "阵营与红绿灯"}
_OLD_ACTION = {
    "四色动作", "普通人当前动作", "普通人动作与安全锚",
    "普通人现阶段动作", "现阶段操作指令", "当前红灯期定位",
    *_LEGACY_SECTOR_HEADERS,
}
_TABLE_COLUMNS = {
    _A_SHARE_SUMMARY: "财报与事件记录",
    _HK_SUMMARY: "财务、事件与税务记录",
    _US_SUMMARY: "预期市盈率记录",
    _US_SUMMARY_EVIDENCE: "财务与政策记录",
    _HK_DETAILS: "估值与税务记录",
    _US_DETAILS: "估值记录",
    _A_SHARE_RISKS: "风险记录",
    _STRATEGY_AND_FUNDS: "相关基金记录",
}
_MD_BREAK = re.compile(r"<br\s*/?>", re.I)
_MD_RULE = re.compile(r":?-+:?")
_SUMMARY_RATING = re.compile(
    r"^[🟢🟡🔵🔴]\s*(?:🔒\s*)?(?:当下底座|未来主攻|分歧观察|高危回避)\s*(?P<note>（[^）]*）)?$"
)
_FLAGSHIP_CHECKLIST = {
    "> - **双钥匙纪律（读下表 76 股铁律）**：":
        "> 该期防守示例采用股票上限 40%、单股上限 8%、跨市场 AI 与科技合计上限 20%。",
    "> - **🔑 钥匙二（四色绝对隔离":
        "> 表内列出当时的公司观察和资料。当前评级及其来源可在股票核查页面查看。",
    '> ☐ **1. 标签与安全锚为“是”**：':
        "> ☐ **1. 同日行情与估值口径**　核对交易日、盈利分母和交易费用。",
    '> ☐ **1. 阵营与路由核对为“是”**：':
        "> ☐ **1. 渠道与费用**　区分离岸与境内的基金份额。两地股票按同日收盘和同一汇率口径比价。",
    "> ☐ **1. 标签与黄金锁核对**：":
        "> ☐ **1. 渠道与黄金仓位**　核对基金份额、费率及当期黄金风控结果。",
}
_ROLE_COUNTS = re.compile(
    r"[（(]\d+\s*只\s*🟢\s*当下底座\s*/[^）)]+[）)]|"
    r"[：:]\d+\s*🟢\s*/\s*\d+\s*🔵\s*/\s*\d+\s*🟡\s*/\s*\d+\s*🔴(?=[）)])"
)
_MARKET_RATING_CHARTS = {
    "a-share": "<!-- CHART_A7 -->",
    "hk-stock": "<!-- CHART_H7 -->",
    "us-stock": "<!-- CHART_U7 -->",
}
_RATING_LABELS = {
    "lower": "估值低于同行",
    "near": "估值接近同行",
    "higher": "估值高于同行",
    "pending": "评级待核",
}


def _markdown_cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip()[1:-1])]


def _neutral_cell(heading: str, cell: str) -> str:
    if (
        heading == "当下（红灯防守期）最稳妥做法"
        and cell.startswith("趁 11 月 25 日小米/哔哩哔哩反抽")
        and "11/30 遭明晟剔除" in cell
        and "12 月 4 日恒生系列季检" in cell
    ):
        return (
            "当时记录的观察事项包括 11 月 25 日小米和哔哩哔哩反弹、"
            "11 月 30 日明晟成分调整及 12 月 4 日恒生系列季检。"
        )
    if heading in {_HK_DETAILS, _US_DETAILS}:
        parts = _MD_BREAK.split(cell, maxsplit=1)
        return parts[1] if len(parts) == 2 and parts[0].startswith(tuple("🟢🟡🔵🔴")) else cell
    if heading in {_A_SHARE_SUMMARY, _HK_SUMMARY}:
        first, _, remaining = cell.partition("；")
        rating = _SUMMARY_RATING.fullmatch(first)
        if rating:
            date_note = (rating["note"] or "").strip("（）").removesuffix("先避短压")
            return "；".join(part for part in (date_note, remaining) if part) or "—"
    if heading == _US_SUMMARY:
        return re.sub(r"\s*·\s*[🟢🟡🔵🔴][^；]*$", "", cell)
    if heading == _US_SUMMARY_EVIDENCE:
        return "；".join(
            part for part in cell.split("；") if not part.lstrip().startswith(("锚 ", "锚点", "安全锚"))
        ) or "—"
    if heading == _A_SHARE_RISKS:
        return re.split(r"<br\s*/?>\s*安全锚", cell, maxsplit=1, flags=re.I)[0]
    if heading == _STRATEGY_AND_FUNDS:
        return cell.partition("替身")[2].strip() or "—"
    return cell


def _flagship_prose(line: str) -> str:
    for lead, replacement in _FLAGSHIP_CHECKLIST.items():
        if line.startswith(lead):
            return replacement + line[len(line.rstrip("\r\n")):]
    return (
        _ROLE_COUNTS.sub("", line)
        .replace("零金矿 🟢！", "")
        .replace("每只买点/观察安全锚均严格低于现价；", "")
        .replace("及 6 只高危回避股", "")
        .replace("每行均显式标明四色评级，“—”表示非核心锚或公网未披露核验值，严守零编造原则。",
                 "每行列示同期公司观察。“—”表示该项缺少可核对的记录。")
    )


def strip_flagship_legacy_ratings(markdown: str) -> str:
    """Project the known handbook tables onto their dated observations and facts."""
    lines = markdown.splitlines(keepends=True)
    output = []
    i = 0
    while i < len(lines):
        text = lines[i].strip()
        if not (text.startswith("|") and text.endswith("|") and i + 1 < len(lines)):
            output.append(_flagship_prose(lines[i]))
            i += 1
            continue
        headings = _markdown_cells(lines[i])
        rules = _markdown_cells(lines[i + 1])
        omitted = _OLD_ACTION
        if _LEGACY_SECTOR_HEADERS.intersection(headings):
            omitted = _OLD_ACTION | {"景气与估值"}
        keep = [n for n, heading in enumerate(headings) if heading not in omitted]
        needs_projection = (
            len(keep) < len(headings)
            or "当下（红灯防守期）最稳妥做法" in headings
            or any(heading in _TABLE_COLUMNS for heading in headings)
        )
        if not needs_projection or len(rules) != len(headings) or not all(_MD_RULE.fullmatch(rule) for rule in rules):
            output.append(lines[i])
            i += 1
            continue
        end = i + 2
        while end < len(lines) and lines[end].strip().startswith("|") and lines[end].strip().endswith("|"):
            end += 1
        rows = [_markdown_cells(line) for line in lines[i + 2:end]]
        if len(keep) == 0 or any(len(row) != len(headings) for row in rows):
            output.extend(lines[i:end])
        else:
            table = [[_TABLE_COLUMNS.get(h, h) for h in headings], rules]
            table.extend([_neutral_cell(heading, cell) for heading, cell in zip(headings, row)] for row in rows)
            for row, source in zip(table, lines[i:end]):
                newline = source[len(source.rstrip("\r\n")):]
                output.append("| " + " | ".join(row[n] for n in keep) + " |" + newline)
        i = end
    return "".join(output)


def current_rating_charts(charts: dict[str, str], stocks: list[dict], market: str) -> dict[str, str]:
    """Replace only the active handbook's old ranking figure with rated sample counts."""
    market = market.replace("_", "-")
    slot = _MARKET_RATING_CHARTS[market]
    counts = dict.fromkeys(_RATING_LABELS, 0)
    for stock in stocks:
        if stock.get("market") != market:
            continue
        status = stock.get("rating_status")
        if status not in counts or not stock.get("rating_day"):
            status = "pending"
        counts[status] += 1
    total = sum(counts.values())
    track = 348
    rows = []
    for i, (status, count) in enumerate(counts.items()):
        y = 20 + i * 31
        label = _RATING_LABELS[status]
        fill = "#475569" if status == "pending" else "#1d4ed8"
        span = track * count / max(total, 1)
        rows.extend((
            f'<text x="133" y="{y + 11}" font-size="11" fill="#172033" text-anchor="end">{label}</text>',
            f'<rect x="146" y="{y}" width="{track}" height="14" rx="3" fill="#e2e8f0"/>',
            f'<rect x="146" y="{y}" width="{span:.2f}" height="14" rx="3" fill="{fill}"/>' if count else "",
            f'<text x="509" y="{y + 11}" font-size="11" fill="#172033">{count} 只</text>',
        ))
    if market == "us-stock" and counts["pending"]:
        pending_note = (
            "待核组表示本期尚未完成同日收盘与财年盈利的交叉核对"
            "（如美国证监会官方年报披露接口临时限流时暂留待核，不以过期或未核数据凑数）。"
        )
    else:
        pending_note = (
            "待核组表示本期同市场同行可比样本不足 3 家，"
            "或财年盈利与同日收盘原件尚未完成交叉核对，暂不强行分组。"
        )
    title = "图 {{CHART_NUM}}：本期股票评级覆盖"
    chart = (
        '<div class="chart-box visual-chart-box">'
        f'<div class="chart-title">{title}</div>'
        f'<div class="chart-sub">同一市场共 {total} 只股票，每条浅色轨道对应全样本。</div>'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 150" width="100%" role="img"'
        f' aria-label="{title}">'
        + "".join(rows)
        + '</svg><div class="chart-note">估值分组来自同市场、同行业、同交易日且有可比年度盈利的样本。'
        + pending_note
        + '分组仅表示相对估值，买卖还需结合风险、费用及账户状况。</div></div>'
    )
    return {**charts, slot: chart}
