"""Canonical Tax & Regulatory Rules SSOT (100% Pure Python Stdlib).

Single authoritative source of truth reconciling all cross-file tax and regulatory rules
across A-share, Hong Kong, US, Ireland UCITS, China fixed income, and gold channels:

1. China 2025-08-08 Bond VAT Restoration (`财政部 税务总局公告2025年第4号`):
   - Retail direct savings/exchange CGBs = 0% effective VAT + 0% IIT
   - Public Bond ETFs/Funds = 3/103 (~2.9126%) simplified VAT on post-2025-08-08 newly issued
     sovereign/local-gov/policy-bank bonds (grandfathered pre-Aug-8 issues exempt);
     corporate/credit/CB coupons remain 100% taxable at 3/103 VAT + 20% issuer-withheld IIT.
   - Bank proprietary desks = 6% general taxpayer VAT on post-Aug-8 issues.
   - Dynamic maturing `estimate_bond_etf_vat_share(as_of_date, avg_maturity_years)` replacing
     hardcoded static 0.20/0.22/0.25 guesses.
   - Accurate MMF VAT rule: interbank deposits / NCDs / repos are VAT-exempt; CPs / MTNs /
     corporate bonds / post-2025-08-08 policy-bank bonds are taxable at 3/103.

2. US-China & Cross-Border ETF Tax Rules:
   - US-China Income Tax Treaty Art. 9 = 10% US dividend WHT with valid W-8BEN (creditable
     against China 20% offshore dividend IIT -> +10% CN top-up = 20% total effective tax).
   - US-Ireland Treaty = 15% fund-level WHT (non-creditable by a China resident individual):
     * Distributing UCITS (e.g. EQQQ) = 1 - 0.85 * 0.80 = 32% effective dividend tax.
     * Accumulating UCITS (e.g. CSPX/VUAA/CNDX/VWRA) = 15% internal + 20% CN CGT on exit,
       $0 US estate tax.
   - China CRS offshore CGT = 20% (same-year loss offset only) vs Onshore QDII = 0% individual CGT.
   - US Estate Tax NRA threshold = $60,000 USD gross US-situs FMV (binary mortality cliff,
     NOT a flat 25 bp/yr expense ratio!). Flags `02840` (SPDR Gold Trust HKEX) as US-situs!
   - Reconciled US Bond ETF QII Registry:
     * SGOV / SHY / IEF / TLT / USFR = verified QII-exempt US Treasury interest (0% WHT with refund)
     * BND = 45% QII-exempt (Vanguard: no monthly QII notice -> conservative 0.0 default refund)
     * USHY = 15% QII-exempt
     * VBIL / VTIP (Vanguard) = 100% Treasury QII-eligible, explicitly flagged
       `vanguard_no_monthly_qii_notice = True`, `effective_broker_refund_default = 0.0`,
       `ibkr_auto_refund = False` (resolving 3-way repo conflict!).
   - IRS Section 1446(f) PTP Registry: USO / UNG / DBC / DBO / GSG (10% gross-proceeds WHT!).

3. A-Share & HK Tax Rules:
   - A-share direct stocks: differentiated dividend IIT (through one calendar month 20%, through one calendar year 10%, then 0%),
     0.05% sell-only stamp duty.
   - A-share ETFs: `财税〔2002〕128号` 0% individual IIT on cash distributions with NO
     holding-period clawback, 0% stamp duty.
   - HK dividend tax SSOT (`resolve_hk_dividend_tax`): HK_0%, H_20%, RED_28%, CH_35%,
     and `southbound_eligible=False -> tau_sb=None`; HK stock stamp duty 0.10%/side vs ETF 0%.

4. 2025-11 Gold VAT (`财政部 税务总局公告2025年第11号`) & 2026-07-24 Channel Shutdown Registry:
   - Investment exchange gold vs non-investment input-VAT deduction cut 13% -> 6%.
   - Permanently closed retail channels (effective 2026-07-24): `纸黄金` / `paper_gold` and
     `bank_sge_personal_proxy`.
"""

from __future__ import annotations

from datetime import date
import math
from typing import Any, Sequence

# =============================================================================
# 1. China 2025-08-08 Bond VAT Restoration (`财政部 税务总局公告2025年第4号`)
# =============================================================================

BOND_VAT_NOTICE = "财政部 税务总局公告2025年第4号"
BOND_VAT_EFFECTIVE_DATE = "2025-08-08"

AM_PRODUCT_SIMPLIFIED_VAT_RATE: float = 3.0 / 103.0  # ~0.0291262136 (exact tax-inclusive 3%)
BANK_PROP_DESK_VAT_RATE: float = 0.06  # 6% general-taxpayer VAT on post-Aug-8 interest
RETAIL_DIRECT_CGB_VAT_RATE: float = 0.0
RETAIL_DIRECT_CGB_IIT_RATE: float = 0.0

CN_BOND_HOLDER_TAX_MATRIX: dict[str, dict[str, Any]] = {
    "retail_direct_cgb": {
        "holder_type": "个人直接持有储蓄国债/交易所国债/地方债",
        "effective_vat_rate": 0.0,
        "iit_rate": 0.0,
        "grandfathered_pre_20250808": True,
        "legal_basis": f"个人所得税法第四条；{BOND_VAT_NOTICE}",
        "note_zh": "个人直接持有国债与地方政府债免征个人所得税，实质增值税负为0%。",
    },
    "retail_direct_corporate": {
        "holder_type": "个人直接持有单只公司债/企业债",
        "effective_vat_rate": 0.0,
        "iit_rate": 0.20,
        "grandfathered_pre_20250808": False,
        "legal_basis": "个人所得税法利息股息红利所得20%",
        "note_zh": "个人直买单只公司债/企业债按票息强制代扣20%个人所得税。",
    },
    "public_bond_fund_sovereign": {
        "holder_type": "公募利率债基金/国债政金债ETF",
        "effective_vat_rate": AM_PRODUCT_SIMPLIFIED_VAT_RATE,
        "iit_rate": 0.0,
        "grandfathered_pre_20250808": True,
        "legal_basis": f"{BOND_VAT_NOTICE}；财税〔2017〕56号；财税〔2002〕128号",
        "note_zh": "2025-08-08起新发国债/地方债/金融债利息在资管产品端按3/103简易计征增值税；老券豁免；持有人分红免个税。",
    },
    "public_bond_fund_credit": {
        "holder_type": "公募信用债/城投债/科创债/可转债ETF",
        "effective_vat_rate": AM_PRODUCT_SIMPLIFIED_VAT_RATE,
        "iit_rate": 0.20,
        "grandfathered_pre_20250808": False,
        "legal_basis": "财税〔2016〕140号；财税〔2017〕56号；基金年报企业债利息代扣披露",
        "note_zh": "信用债/公司债/可转债利息100%适用3/103增值税（不享2025-08-08老券豁免），且基金取得企业债利息由发行人代扣20%个税。",
    },
    "bank_prop_desk_sovereign": {
        "holder_type": "商业银行自营账户（一般纳税人）",
        "effective_vat_rate": BANK_PROP_DESK_VAT_RATE,
        "iit_rate": 0.0,
        "grandfathered_pre_20250808": True,
        "legal_basis": f"{BOND_VAT_NOTICE}",
        "note_zh": "银行自营作为增值税一般纳税人，2025-08-08后新发利率债利息按6%计征增值税（高于公募3/103简易税率）。",
    },
}

CN_MMF_VAT_RULE: dict[str, Any] = {
    "legal_basis": "财税〔2016〕36号；财税〔2016〕70号；财税〔2017〕56号；财政部 税务总局公告2025年第4号",
    "vat_exempt_instruments": (
        "interbank_deposits",  # 同业存款
        "ncds",                # 同业存单
        "bond_repos",          # 质押式/买断式回购
    ),
    "vat_taxable_instruments_3_103": (
        "commercial_paper_cp_scp",   # 短融/超短融
        "medium_term_notes_mtn",     # 中期票据
        "corporate_bonds",           # 公司债/企业债
        "post_20250808_policy_bonds",  # 2025-08-08后新发政金债/国债
    ),
    "simplified_vat_rate": AM_PRODUCT_SIMPLIFIED_VAT_RATE,
    "investor_distribution_iit_rate": 0.0,
    "note_zh": (
        "货币基金与短融ETF底层同业存款、同业存单及债券回购利息免征增值税；"
        "但短融(CP)/中票(MTN)/企业债及2025-08-08后新发政金债利息按3/103计征增值税，"
        "企业债利息另由发行人代扣20%个税（参见511360年报第7.4.6节）。"
    ),
}

# Known CN onshore bond / cash / CB ETF average maturities & tax slices (structural metadata only)
CN_BOND_ETF_TAX_SPECS: dict[str, dict[str, Any]] = {
    # Sovereign / Policy-Bank (grandfathered pre-2025-08-08; dynamic maturing VAT share)
    "511580": {"bond_group": "cn_sovereign", "avg_maturity_years": 1.5, "index_window_years": 3.0, "grandfathered": True, "corp_coupon_iit_share": 0.0},
    "511260": {"bond_group": "cn_sovereign", "avg_maturity_years": 9.0, "index_window_years": 3.0, "grandfathered": True, "corp_coupon_iit_share": 0.0},
    "511520": {"bond_group": "cn_sovereign", "avg_maturity_years": 9.3, "index_window_years": 3.0, "grandfathered": True, "corp_coupon_iit_share": 0.0},
    "511090": {"bond_group": "cn_ultra_sovereign", "avg_maturity_years": 26.5, "index_window_years": 5.0, "grandfathered": True, "corp_coupon_iit_share": 0.0},
    "511130": {"bond_group": "cn_ultra_sovereign", "avg_maturity_years": 27.5, "index_window_years": 5.0, "grandfathered": True, "corp_coupon_iit_share": 0.0},
    # Corporate / Credit / Sci-Tech Bond ETFs (100% taxable at 3/103 VAT + corporate coupon IIT slice)
    "511220": {"bond_group": "cn_credit", "avg_maturity_years": 5.2, "grandfathered": False, "corp_coupon_iit_share": 0.65},
    "511030": {"bond_group": "cn_credit", "avg_maturity_years": 4.2, "grandfathered": False, "corp_coupon_iit_share": 0.55},
    "159600": {"bond_group": "cn_credit", "avg_maturity_years": 3.6, "grandfathered": False, "corp_coupon_iit_share": 0.50},
    "551500": {"bond_group": "cn_credit", "avg_maturity_years": 4.3, "grandfathered": False, "corp_coupon_iit_share": 0.50},
    "551520": {"bond_group": "cn_credit", "avg_maturity_years": 4.4, "grandfathered": False, "corp_coupon_iit_share": 0.50},
    "511070": {"bond_group": "cn_credit", "avg_maturity_years": 4.5, "grandfathered": False, "corp_coupon_iit_share": 0.50},
    "511110": {"bond_group": "cn_credit", "avg_maturity_years": 4.35, "grandfathered": False, "corp_coupon_iit_share": 0.50},
    # Convertible Bond ETFs (100% taxable at 3/103 VAT + 20% issuer-withheld coupon IIT)
    "511380": {"bond_group": "cn_cb", "avg_maturity_years": 3.5, "grandfathered": False, "corp_coupon_iit_share": 1.0},
    "511180": {"bond_group": "cn_cb", "avg_maturity_years": 3.8, "grandfathered": False, "corp_coupon_iit_share": 1.0},
    # Onshore Cash / Short-CP / MMF ETFs
    "511360": {
        "bond_group": "cn_short_cp",
        "avg_maturity_years": 0.35,
        "grandfathered": False,
        "corp_coupon_iit_share": 0.50,
        "mmf_taxable_cp_mtn_share": 0.85,
        "mmf_exempt_interbank_share": 0.15,
    },
    "511880": {
        "bond_group": "cn_mmf",
        "avg_maturity_years": 0.15,
        "grandfathered": False,
        "corp_coupon_iit_share": 0.0,
        "mmf_taxable_cp_mtn_share": 0.20,
        "mmf_exempt_interbank_share": 0.80,
    },
    "511990": {
        "bond_group": "cn_mmf",
        "avg_maturity_years": 0.15,
        "grandfathered": False,
        "corp_coupon_iit_share": 0.0,
        "mmf_taxable_cp_mtn_share": 0.20,
        "mmf_exempt_interbank_share": 0.80,
    },
}


