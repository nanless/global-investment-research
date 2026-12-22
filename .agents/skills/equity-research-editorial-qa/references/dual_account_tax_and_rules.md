# Dual-Account Tax & Channel Rules (`tax_rules.py` SSOT)

SSOT: `scripts/gir_core/tax_rules.py` (zero hardcoded live yields/limits/premiums).

## 1. Domestic Contracts & Calculators
- `ashare_stock_dividend_iit`: acquisition through day before transfer settlement; calendar months/years w/ leap days (no 30/365 buckets); separate stock dividends from ETF distributions.
- `estimate_bond_etf_vat_share`: require as-of date, vintage, maturity & issuer mix; label estimates & check annual tax note. Gold: separate investment use, processing & invoice type.
- `scripts/models_v2/non_equity_v2.py` (`CSRC_2026_SALES_FEE_CAPS`, `redemption_floor_pct`): separate direct/distribution/discount/transition/class/holding; test 6/7, 29/30 & 179/180d; day-7 index/bond requires contract proof (zero min ≠ zero fee); verify A/C redemption fees & `008142`/`008143` separately.
- `scripts/gir_core/deposit_insurance.py`: ¥500k principal+interest cap per bank + `2027-03-21` 200k→100k CD cutover. Pension: pre/post-deduction brackets. Insurance w/o guaranteed surrender values cannot show guarantees/stress (exclude interim benefits). Mortgage: DCF comparison on fixed rate, equal payments, unchanged partial-payoff term.

## 2. Offshore Comparisons
- Model 7-route friction via `scripts/site_builder/cross_border_tools.py`. Verify residence, treaty, account, instrument, payment type, domicile, currency & tax year; separate reporting, withholding, credit, refund & final liability (state if domestic tax excluded; CRS never determines tax).
- Compare distributing vs accumulating UCITS; verify annual QII notices & broker receipts before assuming refunds; check PTP exemptions; separate US-situs filing exposure (`02840.HK`) from estate tax due (never annualize as fee). No offshore securities via personal FX convenience quota.

## 3. Hong Kong & Channels
- `resolve_hk_dividend_tax`: exact ticker, investor, route, eligibility & issuer notice; test `06160.HK`, `01347.HK`, `00823.HK`, `HK_RED_CHIP_28_CODES` (no blanket 28%; non-QDII ≠ zero prem).
- Follow [12-channel table](../../../../AGENTS.md) & [DAILY_REPORT_SPEC.md](../../../../equity/DAILY_REPORT_SPEC.md): separate platform availability vs TA limits; verify effective dates, combined subs & AIP; block unrounded prem ≥2%; ban `00011`/`968118`, flag `968001` & proposed LOF delisting; no CB last-day tax-free claim.
