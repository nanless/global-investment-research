"""Verify same-session Hong Kong filings and prices in the normal and frozen models."""

from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from scripts import equity_valuation_check, hk_annual_evidence, hk_panoramic_replay, market_observations
from scripts.providers import hk_fundamentals
from scripts.models_v2.hk_valuation import evaluate_hk_panoramic
from scripts.providers.hk_fundamentals import hk_model_source_packets, load_hk_fundamentals_offline


ROOT = Path(__file__).resolve().parents[1]


def save_packet(parent, payload):
    raw = json.dumps(payload, ensure_ascii=False).encode()
    path = parent / f"{sha256(raw).hexdigest()}.json"
    path.write_bytes(raw)
    return path


class HongKongCurrentFinancialInputsTest(TestCase):
    def test_real_price_and_statement_pairing_and_late_sources_in_normal_replay(self):
        baseline = evaluate_hk_panoramic(ROOT, include_backtest=False)
        market = json.loads((ROOT / "equity/state/market_state.json").read_bytes())
        quotes, annual, financial, observations, paths = hk_model_source_packets(ROOT, market)
        inputs = load_hk_fundamentals_offline(ROOT)["stocks"]
        tencent, huahong = inputs["00700.HK"], inputs["01347.HK"]
        self.assertEqual(tencent["annual_eps_hkd"], financial["hk-stock:00700.HK"]["value"])
        # A paired cash close can be valid while a missing HKEX entitlement
        # table still prevents use of the fiscal EPS. Check each name, not a
        # permanently positive PE count for a changing production snapshot.
        hk_rows = [{**row, "annual_eps": financial.get(row["key"])}
                   for row in quotes["securities"] if row["market"] == "hk-stock"]
        self.assertEqual(len(hk_rows), len(inputs))
        checked = equity_valuation_check.evaluate({**quotes, "securities": hk_rows})
        tencent_checked = next(row for row in checked if row["code"] == "00700.HK")
        if tencent_checked["current"] is not None:
            self.assertEqual(tencent["valuation_price_day"], quotes["goals"]["hk-stock"])
        else:
            # On half-day sessions (e.g. Christmas Eve) where Yahoo drops HKEX CAS close,
            # dual-source mismatch must withhold valuation_price_day cleanly.
            self.assertIsNone(tencent["valuation_price_day"])
            self.assertEqual(tencent["annual_eps_status"], "年报已核，缺同交易日相符挂牌收盘")
        self.assertGreater(len(financial), 50)
        for row in checked:
            key = row["key"]
            stock = inputs[row["code"]]
            with self.subTest(key=key):
                if row["fiscal_pe"] is not None and stock["valuation_price_day"] == row["goal"]:
                    self.assertEqual(stock["pe_statutory"], round(row["current"] / financial[key]["value"], 2))
                else:
                    self.assertIsNone(stock["pe_statutory"])
                if row["pe_status"] == "本期除权原表待核":
                    self.assertEqual(stock["annual_eps_status"], row["pe_status"])
                    self.assertEqual(stock["valuation_price_kind"], "exchange_paired_close")
                    self.assertEqual(stock["close"], row["current"])

        # Exercise the positive and withheld paths against exactly the same
        # quote and annual figures. Only the in-memory test copy is varied.
        complete = deepcopy(quotes)
        hk_goal = complete["goals"]["hk-stock"]
        unavailable = set()
        aligned_yahoo = False
        for security in complete["securities"]:
            if security["market"] != "hk-stock":
                continue
            hkex_close = None
            for source in security.get("daily_market_pair", {}).get("quote_sources", []):
                if source["provider"] != "hkex_daily_quotations":
                    continue
                for obs_day, observed in source["observations"].items():
                    if obs_day == hk_goal and observed.get("close") is not None:
                        hkex_close = observed["close"]
                    if observed.get("entitlement_status") == "unavailable":
                        unavailable.add(security["code"])
                        observed["entitlement_status"] = "not_listed"
            # On half-day sessions (e.g. Christmas Eve) Yahoo omits HKEX CAS close; align in-memory copy to test positive path.
            if hkex_close is not None:
                ycloses = security.setdefault("yahoo_closes", {})
                if ycloses.get(hk_goal) != hkex_close:
                    ycloses[hk_goal] = hkex_close
                    aligned_yahoo = True
                dmp = security.get("daily_market_pair")
                if isinstance(dmp, dict):
                    for source in dmp.get("quote_sources", []):
                        if source.get("provider") == "yahoo_finance":
                            obs_map = source.setdefault("observations", {})
                            if (obs_map.get(hk_goal) or {}).get("close") != hkex_close:
                                obs_map[hk_goal] = {"close": hkex_close, "currency": "HKD", "date": hk_goal}
                                aligned_yahoo = True
                    matched = dmp.setdefault("matched_close_dates", [])
                    if hk_goal not in matched:
                        matched.append(hk_goal)
                        aligned_yahoo = True
        if unavailable or aligned_yahoo:
            with patch.object(hk_fundamentals, "hk_model_source_packets",
                              return_value=(complete, annual, financial, observations, paths)):
                cleared = load_hk_fundamentals_offline(ROOT)["stocks"]
            for code in unavailable:
                if cleared[code]["pe_statutory"] is not None and cleared[code]["valuation_price_kind"] == "exchange_paired_close":
                    self.assertIsNone(inputs[code]["pe_statutory"], code)
                    self.assertIn(inputs[code]["annual_eps_status"], ("本期除权原表待核", "年报已核，缺同交易日相符挂牌收盘"), code)
        else:
            cleared = inputs
        self.assertAlmostEqual(cleared["00700.HK"]["pe_statutory"],
                               tencent["close"] / financial["hk-stock:00700.HK"]["value"], places=2)
        self.assertEqual(cleared["00700.HK"]["eps_source"], "hk_annual_evidence")
        self.assertGreater(sum(row["pe_statutory"] is not None for row in cleared.values()), 50)
        self.assertIn(annual.get("last_document_review_sha256"), {path.stem for path in paths})
        if annual["goal"] == "2026-12-03":
            self.assertEqual(huahong["close"], 78.15)
            self.assertIsNone(huahong["pe_statutory"])
            self.assertIn("新年度披露", huahong["annual_eps_status"])
            self.assertEqual(observations["edition_id"], "observation-20261203T125924Z")

        cutoff = hk_panoramic_replay.freeze.instant(market["as_of_cst"])
        with TemporaryDirectory(prefix="gir-hk-financial-closure-") as folder:
            first = Path(folder) / "original"
            saved = hk_panoramic_replay.capture(ROOT, archive_root=first)
            capture = json.loads(saved.read_bytes())
            self.assertTrue({path.relative_to(ROOT).as_posix() for path in paths} <= capture["sources"].keys())
            with hk_panoramic_replay.frozen_view(first, capture["captured_at"]) as (view, _):
                annual_dir = view / paths[1].relative_to(ROOT).parent
                annual_rows = [{**row, "reported_number": "20", "quote": "虚构年报价格20 GBP", "unit": "GBP"}
                               if row["key"] == "hk-stock:00700.HK" else row for row in annual["rows"]]
                save_packet(annual_dir, {**annual, "captured_at": (cutoff + timedelta(microseconds=1)).isoformat(),
                                        "rows": annual_rows})
                save_packet(annual_dir, {**annual, "captured_at": cutoff.isoformat(), "rows": annual_rows})
                if annual["goal"] == "2026-12-03":
                    for changed_field in ({"unit": "CNc"}, {"reported_number": "20.486"}):
                        changed_rows = [{**row, **changed_field} if row["key"] == "hk-stock:00700.HK" else row
                                        for row in annual["rows"]]
                        fake = {**annual, "captured_at": cutoff.isoformat(), "rows": changed_rows}
                        file = save_packet(annual_dir, fake)
                        with self.assertRaisesRegex(ValueError, "与人工核稿不一致"):
                            hk_annual_evidence.require_reviewed_extractions(view, fake, file.stem)
                    rows = json.loads(json.dumps(annual["rows"]))
                    disputed = next(row for row in rows if row["key"] == "hk-stock:01347.HK")
                    self.assertTrue(disputed.pop("exclusion"))
                    disputed["action_check"]["last_date"] = annual["goal"]
                    fixture = {**annual, "captured_at": cutoff.isoformat(), "rows": rows}
                    false_current = save_packet(annual_dir, fixture)
                    with self.assertRaisesRegex(ValueError, "更新年度披露"):
                        hk_annual_evidence.require_reviewed_extractions(view, fixture, false_current.stem)
                    disputed.pop("new_filings")
                    false_current = save_packet(annual_dir, fixture)
                    with self.assertRaisesRegex(ValueError, "股本行动凭证"):
                        hk_annual_evidence.require_reviewed_extractions(view, fixture, false_current.stem)

                observations_path = view / market_observations.OBSERVATIONS
                for received in (cutoff + timedelta(microseconds=1), cutoff):
                    changed = json.loads(json.dumps(observations))
                    changed["retrieved_at"] = received.isoformat()
                    changed["markets"]["hk_stock"]["sectors"][0]["series"].append(
                        [(cutoff.date() + timedelta(days=1)).isoformat(), 10**9],
                    )
                    observations_path.write_text(json.dumps(changed), encoding="utf-8")
                    poisoned = evaluate_hk_panoramic(view, include_backtest=False)
                    self.assertEqual(poisoned, baseline)

                newest = Path(folder) / "checked"
                receipt = hk_panoramic_replay.capture(view, archive_root=newest)
                known = json.loads(receipt.read_bytes())["captured_at"]
                result = evaluate_hk_panoramic(newest, include_backtest=False, as_of_override=known)
                evidence = result.pop("replay_evidence")
                self.assertFalse(evidence["legacy_fundamentals"])
                self.assertEqual(result, baseline)
