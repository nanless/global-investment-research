"""Shared policy date and evidence requirements for the two private channels."""

from __future__ import annotations

from datetime import date


TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON = date(2027, 1, 1)
TRUST_ASSET_MANAGEMENT_PUBLIC_ON = date(2026, 10, 30)

PRODUCT_EVIDENCE_REQUIREMENTS = {
    "private_securities": (
        "核实管理人、基金备案及所选份额。由募集机构核实适当性及评估日期。",
        "核对当前基金合同、净值版本与截止日、费用计提及已披露的申赎或清算安排。",
    ),
    "standardized_trust": (
        "核实受托机构、信托登记及产品类别。由销售机构核实适当性及评估时效。",
        "核对当前信托文件、净值版本与截止日、费用分配及已披露的终止、转让或赎回安排。",
    ),
}


def trust_management_state(as_of: date | None) -> str:
    if as_of is None:
        return "date_unverified"
    # This entry accepts edition dates only. The following day is the first unambiguous date.
    if as_of <= TRUST_ASSET_MANAGEMENT_PUBLIC_ON:
        return "not_announced"
    if as_of < TRUST_ASSET_MANAGEMENT_EFFECTIVE_ON:
        return "announced"
    return "effective"