def _parse_date(val: str | date) -> date:
    if isinstance(val, date):
        return val
    s = str(val).strip()[:10]
    return date.fromisoformat(s)


def estimate_bond_etf_vat_share(
    as_of_date: str | date,
    avg_maturity_years: float,
    *,
    grandfathered_sovereign: bool = True,
    effective_date: str | date = BOND_VAT_EFFECTIVE_DATE,
    index_window_years: float | None = None,
) -> float:
    """Dynamically estimate the post-2025-08-08 VAT-taxable portfolio share of a CN bond ETF.

    Replaces stale hardcoded static constants (0.20/0.22/0.25) with a closed-form maturing
    vintage-rollover curve:
      - Non-grandfathered corporate/credit/CB ETFs -> strictly 1.0.
      - Before or on 2025-08-08 -> 0.0.
      - After 2025-08-08 -> monotonically increasing with elapsed time `t` and decreasing
        with longer average maturity `M`:
            share(t, M) = 1 - exp(-t / H)
        where `H = max(0.5, M ** 0.72)` (or `max(0.5, 0.45 * index_window_years + 0.55 * (M ** 0.72))`
        when a constant-maturity band width is supplied so both maturity & band rollover matter).
    """
    if not grandfathered_sovereign:
        return 1.0
    if avg_maturity_years <= 0.0 or not math.isfinite(avg_maturity_years):
        raise ValueError(f"avg_maturity_years must be positive finite, got {avg_maturity_years!r}")

    as_of = _parse_date(as_of_date)
    eff = _parse_date(effective_date)
    if as_of <= eff:
        return 0.0

    elapsed_years = (as_of - eff).days / 365.25
    base_horizon = max(0.5, float(avg_maturity_years) ** 0.72)
    if index_window_years is not None and index_window_years > 0.0:
        roll_horizon = max(0.5, 0.45 * float(index_window_years) + 0.55 * base_horizon)
    else:
        roll_horizon = base_horizon
    share = 1.0 - math.exp(-elapsed_years / roll_horizon)
    return round(max(0.0, min(1.0, share)), 4)


def estimate_mmf_effective_vat_rate(
    *,
    taxable_cp_mtn_policy_share: float = 0.20,
) -> float:
    """Return weighted effective VAT rate for a CN MMF / short-CP fund.

    Interbank deposits, NCDs, and bond repos are VAT-exempt (0%); CPs, MTNs, corporate bonds,
    and post-2025-08-08 newly issued policy-bank bonds incur 3/103 simplified VAT.
    """
    clamped = max(0.0, min(1.0, float(taxable_cp_mtn_policy_share)))
    return round(clamped * AM_PRODUCT_SIMPLIFIED_VAT_RATE, 6)


# 2025-08-08 债券增值税复征细则补充（老券续发行豁免 + 自然人月付息小规模起征点）
CN_BOND_VAT_20250808_POLICY_DETAILS: dict[str, Any] = {
    "notice": BOND_VAT_NOTICE,
    "effective_date": BOND_VAT_EFFECTIVE_DATE,
    "grandfathered_reopening_exempt": True,
    "reopening_rule_zh": (
        "2025-08-08 前已发行的国债、地方政府债、金融债，在 2025-08-08 后进行续发行（增发老券代码）的，"
        "其利息收入继续沿用老券免征增值税政策，不按新发券复征。"
    ),
    "natural_person_monthly_interest_threshold_rmb": 100_000,
    "natural_person_threshold_rule_zh": (
        "自然人个人直接持有金融债等应税债券取得利息时，适用增值税小规模纳税人月销售额 10 万元（含本数）以下免税起征点口径；"
        "公募基金/资管产品管理人则作为独立纳税主体按 3/103 简易计征，不套用个人 10 万元小规模免税起征点。"
    ),
    "note_zh": (
        "公募债基持有 2025-08-08 前老券及其后续续发行份额均免征增值税；仅 2025-08-08 起新发利率债按 3/103 简易计征。"
        "个人直持国债/地方债免增值税与个税，直持金融债须区分自然人月付息 10 万元小规模起征点与资管产品 3/103 税负。"
    ),
}

# =============================================================================
# 1B. 2026 CSRC Public-Fund Sales Fee Reform (`证监会公告〔2025〕22号`)
# =============================================================================

CSRC_2026_SALES_FEE_NOTICE = "证监会公告〔2025〕22号"
CSRC_2026_SALES_FEE_EFFECTIVE_DATE = "2026-01-01"

# 证监会公告〔2025〕22号第 7–11、29 条：普通场外代销认/申购费与销售服务费上限（含货币基金 0.15%/年）
CSRC_2026_SALES_FEE_CAPS: dict[str, dict[str, Any]] = {
    "equity": {
        "a_front_cap_pct": 0.80,
        "c_service_cap_pa_pct": 0.40,
        "c_fee_exempt_after_days": 365.0,
    },
    "mixed": {
        "a_front_cap_pct": 0.50,
        "c_service_cap_pa_pct": 0.40,
        "c_fee_exempt_after_days": 365.0,
    },
    "index": {
        "a_front_cap_pct": 0.30,
        "c_service_cap_pa_pct": 0.20,
        "c_fee_exempt_after_days": 365.0,
    },
    "bond": {
        "a_front_cap_pct": 0.30,
        "c_service_cap_pa_pct": 0.20,
        "c_fee_exempt_after_days": 365.0,
        # 赎回费个人 vs 机构口径差异：个人持债基满 7 日后可依基金合同免收或降档，
        # 机构投资者持债基不满 30 日仍受短期赎回费刚性约束（通常须满 30 日方可豁免），二者不可混同。
        "personal_redemption_exempt_min_days": 7,
        "institutional_redemption_exempt_min_days": 30,
    },
    "index_bond": {
        "a_front_cap_pct": 0.30,
        "c_service_cap_pa_pct": 0.20,
        "c_fee_exempt_after_days": 365.0,
        "personal_redemption_exempt_min_days": 7,
        "institutional_redemption_exempt_min_days": 30,
    },
    "money_market": {
        "a_front_cap_pct": 0.0,
        "c_service_cap_pa_pct": 0.15,
        "c_fee_exempt_after_days": None,
        "note_zh": (
            "货币市场基金不收取认/申购费，销售服务费上限为 0.15%/年（证监会公告〔2025〕22号），"
            "且不适用非货基金持满 1 年免收 C 类销售服务费的豁免口径。"
        ),
    },
}

# 个人持债基满 7 日 vs 机构持债基满 30 日赎回费差异结构化说明
CSRC_2026_BOND_REDEMPTION_FEE_RULES: dict[str, Any] = {
    "notice": CSRC_2026_SALES_FEE_NOTICE,
    "under_7_days_floor_pct": 1.50,
    "personal_investor_exempt_after_days": 7,
    "institutional_investor_exempt_after_days": 30,
    "note_zh": (
        "债券基金赎回费须严格区分持有人身份：持有不满 7 日的，个人与机构均按不低于 1.5% 计收并全额计入基金财产；"
        "持有满 7 日但未满 30 日的，个人投资者可依据基金合同约定适用 0% 或较低赎回费，而机构投资者在未满 30 日前"
        "仍受短期赎回费约束（满 30 日后方按合同豁免或降档），测算短持成本时严禁将个人与机构门槛混为一谈。"
    ),
}


def resolve_csrc_2026_sales_fee_cap(fund_type: str) -> dict[str, Any]:
    """Return canonical CSRC 2026 sales-fee cap specification for a public fund category."""
    key = str(fund_type or "").strip().lower()
    if key not in CSRC_2026_SALES_FEE_CAPS:
        raise ValueError(f"Unsupported fund_type {fund_type!r}; expected one of {sorted(CSRC_2026_SALES_FEE_CAPS)}")
    return dict(CSRC_2026_SALES_FEE_CAPS[key])


# =============================================================================
# 2. US-China & Cross-Border ETF Tax Rules, QII Registry & IRS 1446(f) PTPs
# =============================================================================

US_CN_TREATY_DIVIDEND_WHT: float = 0.10   # US-China Income Tax Treaty Art. 9 (with valid W-8BEN)
US_NON_TREATY_DIVIDEND_WHT: float = 0.30  # Without W-8BEN or non-treaty jurisdiction (HK/SG/TW)
US_IE_TREATY_DIVIDEND_WHT: float = 0.15   # US-Ireland Treaty fund-level WHT (non-creditable to CN individual)
CN_OFFSHORE_DIVIDEND_IIT: float = 0.20    # China global individual offshore dividend IIT (CRS)
CN_OFFSHORE_CGT_RATE: float = 0.20        # China CRS offshore CGT (same-year loss offset only)
ONSHORE_QDII_INDIVIDUAL_CGT: float = 0.0  # Onshore QDII fund individual capital gains tax = 0%

