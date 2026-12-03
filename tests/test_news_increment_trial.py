from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from dataclasses import asdict
import unittest

from scripts import news_increment_trial as trial, news_paired_archive as archive
from scripts.gir_core.json_io import canonical_bytes, sha256_bytes
from scripts.gir_core import news_materials


DAY = timedelta(days=1)
T0 = datetime(2027, 1, 4, 12, tzinfo=timezone.utc)
T1 = T0 + 60 * DAY
SPEC = trial.Target("stock", "us-stock", 1, "direction_up", "probability", "unadjusted USD",
                    "demo-v1", "frozen-v1", "America/New_York")


class PairedTrialTests(unittest.TestCase):
    def setUp(self):
        self.packets = {}

    def event(self, identifier, published, securities, horizon=1, *, url=None, status="confirmed", content_id=None):
        url = url or f"https://www.sec.gov/Archives/reports/{identifier}"
        received = published + timedelta(seconds=1)
        quote = f"The regulator published its dated decision {content_id or identifier}."
        event = dict(event_id=identifier, revision=1, source_kind="authority", status=status,
                     source_url=url, published_at=published.isoformat(), received_at=received.isoformat(),
                     headline="regulator published", summary=quote, affected_markets=["us_stock"],
                     effect=dict(kind="shock", effective_at=published.isoformat(),
                                 expires_at=(published + 7 * DAY).isoformat()),
                     exposures=[dict(instrument_id=k, direction="up", horizon_sessions=horizon,
                                     mechanism="registered demand effect", invalidation="rule withdrawn")
                                for k in securities])
        raw = quote.encode()
        path, packet = news_materials.encode_material(raw, dict(url=url, received_at=received.isoformat(),
            source_sha256=sha256(raw).hexdigest(), byte_length=len(raw)), media="text")
        self.packets[path] = packet
        proof = dict(schema_version=1, verified_at=received.isoformat(),
                     documents=[dict(role="primary", receipt_sha256=path.stem, quote=quote)])
        proof["binding_sha256"] = news_materials.binding_sha256(event, proof)
        event["material"] = proof
        return event

    def pair(self, n, *, key="us-stock:X", spec=SPEC, event=None):
        origin = T0 + n * DAY
        issued = origin + timedelta(hours=1)
        event = event if event is not None else self.event(f"ev-{n}", origin, [key], spec.horizon_sessions)
        return trial.Pair(spec, key, origin, issued, origin + DAY, .5, .7, (event,),
                          outcome=1, outcome_received=origin + DAY + timedelta(seconds=1))

    def evaluate(self, rows, *, known_at=T1, reader=None):
        return trial.evaluate(rows, start=T0, end=T1, known_at=known_at,
                              material_reader=self.packets.get if reader is None else reader)["strata"]

    def test_paired_control_economic_dates_and_uncertainty(self):
        rows = [self.pair(n) for n in range(20)]
        ids = ["us-stock:X", "us-stock:Y", "us-stock:Z"]
        shared = self.event("ev-1", T0 + DAY, ids)
        rows[1] = replace(rows[1], events=(shared,))
        rows.extend(replace(rows[1], instrument=key, origin_close=rows[1].origin_close + timedelta(minutes=i),
                            outcome=0) for i, key in enumerate(ids[1:], 1))
        result, = self.evaluate(rows)
        self.assertEqual((result["counts"]["selected_rows"], result["scored_event_cohorts"]), (22, 20))
        self.assertAlmostEqual(result["baseline_loss"], .25)
        self.assertAlmostEqual(result["with_news_loss"], (19 * .09 + (.09 + 2 * .49) / 3) / 20)
        self.assertLess(result["paired_95pct_interval"][0], result["paired_loss_reduction"])
        self.assertEqual(result, self.evaluate(list(reversed(rows)))[0])
        unchanged, = self.evaluate([replace(p, with_news=p.baseline) for p in rows])
        self.assertEqual(unchanged["paired_95pct_interval"], [0., 0.])
        harmful, = self.evaluate([replace(p, with_news=.3) for p in rows])
        self.assertLess(harmful["paired_95pct_interval"][1], 0)

    def test_development_event_and_same_document_aliases_and_overlapping_outcomes(self):
        old = self.pair(-1)
        shared = old.events[0]
        alias = self.event("renamed", T0 - DAY, [old.instrument], url=shared["source_url"] + "?utm_source=rss")
        rows = [replace(old, target=replace(SPEC, market="other")), self.pair(0, event=alias),
                replace(self.pair(1), target_close=T0+3*DAY, outcome_received=T0+3*DAY),
                self.pair(2), self.pair(3)]
        rows.append(self.pair(4, event=rows[-1].events[0]))
        result = next(g for g in self.evaluate(rows) if g["market"] == "us-stock")
        self.assertEqual(result["counts"]["shares_development_event"], 1)
        self.assertEqual(result["counts"]["overlapping_holdout_window"], 1)
        self.assertEqual(result["counts"]["repeated_holdout_event"], 1)
        self.assertEqual(result["scored_event_cohorts"], 2)

    def test_cutoff_missing_settlement_and_unverified_announcements(self):
        rows = [self.pair(i) for i in range(21)]
        rows[0] = replace(rows[0], outcome_received=T1 + timedelta(microseconds=1))
        r, = self.evaluate(rows)
        self.assertEqual(r["counts"]["pending_rows"], 1)
        self.assertIsNone(r["paired_95pct_interval"])
        self.assertIsNotNone(self.evaluate(rows, known_at=T1+timedelta(microseconds=1))[0]["paired_95pct_interval"])
        excluded = replace(rows[0], outcome=None, outcome_received=T1, excluded=True)
        self.assertIsNone(self.evaluate([excluded, *rows[1:]])[0]["paired_95pct_interval"])
        unavailable, = self.evaluate(rows, reader=lambda path: b"bad")
        self.assertEqual(unavailable["counts"]["unverified_selected_rows"], 21)
        self.assertEqual(unavailable["scored_cohorts"], 0)
        event = self.event("late", rows[0].issued, [rows[0].instrument])
        late, = self.evaluate([replace(rows[0], events=(event,))])
        self.assertEqual(late["counts"]["verified_event_rows"], 0)
        no_event = replace(rows[0], with_news=.5, events=(), outcome_received=T1)
        control, = self.evaluate([no_event])
        self.assertEqual((control["baseline_loss"], control["scored_event_cohorts"]), (.25, 0))
        with self.assertRaisesRegex(ValueError, "no-event"):
            self.evaluate([replace(no_event, with_news=.7)])

    def test_price_yield_return_direction_horizon_are_independent(self):
        rows = [self.pair(1)]
        for family, name, unit, predicted, actual in [
            ("rates", "yield_bp", "basis_points", 408, 410),
            ("fund", "return_pct", "percentage_points", 1.25, 1.75),
            ("commodity", "close_price", "USD/barrel", -40, -42),
        ]:
            spec = replace(SPEC, asset_family=family, target=name, unit=unit)
            p = self.pair(1, spec=spec)
            rows.append(replace(p, baseline=predicted, with_news=predicted, origin_value=-50, outcome=actual))
        rows.append(self.pair(1, spec=replace(SPEC, horizon_sessions=5)))
        results = self.evaluate(rows)
        self.assertEqual(len(results), 5)
        self.assertEqual({r["target"]:r["baseline_loss"] for r in results},
                         {"direction_up": .25, "yield_bp": 2, "return_pct": .5, "close_price": 4})
        with self.assertRaisesRegex(ValueError, "Unit"):
            self.evaluate([replace(rows[0], target=replace(SPEC, unit="USD"))])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.evaluate([rows[0], replace(rows[0], origin_close=rows[0].origin_close + timedelta(minutes=5))])
        with self.assertRaisesRegex(ValueError, "timezone"):
            self.evaluate([replace(rows[0], issued=rows[0].issued.replace(tzinfo=None))])

    def test_exact_same_bytes_different_titles_urls_and_days_cannot_cross_windows(self):
        name = "shared-version"
        development = self.pair(-1, event=self.event("dev", T0-DAY, ["us-stock:X"], content_id=name))
        mirror = self.pair(1, event=self.event("mirror", T0+DAY, ["us-stock:X"], content_id=name))
        result, = self.evaluate([development, mirror])
        self.assertEqual(result["counts"]["shares_development_event"], 1)
        self.assertEqual(result["scored_cohorts"], 0)

    def test_prospective_nonstock_archive_binds_original_prices_model_inputs_and_settlement(self):
        spec = replace(SPEC, asset_family="fund", target="close_price", unit="USD", basis="ETF raw USD close")
        origin = datetime(2026,12,4,21,tzinfo=timezone.utc)
        code = b"frozen example two-arm producer"
        point = origin + 3 * DAY
        url = "https://www.nyse.com/market-data/example"
        security = "us-stock:DEMO"
        event = self.event("policy", origin, [security])
        mapping = dict(source_url=url, source_unit="USD", rows="data", instrument="series",
                       observed_at="at", close_value="bp", unit="unit", basis="basis")
        frozen = canonical_bytes(dict(target=asdict(spec), instrument=security, origin_value=400,
            captured_at=(origin+timedelta(minutes=5)).isoformat(), origin_close=origin.isoformat(),
            target_close=point.isoformat(), events=[event], features={"previous_bp":400}, endpoint=mapping))
        arms = canonical_bytes(dict(model_sha256=sha256_bytes(code), input_sha256=sha256_bytes(frozen),
            computed_at=(origin+timedelta(minutes=6)).isoformat(), without_news=400, with_news=409, uses_surprise=False))
        row = {"series":security, "at":point.isoformat(), "bp":410, "unit":"USD", "basis":spec.basis}

        with TemporaryDirectory() as temp:
            folder = Path(temp)
            store = folder / "trial"
            for path, data in self.packets.items():
                (folder/path.parent).mkdir(parents=True, exist_ok=True)
                (folder/path).write_bytes(data)
            with patch.object(archive, "now", return_value=origin+timedelta(hours=1)):
                with self.assertRaisesRegex(ValueError, "model"):
                    archive.register(store, b"changed code", frozen, arms, folder)
                token = archive.register(store, code, frozen, arms, folder)
                self.assertEqual(archive.register(store, code, frozen, arms, folder), token)
                self.assertEqual(len(archive.archive_pairs(store)), 1)
            recorded = point + timedelta(hours=2)
            def attempt(items, source=url):
                raw = canonical_bytes({"data":items})
                receipt = canonical_bytes(dict(url=source, byte_length=len(raw), source_sha256=sha256_bytes(raw),
                                               received_at=(point+timedelta(hours=1)).isoformat()))
                archive.settle(store, token, receipt, raw)
            with patch.object(archive, "now", return_value=recorded):
                self.assertEqual(archive.register(store, code, frozen, arms, folder), token)
                wrong_day = frozen.replace(point.isoformat().encode(), (point+DAY).isoformat().encode())
                shifted = arms.replace(sha256_bytes(frozen).encode(), sha256_bytes(wrong_day).encode())
                with self.assertRaisesRegex(ValueError, "horizon"):
                    archive.register(store, code, wrong_day, shifted, folder)
                late = arms.replace(b'"with_news":409', b'"with_news":408')
                with self.assertRaisesRegex(ValueError, "already registered"):
                    archive.register(store, code, frozen, late, folder)
                for bad in (dict(row, unit="percent"), dict(row, series="rates:two-year"),
                            dict(row, at=(point+DAY).isoformat()), dict(row, basis="model")):
                    with self.assertRaisesRegex(ValueError, "terminal observation"):
                        attempt([bad])
                with self.assertRaisesRegex(ValueError, "predeclared source"):
                    attempt([row], source=url+"-other")
                with self.assertRaisesRegex(ValueError, "ambiguous"):
                    attempt([row, row])
                attempt([row])
                attempt([row])
                with self.assertRaisesRegex(ValueError, "already been settled"):
                    attempt([dict(row, bp=411)])
            before = archive.archive_report(store, recorded-timedelta(microseconds=1))["strata"][0]
            self.assertEqual(before["counts"]["pending_rows"], 1)
            after = archive.archive_report(store, recorded)["strata"][0]
            self.assertEqual((after["baseline_loss"], after["with_news_loss"], after["paired_loss_reduction"]),
                             (2.5, .25, 2.25))
            stored = store / "objects" / (sha256_bytes(frozen)+".json")
            stored.write_bytes(frozen+b" ")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                archive.archive_pairs(store)

    def test_future_official_stock_registration_and_addendum_require_original_frozen_bytes(self):
        from scripts import stock_news_supplement as supplement
        t = trial.trials
        now = datetime.fromisoformat("2026-12-04T18:00:00+08:00")
        before = now - timedelta(minutes=5)
        event = self.event("source", before, ["us-stock:X"])
        raw = canonical_bytes(dict(edition_id="2026-12-04_1800", as_of_cst=now.isoformat(), event_records=[event]))
        row = dict(key="us-stock:X", name="Example", basis="day", origin="2026-12-03", target="absolute", horizon=1,
                   price_probability=.5, probability=.51, legacy_probability=.49, baseline_probability=.5)
        prices = {("stock","us-stock",row["key"],"day"):([row["origin"]],{row["origin"]:(100,100)})}
        model_raw = t.encoded({"edition_id":"2026-12-04_1800"})
        model = (sha256_bytes(model_raw), model_raw, "model-example")
        args = ("stock", "us-stock", row["origin"], [row], prices, model, now, [])
        base = t.make_batch(*args)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / t.DIRECTORY
            (folder / "models").mkdir(parents=True)
            (folder / "models" / (model[0]+".json")).write_bytes(model_raw)
            packets = t.trial_materials(root, raw, now)
            self.assertEqual(packets, {})
            empty = t.sealed_experiment(raw, now, 2, packets=packets, frozen=False)
            self.assertEqual(empty["events"], [])
            self.assertTrue(empty["protocol"]["version"].endswith("material-v3"))
            for path, data in self.packets.items():
                (root/path.parent).mkdir(parents=True, exist_ok=True)
                (root/path).write_bytes(data)
            malformed = b'{"receipt":{}}'
            wrong = dict(event, material={**event["material"], "documents":[
                {**event["material"]["documents"][0], "receipt_sha256":sha256_bytes(malformed)}]})
            wrong["material"]["binding_sha256"] = news_materials.binding_sha256(wrong, wrong["material"])
            (root/news_materials.material_path(sha256_bytes(malformed))).write_bytes(malformed)
            bad = canonical_bytes(dict(as_of_cst=now.isoformat(), event_records=[wrong]))
            self.assertEqual(t.trial_materials(root, bad, now), {})
            docs = t.trial_materials(root, raw, now)
            exact = t.sealed_experiment(raw, now, 2, packets=docs, frozen=False)
            self.assertEqual(exact["events"][0]["event_id"], "source")
            frozen_prices = t.ModelReceipts(now, now, now, None)
            native = t.sealed_experiment(raw, now, 2, packets=docs)
            self.assertEqual(t.make_batch(*args, experiment=native, receipts=frozen_prices, news_calendar_raw=raw,
                                         news_packets=docs)["rows"][0]["news_trial"]["event_ids"], ["source"])
            with self.assertRaisesRegex(ValueError, "原文"):
                t.make_batch(*args, experiment=exact, news_calendar_raw=raw, news_packets={})
            with self.assertRaisesRegex(ValueError, "试验方案"):
                t.make_batch(*args, experiment={**exact, "protocol": t.stock_news_trial.PROTOCOL})
            with patch.object(t, "parse_model", return_value=(model[2],{("stock","us-stock",row["origin"]):[row]},prices)):
                writes = {}
                extra = supplement.make_record(root,"base-id",base,raw,now,updates=writes)
                self.assertEqual(extra["rows"]["0"]["event_ids"], ["source"])
                for path, value in writes.items():
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(value)
                for path in self.packets:
                    (root/path).unlink()
                replay = supplement.make_record(root,"base-id",base,raw,now,frozen=extra["experiment"])
                self.assertEqual(replay,extra)
                # Later acquisition cannot change a signed empty first collection.
                self.assertEqual(t.trial_materials(root, raw, now, frozen=empty), {})
                (folder/"news_inputs"/(next(iter(docs))+".json")).unlink()
                with self.assertRaises(FileNotFoundError):
                    supplement.make_record(root,"base-id",base,raw,now,frozen=extra["experiment"])

    def test_prior_real_receipts_and_unchanged_original_trial(self):
        cutoff = datetime.fromisoformat("2026-12-04T00:23:00+08:00")
        root = Path(__file__).resolve().parents[1]
        report = trial.evaluate(trial.stock_archive_pairs(root), known_at=cutoff,
                                material_reader=lambda path: news_materials.read_material(root, path))
        counts = [g["counts"] for g in report["strata"]]
        self.assertEqual(sum(c["registered_rows"] for c in counts), 610)
        self.assertEqual(sum(c["verified_event_rows"] for c in counts), 0)
        self.assertTrue(all(g["paired_95pct_interval"] is None for g in report["strata"]))
        self.assertEqual(set(report["families_without_paired_registrations"]), set(trial.FAMILIES) - {"stock"})


if __name__ == "__main__":
    unittest.main()
