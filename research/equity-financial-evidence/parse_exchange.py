"""Reproduce comparative exchange-report lines from original PDF bytes."""

import re
import unicodedata

from scripts.gir_core.pdf_text import open_pdf_bytes

NUMBER = r"[-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\)"


def number(text):
    raw = text.strip().replace(",", "").replace("−", "-")
    return float("-" + raw[1:-1] if raw.startswith("(") else raw)


def pages(raw):
    with open_pdf_bytes(raw) as pdf:
        return [
            "\n".join(unicodedata.normalize("NFKC", line).strip() for line in page.get_text().splitlines())
            for page in pdf
        ]


def pair_after(text, label):
    pattern = re.compile(r"^" + label + r"\s*\n(" + NUMBER + r")\s*\n(" + NUMBER + r")\s*$", re.M)
    pairs = {tuple(number(val) for val in match.groups()) for match in pattern.finditer(text)}
    if len(pairs) != 1:
        raise ValueError(f"该财务行的两期数据无法唯一读取 {label}")
    return list(pairs.pop())


def _section(all_pages, heading, expected_year):
    match = [(i, part) for i, page in enumerate(all_pages)
             if (part := re.search(rf"(?m)^{heading}$", page))]
    if len(match) != 1:
        raise ValueError(f"合并财务表不唯一 {heading}")
    index, tag = match[0]
    joined = "\n".join((all_pages[index][tag.end():], *all_pages[index + 1:index + 4]))
    joined = re.split(r"(?m)^母公司(?:合并)?(?:利润|现金流量)表$|^合并(?:利润|现金流量|资产负债)表$", joined)[0]
    compact = re.sub(r"\s+", "", joined[:350])
    expected_years = (str(expected_year) + "年", str(expected_year - 1) + "年")
    if not all(year in compact for year in expected_years) or "1-9" not in compact and "1—9" not in compact:
        raise ValueError(f"无法证明当年与上年同为前三季度 {heading}")
    if compact.index(expected_years[0]) >= compact.index(expected_years[1]):
        raise ValueError(f"合并财务表两期顺序无法验证 {heading}")
    if re.search(r"人民币百万元|单位:百万元", compact):
        scale = "millions"
    elif re.search(r"人民币千元|单位:千元", compact):
        scale = "thousands"
    elif re.search(r"单位:元|人民币元|单位:人民币元", compact):
        scale = "units"
    else:
        raise ValueError(f"合并财务表缺少明确的人民币金额单位 {heading}")
    return index + 1, scale, joined


def mainland_ytd(raw, code, expected_year=2026):
    all_pages = pages(raw)
    first = "\n".join(all_pages[:2])
    if (not re.search(r"(?:证券|股票)代码\s*:\s*" + re.escape(code) + r"(?!\d)", first)
            or not re.search(rf"{expected_year}\s*年\s*第三季度报告", first)):
        raise ValueError("季度财报与证券代码或报告年度不匹配")
    income_page, scale, income = _section(all_pages, r"(?:未经审计)?合并利润表", expected_year)
    cash_page, cash_scale, cash = _section(all_pages, r"(?:未经审计)?合并现金流量表", expected_year)
    if scale != cash_scale:
        raise ValueError("收入与现金流的报表单位不一致")
    revenue_label = r"其中\s*:\s*营业收入" if re.search(r"(?m)^其中\s*:\s*营业收入$", income) else r"[一二]、营业(?:总)?收入"
    rows = {
        "revenue": pair_after(income, revenue_label),
        "operating_profit": pair_after(income, r"(?:[一二三四五]、)?营业利润(?:\s*\([^\n]*(?:\n列\))?)?"),
        "operating_cash_flow": pair_after(cash, "经营活动产生的现金流量净额"),
    }
    return rows, scale, (income_page, cash_page)


def pdf_result_pair(page, label, columns):
    lines = page.splitlines()
    matches = []
    for position, line in enumerate(lines):
        if line != label:
            continue
        rest = [row for row in lines[position + 1:] if row]
        if len(rest) > max(columns) and all(re.fullmatch(NUMBER, rest[i]) for i in columns):
            matches.append([number(rest[i]) for i in columns])
    if len(matches) != 1:
        raise ValueError(f"无法核实港股原表金额列 {label}")
    return matches[0]


def hk_results(raw, code):
    all_pages = pages(raw)
    head = "\n".join(all_pages[:2])
    if code == "01810.HK" and "Stock Codes: 1810 (HKD counter)" in head:
        return {name: pdf_result_pair(all_pages[7], label, (0, 1)) for name, label in (
            ("revenue", "Revenue"), ("operating_profit", "Operating profit"),
        )}, "millions", "第 8 页，2026 年与 2025 年当季对照"
    if code == "09988.HK" and "Stock Code: 9988 (HKD Counter)" in head:
        return {
            "revenue": pdf_result_pair(all_pages[30], "Revenue", (1, 0)),
            "operating_profit": pdf_result_pair(all_pages[30], "Income from operations", (1, 0)),
            "operating_cash_flow": pdf_result_pair(all_pages[34], "Net cash provided by operating activities", (1, 0)),
        }, "millions", "第 31、35 页，2026 年与 2025 年人民币三个月列"
    if code == "00388.HK" and "Hong Kong Exchanges and Clearing Limited" in head and re.search(r"Stock Codes?\s*:\s*388", head, re.I):
        return {name: pdf_result_pair(all_pages[22], label, (0, 1)) for name, label in (
            ("revenue", "Revenue and other income"), ("operating_profit", "Operating profit"),
        )}, "millions", "第 23 页，2026 年与 2025 年九个月列，收入分母含其他收入"
    if code == "01347.HK" and re.search(r"01347", head):
        rows, scale, located = mainland_ytd(raw, "688347")
        return rows, scale, f"第 {located[0]}、{located[1]} 页，港股交易所刊载发行人同期 A 股合并口径"
    raise ValueError("港股原始财报及证券代码未绑定")


