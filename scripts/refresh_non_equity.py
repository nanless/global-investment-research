"""手动收取非股票研究资料，保存原始观察时点并核对已登记的预测。"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

if __package__:
    from . import (
        non_equity_credit as credit,
        non_equity_benchmarks as benchmarks,
        non_equity_commodities as commodities,
        non_equity_funds as funds,
        non_equity_hk_nav as hk_nav,
        non_equity_rates as rates,
        non_equity_products as products,
        non_equity_forward as forward,
        non_equity_page as page,
    )
else:
    import non_equity_credit as credit
    import non_equity_benchmarks as benchmarks
    import non_equity_commodities as commodities, non_equity_funds as funds, non_equity_hk_nav as hk_nav, non_equity_rates as rates, non_equity_products as products, non_equity_forward as forward, non_equity_page as page

ROOT = Path(__file__).resolve().parents[1]


def capture_funds(root):
    funds.capture(root)
    forward.register(root)
    forward.resolve(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "capture"))
    parts = {
        "commodities": ("黄金与商品", commodities.capture),
        "retail": ("银行黄金渠道", commodities.capture_retail),
        "institutions": ("黄金实物持仓与央行储备", commodities.capture_institutional),
        "benchmarks": ("REITs与转债指数", benchmarks.capture),
        "credit": ("信用利差", credit.capture),
        "rates": ("现金、债券与汇率", rates.capture),
        "hk_nav": ("港元基金正式净值", lambda _root: hk_nav.capture(hk_nav.URL)),
        "funds": ("场内基金与预测结算", capture_funds),
        "products": ("个人产品", products.capture),
    }
    parser.add_argument("--part", choices=parts, help="仅收取指定资料")
    args = parser.parse_args()
    if args.action == "check" and args.part:
        parser.error("--part 适用于 capture")
    failed = []
    if args.action == "capture":
        for key in ([args.part] if args.part else parts):
            label, work = parts[key]
            try:
                work(ROOT)
                print(label, "已处理", flush=True)
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                failed.append(label)
                print(label, str(exc), file=sys.stderr, flush=True)
        if args.part:
            return int(bool(failed))
    report = page.read_reports(ROOT)
    page.render(report)
    for label, key in (
        ("商品", "commodities"),
        ("利率和汇率", "rates"),
        ("REITs与转债指数", "benchmarks"),
        ("信用利差", "credit"),
        ("场内基金", "funds"),
        ("个人渠道与打新", "products"),
    ):
        part = report[key]
        print(
            label,
            len(part["rows"]),
            "项，采集完成于",
            page.instant(part["captured_at"]),
            "北京",
        )
    print(
        "场内基金已登记",
        len(report["forward"]["rows"]),
        "项，已结算",
        report["forward"]["settled"],
        "项",
    )
    return int(bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
