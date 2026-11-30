"""Fixed 2007–2024 external US validation, kept separate from prospective SPDR forecasts."""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import zipfile
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from itertools import takewhile
from pathlib import Path
from urllib.request import Request

if __package__:
    from . import equity_sector_challenger as sector
    from . import non_equity_rates as rates
    from . import research_http
else:
    import equity_sector_challenger as sector
    import non_equity_rates as rates
    import research_http

FIRST, LAST = 2007, 2024
YEARS = range(FIRST, LAST + 1)
ROOT = sector.ROOT
REPORT = Path("equity/state/sector_challenger_history.json")
DIRECTORY = Path("equity/state/sector_challenger_history_inputs")
FTP = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
SECTORS = "49_Industry_Portfolios_Daily_CSV.zip"
FACTORS = "F-F_Research_Data_Factors_daily_CSV.zip"
BLOCKS = (
    ("2007–2012", 2007, 2012),
    ("2013–2018", 2013, 2018),
    ("2019–2024", 2019, 2024),
)


def french_table(raw, header):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        if len(names) != 1 or not names[0].lower().endswith(".csv"):
            raise ValueError("官方压缩包结构异常")
        lines = archive.read(names[0]).decode("latin1").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(header))
    if header == ",Agric" and "Average Value Weighted Returns" not in lines[start - 1]:
        raise ValueError("行业文件未指向市值加权日收益")
    names = [s.strip() for s in lines[start].split(",")[1:]]
    rows = {}
    for line in takewhile(lambda line: bool(line.strip()), lines[start + 1 :]):
        d, *values = line.split(",")
        if not re.fullmatch("[0-9]{8}", d):
            raise ValueError("交易日格式错误")
        if FIRST <= int(d[:4]) <= LAST:
            day = date(int(d[:4]), int(d[4:6]), int(d[6:])).isoformat()
            bps = [int(Decimal(x.strip()) * 100) for x in values]
            if len(bps) != len(names) or min(bps) <= -9999 or day in rows:
                raise ValueError("收益缺数或重复")
            rows[day] = bps
    return names, rows


def collect(folder=None):
    receipts = {}

    def load(name, url):
        raw = (
            (folder / name).read_bytes()
            if folder
            else research_http.read(
                Request(url, headers={"User-Agent": "Global Investment Research/1.0"}),
                120,
            )
        )
        receipts[name] = {"url": url, "sha256": sector.audit.digest(raw)}
        return raw

    codes, industry = french_table(load(SECTORS, FTP + SECTORS), ",Agric")
    factor_names, factors = french_table(load(FACTORS, FTP + FACTORS), ",Mkt-RF")
    if len(codes) != 49 or set(industry) != set(factors):
        raise ValueError("宽基与行业交易日或分类不匹配")
    treasury = {}
    for y in YEARS:
        url = rates.official_requests(date(y, 12, 31))[f"us_{y}"][0]
        data = load(f"{y}.csv", url)
        for row in csv.DictReader(io.StringIO(data.decode("utf-8-sig"))):
            if row.get("10 Yr", "") not in ("", "N/A"):
                d = datetime.strptime(row["Date"], "%m/%d/%Y").date()
                if d.year != y:
                    raise ValueError("国债数据年份不匹配")
                treasury[d.isoformat()] = float(row["10 Yr"])
    if len(treasury) < 240 * len(YEARS):
        raise ValueError("缺少足够的美国国债观测")
    excess, rf = map(factor_names.index, ("Mkt-RF", "RF"))
    dates = sorted(industry)
    return {
        "version": 1,
        "units": "万分之一日收益，国债利率为百分数",
        "sources": receipts,
        "codes": codes,
        "dates": dates,
        "industry_returns_bps": [industry[d] for d in dates],
        "market_returns_bps": [factors[d][excess] + factors[d][rf] for d in dates],
        "us_10y": treasury,
    }


def levels(returns):
    total = 100.0
    output = []
    for value in returns:
        total *= 1 + value / 10000
        output.append(total)
    return output


