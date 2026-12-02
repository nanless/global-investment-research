"""Publication contracts for index observations and their reader-facing headings."""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from math import isfinite
from urllib.parse import urlsplit

LAST_LEGACY_EDITION = "2026-12-02_1800"
FIRST_VERIFIED_EDITION = LAST_LEGACY_EDITION
MARKETS = ("a_share", "hk_stock", "us_stock")
GOLD_LABELS = {
    "cmd_XAU": "国际现货", "cmd_GC": "国际期金", "cmd_AU0": "国内期金",
    "cmd_Au9999": "国内现货", "cmd_XAG": "国际白银", "cmd_AG0": "国内白银",
}


def gold_matrix_errors(rows, *, require_fields):
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return ["黄金指数矩阵须列出六个优先标的"]
    if [row.get("id") for row in rows] != list(GOLD_LABELS):
        return ["黄金指数矩阵的标的或先后顺序不符"]
    errors = []
    for rank, row in enumerate(rows, 1):
        for field, expected in (("rank", rank), ("tier_label", GOLD_LABELS[row["id"]])):
            if (require_fields or field in row) and (type(row.get(field)) is not type(expected) or row[field] != expected):
                errors.append(f"{row['id']} 的 {field} 须为 {expected}")
    return errors


def equity_index_heading(state):
    stamp = datetime.fromisoformat(state["as_of_cst"])
    if stamp.utcoffset() != timedelta(hours=8):
        raise ValueError("权益刊头须使用北京时间")
    return f"## 三市场和黄金（截至{stamp:%Y-%m-%d %H:%M}北京时间）"


def synchronize_heading(markdown, state):
    text, count = re.subn(r"^## 三市场和黄金（截至[^\n]*）[ \t]*$", lambda _: equity_index_heading(state),
                          markdown, flags=re.MULTILINE)
    if count != 1:
        raise ValueError("权益总索引须有唯一的三市场和黄金刊头")
    edition = state.get("edition_id")
    if not edition:
        return text
    parts = re.fullmatch(r"(\d{4}-\d{2}-\d{2}_\d{4})(?:_(r\d+))?", edition)
    if not parts:
        raise ValueError("权益总索引期号无效")
    revision = f"_{parts[2]}" if parts[2] else ""
    names = []
    has_new = False
    for market in MARKETS:
        new_name = f"{parts[1]}_{market}{revision}.md"
        pointer = state.get("markets", {}).get(market, {}).get("latest_daily", "")
        actual = pointer.removeprefix("daily/") if pointer else new_name
        has_new |= actual == new_name
        names.append(f"({actual})")
    # A fully carried edition can link the same historical dailies on multiple rows.
    # Never retimestamp any of those source rows.
    if not has_new:
        return text
    lines = text.splitlines(keepends=True)
    matched = [i for i, line in enumerate(lines) if line.startswith("|") and all(name in line for name in names)]
    if len(matched) != 1:
        raise ValueError("权益总索引应有一行链接当班全部三市稿件")
    line = matched[0]
    label = datetime.fromisoformat(state["as_of_cst"]).strftime("%Y-%m-%d %H:%M")
    lines[line], count = re.subn(r"^(\|\s*\*\*)\d{4}-\d{2}-\d{2} \d{2}:\d{2}(\*\*)",
                                 lambda m: m[1] + label + m[2], lines[line], count=1)
    if not count:
        raise ValueError("权益索引本班稿件行缺少资料截点")
    return "".join(lines)


def _finite(value):
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def _positive(value):
    return _finite(value) and value > 0


def _day(value):
    try:
        return date.fromisoformat(value).isoformat() == value
    except (TypeError, ValueError):
        return False


def _source_url(value):
    try:
        u = urlsplit(value) if isinstance(value, str) else None
        return bool(u and u.scheme == "https" and u.hostname and not u.username and not u.password)
    except ValueError:
        return False