US_ESTATE_TAX_NRA_THRESHOLD_USD: int = 60_000
US_ESTATE_TAX_MAX_MARGINAL_RATE: float = 0.40

# Cross-Border 7-Route Regulatory Constants & SAFE Annual Facilitation Quota
SAFE_ANNUAL_FACILITATION_QUOTA_USD: int = 50_000
SAFE_FACILITATION_QUOTA_NOTICE_ZH: str = (
    "境内个人年度便利化购汇额度为等值 50,000 美元（国家外汇管理局（SAFE）便利化额度），法定不得用于境外证券/房产/资本项目投资；"
    "离岸路线仅适用于已有合规境外资金或法定批准渠道，普通个人跨境配置优先核查境内 QDII、港股通、互认基金或大湾区跨境理财通。"
)
QDII_RMB_SAFE_QUOTA_RULE: dict[str, Any] = {
    "rmb_subscription_rmb_qdii_uses_safe_quota": False,
    "new_fx_purchase_for_usd_qdii_share_uses_safe_quota": True,
    "existing_compliant_usd_subscription_uses_safe_quota": False,
    "safe_annual_quota_usd": SAFE_ANNUAL_FACILITATION_QUOTA_USD,
    "note_zh": (
        "个人使用人民币直接申购境内公募 QDII 基金的人民币份额（含场内 QDII ETF 与场外人民币份额），"
        "占用的是基金公司机构的 QDII 外汇额度，不占用个人每年等值 5 万美元 SAFE 便利化购汇额度；"
        "仅当个人通过银行新购汇换取美元以申购 QDII 美元现汇份额时，其中的个人购汇环节占用年度 5 万美元便利化额度。"
    ),
}
QDII_ETF_PREMIUM_HARD_WARN_PCT: float = 2.0
MRF_MAINLAND_SALES_CAP_PCT: float = 80.0
MRF_CGT_EXEMPT_UNTIL: str = "2027-12-31"
MRF_DIVIDEND_IIT_RATE: float = 0.20
# 语义更准确的互认基金暂停/不可申购代码清单（968118 系触发 80% 内地销售上限而暂停内地申购，非监管违禁）
MRF_SUSPENDED_OR_UNAVAILABLE_CODES: frozenset[str] = frozenset({"968118"})
# 向后兼容别名：保留 MRF_BANNED_CODES 供存量调用方与测试无缝使用
MRF_BANNED_CODES: frozenset[str] = MRF_SUSPENDED_OR_UNAVAILABLE_CODES
MRF_WARNING_CODES: frozenset[str] = frozenset({"968001"})
MRF_CODE_STATUS_DETAILS: dict[str, dict[str, Any]] = {
    "968118": {
        "code": "968118",
        "status": "suspended_mainland_sales_cap_80pct",
        "is_regulatory_ban": False,
        "available_for_mainland_subscription": False,
        "reason_zh": (
            "968118 因内地销售规模触及香港互认基金 80% 客地销售占比上限而暂停内地申购（属额度触发暂停，而非监管违禁/违规产品）；"
            "因客观无法新申购，须归入不可配置/排除清单。"
        ),
    },
    "968001": {
        "code": "968001",
        "status": "warning_cap_and_tax_check",
        "is_regulatory_ban": False,
        "available_for_mainland_subscription": True,
        "reason_zh": "968001 须实时核查内地销售占比余量、限购状态与分红代扣 20% 个税口径。",
    },
}
WMC_2_CLOSED_LOOP_QUOTA_RMB: int = 3_000_000

CROSS_BORDER_7_ROUTES_REGISTRY: dict[str, dict[str, Any]] = {
    "qdii_otc": {
        "route_id": "qdii_otc",
        "name_zh": "境内场外 QDII 基金（直销/代销）",
        "cgt_rate": ONSHORE_QDII_INDIVIDUAL_CGT,
        "cgt_exempt": True,
        "us_estate_tax_applies": False,
        "queue_limit_risk": True,
        "note_zh": "按净值申购零溢价、个人免 20% 资本利得税，但限额严格时存在单日申购上限导致的排队踏空机会成本。",
    },
    "qdii_etf": {
        "route_id": "qdii_etf",
        "name_zh": "境内场内 QDII ETF",
        "cgt_rate": ONSHORE_QDII_INDIVIDUAL_CGT,
        "cgt_exempt": True,
        "us_estate_tax_applies": False,
        "premium_hard_warn_pct": QDII_ETF_PREMIUM_HARD_WARN_PCT,
        "note_zh": "T+0 场内交易便捷、免 20% 资本利得税，但场内溢价达到或超过 2% 触发硬回避红线并排除出最优路线。",
    },
    "stock_connect": {
        "route_id": "stock_connect",
        "name_zh": "港股通（沪港通/深港通）",
        "cgt_rate": 0.0,
        "cgt_exempt_until": "2027-12-31",
        "dividend_wht_h_pct": 20.0,
        "dividend_wht_red_chip_pct": 28.0,
        "us_estate_tax_applies": False,
        "note_zh": "个人港股通差价暂免个税至 2027-12-31；红利税按标的属性适用 20%（H 股/非红筹）或 28%（内地税务居民红筹股）。",
    },
    "mrf": {
        "route_id": "mrf",
        "name_zh": "香港互认基金（MRF）",
        "cgt_rate": 0.0,
        "cgt_exempt_until": MRF_CGT_EXEMPT_UNTIL,
        "dividend_iit_pct": round(MRF_DIVIDEND_IIT_RATE * 100.0, 2),
        "mainland_sales_cap_pct": MRF_MAINLAND_SALES_CAP_PCT,
        "banned_codes": tuple(sorted(MRF_BANNED_CODES)),
        "suspended_or_unavailable_codes": tuple(sorted(MRF_SUSPENDED_OR_UNAVAILABLE_CODES)),
        "warning_codes": tuple(sorted(MRF_WARNING_CODES)),
        "us_estate_tax_applies": False,
        "note_zh": (
            "内地销售占比上限放宽至 80%，差价暂免个税至 2027-12-31，分红按 20% 代扣个税；"
            "968118 因触发 80% 销售上限暂停内地申购（非监管违禁，属不可申购清单），警示核查 968001。"
        ),
    },
    "wmc_2": {
        "route_id": "wmc_2",
        "name_zh": "粤港澳大湾区跨境理财通 2.0",
        "cgt_rate": 0.0,
        "closed_loop_quota_rmb": WMC_2_CLOSED_LOOP_QUOTA_RMB,
        "gba_eligibility_required": True,
        "us_estate_tax_applies": False,
        "note_zh": "个人闭环额度提升至人民币 300 万元，仅限粤港澳大湾区内地九市符合户籍/社保/个税及资产门槛的合资格投资者。",
    },
    "us_etf": {
        "route_id": "us_etf",
        "name_zh": "离岸美籍 ETF（如 VOO / QQQ）",
        "cgt_rate": CN_OFFSHORE_CGT_RATE,
        "treaty_wht_pct": round(US_CN_TREATY_DIVIDEND_WHT * 100.0, 2),
        "us_estate_tax_applies": True,
        "us_estate_tax_threshold_usd": US_ESTATE_TAX_NRA_THRESHOLD_USD,
        "ptp_1446f_wht_pct": 10.0,
        "note_zh": "中国税收居民适用 20% 境外资本利得税（仅限同年度盈亏互抵）、10% 协定预扣+境内补税至 20%；存在 6 万美元美国遗产税悬崖及商品 PTP 第 1446(f) 条 10% 成交总额预扣警示。",
    },
    "ucits_ie": {
        "route_id": "ucits_ie",
        "name_zh": "爱尔兰注册 UCITS ETF（Acc 累积 / Dist 派息）",
        "cgt_rate": CN_OFFSHORE_CGT_RATE,
        "fund_level_wht_pct": round(US_IE_TREATY_DIVIDEND_WHT * 100.0, 2),
        "us_estate_tax_applies": False,
        "note_zh": "享受美爱 15% 基金内股息预扣且无美国遗产税悬崖；累积型（Acc）递延至卖出计 20% 利得税，派息型（Dist）有效股息税达 32%（1 - 0.85×0.80）。",
    },
}


