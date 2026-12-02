"""Single source of truth for the 12 MECE compliant personal investment channels."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleTierSpec:
    tier_id: str
    label_zh: str
    summary_zh: str
    channel_ids: tuple[str, ...]


# Canonical 4-role-tier functional grouping (3-4-1-4 across 12 MECE channels); portal cards render a symmetric 4×3 grid.
ROLE_TIER_SPECS: tuple[RoleTierSpec, ...] = (
    RoleTierSpec(
        tier_id="cash_liquidity",
        label_zh="活钱与安全垫",
        summary_zh="高流动性应急资金、存款保险红线与境内外币活期/定存",
        channel_ids=("reverse_repo", "large_cds", "fx_deposits_wm"),
    ),
    RoleTierSpec(
        tier_id="fixed_income_core",
        label_zh="稳健生息与税优底座",
        summary_zh="国债/债基、银行理财投顾、储蓄型商保与个人养老金税优",
        channel_ids=("bonds", "funds_wm", "savings_insurance", "tax_advantaged_accounts"),
    ),
    RoleTierSpec(
        tier_id="global_cross_border",
        label_zh="全球跨境与低门槛配置",
        summary_zh="10元起普惠 QDII、香港北向互认与跨境理财通",
        channel_ids=("qdii_mrf",),
    ),
    RoleTierSpec(
        tier_id="alternative_satellites",
        label_zh="攻守卫星与进阶合规通道",
        summary_zh="可转债、公募 REITs、非黄金大宗商品及合格投资者私募信托",
        channel_ids=("convertible_bonds", "c_reits", "commodity_etfs", "private_funds_trust"),
    ),
)

ROLE_TIER_ORDER: tuple[str, ...] = tuple(spec.tier_id for spec in ROLE_TIER_SPECS)

CHANNEL_IDS: tuple[str, ...] = (
    "reverse_repo",
    "large_cds",
    "fx_deposits_wm",
    "bonds",
    "funds_wm",
    "savings_insurance",
    "tax_advantaged_accounts",
    "qdii_mrf",
    "convertible_bonds",
    "c_reits",
    "commodity_etfs",
    "private_funds_trust",
)

CHANNEL_ROLE_TIERS: dict[str, str] = {
    cid: spec.tier_id for spec in ROLE_TIER_SPECS for cid in spec.channel_ids
}


def channel_role_tier(channel_id: str) -> str:
    try:
        return CHANNEL_ROLE_TIERS[channel_id]
    except KeyError as exc:
        raise KeyError(f"Unknown MECE channel id: {channel_id!r}") from exc
