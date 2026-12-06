# Dual-Account Tax & Channel Rules (`tax_rules.py` SSOT)

SSOT: `scripts/gir_core/tax_rules.py` (zero hardcoded live yields/limits/premiums).

## 1. Onshore A-Share, Bond VAT & 2026 Fee Reform
- **A-Share**: Stocks `0.05%` sell stamp; div IIT `≤30d` 20%/`31–365d` 10%/`>365d` 0%. **A-share ETFs** (`财税〔2002〕128号`) = **`0%` distribution IIT (no clawback)**, `0%` stamp. 0.20% core: `510300`/`563360`/`159201`/`563020`/`515180`/`516310` (≠`561910`/`515080`); bypass STAR (`588000`)/ChiNext (`159915`). Ban `158008`/`020035`.
- **2025-08-08 Bond VAT (`公告2025年第4号`)**: Direct CGB `0%/0%`; corp `20%` IIT. Public bond ETFs `3/103` (`~2.91%`) post-Aug-8 sovereign/policy (pre-Aug-8 exempt); corp/credit/CB 100% `3/103` + `20%` issuer-withheld IIT (`511360` Sec 7.4.6). Bank prop `6%`. MMF: interbank/NCD/repo exempt; CP/MTN/corp/post-Aug-8 policy `3/103`.
- **2026 Reform & Gold**: Sub cap `0.30%`, sales fee `0.20%/yr` (stops `>1yr`). Gold `008142`(A 0.20%) vs `008143`(C legacy 0.55%, `≥30d` free — NEVER 7d). Retail bank account gold & SGE proxy closed `2026-07-24`; use Gold ETFs (`518880`/`159934`/`518660`) & Big-4 bars.

## 2. Offshore US, UCITS, QII, IRS 1446(f) & CRS
- **W-8BEN & UCITS**: US-CN `10%` WHT+`10%` CN=`20%`. US-IE `15%` fund WHT (non-creditable): **Distributing UCITS (`EQQQ`) = `32%` div tax** (`1−0.85×0.80`); **Accumulating (`VUAA`/`CSPX`/`CNDX`/`VWRA`/`IB01`)** = `15%` internal + `20%` CN CGT, `$0` US estate tax.
- **QII**: `SGOV`/`SHY`/`IEF`/`TLT`/`USFR` 100% (IBKR auto-refund); `BND` 45% (Vanguard, no monthly QII notice → default refund `0.0` / `10%` WHT, `ibkr_auto_refund=False`); `USHY` 15% (iShares, auto-refund); **Vanguard `VBIL`/`VTIP`** `vanguard_no_monthly_qii_notice=True` → default refund `0.0`, `ibkr_auto_refund=False`.
- **IRS 1446(f) PTPs**: `USO`/`UNG`/`DBC`/`DBO`/`GSG` = **`10%` gross-proceeds WHT**.
- **CRS & Estate**: **CRS offshore CGT = `20%`** (same-year loss offset) vs onshore QDII `0%`; 50k USD FX banned for offshore stocks. US NRA estate cliff **`$60k`** US-situs FMV (flags **`02840.HK`**; use `IGLN.L`/`03081.HK` unlocked).

## 3. HK Tax & Channels
- **HK (`resolve_hk_dividend_tax`)**: **`06160.HK` 35% (`CH_35%`)**, **`01347.HK` 0% (`HK_0%`)**, **`00823.HK` non-Southbound (`tau_sb=None`)**, H `20%`, red-chips per notice (NEVER blanket 28%). Stamp `0.10%/side` vs `0%` ETF; SB CGT exempt thru `2027-12-31`. Non-QDII (`159545`/`159792`/`520900`/`159570`/`513750`, NEVER "zero prem") vs QDII (`513530`/`513950`/`513970`/`513260`/`513010`). Offshore: `02800`, `03067`>`03033`, `03110`/`03070`/`03437`; ban `00011`.
- **Channels**: CD 200k→100k `2027-03-21` (`央行公告〔2026〕第30号`), no 2nd transfer/early-exit loss/500k ins; pension 12k/yr, 3% exit; **Ch08 `qdii_mrf`** (10 RMB, prem>2–3% ban, `0.5*(N/250)*r_excess`, TA merge vs direct App, USD SAFE, look-through TER, ban `968118`, warn `968001`, `2027-12-31` LOF draft); CB `511380` 0.20% vs `511180` 0.30% (Z-flag); REITs NOI/IRR; `159985` vs `161226`; private 3M/500k; limit orders, ≤8% stock, ≤20% AI.