def simulate_crs_annual_loss_asymmetry(
    annual_returns_pct: Sequence[float],
    *,
    principal_rmb: float = 500_000.0,
    cgt_rate: float = CN_OFFSHORE_CGT_RATE,
) -> dict[str, Any]:
    """Simulate China CRS 20% offshore CGT same-year-only loss offset asymmetry (no multi-year carryforward).

    Compares:
      1. `pre_tax`: compounding without CGT.
      2. `symmetric_carryforward`: hypothetical full multi-year loss carryforward (tax only on cumulative net gain).
      3. `crs_no_carryforward`: China CRS individual offshore CGT when positions are realized/rebalanced annually
         (within-year gains/losses net out, but net annual losses expire at year-end and CANNOT offset later years' gains).
    """
    rets = [float(r) for r in annual_returns_pct]
    if not rets:
        raise ValueError("annual_returns_pct must be non-empty")
    if any((not math.isfinite(r) or r <= -100.0) for r in rets):
        raise ValueError("Each annual return must be finite and > -100%")
    principal = float(principal_rmb)
    if not math.isfinite(principal) or principal <= 0.0:
        raise ValueError(f"principal_rmb must be positive finite, got {principal_rmb!r}")
    tax_r = float(cgt_rate)
    if not math.isfinite(tax_r) or tax_r < 0.0 or tax_r > 1.0:
        raise ValueError(f"cgt_rate must be finite and in [0, 1], got {cgt_rate!r}")

    yrs = len(rets)
    pre_tax_val = principal
    crs_val = principal
    crs_total_tax = 0.0
    total_expired_losses = 0.0
    schedule: list[dict[str, Any]] = []

    for idx, r_pct in enumerate(rets, start=1):
        r = r_pct / 100.0
        pre_tax_val *= (1.0 + r)
        start_v = crs_val
        pnl = start_v * r
        if pnl > 0.0:
            tax_paid = pnl * tax_r
            expired_loss = 0.0
        else:
            tax_paid = 0.0
            expired_loss = abs(pnl)
        end_v = max(0.0, start_v + pnl - tax_paid)
        crs_total_tax += tax_paid
        total_expired_losses += expired_loss
        crs_val = end_v
        schedule.append(
            {
                "year": idx,
                "return_pct": round(r_pct, 4),
                "start_rmb": round(start_v, 2),
                "pnl_rmb": round(pnl, 2),
                "tax_paid_rmb": round(tax_paid, 2),
                "expired_loss_rmb": round(expired_loss, 2),
                "end_rmb": round(end_v, 2),
            }
        )

    pre_tax_gain = pre_tax_val - principal
    sym_tax = max(0.0, pre_tax_gain) * tax_r
    sym_terminal = pre_tax_val - sym_tax

    def _cagr(terminal: float) -> float:
        if terminal <= 0.0:
            return -100.0
        return ((terminal / principal) ** (1.0 / yrs) - 1.0) * 100.0

    pre_tax_cagr = _cagr(pre_tax_val)
    sym_cagr = _cagr(sym_terminal)
    crs_cagr = _cagr(crs_val)
    excess_tax = crs_total_tax - sym_tax
    wealth_drag = sym_terminal - crs_val
    vol_tax_drag_bp = (sym_cagr - crs_cagr) * 100.0
    tax_despite_net_loss = bool(pre_tax_gain <= 0.0 and crs_total_tax > 0.0)
    eff_tax_on_net_gain = (crs_total_tax / pre_tax_gain * 100.0) if pre_tax_gain > 0.0 else None

    return {
        "principal_rmb": round(principal, 2),
        "years": yrs,
        "cgt_rate_pct": round(tax_r * 100.0, 2),
        "pre_tax_terminal_rmb": round(pre_tax_val, 2),
        "pre_tax_net_gain_rmb": round(pre_tax_gain, 2),
        "pre_tax_cagr_pct": round(pre_tax_cagr, 3),
        "symmetric_carryforward_tax_rmb": round(sym_tax, 2),
        "symmetric_carryforward_terminal_rmb": round(sym_terminal, 2),
        "symmetric_carryforward_cagr_pct": round(sym_cagr, 3),
        "crs_no_carryforward_tax_rmb": round(crs_total_tax, 2),
        "crs_no_carryforward_terminal_rmb": round(crs_val, 2),
        "crs_no_carryforward_cagr_pct": round(crs_cagr, 3),
        "total_expired_losses_rmb": round(total_expired_losses, 2),
        "excess_tax_paid_rmb": round(excess_tax, 2),
        "terminal_wealth_drag_rmb": round(wealth_drag, 2),
        "volatility_tax_drag_cagr_bp": round(vol_tax_drag_bp, 1),
        "effective_tax_rate_on_net_gain_pct": round(eff_tax_on_net_gain, 2) if eff_tax_on_net_gain is not None else None,
        "tax_paid_despite_net_loss": tax_despite_net_loss,
        "yearly_schedule": schedule,
        "safe_annual_quota_usd": SAFE_ANNUAL_FACILITATION_QUOTA_USD,
        "safe_quota_notice_zh": SAFE_FACILITATION_QUOTA_NOTICE_ZH,
        "rule_summary_zh": (
            "中国税收居民境外财产转让所得按 20% 计征个税，仅允许同一纳税年度内盈亏互抵，不允许跨年度结转亏损；"
            "若在波动路径中频繁跨年兑现/调仓，即使多年度累计不盈利或微利，盈利年份仍须缴税，形成显著的非对称波动税损。"
        ),
    }

# HKEX-listed funds whose legal wrapper is a US-domiciled grantor trust (US-situs!)
US_SITUS_NON_US_LISTED_CODES: frozenset[str] = frozenset({"02840", "02840.HK"})