def analyze(data, key):
    dates = data["dates"]
    quotes = {
        c: levels(values)
        for c, values in zip(data["codes"], zip(*data["industry_returns_bps"]))
    }
    benchmark = levels(data["market_returns_bps"])
    macro = sector.rate_calendar(dates, data["us_10y"])
    features, _ = sector.features_for(dates, quotes, macro, {})
    tests = []
    positions = {d: i for i, d in enumerate(dates)}
    for target in sector.TARGETS:
        for h in sector.audit.HORIZONS:
            scores = defaultdict(list)
            for c, rows in quotes.items():
                samples, _ = sector.sector_trial(
                    dates,
                    rows,
                    benchmark if target == "excess" else None,
                    features[c],
                    h,
                )
                scores["全期"].extend(samples)
                for row in samples:
                    origin = row[0]
                    end = dates[positions[origin] + h]
                    for label, first, last in BLOCKS:
                        if str(first) <= origin[:4] and end[:4] <= str(last):
                            scores[label].append(row)
                            break
            for scope, samples in scores.items():
                tests.append(
                    dict(
                        target=target, horizon=h, period=scope, **sector.score(samples)
                    )
                )
    return {
        "version": 1,
        "input_sha256": key,
        "from": dates[0],
        "through": dates[-1],
        "n_sessions": len(dates),
        "n_sectors": len(quotes),
        "universe": "按美国标准行业代码划分的49个市值加权组合。每年6月底重新分组，市场基准取研究库全部合资格美国股票的市值加权回报。",
        "basis": "美国学者法玛和弗伦奇的研究组合收益包含分配，宽基日收益由市场超额收益与同期无风险利率相加。国债变化取当日之前的最近报价。",
        "purpose": "预先固定2007至2024年，覆盖国际金融危机、疫情和美国加息期，另按三个连续六年段检查。截断的分段测试窗口不跨年段边界。使用日常行业候选的原始参数和同一对照规则。研究组合和基金采用不同分类及收益口径，成绩各自列示。",
        "limitation": "历史下载版本可能含修订。长样本检验与当前行业基金实盘各自比较，两者行情和成分不同。训练与选题均为事后研究，股息、成本和滑点会影响实际回报。",
        "source_docs": [
            "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/det_49_ind_port.html",
            "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/Data_Library/f-f_factors.html",
            "https://home.treasury.gov/resource-center/data-chart-center/interest-rates",
        ],
        "tests": tests,
    }


def history_path(key):
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("长期数据摘要无效")
    return DIRECTORY / (key + ".json")


def refresh(root=ROOT, folder=None):
    root = Path(root).resolve()
    data = collect(folder)
    raw = sector.audit.encoded(data)
    key = sector.audit.digest(raw)
    report = analyze(data, key)
    dest = root / history_path(key)
    saved = root / REPORT
    rendered = sector.audit.encoded(report)
    with sector.state_write_lock(root):
        if dest.exists() and dest.read_bytes() != raw:
            raise ValueError("长期冻结输入摘要不匹配")
        writes = [] if dest.exists() else [(dest, raw)]
        if not saved.exists() or saved.read_bytes() != rendered:
            writes.append((saved, rendered))
        sector.install_locked(root, writes)
    return report


def check(root=ROOT):
    root = Path(root).resolve()
    with sector.state_read_lock(root):
        saved = json.loads((root / REPORT).read_bytes())
        key = saved["input_sha256"]
        raw = (root / history_path(key)).read_bytes()
    if sector.audit.digest(raw) != key or saved != analyze(json.loads(raw), key):
        raise ValueError("行业历史检验不能按冻结资料复算")
    return saved


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("refresh", "check"))
    parser.add_argument(
        "--source-dir", type=Path, help="已从研究库与美国财政部取得的原始文件目录"
    )
    args = parser.parse_args()
    result = refresh(folder=args.source_dir) if args.action == "refresh" else check()
    print(
        f"{result['from']} 至 {result['through']}，{result['n_sectors']} 个研究行业，{result['n_sessions']} 个交易日"
    )


if __name__ == "__main__":
    main()