def comparison_errors(state, core):
    """Validate displayed returns against original comparison inputs, including a sealed legacy edition."""
    edition = state.get("edition_id", "")
    if edition < FIRST_VERIFIED_EDITION:
        return []
    modern = edition > LAST_LEGACY_EDITION
    same_edition = isinstance(core, dict) and core.get("edition_id") == edition
    errors = []
    for market in MARKETS:
        for row in state.get("markets", {}).get(market, {}).get("index_matrix", []):
            if not isinstance(row, dict) or row.get("change_pct") is None:
                continue
            symbol = row.get("id")
            observed = row.get("observation_date") or row.get("quote_date")
            change, value = row.get("change_pct"), row.get("value")
            if not _day(observed) or not _positive(value) or not _finite(change):
                errors.append(f"{symbol} 涨跌幅缺少有效观察日、点位或百分比")
                continue
            source = row.get("previous_source_url")
            kind = row.get("comparison_basis", "previous_close")
            day, price = row.get("previous_observation_date"), row.get("previous_value")
            explicit = _day(day) and day < observed and _positive(price)
            if modern and (not explicit or kind not in ("previous_close", "provider_reference") or
                           not _source_url(source)
                           or "comparison_basis" not in row):
                errors.append(f"{symbol} 须列出比较值、前次观察日期、基准类型和原始 HTTPS 出处")
                continue
            if kind == "provider_reference":
                if not isinstance(row.get("comparison_note"), str) or not row["comparison_note"].strip():
                    errors.append(f"{symbol} 须解释报价方比较基准和日线前收的不同")
                    continue
            else:
                source_series = core.get("series") if same_edition else {}
                series = source_series.get(symbol) if isinstance(source_series, dict) else None
                bars = series.get("bars") if isinstance(series, dict) else None
                bars = bars if isinstance(bars, list) else []
                # Compare only a demonstrably adjacent pair from the same edition.
                for previous, current in zip(bars, bars[1:]):
                    if isinstance(current, list) and current and current[0] == observed:
                        if (not isinstance(previous, list) or len(previous) < 5
                                or not _day(previous[0]) or not _positive(previous[4])):
                            errors.append(f"{symbol} 日线分片中的比较值无效")
                            break
                        if explicit and (day != previous[0] or abs(price - previous[4]) > 1e-6 * price):
                            errors.append(f"{symbol} 所列前收与同一分片的原始比较值不同")
                        day, price = previous[0], previous[4]
                        break
            if not _positive(price) or not _day(day) or day >= observed:
                errors.append(f"{symbol} 无同口径前收凭证，须将涨跌留空")
            elif abs(change - (value / price - 1) * 100) > .01000001:
                errors.append(f"{symbol} 涨跌幅 {change}% 与 {day} 比较值 {price} 复算不符")
    return errors


class _IndexMoves(HTMLParser):
    def __init__(self):
        super().__init__()
        self.moves = {}
        self.active = None
        self.reading = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "button" and "idx-tile" in (attrs.get("class") or "").split():
            self.active = (attrs.get("data-kline-tab"), attrs.get("data-kline-jump"))
        if self.active and tag == "span" and "idx-tile-chg" in (attrs.get("class") or "").split():
            self.reading = True

    def handle_data(self, text):
        if self.reading:
            self.moves.setdefault(self.active, []).append(text.strip())

    def handle_endtag(self, tag):
        if tag == "span":
            self.reading = False
        if tag == "button":
            self.active = None


def published_move_errors(markup, matrix):
    reader = _IndexMoves()
    reader.feed(markup)
    errors = []
    for market in MARKETS:
        for row in matrix[market]:
            change = row["change_pct"]
            key = (market, row["id"])
            text = reader.moves.get(key)
            expected = "涨跌待核" if change is None else f"{change:+.2f}%"
            if not text or not all(value.split()[-1:] == [expected] for value in text):
                errors.append(f"{row['id']} 门户指数涨跌须显示 {expected}")
    return errors


if __name__ == "__main__":
    import json
    from pathlib import Path
    from state_transaction import state_read_lock

    root = Path(__file__).resolve().parents[1]
    with state_read_lock(root):
        state = json.loads((root / "equity/state/market_state.json").read_bytes())
        index = (root / "equity/daily/INDEX.md").read_text(encoding="utf-8")
        print(synchronize_heading(index, state), end="")
