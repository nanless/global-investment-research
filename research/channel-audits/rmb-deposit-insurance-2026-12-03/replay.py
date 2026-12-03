"""Replay a documented same-bank deposit insurance illustration offline."""
import argparse
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
CACHE = Path.home() / ".cache/global-investment-research/rmb-deposit-insurance-20261203"
CENT = Decimal("0.01")


def verify_source(cache, receipt):
    digest = receipt["source_sha256"]
    if len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest):
        raise ValueError("Invalid source digest")
    data = (cache / digest).read_bytes()
    if sha256(data).hexdigest() != digest or len(data) != receipt["byte_length"]:
        raise ValueError("Private bank original hash or byte length has changed")
    return data.decode("utf-8")


def replay(cache):
    sys.path.insert(0, str(ROOT))
    from scripts.gir_core.time_cst import CST, parse_iso_aware
    from scripts.models_v2 import channel_scorer_v2 as scorer
    from scripts.non_equity_products import ExchangeTable

    facts = json.loads((HERE / "evidence.json").read_text())
    if facts["schema_version"] != 1:
        raise ValueError("Unrecognized evidence version")
    effective = date.fromisoformat(facts["rate_effective_date"])
    receipts = facts["source_receipts"]
    for receipt in receipts.values():
        received = parse_iso_aware(receipt["received_at"])
        if received.astimezone(CST).date() < effective:
            raise ValueError("Source receipt cannot precede the Beijing effective date")
    sources = {key: verify_source(cache, receipt) for key, receipt in receipts.items()}
    day_label = f"{effective.year}年{effective.month}月{effective.day}日"
    if (f"人民币存款利率表{effective.isoformat()}" not in sources["rate_sheet"]
            or f"自{day_label}起调整人民币存款利率" not in sources["announcement"]
            or facts["institution"] not in sources["announcement"]
            or "到期时按存入日相应期限档次" not in sources["product"]):
        raise ValueError("Bank rate date, issuer, or product terms failed verification")

    table = ExchangeTable()
    table.feed(sources["rate_sheet"])
    labels = [row[0] for row in table.rows]
    start = labels.index("1.整存整取")
    stop = labels.index("2.零存整取、整存零取、存本取息", start)
    rate = Decimal(facts["annual_rate_pct"])
    year_rates = [Decimal(row[1]) for row in table.rows[start + 1:stop] if row[0] == "一年"]
    if year_rates != [rate]:
        raise ValueError("One-year lump-sum deposit rate disagrees with original")

    sample = facts["illustration"]
    opened = date.fromisoformat(sample["opening_date"])
    matures = date.fromisoformat(sample["maturity_date"])
    if opened != effective or matures != opened.replace(year=opened.year + 1):
        raise ValueError("Illustration must use the verified quote date and a full year")
    principals = [Decimal(row["principal_rmb"]) for row in sample["accounts"]]
    if len(principals) != 2 or any(not balance.is_finite() or balance <= 0 for balance in principals):
        raise ValueError("The same-institution illustration requires two positive principal balances")
    interest = [(balance * rate / 100).quantize(CENT, rounding=ROUND_HALF_UP) for balance in principals]
    cap = Decimal(facts["insured_limit_rmb"])
    total = sum(principals) + sum(interest)

    fixed_income = scorer.evaluate_fixed_income_panoramic(ROOT, include_backtest=False)
    comparisons = {}
    for key, amount in (("principal_only", sum(principals)), ("at_limit", cap), ("principal_and_interest", total)):
        channels = scorer.evaluate_all_12_channels(
            ROOT, fi_result=fixed_income, user_profile={"single_bank_deposit_rmb": float(amount)}
        )["channels"]
        score = channels["large_cds"]
        metrics = score["actuarial_metrics"]
        if Decimal(str(metrics["deposit_insurance_cap_rmb"])) != cap or metrics["single_bank_exceeds_50w"] != (amount > cap):
            raise ValueError("Existing 12-channel scorer disagrees with the insured limit")
        comparisons[key] = {
            "amount_rmb": f"{amount:.2f}",
            "lamp": score["lamp"],
            "limit_exceeded": metrics["single_bank_exceeds_50w"],
        }

    scope = {
        "depositor_id": "sample-person",
        "institution_id": "911000001000013428",
        "balance_date": matures.isoformat(),
    }
    packet = {
        **scope,
        "all_insured_cny_accounts_reported": True,
        "no_insured_foreign_deposits": True,
        "accounts": [
            {**scope, "account_id": f"sample-{index}", "currency": "CNY",
             "eligible_domestic_personal_deposit": True, "principal_rmb": str(principal),
             "interest_rmb": str(earned)}
            for index, (principal, earned) in enumerate(zip(principals, interest), 1)
        ],
    }
    channel = scorer.evaluate_all_12_channels(
        ROOT, fi_result=fixed_income, user_profile={"deposit_insurance_accounts": packet}
    )["channels"]["large_cds"]
    pool = channel["actuarial_metrics"]["deposit_account_comparison"]
    if (not pool["complete"] or pool["complete_account_count"] != 2
            or Decimal(pool["known_subtotal_rmb"]) != total or Decimal(pool["known_excess_rmb"]) != total - cap
            or pool["exceeds_limit"] is not True or channel["lamp"] != comparisons["principal_and_interest"]["lamp"]):
        raise ValueError("Production account comparison diverged from the two-account illustration")

    return {
        "rate_effective_date": effective.isoformat(),
        "source_received_at": {key: receipt["received_at"] for key, receipt in receipts.items()},
        "individual_interest_rmb": [f"{value:.2f}" for value in interest],
        "total_principal_and_interest_rmb": f"{total:.2f}",
        "within_statutory_limit_rmb": f"{min(total, cap):.2f}",
        "above_statutory_limit_rmb": f"{max(total - cap, 0):.2f}",
        "existing_scorer": comparisons,
        "account_scorer": pool,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-cache", type=Path, default=CACHE)
    print(json.dumps(replay(parser.parse_args().source_cache), ensure_ascii=False, indent=2))
