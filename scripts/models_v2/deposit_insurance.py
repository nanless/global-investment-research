"""Article 4–5 deposit limit comparison for one person, one mainland bank and one date."""

from collections import Counter
from datetime import date
import re

# Legal persons verified against the bank documents linked in the case README.
REVIEWED_BANKS = {
    "911000001000013428": "中国银行股份有限公司",
    "91100000100003962T": "中国工商银行股份有限公司",
}
CAP_FEN = 50_000_000
ALIAS = re.compile(r"[a-z][a-z0-9_-]{0,63}")
MONEY = re.compile(r"(0|[1-9][0-9]{0,17})(?:\.([0-9]{1,2}))?")


def _alias(value):
    return isinstance(value, str) and ALIAS.fullmatch(value) is not None


def _fen(value):
    if type(value) is int and 0 <= value < 10**18:
        return 100 * value
    match = MONEY.fullmatch(value) if isinstance(value, str) else None
    if match:
        return int(match[1]) * 100 + int((match[2] or "").ljust(2, "0"))
    return None


def _rmb(fen):
    return f"{fen // 100}.{fen % 100:02d}"


def compare_deposit_accounts(packet, *, as_of_date: date):
    """Only confirmed unique rows can contribute to the lower bound, even in partial cases."""
    packet = packet if isinstance(packet, dict) else {}
    person = packet.get("depositor_id")
    bank = packet.get("institution_id")
    bank_name = REVIEWED_BANKS.get(bank) if isinstance(bank, str) else None
    day = packet.get("balance_date")
    try:
        balance_date = date.fromisoformat(day) if isinstance(day, str) else None
        valid_day = (balance_date is not None and balance_date.isoformat() == day
                     and date(2015, 5, 1) <= balance_date <= as_of_date)
    except ValueError:
        valid_day = False

    issues = set()
    if not _alias(person):
        issues.add("unverified_depositor")
    if not bank_name:
        issues.add("unverified_institution")
    if not valid_day:
        issues.add("unverified_balance_date")
    if packet.get("all_insured_cny_accounts_reported") is not True:
        issues.add("cny_inventory_incomplete")
    if packet.get("no_insured_foreign_deposits") is not True:
        issues.add("foreign_deposits_unresolved")

    rows = packet.get("accounts")
    if not isinstance(rows, list) or not rows:
        rows = []
        issues.add("missing_accounts")
    ids = Counter(row["account_id"] for row in rows if isinstance(row, dict) and _alias(row.get("account_id")))
    principal = interest = 0
    complete_rows = 0
    for row in rows:
        if not isinstance(row, dict) or not _alias(row.get("account_id")):
            issues.add("invalid_account_id")
            continue
        if ids[row["account_id"]] != 1:
            issues.add("duplicate_account_id")
            continue
        if (not _alias(person) or not bank_name or not valid_day or row.get("depositor_id") != person
                or row.get("institution_id") != bank or row.get("balance_date") != day):
            issues.add("account_scope_mismatch")
            continue
        if row.get("currency") != "CNY" or row.get("eligible_domestic_personal_deposit") is not True:
            issues.add("currency_or_eligibility_unverified")
            continue
        p, i = _fen(row.get("principal_rmb")), _fen(row.get("interest_rmb"))
        if p is None or i is None:
            issues.add("account_amount_incomplete")
        else:
            complete_rows += 1
        principal += p or 0
        interest += i or 0

    subtotal = principal + interest
    complete = not issues
    excess = max(0, subtotal - CAP_FEN)
    exceeds = bool(excess) if complete or excess else None
    if excess:
        summary = f"已核人民币本息合计 {_rmb(subtotal)} 元，已录部分超过同一投保机构的限额 {_rmb(excess)} 元。"
    elif complete:
        summary = f"所填同一人、同一投保法人全部账户，同日人民币本息共 {_rmb(subtotal)} 元，在 50 万元限额内。"
    else:
        summary = f"可核人民币本息小计 {_rmb(subtotal)} 元，该存款人在该机构的完整本外币金额待核。"
    if excess and not complete:
        summary += "其余账户或币种仍待核，实际超额可能更高。"
    if valid_day:
        summary = f"按 {day} 余额，" + summary
    return {
        "institution": bank_name,
        "balance_date": day if valid_day else None,
        "complete": complete,
        "issues": sorted(issues),
        "complete_account_count": complete_rows,
        "known_principal_rmb": _rmb(principal),
        "known_interest_rmb": _rmb(interest),
        "known_subtotal_rmb": _rmb(subtotal),
        "known_excess_rmb": _rmb(excess),
        "exceeds_limit": exceeds,
        "summary_zh": summary,
    }