def _us_tables(raw):
    from bs4 import BeautifulSoup

    tables = BeautifulSoup(raw, "html.parser").find_all("table")
    return [[[" ".join(cell.stripped_strings) for cell in tr.find_all(("td", "th"), recursive=False)]
             for tr in table.find_all("tr")] for table in tables]


def _us_amounts(parts):
    cells = [piece.lstrip("$ ").replace(" ", "") for piece in parts[1:]]
    return [number(raw_cell) for raw_cell in cells if re.fullmatch(NUMBER, raw_cell)]


def us_results(raw, ticker):
    tables = _us_tables(raw)
    selectors = {
        "NVDA": ((2, "Revenue", 4, (0, 1)), (2, "Operating income", 4, (0, 1)),
                 (4, "Net cash provided by operating activities", 4, (0, 1))),
        "MSFT": ((1, "Revenue", 3, (0, 1)), (1, "Operating income", 3, (0, 1))),
        "AMD": ((6, "Net revenue", 5, (0, 2)), (6, "Operating income", 5, (0, 2)),
                (8, "Net cash provided by operating activities of continuing operations", 4, (0, 1))),
        "AMZN": ((1, "Total net sales", 4, (1, 0)), (1, "Operating income", 4, (1, 0)),
                (0, "Net cash provided by (used in) operating activities", 6, (1, 0))),
    }

    def values(index, label, width, columns):
        matches = []
        for parts in tables[index]:
            if parts and parts[0] == label:
                nums = _us_amounts(parts)
                if len(nums) == width:
                    matches.append([nums[i] for i in columns])
        if len(matches) != 1:
            raise ValueError(f"当期官方财务表找不到唯一可比栏 {ticker}/{label}")
        return matches[0]

    return {name: values(*selector) for name, selector in zip(
        ("revenue", "operating_profit", "operating_cash_flow"), selectors[ticker],
    )}


def business_series(raw, security):
    if security == "a-share:601899":
        all_pages = pages(raw)
        match = re.search(r"(?m)^矿山产金\s*\n千克\s*\n(" + NUMBER + r")\s*\n(" + NUMBER + r")\s*$", all_pages[5])
        if not match:
            raise ValueError("紫金矿业原件缺少核证的矿产金量")
        return [{"label": "矿山产金", "measure": "production_volume", "unit": "kg",
                 "values": [number(term) for term in match.groups()], "locator": "第 6 页按产品产量，前三季度列"}]
    if security == "hk-stock:09988.HK":
        raw_page = pages(raw)[8]
        return [{"label": "AI 云与算力服务", "measure": "reported_segment_revenue", "unit": "CNY_millions",
                 "values": pdf_result_pair(raw_page, "AI Cloud and Compute Services", (1, 0)),
                 "locator": "第 9 页按重述后的分部口径，人民币三个月列"}]
    if security == "us-stock:AMD":
        table = _us_tables(raw)[9]
        revenue = next(parts for parts in table if parts and parts[0] == "Data Center Segment")
        values = _us_amounts(revenue)
        if len(values) != 5:
            raise ValueError("AMD 分部收入无法匹配原有三个月列")
        return [{"label": "数据中心", "measure": "reported_segment_revenue", "unit": "USD_millions",
                 "values": [values[0], values[2]], "locator": "分部净收入表，第三财季同比列"}]
    return []


def documented_business_events(raw, security):
    if security == "a-share:601899":
        disclosure = re.sub(r"\s+", "", pages(raw)[4])
        if "赤峰黄金控制权收购已于2026年10月22日顺利完成" not in disclosure:
            raise ValueError("未证实紫金矿业披露的控制权交割")
        return [{"kind": "acquisition_completed", "label": "完成赤峰黄金控制权收购",
                 "event_day": "2026-10-22", "day_basis": "completion_day",
                 "exposure": "公司取得目标公司控制权，矿山新增产能与现金回报仍须用后续披露复核。",
                 "locator": "第 5 页，报告期经营情况"}]
    if security == "us-stock:NVDA":
        from bs4 import BeautifulSoup

        excerpt = "Vera Rubin NVL72, the most versatile and advanced computing platform ever built, has shipped"
        source = " ".join(BeautifulSoup(raw, "html.parser").stripped_strings)
        if excerpt not in source:
            raise ValueError("未证实英伟达披露的 Vera Rubin 系统出货状态")
        return [{"kind": "reported_product_shipment", "label": "披露 Vera Rubin NVL72 已开始出货",
                 "event_day": None, "day_basis": "first_day_seen_in_this_release",
                 "exposure": "原件确认出货进度，实际出货数量及收入确认仍待具体数据。",
                 "locator": "财报首屏业务进展"}]
    return []
