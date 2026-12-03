import copy
import csv
import gzip
import io
import math
import shutil
from datetime import datetime, date, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from scripts import non_equity_rates as rates

ECB_RECEIPT = "c38c96bccb1195f70c292f7e9d8ff9ceec949e521b262f4d64111addaecc4ef5"
ECB_RECEIPT_DIR = Path("settlements/20261202T174122.803205Z")


class NonEquityRatesTests(unittest.TestCase):
    def test_change_units_and_shock(self):
        self.assertAlmostEqual(rates.delta(1.5, 1.6, "yield"), 10)
        self.assertAlmostEqual(rates.delta(2, 2.2, "fx"), -rates.delta(2.2, 2, "fx"))
        short = rates.bond_shock(2, 2)
        long = rates.bond_shock(2, 30)
        self.assertLess(long["price_if_up_25bp"], short["price_if_up_25bp"])
        self.assertGreater(long["price_if_down_25bp"], 100)

    def test_chinabond_preview_preserves_prior_day_and_reads_todays_curve_at_release(self):
        rows = [{"workTime": day, "qxmc": "中债国债收益率曲线", **dict.fromkeys(rates.TENORS, 1.5)}
                for day in ("2026-12-02", "2026-12-03")]
        raw = rates.encoded(rows)
        ref = {"url": rates.CN_API + "?endDate=2026-12-03", "received_at": "2026-12-03T09:29:59.999999+00:00"}
        manifest = {"sources": {"cn_2026": ref}}
        series, _, _ = rates.read_sources(manifest, {"cn_2026": raw})
        self.assertEqual(series["cn_10Y"], {"2026-12-02": 1.5})
        ref["received_at"] = "2026-12-03T17:30:00+08:00"
        series, _, _ = rates.read_sources(manifest, {"cn_2026": raw})
        self.assertEqual(series["cn_10Y"], {"2026-12-02": 1.5, "2026-12-03": 1.5})
        ref["url"] = "https://www.chinamoney.org.cn/chinese/bkcurvclosedy/"
        with self.assertRaisesRegex(ValueError, "查值地址不符"):
            rates.read_sources(manifest, {"cn_2026": raw})

    def test_paired_origins_nonoverlap_and_identical_baseline(self):
        days = [
            ((date(2025, 1, 1) + timedelta(days=i)).isoformat(), 2 + i * 0.001)
            for i in range(206)
        ]
        next_, five = rates.backtest(days, "yield")
        self.assertEqual((next_["n"], five["n"]), (200, 40))
        self.assertAlmostEqual(next_["model_rmse"], 0)
        self.assertAlmostEqual(next_["baseline_mae"], 0.1)
        self.assertAlmostEqual(five["baseline_mae"], 0.5)
        frozen = [(day, 2) for day, _ in days]
        self.assertIsNone(rates.backtest(frozen, "yield")[0]["skill_pct"])

    def test_no_future_curve_in_cross_region_trial(self):
        point_dates = [
            (date(2025, 1, 1) + timedelta(days=i)).isoformat() for i in range(240)
        ]
        a = dict(zip(point_dates, range(240)))
        b = dict.fromkeys(point_dates, 0.0)
        # Evaluate final predicted value using first the original and then a changed final feature.
        # A cross-region model may only read previous common days for its origin.
        prices = list(
            zip(point_dates, [1 + 0.0001 * i + (i % 9) / 10000 for i in range(240)])
        )
        score = rates.factor_trial(prices, "fx", a, b, True)
        a[point_dates[-2]] = 9999
        self.assertEqual(score, rates.factor_trial(prices, "fx", a, b, True))

    def test_source_time_gates(self):
        base = "2026-11-27"
        self.assertEqual(
            rates.prospective(
                base, datetime(2026, 11, 30, 12, 55, tzinfo=timezone.utc), "us_10Y"
            ),
            "2026-11-30",
        )
        self.assertIsNone(
            rates.prospective(
                base, datetime(2026, 11, 30, 14, tzinfo=timezone.utc), "us_10Y"
            )
        )
        self.assertIsNone(
            rates.prospective(
                base,
                datetime(2026, 11, 30, 12, 56, tzinfo=timezone.utc),
                "hibor_overnight",
            )
        )
        self.assertIsNone(
            rates.prospective(
                "2026-11-25",
                datetime(2026, 11, 30, 12, 56, tzinfo=timezone.utc),
                "sofr",
            )
        )
        self.assertFalse(
            rates.is_available(
                base,
                datetime(2026, 11, 27, 19, tzinfo=timezone.utc),
                rates.NY,
                rates.time(15, 30),
            )
        )

    def test_fixing_quotation_size_reversed_pair_and_unordered_bid_ask(self):
        at = "2026-11-30T09:00:00+00:00"
        fix = {
            "head": {"ts": 1796004933229, "rep_code": "200"},
            "data": {
                "vo": {
                    "price": "100日元对人民币4.1934元，人民币1元对200.36韩元。",
                    "showDateForCn": "2026年11月30日",
                }
            },
        }
        m = {"sources": {"fix": {"received_at": at, "url": "https://example.test/f"}}}
        book, extra, _ = rates.read_sources(m, {"fix": json.dumps(fix).encode()})
        self.assertAlmostEqual(book["fix_JPYCNY"]["2026-11-30"], 0.041934)
        self.assertEqual(book["fix_CNYKRW"]["2026-11-30"], 200.36)
        self.assertEqual(extra["fix_JPYCNY"]["lot"], 100)
        m = {
            "sources": {"fx_book": {"received_at": at, "url": "https://example.test/q"}}
        }
        quote = {
            "head": fix["head"],
            "data": {"showDateCN": "2026-11-30 16:30:00"},
            "records": [{"bidPrc": "6.6", "askPrc": "6.5", "ccyPair": "USD/CNY"}],
        }
        with self.assertRaisesRegex(ValueError, "买卖报价"):
            rates.read_sources(m, {"fx_book": json.dumps(quote).encode()})

    def test_earliest_capture_and_frozen_evidence(self):
        d = rates.ROOT / rates.DIR
        initial = json.loads((d / "latest.json").read_bytes())["captures"][0]
        with self.assertRaisesRegex(ValueError, "尚未"):
            rates.load_verified(rates.ROOT, "2000-01-01T00:00:00+00:00")
        rows = rates.load_verified(rates.ROOT, initial["captured_at"])["rows"]
        self.assertFalse(any(r["forecast"] for r in rows))

    def test_registration_before_fixing_can_be_well_inside_global_trading(self):
        fc = {
            "base_date": "2026-11-27",
            "target_date": "2026-11-30",
            "registered_at": "2026-11-30T12:56:03+00:00",
        }
        self.assertEqual(rates.registration_window("us_10Y", fc)["kind"], "nowcast")
        self.assertEqual(rates.registration_window("fx_EURUSD", fc)["kind"], "nowcast")
        early = {**fc, "registered_at": "2026-11-29T09:56:03+00:00"}
        self.assertEqual(
            rates.registration_window("us_10Y", early)["kind"], "full_session"
        )
        self.assertEqual(
            rates.registration_window("fx_EURUSD", early)["kind"], "full_session"
        )
        next_cn = {**fc, "base_date": "2026-11-30", "target_date": "2026-12-01"}
        self.assertEqual(
            rates.registration_window("gc", next_cn)["kind"], "full_session"
        )

    def test_settlement_requires_later_evidence_same_base_and_next_observation(self):
        at = "2026-11-30T12:56:03+00:00"
        seen = "2026-12-01T10:00:00+00:00"
        fc = {
            "registered_at": at,
            "base_date": "2026-11-30",
            "target_date": "2026-12-01",
            "base_value": 1.6,
            "model_change": 2.0,
            "baseline_change": 0.0,
            "unit": "基点",
        }
        base, target = fc["base_date"], fc["target_date"]

        def settle(data, received=seen, mode="yield", forecast=None):
            return rates.settle_observation(
                forecast or fc,
                data,
                mode,
                seen,
                received,
                "https://test.invalid/fixture",
                "a" * 64,
            )

        good = {base: 1.6, target: 1.65}
        self.assertIsNone(settle(good, received=at))
        self.assertIsNone(settle({base: 1.6}))
        self.assertIsNone(settle({target: 1.65}))
        for case in ({base: 1.61, target: 1.65}, {base: 1.6, "2026-12-02": 1.65}):
            excluded = settle(case)
            self.assertEqual(excluded["status"], "不计分")
            self.assertIsNone(excluded["actual_change"])
        result = settle(good)
        self.assertEqual(result["status"], "已计分")
        self.assertAlmostEqual(result["actual_change"], 5)
        self.assertAlmostEqual(result["model_squared_error"], 9)
        self.assertAlmostEqual(result["baseline_squared_error"], 25)
        with self.assertRaisesRegex(ValueError, "单位"):
            settle(good, mode="fx")
        fx = settle(good, mode="fx", forecast={**fc, "unit": "对数变动基点"})
        self.assertAlmostEqual(fx["actual_change"], 10000 * math.log(1.65 / 1.6))

    def test_forward_replay_coalesces_reissues_and_preserves_first_available_outcome(
        self,
    ):
        issued = "2026-11-30T12:56:03+00:00"
        report, blobs = rates._bundle(rates.ROOT, issued)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            directory = root / rates.DIR
            shutil.copytree(rates.ROOT / rates.DIR, directory)
            pointer_path = directory / "latest.json"
            pointer = json.loads(pointer_path.read_bytes())
            pointer["captures"] = [
                x for x in pointer["captures"] if x["captured_at"] <= issued
            ]
            pointer["sha256"] = pointer["captures"][-1]["sha256"]
            pointer_path.write_bytes(rates.encoded(pointer))

            def append(doc):
                raw = rates.encoded(doc)
                digest = rates.sha(raw)
                (directory / "captures" / (digest + ".json")).write_bytes(raw)
                pointer["sha256"] = digest
                pointer["captures"].append(
                    {"captured_at": doc["captured_at"], "sha256": digest}
                )
                pointer_path.write_bytes(rates.encoded(pointer))
                return digest

            repeated = copy.deepcopy(report)
            repeated["captured_at"] = "2026-11-30T12:57:00+00:00"
            for f in repeated["frozen_forecasts"].values():
                f["registered_at"] = repeated["captured_at"]
            duplicate = append(repeated)
            base = next(
                row
                for row in json.loads(blobs["cn_2026_1"])
                if row["workTime"] == "2026-11-30"
            )

            def evidence(at, value):
                data = rates.encoded(
                    [base, {**base, "workTime": "2026-12-01", "tenYear": value}]
                )
                h = rates.sha(data)
                (directory / "raw" / (h + ".gz")).write_bytes(
                    gzip.compress(data, mtime=0)
                )
                return append(
                    {
                        "captured_at": at,
                        "sources": {
                            "cn_fixture": {
                                "url": rates.CN_API,
                                "received_at": at,
                                "sha256": h,
                            }
                        },
                    }
                )

            early_curve = "2026-12-01T09:29:59.999999+00:00"
            evidence(early_curve, "1.62")
            pending = rates.forward_results(root, early_curve)
            self.assertIsNone(next(r for r in pending["rows"] if r["id"] == "cn_10Y")["settlement"])
            first = evidence("2026-12-01T09:30:00+00:00", "1.63")
            evidence("2026-12-02T10:00:00+00:00", "9.99")
            self.assertEqual(
                rates.forward_results(root, "2026-11-30T12:52:00+00:00")["registered"],
                0,
            )
            # A later observation of a US curve belongs to the ongoing-session group.
            us_data = b"Date,10 Yr\n11/27/2026,4.94\n11/30/2026,4.95\n"
            h = rates.sha(us_data)
            (directory / "raw" / (h + ".gz")).write_bytes(
                gzip.compress(us_data, mtime=0)
            )
            published = "2026-12-02T10:05:00+00:00"
            append(
                {
                    "captured_at": published,
                    "sources": {
                        "us_fixture": {
                            "url": "https://test.invalid/us",
                            "received_at": published,
                            "sha256": h,
                        }
                    },
                }
            )
            early = rates.forward_results(root, repeated["captured_at"])
            self.assertEqual(
                (early["registered"], early["scored"], early["pending"]), (41, 0, 41)
            )
            late = rates.forward_results(root, published)
            self.assertEqual(late["by_window"]["nowcast"]["registered"], 25)
            self.assertEqual(late["by_window"]["full_session"]["registered"], 16)
            self.assertEqual(late["nowcast_scored"], 1)
            self.assertIn("us_10Y", late["scores_by_instrument"]["nowcast"])
            self.assertNotIn("us_10Y", late["scores_by_instrument"]["full_session"])
            self.assertEqual(late["settled"], 10)
            self.assertEqual(
                (late["registered"], late["scored"], late["excluded"]), (41, 9, 0)
            )
            row = next(r for r in late["rows"] if r["id"] == "cn_10Y")
            self.assertEqual(row["registered_at"], issued)
            self.assertEqual(row["later_registration_receipts"], [duplicate])
            self.assertEqual(row["settlement"]["evidence_sha256"], first)
            self.assertEqual(row["settlement"]["observed_value"], 1.63)
            self.assertAlmostEqual(row["settlement"]["actual_change"], 5.0)

    def test_corruption_cannot_change_frozen_forecast(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            d = root / rates.DIR
            (d / "captures").mkdir(parents=True)
            (d / "latest.json").write_text(json.dumps({"sha256": "a" * 64}))
            (d / "captures" / ("a" * 64 + ".json")).write_text("{}")
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                rates.load_verified(root)
        base = "2026-11-30T12:56:03+00:00"
        report = rates.load_verified(rates.ROOT, base)
        series = rates.settlement_observations(rates.ROOT, base)["series"]
        for row in report["rows"]:
            f = row["forecast"]
            if f:
                self.assertEqual(series[row["id"]][f["base_date"]], f["base_value"])
        self.assertEqual(
            next(r for r in report["rows"] if r["id"] == "gc")["value"], 1.285
        )
        self.assertNotEqual(
            next(r for r in report["rows"] if r["id"] == "DR001")["value"], 1.285
        )

    def test_rate_target_day_results_do_not_count_each_tenor_as_a_day(self):
        from scripts.non_equity_page import rate_forecasts

        report = rates.forward_results(rates.ROOT, "2026-12-03T02:00:00+08:00")
        full, partial = (report["by_window"][key] for key in ("full_session", "nowcast"))
        self.assertEqual((full["scored"], full["scored_target_days"]), (16, 1))
        self.assertEqual((partial["scored"], partial["scored_target_days"]), (35, 2))
        rows = {(r["market"], r["target_date"]): r for r in report["score_by_target_day"]}
        gold = rows["中国国债", "2026-12-01"]
        self.assertEqual((gold["registered"], gold["scored"]), (9, 9))
        self.assertAlmostEqual(gold["model_rmse"], 1.3249737942901207)
        self.assertAlmostEqual(gold["baseline_rmse"], 1.598610507770908)
        later = rows["中国国债", "2026-12-03"]
        self.assertEqual((later["registered"], later["pending"], later["model_rmse"]), (9, 9, None))
        american = [r for r in rows.values() if r["market"] in {"美国国债", "美国实际利率"}]
        self.assertEqual(sum(r["scored"] for r in american), 15)
        self.assertEqual({r["target_date"] for r in american}, {"2026-11-30"})
        self.assertTrue(all(r["model_rmse"] > r["baseline_rmse"] for r in american))
        html = rate_forecasts(report)
        self.assertIn('id="rate-target-day-scores"', html)
        self.assertIn("已计分 16 项，覆盖 1 个日期", html)
        self.assertIn("已计分 35 项，覆盖 2 个日期", html)

    def test_ecb_target_receipt_only_scores_its_original_nowcasts(self):
        d = rates.ROOT / rates.DIR
        receipt = rates.read_manifest(d / ECB_RECEIPT_DIR, ECB_RECEIPT)
        raw = rates.read_payloads(d, receipt)["ecb"]
        source = receipt["sources"]["ecb"]
        target = "2026-12-02"
        base = "2026-12-01"
        at = datetime.fromisoformat(receipt["captured_at"])
        self.assertEqual(at.isoformat(), "2026-12-03T01:41:22.803205+08:00")
        self.assertEqual(source["received_at"], at.isoformat())
        self.assertGreaterEqual(at.astimezone(rates.EU).hour, 16)
        self.assertEqual(at.astimezone(rates.EU).date().isoformat(), target)
        before_receipt = at - timedelta(microseconds=1)
        early = rates.forward_results(rates.ROOT, before_receipt)
        late = rates.forward_results(rates.ROOT, at)
        self.assertEqual(early["registered"], late["registered"])
        self.assertEqual(
            early["by_window"]["full_session"], late["by_window"]["full_session"]
        )
        ecb = {
            (row["CURRENCY"], row["TIME_PERIOD"]): float(row["OBS_VALUE"])
            for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        }
        self.assertEqual((len(ecb), {day for _, day in ecb}), (20, {base, target}))
        changed = []
        self.assertEqual(len(early["rows"]), len(late["rows"]))
        for old, new in zip(early["rows"], late["rows"]):
            if old == new:
                continue
            changed.append(new["id"])
            self.assertIsNone(old["settlement"])
            self.assertEqual({**new, "settlement": None}, old)
            self.assertEqual(
                new["registration_sha256"], receipt["settlement_only"]["registration_sha256"]
            )
            self.assertEqual(new["forecast_window"]["kind"], "nowcast")
            self.assertEqual(new["forecast"]["base_date"], base)
            self.assertEqual(new["forecast"]["target_date"], target)
            pair = new["id"].removeprefix("fx_")

            def cross(day):
                usd = ecb["USD", day]
                if pair == "EURUSD":
                    return usd
                if pair.endswith("USD"):
                    return usd / ecb[pair[:3], day]
                return ecb[pair[3:], day] / usd

            outcome = new["settlement"]
            self.assertEqual(outcome["status"], "已计分")
            self.assertEqual(outcome["next_observed_date"], target)
            self.assertEqual(outcome["source_received_at"], source["received_at"])
            self.assertEqual(outcome["source_url"], source["url"])
            self.assertEqual(outcome["evidence_sha256"], ECB_RECEIPT)
            self.assertEqual(outcome["unit"], "对数变动基点")
            self.assertAlmostEqual(cross(base), new["forecast"]["base_value"])
            self.assertAlmostEqual(cross(target), outcome["observed_value"])
            actual = 10000 * math.log(cross(target) / cross(base))
            self.assertAlmostEqual(outcome["actual_change"], actual)
            self.assertAlmostEqual(
                outcome["model_squared_error"], (new["forecast"]["model_change"] - actual) ** 2
            )
            self.assertAlmostEqual(outcome["baseline_squared_error"], actual ** 2)
        self.assertEqual(len(changed), 10)
        self.assertCountEqual(changed, receipt["settlement_only"]["instruments"])
        self.assertEqual(late["nowcast_scored"] - early["nowcast_scored"], 10)
        self.assertEqual(
            rates.load_verified(rates.ROOT, at), rates.load_verified(rates.ROOT, before_receipt)
        )

    def test_ecb_settlement_rejects_unit_and_scale_mismatches(self):
        d = rates.ROOT / rates.DIR
        receipt = rates.read_manifest(d / ECB_RECEIPT_DIR, ECB_RECEIPT)
        raw = rates.read_payloads(d, receipt)["ecb"]
        records = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        row = next(row for row in records if row["TIME_PERIOD"] == "2026-12-02")
        for changed in ({**row, "UNIT": "EUR"}, {**row, "UNIT_MULT": "2"}):
            csv_output = io.StringIO()
            writer = csv.DictWriter(csv_output, records.fieldnames)
            writer.writeheader()
            writer.writerow(changed)
            with self.assertRaisesRegex(ValueError, "单位或倍率"):
                rates.read_sources(receipt, {"ecb": csv_output.getvalue().encode()})

    def test_target_receipt_cannot_substitute_a_later_day_or_register(self):
        d = rates.ROOT / rates.DIR
        receipt = rates.read_manifest(d / ECB_RECEIPT_DIR, ECB_RECEIPT)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            directory = root / rates.DIR
            shutil.copytree(d, directory)
            original = directory / ECB_RECEIPT_DIR / (ECB_RECEIPT + ".json")
            original.unlink()
            before = rates.forward_results(root)

            def install(doc):
                body = rates.encoded(doc)
                path = original.with_name(rates.sha(body) + ".json")
                path.write_bytes(body)
                return path

            wrong_target = copy.deepcopy(receipt)
            wrong_target["settlement_only"]["target_date"] = "2026-12-03"
            path = install(wrong_target)
            self.assertEqual(rates.forward_results(root), before)
            path.unlink()

            too_soon = copy.deepcopy(receipt)
            too_soon["sources"]["ecb"]["received_at"] = "2026-12-02T15:59:59+01:00"
            path = install(too_soon)
            self.assertEqual(rates.forward_results(root), before)
            path.unlink()

            wrong_registration = copy.deepcopy(receipt)
            wrong_registration["settlement_only"]["registration_sha256"] = "a" * 64
            path = install(wrong_registration)
            self.assertEqual(rates.forward_results(root), before)
            path.unlink()

            install({**receipt, "frozen_forecasts": {}})
            with self.assertRaisesRegex(ValueError, "独立到期凭证"):
                rates.forward_results(root)

    def test_future_corruption_cannot_break_earlier_rates_replay(self):
        d = rates.ROOT / rates.DIR
        receipt = rates.read_manifest(d / ECB_RECEIPT_DIR, ECB_RECEIPT)
        at = datetime.fromisoformat(receipt["captured_at"])
        before = at - timedelta(microseconds=1)
        expected = rates.forward_results(rates.ROOT, before)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            directory = root / rates.DIR
            shutil.copytree(d, directory)
            path = directory / ECB_RECEIPT_DIR / (ECB_RECEIPT + ".json")
            original = path.read_bytes()
            path.write_bytes(b"{}")
            self.assertEqual(rates.forward_results(root, before), expected)
            with self.assertRaisesRegex(ValueError, "摘要不符"):
                rates.forward_results(root, at)

            path.write_bytes(original)
            raw_path = directory / "raw" / (receipt["sources"]["ecb"]["sha256"] + ".gz")
            raw = raw_path.read_bytes()
            raw_path.write_bytes(gzip.compress(b"changed source", mtime=0))
            self.assertEqual(rates.forward_results(root, before), expected)
            with self.assertRaisesRegex(ValueError, "内容与摘要不符"):
                rates.forward_results(root, at)
            raw_path.write_bytes(raw)

            later = at + timedelta(hours=1)
            later_name = later.astimezone(timezone.utc).strftime(rates.SETTLEMENT_TIME_FORMAT)
            renamed = path.parent.with_name(later_name)
            path.parent.rename(renamed)
            self.assertEqual(rates.forward_results(root, at), expected)
            with self.assertRaisesRegex(ValueError, "路径与收件时间不同"):
                rates.forward_results(root, later)


if __name__ == "__main__":
    unittest.main()