# Ireland UCITS ETF distribution policy registry (Acc vs Dist)
IRELAND_UCITS_REGISTRY: dict[str, dict[str, Any]] = {
    "CSPX": {"distribution_policy": "accumulating", "asset_type": "us_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "VUAA": {"distribution_policy": "accumulating", "asset_type": "us_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "CNDX": {"distribution_policy": "accumulating", "asset_type": "us_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "EQQQ": {"distribution_policy": "distributing", "asset_type": "us_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "IUIT": {"distribution_policy": "accumulating", "asset_type": "us_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "XDEW": {"distribution_policy": "accumulating", "asset_type": "us_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "SWDA": {"distribution_policy": "accumulating", "asset_type": "global_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "VWRA": {"distribution_policy": "accumulating", "asset_type": "global_equity", "us_dividend_wht": US_IE_TREATY_DIVIDEND_WHT},
    "IB01": {"distribution_policy": "accumulating", "asset_type": "us_treasury", "us_dividend_wht": 0.0},
}


def ucits_effective_dividend_tax(
    distribution_policy: str,
    *,
    fund_level_wht: float = US_IE_TREATY_DIVIDEND_WHT,
    cn_individual_dividend_iit: float = CN_OFFSHORE_DIVIDEND_IIT,
) -> dict[str, Any]:
    """Compute China resident individual effective dividend tax for Ireland UCITS ETFs.

    Because the 15% US-Ireland treaty WHT is levied at the Irish fund level, it is NOT
    creditable against a China resident individual's 20% offshore dividend IIT:
      - Distributing UCITS (e.g. EQQQ): 1 - (1 - 0.15) * (1 - 0.20) = 0.32 (32.0%!)
      - Accumulating UCITS (e.g. CSPX/VUAA/CNDX): 15.0% internal fund-level WHT, 0% annual
        dividend IIT, and 20% China CRS offshore CGT upon eventual sale; $0 US estate tax.
    """
    pol = str(distribution_policy or "accumulating").strip().lower()
    if pol == "distributing":
        eff = round(1.0 - (1.0 - fund_level_wht) * (1.0 - cn_individual_dividend_iit), 6)
        return {
            "distribution_policy": "distributing",
            "fund_level_wht_pct": round(fund_level_wht * 100.0, 2),
            "cn_dividend_iit_on_net_dist_pct": round(cn_individual_dividend_iit * 100.0, 2),
            "foreign_tax_creditable_in_cn": False,
            "effective_dividend_tax_rate": eff,
            "effective_dividend_tax_pct": round(eff * 100.0, 2),
            "cn_exit_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
            "us_estate_tax_applies": False,
        }
    return {
        "distribution_policy": "accumulating",
        "fund_level_wht_pct": round(fund_level_wht * 100.0, 2),
        "cn_dividend_iit_on_net_dist_pct": 0.0,
        "foreign_tax_creditable_in_cn": False,
        "effective_dividend_tax_rate": round(fund_level_wht, 6),
        "effective_dividend_tax_pct": round(fund_level_wht * 100.0, 2),
        "cn_exit_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
        "us_estate_tax_applies": False,
    }


def us_direct_equity_dividend_tax(
    *, has_w8ben_cn_treaty: bool = True, actual_wht_pct: float | None = None,
    cn_creditable_pct: float | None = None,
) -> dict[str, Any]:
    """Ordinary dividend scenario for a Chinese tax resident. Treaty Art. 9 and 财税公告2020年第3号第四条.

    Treaty eligibility, broker withholding and documented credit are distinct.
    A missing treaty form or a 30% deduction alone does not prove the credit.
    """
    treaty = US_CN_TREATY_DIVIDEND_WHT
    wht = (treaty if has_w8ben_cn_treaty else US_NON_TREATY_DIVIDEND_WHT) if actual_wht_pct is None else actual_wht_pct / 100
    if not 0 <= wht <= 1:
        raise ValueError("Invalid dividend withholding")
    if cn_creditable_pct is not None:
        credit = cn_creditable_pct / 100
        if not 0 <= credit <= min(wht, CN_OFFSHORE_DIVIDEND_IIT, treaty if has_w8ben_cn_treaty else 1):
            raise ValueError("Credit exceeds the permitted scenario limit")
    else:
        credit = wht if has_w8ben_cn_treaty and wht <= treaty else None
    topup = CN_OFFSHORE_DIVIDEND_IIT - credit if credit is not None else None
    total = round(wht + topup, 6) if topup is not None else None
    return {
        "has_w8ben_cn_treaty": has_w8ben_cn_treaty,
        "us_wht_pct": round(wht * 100, 2),
        "foreign_tax_creditable_in_cn": credit > 0 if credit is not None else None,
        "cn_dividend_iit_topup_pct": round(topup * 100, 2) if topup is not None else None,
        "effective_dividend_tax_rate": total,
        "effective_dividend_tax_pct": round(total * 100, 2) if total is not None else None,
        "cn_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
        "cn_cgt_loss_offset_rule": "same_tax_year_only",
    }


def us_estate_tax_assessment(
    *, is_us_situs: bool, portfolio_us_situs_usd: float | None = None,
    adjusted_taxable_gifts_usd: float | None = None, noncitizen_nondomiciled: bool | None = None,
) -> dict[str, Any]:
    """Evaluate the ordinary NRNC filing screen separately from this instrument's situs.

    Portfolio input must include all US-situs assets at death. Do not infer a
    decedent's domicile from income-tax residence, or a tax bill from filing.
    """
    for amount in (portfolio_us_situs_usd, adjusted_taxable_gifts_usd):
        if amount is not None and (not math.isfinite(amount) or amount < 0):
            raise ValueError("Invalid estate amount")
    exceeds = None
    if portfolio_us_situs_usd is not None and adjusted_taxable_gifts_usd is not None:
        exceeds = portfolio_us_situs_usd + adjusted_taxable_gifts_usd > US_ESTATE_TAX_NRA_THRESHOLD_USD
    return {
        "is_us_situs": is_us_situs,
        "applies": is_us_situs,
        "model_type": "binary_mortality_cliff" if is_us_situs else "not_applicable",
        "threshold_usd": US_ESTATE_TAX_NRA_THRESHOLD_USD,
        "max_marginal_rate_pct": round(US_ESTATE_TAX_MAX_MARGINAL_RATE * 100, 1) if is_us_situs else None,
        "annualized_fee_equivalent_bp": 0.0,
        "exceeds_threshold": exceeds,
        "form_name": "IRS Form 706-NA",
        "form_required": exceeds if noncitizen_nondomiciled is True else None,
        "note_zh": ("此项计入" if is_us_situs else "此项不计入") +
                   "美国所在地资产。非美国公民且无美国住所者按死亡时全部美国所在地资产和调整后应税赠与等核查6万美元申报门槛，申报不等于应纳税。",
    }


# Reconciled US Bond ETF QII Registry (Resolves 3-way conflict across us_factor_graph,
# fixed_income_valuation, and dual_account_tax_and_rules.md!)
US_BOND_ETF_QII_REGISTRY: dict[str, dict[str, Any]] = {
    "SGOV": {
        "code": "SGOV",
        "issuer": "iShares",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": False,
        "effective_broker_refund_default": 1.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 0.0,
        "ibkr_auto_refund": True,
        "note_zh": "iShares 0-3M美国国库券：经核验100%合格利息收入(QII)豁免，IBKR等支持自动退税后实际预扣0%。",
    },
    "SHY": {
        "code": "SHY",
        "issuer": "iShares",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": False,
        "effective_broker_refund_default": 1.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 0.0,
        "ibkr_auto_refund": True,
        "note_zh": "iShares 1-3Y美国国债：经核验100% QII豁免，券商退税后实际预扣0%。",
    },
    "IEF": {
        "code": "IEF",
        "issuer": "iShares",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": False,
        "effective_broker_refund_default": 1.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 0.0,
        "ibkr_auto_refund": True,
        "note_zh": "iShares 7-10Y美国国债：经核验100% QII豁免，券商退税后实际预扣0%。",
    },
    "TLT": {
        "code": "TLT",
        "issuer": "iShares",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": False,
        "effective_broker_refund_default": 1.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 0.0,
        "ibkr_auto_refund": True,
        "note_zh": "iShares 20+Y美国国债：经核验100% QII豁免，券商退税后实际预扣0%。",
    },
    # Vanguard does not publish monthly QII notices (unlike iShares/WisdomTree); although
    # VBIL holds 100% US T-bills (eligible for 100% QII exemption upon broker-level year-end
    # reclassification), offshore brokers do not guarantee automatic monthly WHT refunds
    # without issuer notices. Align conservatively with VTIP/BND (0.0 default refund, False auto-refund).
    "VBIL": {
        "code": "VBIL",
        "issuer": "Vanguard",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": True,
        "effective_broker_refund_default": 0.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 10.0,
        "ibkr_auto_refund": False,
        "note_zh": (
            "Vanguard 0-3M美国国库券：底层100%美国国库券具QII豁免资格（券商年度重分类退税后0% WHT）；"
            "但Vanguard不单发月度QII通知表，离岸券商不保证月度自动退税（effective_broker_refund_default=0.0），"
            "保守按W-8BEN 10%预扣计提（与VTIP/BND同口径）。"
        ),
    },
    "USFR": {
        "code": "USFR",
        "issuer": "WisdomTree",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": False,
        "effective_broker_refund_default": 1.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 0.0,
        "ibkr_auto_refund": True,
        "note_zh": "WisdomTree浮息美国国债：经核验100% QII豁免，券商退税后实际预扣0%。",
    },
    "BND": {
        "code": "BND",
        "issuer": "Vanguard",
        "qii_exempt_pct": 45.0,
        "qii_verified_treasury": False,
        "vanguard_no_monthly_qii_notice": True,
        "effective_broker_refund_default": 0.0,
        "effective_wht_with_refund_pct": 5.5,
        "conservative_default_wht_pct": 10.0,
        "ibkr_auto_refund": False,
        "note_zh": "Vanguard综合美债：约45%国债仓位具QII资格（MBS与公司债不豁免）；因Vanguard不单发月度QII表，保守默认退税率为0%（W-8BEN扣10%）。",
    },
    "USHY": {
        "code": "USHY",
        "issuer": "iShares",
        "qii_exempt_pct": 15.0,
        "qii_verified_treasury": False,
        "vanguard_no_monthly_qii_notice": False,
        "effective_broker_refund_default": 0.15,
        "effective_wht_with_refund_pct": 8.5,
        "conservative_default_wht_pct": 8.5,
        "ibkr_auto_refund": True,
        "note_zh": "iShares高收益企业债：仅约15% QII豁免比例，W-8BEN下扣税约8.5%。",
    },
    "VTIP": {
        "code": "VTIP",
        "issuer": "Vanguard",
        "qii_exempt_pct": 100.0,
        "qii_verified_treasury": True,
        "vanguard_no_monthly_qii_notice": True,
        "effective_broker_refund_default": 0.0,
        "effective_wht_with_refund_pct": 0.0,
        "conservative_default_wht_pct": 10.0,
        "ibkr_auto_refund": False,
        "note_zh": (
            "Vanguard 0-5Y TIPS：底层虽为美国通胀保值国债，但Vanguard不单发月度QII通知表，"
            "多数离岸券商默认不自动退税（effective_broker_refund_default=0.0），保守按W-8BEN 10%预扣计提。"
        ),
    },
}


def resolve_us_bond_qii(code: str, *, treaty_wht_rate: float = US_CN_TREATY_DIVIDEND_WHT) -> dict[str, Any] | None:
    """Return the reconciled QII record for a US-domiciled bond/cash ETF."""
    c = str(code or "").strip().upper()
    rec = US_BOND_ETF_QII_REGISTRY.get(c)
    if rec is None:
        return None
    eff_wht = round(treaty_wht_rate * (1.0 - rec["qii_exempt_pct"] / 100.0) * 100.0, 2)
    default_wht = round(treaty_wht_rate * (1.0 - rec["effective_broker_refund_default"]) * 100.0, 2)
    return {
        **rec,
        "effective_wht_with_refund_pct": eff_wht,
        "conservative_default_wht_pct": default_wht,
    }


# IRS Section 1446(f) Publicly Traded Partnership (PTP) Commodity ETFs
US_PTP_COMMODITY_ETFS: frozenset[str] = frozenset({"USO", "UNG", "DBC", "DBO", "GSG"})
IRS_1446F_GROSS_PROCEEDS_WHT: float = 0.10


def is_us_ptp_1446f(code: str) -> bool:
    """Return True if ticker is a US PTP commodity ETF subject to IRS Section 1446(f)."""
    return str(code or "").strip().upper() in US_PTP_COMMODITY_ETFS


def us_ptp_1446f_warning(code: str) -> dict[str, Any] | None:
    """Return structured IRS Section 1446(f) 10% gross-proceeds withholding warning if applicable."""
    c = str(code or "").strip().upper()
    if c not in US_PTP_COMMODITY_ETFS:
        return None
    return {
        "code": c,
        "is_ptp_1446f": True,
        "gross_proceeds_wht_rate": IRS_1446F_GROSS_PROCEEDS_WHT,
        "gross_proceeds_wht_pct": 10.0,
        "statutory_basis": "IRS Section 1446(f) (effective 2023-01-01)",
        "warning_zh": (
            f"{c} 属美国公开交易合伙企业(PTP)，非美投资者卖出时按成交总额（而非盈利）强制预扣10%税款"
            "（除非当期92天合格通知豁免有效），多数中资/国际券商已限制开仓，建议彻底规避。"
        ),
    }


# =============================================================================
# 3. A-Share & Hong Kong Tax Rules
# =============================================================================

ASHARE_STOCK_SELL_STAMP_DUTY: float = 0.0005  # 0.05% sell-only (since 2023-08-28)
ASHARE_STOCK_BUY_STAMP_DUTY: float = 0.0
ASHARE_STOCK_CGT: float = 0.0

ASHARE_ETF_CASH_DIST_IIT: float = 0.0  # 财税〔2002〕128号: 0% IIT on ETF cash dist, NO holding-period clawback
ASHARE_ETF_STAMP_DUTY: float = 0.0
ASHARE_ETF_CGT: float = 0.0

HK_STOCK_STAMP_DUTY_PER_SIDE: float = 0.001  # 0.10% per side (0.20% round-trip)
HK_ETF_STAMP_DUTY: float = 0.0
HK_SOUTHBOUND_CGT_EXEMPT_UNTIL: str = "2027-12-31"


ASHARE_DIVIDEND_RATES = {"<=1m": 0.20, "1m-1y": 0.10, ">1y": 0.0}


def ashare_stock_dividend_iit(acquired_on: str | date, transfer_settled_on: str | date) -> float:
    """财税〔2012〕85号第八条、财税〔2015〕101号。持有至转让交割前一日。"""
    start, end = _parse_date(acquired_on), _parse_date(transfer_settled_on)
    if end < start:
        raise ValueError("Transfer precedes acquisition")
    # Compare year/month offsets and calendar day directly, including leap years.
    elapsed = ((end.year - start.year) * 12 + end.month - start.month, end.day)
    bucket = "<=1m" if elapsed <= (1, start.day) else "1m-1y" if elapsed <= (12, start.day) else ">1y"
    return ASHARE_DIVIDEND_RATES[bucket]


def ashare_etf_distribution_iit(holding_days: int = 1) -> float:
    """A-share ETF cash distribution IIT (`财税〔2002〕128号`): strictly 0%, NO holding-period clawback."""
    if holding_days < 0:
        raise ValueError(f"holding_days must be non-negative, got {holding_days!r}")
    return ASHARE_ETF_CASH_DIST_IIT


# Canonical HK 75-stock tax domicile & southbound eligibility registry (mirrored with hk_factor_graph.py)
HK_RED_CHIP_28_CODES: frozenset[str] = frozenset({"00836.HK", "00883.HK", "00941.HK", "01378.HK"})
HK_SWISS_35_CODES: frozenset[str] = frozenset({"06160.HK"})
HK_NON_SOUTHBOUND_CODES: frozenset[str] = frozenset({"00823.HK"})

HK_TAX_DOMICILE_BY_CODE: dict[str, str] = {
    # Mainland-tax-resident Red-Chips (10% CIT + 20% SB PIT = 28%)
    "00836.HK": "RED_28%",
    "00883.HK": "RED_28%",
    "00941.HK": "RED_28%",
    "01378.HK": "RED_28%",
    # Swiss-domiciled issuer (35% statutory Swiss WHT)
    "06160.HK": "CH_35%",
    # HK / UK / Bermuda / Cayman / REIT / SS non-Mainland-tax-resident issuers (0% offshore WHT)
    "00002.HK": "HK_0%", "00005.HK": "UK_0%", "00006.HK": "HK_0%", "00016.HK": "HK_0%",
    "00027.HK": "HK_0%", "00175.HK": "CY_0%", "00293.HK": "HK_0%", "00388.HK": "HK_0%",
    "00522.HK": "CY_0%", "00700.HK": "CY_0%", "00823.HK": "REIT_0%", "00981.HK": "CY_0%",
    "01024.HK": "CY_0%", "01038.HK": "BM_0%", "01299.HK": "HK_0%", "01347.HK": "HK_0%",
    "01698.HK": "CY_0%", "01801.HK": "CY_0%", "01810.HK": "CY_0%", "01928.HK": "CY_0%",
    "01929.HK": "CY_0%", "02015.HK": "CY_0%", "02020.HK": "CY_0%", "02268.HK": "CY_0%",
    "02269.HK": "CY_0%", "02313.HK": "CY_0%", "02382.HK": "CY_0%", "02388.HK": "HK_0%",
    "02888.HK": "UK_0%", "03690.HK": "CY_0%", "03692.HK": "CY_0%", "06823.HK": "SS_0%",
    "09618.HK": "CY_0%", "09626.HK": "CY_0%", "09888.HK": "CY_0%", "09926.HK": "CY_0%",
    "09961.HK": "CY_0%", "09988.HK": "CY_0%", "09992.HK": "CY_0%", "09999.HK": "CY_0%",
    # Mainland H-shares (10% offshore CIT; 20% SB PIT)
    "00300.HK": "H_20%", "00728.HK": "H_20%", "00857.HK": "H_20%", "00939.HK": "H_20%",
    "01088.HK": "H_20%", "01138.HK": "H_20%", "01211.HK": "H_20%", "01276.HK": "H_20%",
    "01398.HK": "H_20%", "01816.HK": "H_20%", "01919.HK": "H_20%", "02050.HK": "H_20%",
    "02097.HK": "H_20%", "02318.HK": "H_20%", "02328.HK": "H_20%", "02359.HK": "H_20%",
    "02475.HK": "H_20%", "02600.HK": "H_20%", "02628.HK": "H_20%", "02899.HK": "H_20%",
    "03308.HK": "H_20%", "03606.HK": "H_20%", "03750.HK": "H_20%", "03968.HK": "H_20%",
    "03993.HK": "H_20%", "06030.HK": "H_20%", "06181.HK": "H_20%", "06936.HK": "H_20%",
    "09633.HK": "H_20%", "09880.HK": "H_20%",
}


def normalize_hk_code(code: str) -> str:
    raw = str(code or "").strip().upper()
    if raw.endswith(".HK"):
        raw = raw[:-3]
    digits = "".join(ch for ch in raw if ch.isdigit())
    return f"{digits.zfill(5)}.HK" if digits else raw


def resolve_hk_dividend_tax(
    tax_domicile: str | None,
    *,
    southbound_eligible: bool = True,
    div_tax_cut: bool = False,
) -> tuple[float | None, float, bool]:
    """Unified HK dividend retention SSOT (mirrors `hk_factor_graph.resolve_hk_dividend_tax`).

    Returns `(tau_sb, tau_offshore, requires_withholding_check)`:
      - `HK_0%` (and `CY_0%`/`UK_0%`/`BM_0%`/`SS_0%`/`REIT_0%`): 0% offshore WHT (`tau_offshore=1.0`);
        20% SB PIT (`tau_sb=0.80`; `1.00` if SB tax cut enacted).
      - `H_20%`: 10% offshore CIT (`tau_offshore=0.90`); 20% SB PIT (`tau_sb=0.80`; `0.90` if cut).
      - `RED_28%`: 10% CIT + 20% SB PIT = 28% (`tau_sb=0.72`; `0.90` if cut); `tau_offshore=0.90`.
      - `CH_35%`: Swiss statutory 35% WHT (`tau_sb=0.65`, `tau_offshore=0.65`).
    When `southbound_eligible=False` (e.g. `00823.HK` Link REIT), `tau_sb` is strictly `None`.
    """
    dom = str(tax_domicile or "H_20%").strip()
    if dom == "RED_28%":
        tau_off = 0.90
        tau_sb: float | None = (0.90 if div_tax_cut else 0.72) if southbound_eligible else None
    elif dom == "CH_35%":
        tau_off = 0.65
        tau_sb = 0.65 if southbound_eligible else None
    elif dom == "H_20%":
        tau_off = 0.90
        tau_sb = (0.90 if div_tax_cut else 0.80) if southbound_eligible else None
    else:
        tau_off = 1.00
        tau_sb = (1.00 if div_tax_cut else 0.80) if southbound_eligible else None
    requires_check = dom in ("RED_28%", "CH_35%")
    return tau_sb, tau_off, requires_check


def resolve_stock_tax_profile(
    market: str,
    code: str,
    *,
    holding_bucket_ref: str = ">1y",
    div_tax_cut: bool = False,
) -> dict[str, Any]:
    """Return canonical stock-level tax profile for A-share, HK-stock, or US-stock."""
    mkt = str(market or "").strip().lower()
    if mkt == "a-share":
        return {
            "market": "a-share",
            "dividend_iit_schedule": dict(ASHARE_DIVIDEND_RATES),
            "holding_bucket_ref": holding_bucket_ref,
            "dividend_iit_at_ref_holding": ASHARE_DIVIDEND_RATES[holding_bucket_ref],
            "stamp_duty_buy_pct": 0.0,
            "stamp_duty_sell_pct": round(ASHARE_STOCK_SELL_STAMP_DUTY * 100.0, 4),
            "cgt_pct": 0.0,
            "us_estate_tax_applies": False,
        }
    if mkt == "hk-stock":
        norm = normalize_hk_code(code)
        sb_eligible = norm not in HK_NON_SOUTHBOUND_CODES
        dom = HK_TAX_DOMICILE_BY_CODE.get(norm, "H_20%")
        tau_sb, tau_off, req_check = resolve_hk_dividend_tax(
            dom, southbound_eligible=sb_eligible, div_tax_cut=div_tax_cut
        )
        return {
            "market": "hk-stock",
            "tax_domicile": dom,
            "southbound_eligible": sb_eligible,
            "tau_sb": tau_sb,
            "tau_offshore": tau_off,
            "sb_effective_div_tax_pct": round((1.0 - tau_sb) * 100.0, 2) if tau_sb is not None else None,
            "offshore_issuer_wht_pct": round((1.0 - tau_off) * 100.0, 2),
            "requires_withholding_check": req_check,
            "stamp_duty_per_side_pct": round(HK_STOCK_STAMP_DUTY_PER_SIDE * 100.0, 4),
            "southbound_cgt_exempt_until": HK_SOUTHBOUND_CGT_EXEMPT_UNTIL,
            "offshore_crs_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
            "us_estate_tax_applies": False,
        }
    # us-stock
    div_info = us_direct_equity_dividend_tax(has_w8ben_cn_treaty=True)
    est_info = us_estate_tax_assessment(is_us_situs=True)
    return {
        "market": "us-stock",
        **div_info,
        "stamp_duty_pct": 0.0,
        "us_estate_tax_applies": True,
        "us_estate_tax_threshold_usd": est_info["threshold_usd"],
        "us_estate_tax_model": est_info["model_type"],
        "us_estate_tax_annualized_fee_bp": est_info["annualized_fee_equivalent_bp"],
    }


# =============================================================================
# 4. 2025-11 Gold VAT (`财政部 税务总局公告2025年第11号`) & 2026-07-24 Shutdowns
# =============================================================================

GOLD_VAT_NOTICE = "财政部 税务总局公告2025年第11号"
GOLD_VAT_EFFECTIVE_DATE = "2025-11-01"
GOLD_VAT_EFFECTIVE_END_DATE = "2027-12-31"
GOLD_VAT_EXECUTION_PERIOD: tuple[str, str] = (GOLD_VAT_EFFECTIVE_DATE, GOLD_VAT_EFFECTIVE_END_DATE)
GOLD_NON_INVESTMENT_INPUT_VAT_OLD: float = 0.13
GOLD_NON_INVESTMENT_INPUT_VAT_NEW: float = 0.06

GOLD_VAT_RULES: dict[str, Any] = {
    "notice": GOLD_VAT_NOTICE,
    "effective_date": GOLD_VAT_EFFECTIVE_DATE,
    "effective_end_date": GOLD_VAT_EFFECTIVE_END_DATE,
    "execution_period": {
        "start_date": GOLD_VAT_EFFECTIVE_DATE,
        "end_date": GOLD_VAT_EFFECTIVE_END_DATE,
    },
    "ordinary_invoice_non_deductible": True,
    "ordinary_invoice_note_zh": (
        "依据财政部、税务总局公告2025年第11号（执行期 2025-11-01 至 2027-12-31），"
        "非投资性用途购入黄金若取得增值税普通发票（普票）不得抵扣进项税额；"
        "合规计算抵扣扣除率由 13% 下调至 6%，进一步拉大实体金饰/加工金与场内投资金 ETF 的税费落差。"
    ),
    "investment_exchange_gold": {
        "vat_regime": "exchange_exempt_or_immediate_refund",
        "effective_input_vat_cut_pp": 0.0,
        "note_zh": "经上海黄金交易所/上期所标准交割的投资用途黄金及黄金ETF(如518660/518850)延续免征/即征即退安排。",
    },
    "non_investment_retail_jewelry": {
        "vat_regime": "input_vat_deduction_reduced",
        "old_input_vat_deduction_rate": GOLD_NON_INVESTMENT_INPUT_VAT_OLD,
        "new_input_vat_deduction_rate": GOLD_NON_INVESTMENT_INPUT_VAT_NEW,
        "deduction_cut_pp": 7.0,
        "ordinary_invoice_deductible": False,
        "note_zh": (
            "非投资用途（首饰/零售加工）黄金进项税扣除率由 13% 下调至 6%（执行期 2025-11-01 至 2027-12-31），"
            "且增值税普通发票（普票）不可抵扣，显著扩大金饰相对 ETF 的税费价差。"
        ),
    },
}

CHANNEL_SHUTDOWN_EFFECTIVE_DATE = "2026-07-24"
PAPER_GOLD_SUSPENSION_PERIOD = "2020-2022"
PAPER_GOLD_SUSPENSION_START_DATE = "2020-11-28"
PAPER_GOLD_SUSPENSION_END_DATE = "2022-08-15"

PERMANENTLY_CLOSED_RETAIL_CHANNELS: dict[str, dict[str, Any]] = {
    "paper_gold": {
        "canonical_id": "paper_gold",
        "aliases": ("纸黄金", "账户贵金属", "银行纸黄金", "paper_gold"),
        "status": "permanently_closed",
        "shutdown_phase": "new_open_suspended_2020_2022_then_full_exit",
        "new_open_suspended_period": PAPER_GOLD_SUSPENSION_PERIOD,
        "new_open_suspended_start_date": PAPER_GOLD_SUSPENSION_START_DATE,
        "new_open_suspended_end_date": PAPER_GOLD_SUSPENSION_END_DATE,
        "full_exit_effective_date": CHANNEL_SHUTDOWN_EFFECTIVE_DATE,
        # 保留 effective_date 为统一全面清退节点以兼容既有调用与测试；新开户暂停节点见 new_open_suspended_* 字段
        "effective_date": CHANNEL_SHUTDOWN_EFFECTIVE_DATE,
        "note_zh": (
            "商业银行个人纸黄金/账户贵金属渠道已于 2020–2022 年陆续暂停新开户与买入开仓"
            "（区别于 2026-07-24 的银行代理上金所个人贵金属停办清算节点），仅剩存量平仓与逐步清退，禁止列入可执行配置通道。"
        ),
    },
    "bank_sge_personal_proxy": {
        "canonical_id": "bank_sge_personal_proxy",
        "aliases": (
            "bank_sge_personal_proxy",
            "银行代理上金所个人贵金属",
            "银行代理个人Au(T+D)",
            "个人贵金属延期代理",
        ),
        "status": "permanently_closed",
        "shutdown_phase": "full_proxy_liquidation_2026_07_24",
        "shutdown_event": "银行代理上金所个人贵金属停办清算",
        "full_exit_effective_date": CHANNEL_SHUTDOWN_EFFECTIVE_DATE,
        "effective_date": CHANNEL_SHUTDOWN_EFFECTIVE_DATE,
        "note_zh": (
            "银行代理个人上海黄金交易所贵金属延期/现货交易业务（含个人 Au(T+D) 代理）真实停办清算节点为 2026-07-24"
            "（与 2020–2022 年暂停新开户的银行纸黄金分属不同政策节点），已永久关停、严禁推荐。"
        ),
    },
}


def get_closed_channel_info(channel_key: str) -> dict[str, Any] | None:
    """Look up permanently closed retail channel metadata by canonical ID or Chinese alias."""
    raw = str(channel_key or "").strip()
    low = raw.lower()
    for cid, meta in PERMANENTLY_CLOSED_RETAIL_CHANNELS.items():
        if low == cid.lower() or raw in meta["aliases"] or low in tuple(a.lower() for a in meta["aliases"]):
            return meta
    return None


def is_channel_new_open_suspended(channel_key: str, *, as_of_date: str | date | None = None) -> bool:
    """Return True if a closed retail channel has suspended new account openings / new buys."""
    info = get_closed_channel_info(channel_key)
    if info is None:
        return False
    if as_of_date is None:
        return True
    cutoff = info.get("new_open_suspended_start_date") or info["effective_date"]
    return _parse_date(as_of_date) >= _parse_date(cutoff)


def is_channel_permanently_closed(channel_key: str, *, as_of_date: str | date | None = None) -> bool:
    """Return True if a retail channel is permanently closed as of `as_of_date` (default: active)."""
    info = get_closed_channel_info(channel_key)
    if info is None:
        return False
    if as_of_date is None:
        return True
    return _parse_date(as_of_date) >= _parse_date(info["effective_date"])


# =============================================================================
# 5. Unified ETF Tax Profile Resolver
# =============================================================================

def resolve_etf_tax_profile(
    etf_record: dict[str, Any],
    *,
    as_of_date: str | date | None = None,
) -> dict[str, Any]:
    """Resolve the complete, zero-contradiction tax & regulatory profile for any ETF."""
    resolved_as_of: date = _parse_date(as_of_date) if as_of_date is not None else date.today()
    code = str(etf_record.get("code") or "").strip().upper()
    code_bare = code[:-3] if code.endswith(".HK") else code
    channel = str(etf_record.get("channel") or "").strip()
    asset_class = str(etf_record.get("asset_class") or "equity").strip().lower()
    region = str(etf_record.get("region") or "").strip().lower()
    is_gold_asset = asset_class == "gold"
    raw_gold_locked = etf_record.get("gold_locked")
    gold_locked = bool(raw_gold_locked) if raw_gold_locked is not None else is_gold_asset

    warnings: list[str] = []

    # Check IRS Section 1446(f) PTP first (can apply to any US-listed commodity ticker)
    ptp_info = us_ptp_1446f_warning(code_bare)
    if ptp_info:
        warnings.append("irs_1446f_ptp_10pct_gross_proceeds_wht")

    # IGLN is a secured debt security. UCITS eligibility does not make it a fund.
    if code_bare == "IGLN":
        return {
            "domicile": "ireland_etc", "account_channel": "爱尔兰实物黄金 ETC",
            "gold_vat_regime": "offshore_physical_gold_etc",
            "us_estate_tax": us_estate_tax_assessment(is_us_situs=False),
            "dividend_tax": {"distribution_policy": "not_applicable"},
            "cn_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
            "cn_cgt_loss_offset_rule": "same_tax_year_only",
            "qii_profile": None, "ptp_1446f": None, "cn_bond_vat": None,
            "regulatory_warnings": ["gold_red_light_locked"] if gold_locked else [],
        }

    # 1. Ireland UCITS
    if channel == "爱尔兰UCITS" or code_bare in IRELAND_UCITS_REGISTRY:
        spec = IRELAND_UCITS_REGISTRY.get(
            code_bare,
            {
                "distribution_policy": "distributing" if code_bare == "EQQQ" else "accumulating",
                "asset_type": "us_treasury" if asset_class in ("fixed_income", "cash_mmf") else "us_equity",
                "us_dividend_wht": 0.0 if asset_class in ("fixed_income", "cash_mmf", "gold") else US_IE_TREATY_DIVIDEND_WHT,
            },
        )
        fund_wht = float(spec["us_dividend_wht"])
        ucits_div = ucits_effective_dividend_tax(
            spec["distribution_policy"],
            fund_level_wht=fund_wht,
        )
        if spec["distribution_policy"] == "distributing" and fund_wht > 0.0:
            warnings.append("ucits_distributing_32pct_effective_div_tax")
        if gold_locked:
            warnings.append("gold_red_light_locked")
        return {
            "domicile": "ireland_ucits",
            "account_channel": channel or "爱尔兰UCITS",
            "stamp_duty_pct": 0.0,
            "us_estate_tax": us_estate_tax_assessment(is_us_situs=False),
            "dividend_tax": ucits_div,
            "cn_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
            "cn_cgt_loss_offset_rule": "same_tax_year_only",
            "qii_profile": None,
            "ptp_1446f": ptp_info,
            "cn_bond_vat": None,
            "gold_vat_regime": "offshore_physical_gold_etc" if (is_gold_asset or gold_locked) else None,
            "regulatory_warnings": warnings,
        }

    # 2. Offshore US-Listed ETF
    if channel == "离岸美股" or code_bare in US_BOND_ETF_QII_REGISTRY or ptp_info is not None:
        estate = us_estate_tax_assessment(is_us_situs=True)
        warnings.append("us_estate_tax_60k_binary_cliff")
        qii = resolve_us_bond_qii(code_bare)
        if qii is not None:
            if qii["vanguard_no_monthly_qii_notice"] and qii["effective_broker_refund_default"] == 0.0:
                warnings.append("vanguard_no_monthly_qii_notice_default_no_refund")
            div_tax: dict[str, Any] = {
                "has_w8ben_cn_treaty": True,
                "us_wht_pct": qii["conservative_default_wht_pct"],
                "us_wht_with_qii_refund_pct": qii["effective_wht_with_refund_pct"],
                "cn_dividend_iit_topup_pct": round(max(0.0, 20.0 - qii["conservative_default_wht_pct"]), 2),
                "effective_dividend_tax_pct": 20.0,
                "qii_exempt_pct": qii["qii_exempt_pct"],
            }
        elif is_gold_asset:
            div_tax = {
                "has_w8ben_cn_treaty": True,
                "us_wht_pct": 0.0,
                "cn_dividend_iit_topup_pct": 0.0,
                "effective_dividend_tax_pct": 0.0,
            }
        else:
            div_tax = us_direct_equity_dividend_tax(has_w8ben_cn_treaty=True)
        if gold_locked:
            warnings.append("gold_red_light_locked")
        return {
            "domicile": "us_domiciled",
            "account_channel": channel or "离岸美股",
            "stamp_duty_pct": 0.0,
            "us_estate_tax": estate,
            "dividend_tax": div_tax,
            "cn_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
            "cn_cgt_loss_offset_rule": "same_tax_year_only",
            "qii_profile": qii,
            "ptp_1446f": ptp_info,
            "cn_bond_vat": None,
            "gold_vat_regime": "us_grantor_trust_gold" if (is_gold_asset or gold_locked) else None,
            "regulatory_warnings": warnings,
        }

    # 3. Offshore HKEX-Listed ETF
    if channel == "离岸港交所":
        norm_hk = normalize_hk_code(code)
        is_us_situs_hk = (
            norm_hk in US_SITUS_NON_US_LISTED_CODES
            or code_bare in US_SITUS_NON_US_LISTED_CODES
            or code in US_SITUS_NON_US_LISTED_CODES
        )
        if is_us_situs_hk:
            warnings.append("hkex_us_grantor_trust_estate_tax_trap_02840")
        if gold_locked:
            warnings.append("gold_red_light_locked")
        return {
            "domicile": "us_grantor_trust_hkex_listed" if is_us_situs_hk else "hk_domiciled",
            "account_channel": channel,
            "stamp_duty_pct": round(HK_ETF_STAMP_DUTY * 100.0, 4),
            "us_estate_tax": us_estate_tax_assessment(is_us_situs=is_us_situs_hk),
            "dividend_tax": {
                "hk_etf_investor_wht_pct": 0.0,
                "cn_crs_offshore_dividend_iit_pct": 20.0 if asset_class == "equity" else 0.0,
                "note_zh": "港股ETF免买卖印花税；基金底层对内地H股/美股或存在源头预扣，个人分红按中国CRS境外所得口径核验。",
            },
            "cn_cgt_pct": round(CN_OFFSHORE_CGT_RATE * 100.0, 2),
            "cn_cgt_loss_offset_rule": "same_tax_year_only",
            "qii_profile": None,
            "ptp_1446f": None,
            "cn_bond_vat": None,
            "gold_vat_regime": (
                "us_grantor_trust_gold_hkex" if is_us_situs_hk else "hk_physical_gold_etf"
            ) if (is_gold_asset or gold_locked) else None,
            "regulatory_warnings": warnings,
        }

    # 4. Onshore QDII ETF (China-domiciled cross-border)
    if channel == "境内QDII":
        if gold_locked:
            warnings.append("gold_red_light_locked")
        return {
            "domicile": "cn_onshore_qdii",
            "account_channel": channel,
            "stamp_duty_pct": 0.0,
            "us_estate_tax": us_estate_tax_assessment(is_us_situs=False),
            "dividend_tax": {
                "investor_cash_dist_iit_pct": 0.0,
                "holding_period_clawback": False,
                "underlying_fund_wht_pct": 10.0 if region in ("us", "hk") else None,
                "legal_basis": "财税〔2002〕128号；中美/内地-香港税收安排",
            },
            "cn_cgt_pct": round(ONSHORE_QDII_INDIVIDUAL_CGT * 100.0, 2),
            "cn_cgt_loss_offset_rule": "exempt",
            "qii_profile": None,
            "ptp_1446f": None,
            "cn_bond_vat": None,
            "gold_vat_regime": None,
            "regulatory_warnings": warnings,
        }

    # 5. Onshore Non-QDII Stock Connect HK ETF
    if channel == "境内非QDII港股通":
        if gold_locked:
            warnings.append("gold_red_light_locked")
        return {
            "domicile": "cn_onshore_non_qdii_stock_connect",
            "account_channel": channel,
            "stamp_duty_pct": 0.0,
            "us_estate_tax": us_estate_tax_assessment(is_us_situs=False),
            "dividend_tax": {
                "investor_cash_dist_iit_pct": 0.0,
                "holding_period_clawback": False,
                "fund_level_southbound_div_tax_pct": 20.0,
                "legal_basis": "财税〔2002〕128号；内地证券投资基金港股通股息税规则",
            },
            "cn_cgt_pct": 0.0,
            "cn_cgt_loss_offset_rule": "exempt",
            "qii_profile": None,
            "ptp_1446f": None,
            "cn_bond_vat": None,
            "gold_vat_regime": None,
            "regulatory_warnings": warnings,
        }

    # 6. Onshore A-Share / CN Fixed Income / MMF / CB / Commodity / Gold ETF (`境内场内`)
    cn_bond_vat: dict[str, Any] | None = None
    if code_bare in CN_BOND_ETF_TAX_SPECS:
        bspec = CN_BOND_ETF_TAX_SPECS[code_bare]
        bgroup = bspec["bond_group"]
        if bgroup in ("cn_mmf", "cn_short_cp"):
            taxable_share = float(bspec["mmf_taxable_cp_mtn_share"])
            cn_bond_vat = {
                "bond_group": bgroup,
                "vat_rate_pct": round(AM_PRODUCT_SIMPLIFIED_VAT_RATE * 100.0, 4),
                "taxable_vat_share": taxable_share,
                "exempt_interbank_share": float(bspec["mmf_exempt_interbank_share"]),
                "weighted_effective_vat_rate_pct": round(
                    estimate_mmf_effective_vat_rate(taxable_cp_mtn_policy_share=taxable_share) * 100.0, 4
                ),
                "corp_coupon_iit_share": float(bspec["corp_coupon_iit_share"]),
                "grandfathered_pre_20250808": False,
                "legal_basis": CN_MMF_VAT_RULE["legal_basis"],
            }
        else:
            gf = bool(bspec["grandfathered"])
            vat_share = estimate_bond_etf_vat_share(
                resolved_as_of,
                float(bspec["avg_maturity_years"]),
                grandfathered_sovereign=gf,
                index_window_years=bspec.get("index_window_years"),
            )
            cn_bond_vat = {
                "bond_group": bgroup,
                "as_of_date": resolved_as_of.isoformat(),
                "effective_date": BOND_VAT_EFFECTIVE_DATE,
                "avg_maturity_years": float(bspec["avg_maturity_years"]),
                "grandfathered_pre_20250808": gf,
                "vat_rate_pct": round(AM_PRODUCT_SIMPLIFIED_VAT_RATE * 100.0, 4),
                "dynamic_vat_share": vat_share,
                "weighted_effective_vat_rate_pct": round(vat_share * AM_PRODUCT_SIMPLIFIED_VAT_RATE * 100.0, 4),
                "corp_coupon_iit_share": float(bspec["corp_coupon_iit_share"]),
                "legal_basis": BOND_VAT_NOTICE if gf else "财税〔2016〕140号；财税〔2017〕56号",
            }
            if gf:
                warnings.append("cn_bond_vat_post_20250808_dynamic_maturing")
            else:
                warnings.append("cn_credit_cb_full_vat_3_103_and_20pct_coupon_iit")
    elif asset_class in ("fixed_income", "convertible_bond"):
        cn_bond_vat = {
            "bond_group": "cn_credit_generic",
            "vat_rate_pct": round(AM_PRODUCT_SIMPLIFIED_VAT_RATE * 100.0, 4),
            "dynamic_vat_share": 1.0,
            "grandfathered_pre_20250808": False,
            "legal_basis": "财税〔2016〕140号；财税〔2017〕56号",
        }

    gold_vat_regime = None
    if gold_locked:
        warnings.append("gold_red_light_locked")
    if is_gold_asset or gold_locked:
        gold_vat_regime = (
            "cn_exchange_investment_gold_vat_exempt"
            if region == "global"
            else "cn_gold_miner_equity_etf"
        )

    return {
        "domicile": "cn_onshore",
        "account_channel": channel or "境内场内",
        "stamp_duty_pct": round(ASHARE_ETF_STAMP_DUTY * 100.0, 4),
        "us_estate_tax": us_estate_tax_assessment(is_us_situs=False),
        "dividend_tax": {
            "investor_cash_dist_iit_pct": round(ASHARE_ETF_CASH_DIST_IIT * 100.0, 2),
            "holding_period_clawback": False,
            "legal_basis": "财税〔2002〕128号（公募ETF现金分红免个人所得税，无持股期限追缴）",
        },
        "cn_cgt_pct": round(ASHARE_ETF_CGT * 100.0, 2),
        "cn_cgt_loss_offset_rule": "exempt",
        "qii_profile": None,
        "ptp_1446f": None,
        "cn_bond_vat": cn_bond_vat,
        "gold_vat_regime": gold_vat_regime,
        "regulatory_warnings": warnings,
    }


__all__ = [
    "AM_PRODUCT_SIMPLIFIED_VAT_RATE",
    "ASHARE_ETF_CASH_DIST_IIT",
    "ASHARE_ETF_CGT",
    "ASHARE_ETF_STAMP_DUTY",
    "ASHARE_STOCK_BUY_STAMP_DUTY",
    "ASHARE_STOCK_CGT",
    "ASHARE_STOCK_SELL_STAMP_DUTY",
    "BANK_PROP_DESK_VAT_RATE",
    "BOND_VAT_EFFECTIVE_DATE",
    "BOND_VAT_NOTICE",
    "CHANNEL_SHUTDOWN_EFFECTIVE_DATE",
    "CN_BOND_ETF_TAX_SPECS",
    "CN_BOND_HOLDER_TAX_MATRIX",
    "CN_BOND_VAT_20250808_POLICY_DETAILS",
    "CN_MMF_VAT_RULE",
    "CN_OFFSHORE_CGT_RATE",
    "CN_OFFSHORE_DIVIDEND_IIT",
    "CROSS_BORDER_7_ROUTES_REGISTRY",
    "CSRC_2026_BOND_REDEMPTION_FEE_RULES",
    "CSRC_2026_SALES_FEE_CAPS",
    "CSRC_2026_SALES_FEE_EFFECTIVE_DATE",
    "CSRC_2026_SALES_FEE_NOTICE",
    "GOLD_NON_INVESTMENT_INPUT_VAT_NEW",
    "GOLD_NON_INVESTMENT_INPUT_VAT_OLD",
    "GOLD_VAT_EFFECTIVE_DATE",
    "GOLD_VAT_EFFECTIVE_END_DATE",
    "GOLD_VAT_EXECUTION_PERIOD",
    "GOLD_VAT_NOTICE",
    "GOLD_VAT_RULES",
    "HK_ETF_STAMP_DUTY",
    "HK_NON_SOUTHBOUND_CODES",
    "HK_RED_CHIP_28_CODES",
    "HK_SOUTHBOUND_CGT_EXEMPT_UNTIL",
    "HK_STOCK_STAMP_DUTY_PER_SIDE",
    "HK_SWISS_35_CODES",
    "HK_TAX_DOMICILE_BY_CODE",
    "IRELAND_UCITS_REGISTRY",
    "IRS_1446F_GROSS_PROCEEDS_WHT",
    "MRF_BANNED_CODES",
    "MRF_CGT_EXEMPT_UNTIL",
    "MRF_CODE_STATUS_DETAILS",
    "MRF_DIVIDEND_IIT_RATE",
    "MRF_MAINLAND_SALES_CAP_PCT",
    "MRF_SUSPENDED_OR_UNAVAILABLE_CODES",
    "MRF_WARNING_CODES",
    "ONSHORE_QDII_INDIVIDUAL_CGT",
    "PAPER_GOLD_SUSPENSION_END_DATE",
    "PAPER_GOLD_SUSPENSION_PERIOD",
    "PAPER_GOLD_SUSPENSION_START_DATE",
    "PERMANENTLY_CLOSED_RETAIL_CHANNELS",
    "QDII_ETF_PREMIUM_HARD_WARN_PCT",
    "QDII_RMB_SAFE_QUOTA_RULE",
    "RETAIL_DIRECT_CGB_IIT_RATE",
    "RETAIL_DIRECT_CGB_VAT_RATE",
    "SAFE_ANNUAL_FACILITATION_QUOTA_USD",
    "SAFE_FACILITATION_QUOTA_NOTICE_ZH",
    "US_BOND_ETF_QII_REGISTRY",
    "US_CN_TREATY_DIVIDEND_WHT",
    "US_ESTATE_TAX_MAX_MARGINAL_RATE",
    "US_ESTATE_TAX_NRA_THRESHOLD_USD",
    "US_IE_TREATY_DIVIDEND_WHT",
    "US_NON_TREATY_DIVIDEND_WHT",
    "US_PTP_COMMODITY_ETFS",
    "US_SITUS_NON_US_LISTED_CODES",
    "WMC_2_CLOSED_LOOP_QUOTA_RMB",
    "ashare_etf_distribution_iit",
    "ashare_stock_dividend_iit",
    "estimate_bond_etf_vat_share",
    "estimate_mmf_effective_vat_rate",
    "get_closed_channel_info",
    "is_channel_new_open_suspended",
    "is_channel_permanently_closed",
    "is_us_ptp_1446f",
    "normalize_hk_code",
    "resolve_csrc_2026_sales_fee_cap",
    "resolve_etf_tax_profile",
    "resolve_hk_dividend_tax",
    "resolve_stock_tax_profile",
    "resolve_us_bond_qii",
    "simulate_crs_annual_loss_asymmetry",
    "ucits_effective_dividend_tax",
    "us_direct_equity_dividend_tax",
    "us_estate_tax_assessment",
    "us_ptp_1446f_warning",
]
