"""Replay the first prospective A-share issuer-news comparison."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts import equity_challenger_trials as trials
from scripts import equity_stock_challenger as stocks
from scripts import stock_news_trial as news

FOLDER = Path(__file__).resolve().parent
BASE = Path("equity/state/challenger_trials")
FIELDS = ("price", "price_and_earnings", "news", "news_and_surprise", "shuffled", "reversed", "duplicated")


def read_object(root, folder, digest):
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise ValueError("Invalid object digest")
    raw = (root / folder / (digest + ".json")).read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"Object digest mismatch: {digest}")
    return raw


def check(condition, note):
    if not condition:
        raise ValueError(note)


def replay(private=None):
    receipt = json.loads((FOLDER / "receipt.json").read_bytes())
    base = json.loads(read_object(ROOT, BASE/"news_origin_registrations", receipt["batch_sha256"]))
    evidence = json.loads(read_object(ROOT, BASE/"news_inputs", receipt["evidence_sha256"]))
    experiment = base["experiment"]
    at = trials.old.stamp(base["issued_at"])
    cutoff = trials.old.stamp(experiment["cutoff"])
    check(base["issued_at"] == receipt["issued_at"] and receipt["origin"] == base["origin"], "Issuance metadata differs")
    check(cutoff <= at < trials.old.stamp(base["latest_issue"]), "Outside the original forecast window")
    check(trials.deadline(base["market"], base["origin"], base["calendar_rules"], base["clock_version"]) ==
          trials.old.stamp(base["latest_issue"]), "Exchange deadline differs")
    check(experiment["input_sha256"] == receipt["evidence_sha256"] and experiment["protocol"] == news.PROTOCOL,
          "News evidence or registered protocol has changed")
    check(evidence["as_of_cst"] == experiment["cutoff"], "Different event cutoff")
    events = news.eligible_events(evidence, experiment["cutoff"])
    check(experiment["events"] == events, "Event versions differ from frozen inputs")
    for event in events:
        matches = [r for r in evidence["source_receipts"].values() if r["url"] == event["source_url"]]
        check(len(matches) == 1 and matches[0]["status"] == 200, "Unidentified source")
        recv = trials.old.stamp(matches[0]["received_at"])
        check(trials.old.stamp(event["published_at"]) <= recv <= trials.old.stamp(event["received_at"]) <= cutoff,
              "Source observation was not available at registration")
    rows = [r for r in base["rows"] if "news_trial" in r]
    setup = [dict(r, price_probability=r["news_trial"]["price"]) for r in rows]
    recalculated = news.forecasts(setup, events)
    for row in rows:
        check(row["news_trial"] == recalculated[(row["key"], row["horizon"])], "Issued probability differs")
        check(all(f in row["news_trial"] for f in FIELDS), "Missing matched comparison")
    matches = [(r["key"],r["horizon"]) for r in rows if r["news_trial"]["event_ids"]]
    check(Counter(r["horizon"] for r in rows) == {1:76,5:76} and len(rows) == receipt["registered_news_rows"],
          "Unexpected registration universe")
    check(matches == [("a-share:000333",5)] and receipt["scored"] == 0, "Unexpected match or outcome")
    if private:
        raw = read_object(private, BASE/"models", receipt["model_sha256"])
        model = json.loads(raw)
        price_pack = json.loads(read_object(private, stocks.old.ARCHIVE, receipt["price_sha256"]))
        supplement = json.loads(read_object(private, stocks.ARCHIVE, receipt["fundamental_sha256"]))
        check(trials.old.stamp(price_pack["captured_at"]) <= cutoff and model["inputs_sha256"] == receipt["price_sha256"]
              and supplement["prices_sha256"] == receipt["price_sha256"] and model["supplement_sha256"] == receipt["fundamental_sha256"],
              "Different model inputs or price cutoff")
        check(model == stocks.make_report(price_pack,supplement,receipt["fundamental_sha256"],method_version=model["method_version"]),
              "Issuer model cannot be reproduced")
        ver, forecasts, prices = trials.parse_model(private, "stock", raw)
        rebuilt = trials.make_batch("stock",base["market"],base["origin"],forecasts[("stock",base["market"],base["origin"])],
                                    prices,(receipt["model_sha256"],raw,ver),at,base["calendar_rules"],base["clock_version"],experiment)
        check(rebuilt == base, "Original stock forecasts or source prices differ")
    print(f"{base['origin']} / {base['market']} / {len(rows)} forecasts / {len(matches)} with issuer news / 0 settled")
    print("Frozen prices and financial model replayed." if private else "Public controls and registration verified.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--private-archive", type=Path, help="Authorized local store containing the original price and feature objects")
    replay(cli.parse_args().private_archive)
