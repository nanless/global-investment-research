# Dual-Account Tax & Channel Rules (`tax_rules.py` SSOT)

SSOT: `scripts/gir_core/tax_rules.py` (zero hardcoded live yields/limits/premiums).

## 1. Domestic contracts and calculators

- Use `ashare_stock_dividend_iit` from acquisition through the day before transfer settlement. Compare calendar months and years, including leap days. Avoid fixed 30/365-day buckets. Keep stock dividends separate from ETF distributions.
- Bond VAT estimates via `estimate_bond_etf_vat_share` need the as-of date, vintage, maturity and issuer mix. Label estimates and check the annual tax note. For gold distinguish investment use, non-investment processing and the applicable invoice.
- Use `scripts/models_v2/non_equity_v2.py` (`CSRC_2026_SALES_FEE_CAPS`, `redemption_floor_pct`). Separate direct sales, distribution, discount, transition, class and holding period. For adjusted ordinary off-exchange personal units check equity, mixed, index and bond caps separately. Test 6/7, 29/30 and 179/180 days. Index and bond holdings from day 7 require contract evidence. Zero minimum never proves zero charge. Verify both A/C redemption fees and amounts. Check `008142` and `008143` separately.
- Pension savings use tax before and after deduction across brackets. Insurance without guaranteed surrender values cannot show a guarantee or stress result. Exclude interim benefits from that illustration. Compare mortgage continuation, partial and full payoff on discounted cash flows, fixed rate, equal payments and unchanged partial-payoff term.

## 2. Offshore comparisons

- Verify residence, treaty, account, instrument, payment type, fund domicile, currency and tax year. Distinguish reporting, withholding, credit, potential refund and final liability. A comparison excluding domestic tax must say so. CRS reporting alone never determines tax.
- Compare distributing and accumulating UCITS separately. Check annual QII notices and broker receipts before assuming any refund. Verify PTP classification and exceptions before modeling gross-proceeds withholding. Check US-situs assets including `02840.HK` for filing exposure separately from estate tax due. Never annualize estate risk as a fee. No offshore securities purchases using the personal FX convenience quota.

## 3. Hong Kong and channels

- Use `resolve_hk_dividend_tax` with the precise ticker, investor, route, eligibility and issuer notice. Test `06160.HK`, `01347.HK`, `00823.HK` and `HK_RED_CHIP_28_CODES`. No blanket red-chip rate. Never infer zero premium from non-QDII status.
- Follow [the 12-channel table](../../../../AGENTS.md) and [fund execution checks](../../../../equity/DAILY_REPORT_SPEC.md). Distinguish platform availability from TA limits. Confirm effective dates, combined subscriptions and recurring buys. Block verified unrounded premiums ≥2%. Structural, listing and liquidity warnings remain separate. Exclude `00011` and `968118`, flag `968001` and proposed LOF delisting. Never infer tax exemption from selling a convertible on its last day.
