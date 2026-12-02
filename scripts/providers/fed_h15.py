"""Read the Federal Reserve's distribution of Treasury constant-maturity yields."""

import csv
from datetime import date, datetime
from decimal import Decimal
from html import unescape
import io
import re


def _text(markup):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _table_release_date(page):
    stamp = re.search(r'<div class="dates">Release date: (.*?)</div>', page)
    if not stamp or '<span class="tableunit">Yields in percent per annum</span>' not in page:
        raise ValueError("美联储 H.15 刊期或收益率单位不符")
    return datetime.strptime(stamp.group(1), "%B %d, %Y").date()


def release_rows(raw, release_date):
    """Read H.15 observation dates from the table headers, with Treasury footnotes."""
    page = raw.decode("utf-8-sig")
    if _table_release_date(page) != date.fromisoformat(release_date):
        raise ValueError("美联储 H.15 刊期不符")
    table = re.search(r'<table id="h15table"[^>]*>(.*?)</table>', page, re.S)
    treasury = {
        "9": ("us", "Nominal 9"),
        "10": ("tips", "Inflation indexed 10"),
    }
    for note in treasury:
        text = re.search(rf'<a name="fn{note}">.*?</p>', page, re.S)
        if not text or "Source: U.S. Treasury." not in _text(text.group()):
            raise ValueError("美联储 H.15 缺美国财政部原始口径说明")
    if not table:
        raise ValueError("美联储 H.15 收益率表缺失")
    table = table.group(1)
    days = {
        column: datetime.strptime(_text(raw_day).rstrip("*"), "%Y %b %d").date().isoformat()
        for column, raw_day in re.findall(r'<th id="(col\d+)"[^>]*>(.*?)</th>', table, re.S)
    }
    if not days or len(set(days.values())) != len(days) or max(days.values()) > release_date:
        raise ValueError("美联储 H.15 观察日无效")

    group = None
    rows = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.S):
        header = re.search(r'<th\b([^>]*)class="stub in(\d+)"[^>]*>(.*?)</th>', row, re.S)
        if not header:
            continue
        attrs, depth, title = header.groups()
        if depth != "4":
            group = None
            note = re.search(r'href="#fn(9|10)"', title)
            if depth == "3" and note:
                group, label = treasury[note.group(1)]
                if _text(title) != label:
                    raise ValueError("美联储 H.15 名义或实际收益率系列不符")
            continue
        if group is None:
            continue
        tenor = re.fullmatch(r"(\d+)-(month|year)", _text(title))
        if not tenor:
            raise ValueError("美联储 H.15 期限无效")
        row_id = re.search(r'\bid="([^"]+)"', attrs).group(1)
        key = f"{group}_{tenor[1]}{tenor[2][0].upper()}"
        for headers, cell in re.findall(r'<td\b[^>]*headers="([^"]+)"[^>]*>(.*?)</td>', row, re.S):
            heading, column = headers.split()[-2:]
            if heading != row_id or column not in days:
                raise ValueError("美联储 H.15 数据列与观察日不符")
            if value := _text(cell):
                rows.append((key, days[column], value))
    if not rows or {key.split("_")[0] for key, _, _ in rows} != {"us", "tips"}:
        raise ValueError("美联储 H.15 缺名义或实际收益率")
    return rows


def nominal_download_rows(raw):
    """Cross-check the nominal H.15 rows using the Board's dated CSV download."""
    records = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    if len(records) < 7 or any(not row for row in records[:6]):
        raise ValueError("美联储 H.15 CSV 缺少元数据或观察")
    _, unit, multiplier, _, unique, series = records[:6]
    if (
        unit[0] != "Unit:"
        or multiplier[0] != "Multiplier:"
        or series[0] != "Time Period"
        or unit[1:] != ["Percent:_Per_Year"] * (len(series) - 1)
        or multiplier[1:] != ["1"] * (len(series) - 1)
        or unique[1:] != ["H15/H15/" + code for code in series[1:]]
    ):
        raise ValueError("美联储 H.15 CSV 单位或系列身份不符")
    keys = []
    for code in series[1:]:
        match = re.fullmatch(r"RIFLGFC([MY])(\d{2})_N\.B", code)
        if not match:
            raise ValueError("美联储 H.15 CSV 期限不符")
        keys.append(f"us_{int(match[2])}{match[1]}")
    rows = []
    for day, *values in records[6:]:
        if len(values) != len(keys):
            raise ValueError("美联储 H.15 CSV 日期与期限列不符")
        rows.extend((key, day, value) for key, value in zip(keys, values) if value)
    return rows


def verify_nominal_download(primary_rows, raw, days):
    """Require both sources to cover every nominal field on the two comparison dates."""
    if len(days) != 2 or days[0] >= days[1]:
        raise ValueError("美联储 H.15 名义收益率交叉核对日期无效")
    expected = {
        (key, day): Decimal(value)
        for key, day, value in primary_rows
        if key.startswith("us_") and day in days
    }
    download = nominal_download_rows(raw)
    actual = {(key, day): Decimal(value) for key, day, value in download}
    if (
        set(day for _, day in expected) != set(days)
        or actual.keys() != expected.keys()
        or len(actual) != len(download)
    ):
        raise ValueError("美联储 H.15 名义收益率交叉核对缺期限或日期")
    if any(not value.is_finite() or value != expected[key] for key, value in actual.items()):
        raise ValueError("美联储 H.15 名义收益率交叉核对读数有分歧")
