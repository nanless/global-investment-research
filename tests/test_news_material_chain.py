from base64 import b64encode
from datetime import date, timedelta
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import edition_news_review, patch_state_dbs, review_evidence
from scripts.gir_core import events, news_materials
from tests.test_patch_state_dbs import _build_clean_fixture


EDITION = "2026-12-04_0730"
CUTOFF = "2026-12-04T07:55:00+08:00"
SOURCE = "https://www.bls.gov/news.release/cpi.fixture.htm"
FORECAST = "https://www.reuters.com/markets/us-inflation-consensus/"
FACT = "2026 年 12 月同比物价指数上升 2.8%。"
TITLE = "统计部门公布当月消费者物价指数实测结果"


class NewsMaterialChainTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def document(self, title, line, url, received, *, archive=True):
        raw = f"<main><h1>{title}</h1><p>{line}</p></main>".encode()
        receipt = {"url": url, "received_at": received, "byte_length": len(raw), "source_sha256": sha256(raw).hexdigest()}
        path, packet = news_materials.encode_material(raw, receipt, media="html")
        if archive:
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(packet)
        return {"receipt_sha256": path.stem, "quote": line}, {
            "body_b64": b64encode(raw).decode(), "receipt": receipt, "media": "html",
        }

    def item(self, *, title=TITLE, fact=FACT, state="effective", revision=1, url=SOURCE,
             published="2026-12-04T06:00:00+08:00", received="2026-12-04T06:00:19+08:00",
             verified="2026-12-04T06:00:21+08:00", archive=True, **extra):
        proof, packet = self.document(title, fact, url, received, archive=archive)
        record = {
            "event_id": "us-cpi-confirmation", "revision": revision, "headline": title, "summary": fact,
            "date_cst": date.fromisoformat(published[:10]).isoformat(), "status": state, "source_kind": "authority",
            "source_url": url, "published_at": published, "received_at": received, "affected_markets": ["us_stock"],
            "effect": {"kind": "shock", "effective_at": published, "expires_at": "2026-12-05T06:00:00+08:00"},
            **extra,
            "material": {"schema_version": 1, "verified_at": verified, "documents": [{"role": "primary", **proof}]},
        }
        record["material"]["binding_sha256"] = news_materials.binding_sha256(record, record["material"])
        return record, packet

    def direction(self, calendar, cutoff, **options):
        return events.policy_news(calendar, cutoff, purpose="direction", evidence_root=self.root, **options)

    def read(self, path):
        return news_materials.read_material(self.root, path)

    def test_same_time_material_replay_and_formal_legacy_boundary(self):
        row, _ = self.item()
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF}
        self.assertEqual(patch_state_dbs._append_event_records(calendar, [row], material_reader=self.read), 1)
        known = events.cutoff_time(row["material"]["verified_at"])
        self.assertEqual(self.direction(calendar, (known - timedelta(microseconds=1)).isoformat()), [])
        [visible] = self.direction(calendar, known.isoformat())
        self.assertEqual(visible["event_id"], row["event_id"])
        self.assertEqual(self.direction(calendar, "2026-12-05T06:00:00+08:00"), [])
        self.assertEqual(events.policy_news(calendar, known.isoformat(), purpose="direction"), [])
        self.assertEqual(self.direction({"edition_id": EDITION}, known.isoformat(), extra_news=[row]), [])
        self.assertEqual(events.policy_news(
            calendar, known.isoformat(), purpose="direction", material_reader=self.read,
        ), [visible])
        paths = news_materials.event_material_paths(calendar)
        self.assertEqual(len(paths), 1)
        (self.root / paths[0]).unlink()
        self.assertEqual(self.direction(calendar, known.isoformat()), [])
        self.assertEqual(events.policy_news(calendar, known.isoformat())[0]["material_status"], "unverified")
        old = {key: value for key, value in row.items() if key not in {"material", "effect"}}
        for key in ("date_cst", "published_at", "received_at"):
            old[key] = old[key].replace("2026-12-04", "2026-12-03")
        archived = {"edition_id": "2026-12-03_1800", "event_records": [old]}
        self.assertEqual(self.direction(archived, "2026-12-03T08:00:00+08:00"), [])
        self.assertEqual(len(self.direction(archived, "2026-12-03T08:00:00+08:00", legacy_replay=True)), 1)
        self.assertEqual(self.direction({**archived, "edition_id": EDITION}, CUTOFF, legacy_replay=True), [])

    def test_late_policy_withdrawal_or_damaged_revision_cannot_resurrect_direction(self):
        original, _ = self.item(effect={"kind": "policy", "effective_at": "2026-12-04T06:00:00+08:00", "expires_at": None})
        schedule = {"event_id": original["event_id"], "date_cst": "2027-02-11", "announced_at": original["published_at"]}
        calendar = {"edition_id": "2027-02-10_0730", "as_of_cst": "2027-02-10T07:55:00+08:00", "events": [schedule]}
        withdrawal = f"《{TITLE}》所列措施正式撤回，不再继续生效。"
        correction, _ = self.item(
            title="统计机构撤回前次公告的适用事项", fact=withdrawal,
            revision=2, state="withdrawn", published="2027-02-10T06:00:00+08:00",
            received="2027-02-10T06:00:10+08:00", verified="2027-02-10T06:00:11+08:00",
            effect={"kind": "policy", "effective_at": "2027-02-10T06:00:00+08:00", "expires_at": None},
            amends={"revision": 1, "reference": TITLE, "quote": withdrawal},
        )
        patch_state_dbs._append_event_records(calendar, [original, correction], material_reader=self.read)
        before, at = "2027-02-10T06:00:10.999999+08:00", "2027-02-10T06:00:11+08:00"
        self.assertEqual(self.direction(calendar, before)[0]["revision"], 1)
        self.assertEqual(self.direction(calendar, at), [])
        self.assertEqual(events.scheduled_events(calendar, before, material_reader=self.read), [schedule])
        self.assertEqual(events.scheduled_events(calendar, at, material_reader=self.read), [])
        bad = {**correction, "summary": "归档内容被篡改后仍声称撤回"}
        changed = {**calendar, "event_records": [original, bad]}
        self.assertEqual(self.direction(changed, at), [])
        self.assertEqual(events.scheduled_events(changed, at, material_reader=self.read), [schedule])
        self.assertEqual(events.policy_news(changed, at, material_reader=self.read)[0]["status"], "proposed")

    def test_refetching_identical_publication_does_not_create_a_withdrawal(self):
        fact = f"《{TITLE}》中关于此前数据撤回的事项见另行发布的通知。"
        confirmed, _ = self.item(fact=fact)
        reissued, _ = self.item(
            fact=fact, state="withdrawn", revision=2, published="2026-12-04T07:00:00+08:00",
            received="2026-12-04T07:00:03+08:00", verified="2026-12-04T07:00:05+08:00",
            amends={"revision": 1, "reference": TITLE, "quote": fact},
        )
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF}
        patch_state_dbs._append_event_records(calendar, [confirmed], material_reader=self.read)
        with self.assertRaisesRegex(ValueError, "同一原件重抓"):
            patch_state_dbs._append_event_records(calendar, [reissued], material_reader=self.read)
        self.assertEqual(len(calendar["event_records"]), 1)

    def test_unrelated_official_retraction_cannot_shadow_an_event_or_a_schedule(self):
        original, _ = self.item()
        schedule = {"event_id": original["event_id"], "date_cst": "2026-12-05", "announced_at": original["published_at"]}
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF, "events": [schedule]}
        patch_state_dbs._append_event_records(calendar, [original], material_reader=self.read)
        for published, error in (("2025-03-28T06:00:00+08:00", "不得先于原事项"),
                                 ("2026-12-04T07:00:00+08:00", "逐字引用原公告")):
            with self.subTest(published=published):
                unrelated = "现废止此前关于另一行业资料报送的法规。"
                record, _ = self.item(
                    title="统计机构公布废止另一部门规章的公告", fact=unrelated,
                    revision=2, state="withdrawn", published=published,
                    received="2026-12-04T07:00:03+08:00", verified="2026-12-04T07:00:05+08:00",
                    effect={"kind": "policy", "effective_at": published, "expires_at": None},
                    amends={"revision": 1, "reference": "另一行业资料报送的法规", "quote": unrelated},
                )
                with self.assertRaisesRegex(ValueError, error):
                    patch_state_dbs._append_event_records(calendar, [record], material_reader=self.read)
                candidate = {**calendar, "event_records": [original, record]}
                self.assertEqual([item["revision"] for item in self.direction(candidate, CUTOFF)], [1])
                self.assertEqual(events.scheduled_events(candidate, CUTOFF, material_reader=self.read), [schedule])
        fabricated_quote = f"《{TITLE}》所列措施正式撤回。"
        record["amends"] = {"revision": 1, "reference": TITLE, "quote": fabricated_quote}
        record["material"]["binding_sha256"] = news_materials.binding_sha256(record, record["material"])
        with self.assertRaisesRegex(ValueError, "原件、收件"):
            patch_state_dbs._append_event_records(calendar, [record], material_reader=self.read)
        two_subjects = f"《{TITLE}》所列条款继续执行。现废止另一行业的规章。"
        record, _ = self.item(
            title="统计机构发布多项公告处理决定", fact=two_subjects, revision=2, state="withdrawn",
            published="2026-12-04T07:00:00+08:00", received="2026-12-04T07:00:03+08:00",
            verified="2026-12-04T07:00:05+08:00",
            amends={"revision": 1, "reference": TITLE, "quote": two_subjects},
        )
        with self.assertRaisesRegex(ValueError, "同一原句"):
            patch_state_dbs._append_event_records(calendar, [record], material_reader=self.read)
        record["revision"] = 1
        record["material"]["binding_sha256"] = news_materials.binding_sha256(record, record["material"])
        empty = {**calendar, "event_records": []}
        with self.assertRaisesRegex(ValueError, "先登记原事项"):
            patch_state_dbs._append_event_records(empty, [record], material_reader=self.read)
        self.assertEqual(events.scheduled_events({**empty, "event_records": [record]}, CUTOFF, material_reader=self.read),
                         [schedule])

    def test_original_context_distinguishes_cancellation_and_denial_from_reports_of_them(self):
        title = "Weekly Unemployment Claims Publication Schedule"
        original, _ = self.item(title=title, fact="The regular weekly publication is scheduled.")
        schedule = {"event_id": original["event_id"], "date_cst": "2026-12-05", "announced_at": original["published_at"]}
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF, "events": [schedule]}
        patch_state_dbs._append_event_records(calendar, [original], material_reader=self.read)
        cancelled = f"The {title} is cancelled"
        for state, quote, context, accepted in (
            ("cancelled", cancelled + ".", cancelled + ".", True),
            ("cancelled", f"The {title} is not cancelled and will proceed as planned.",
             f"The {title} is not cancelled and will proceed as planned.", False),
            ("cancelled", cancelled, f"Rumor: {cancelled}. The original schedule remains in effect.", False),
            ("cancelled", f"《{title}》并未取消，仍按原计划进行。", f"《{title}》并未取消，仍按原计划进行。", False),
            ("cancelled", f"The agency rejected a request to cancel the {title}.",
             f"The agency rejected a request to cancel the {title}.", False),
            ("cancelled", f"代理人请求取消《{title}》。", f"代理人请求取消《{title}》。", False),
            ("denied", f"The assertion about the {title} is false.", f"The assertion about the {title} is false.", True),
            ("denied", f"We did not deny the {title}.", f"We did not deny the {title}.", False),
        ):
            with self.subTest(state=state, quote=quote):
                update, _ = self.item(title="An update from the issuing department", fact=context, state=state,
                                      revision=2, published="2026-12-04T06:30:00+08:00",
                                      received="2026-12-04T06:30:10+08:00", verified="2026-12-04T06:30:12+08:00",
                                      url="https://www.bls.gov/news.release/calendar-update.htm",
                                      amends={"revision": 1, "reference": title, "quote": quote})
                working = {**calendar, "event_records": [original]}
                known = update["material"]["verified_at"]
                if accepted:
                    self.assertEqual(patch_state_dbs._append_event_records(working, [update], material_reader=self.read), 1)
                    before = (events.cutoff_time(known) - timedelta(microseconds=1)).isoformat()
                    self.assertEqual(events.scheduled_events(working, before, material_reader=self.read), [schedule])
                    self.assertEqual(events.scheduled_events(working, known, material_reader=self.read), [])
                else:
                    with self.assertRaises(ValueError):
                        patch_state_dbs._append_event_records(working, [update], material_reader=self.read)
                    self.assertEqual(events.scheduled_events(working, known, material_reader=self.read), [schedule])

    def test_actual_and_forecast_require_unique_amount_unit_and_period_from_separate_sources(self):
        row, _ = self.item(actual={"value": 2.8, "period": "2026-12", "unit": "pct"},
                           expectation={"value": 3.1, "period": "2026-12", "unit": "pct", "source_url": FORECAST,
                                        "available_at": "2026-12-04T05:10:00+08:00"})
        forecast, _ = self.document("数据公布前的预期调查", "此前市场预计 2026 年 12 月同比 3.1%。", FORECAST,
                                    "2026-12-04T05:00:00+08:00")
        row["material"]["documents"].append({"role": "expectation", **forecast})
        row["material"]["binding_sha256"] = news_materials.binding_sha256(row, row["material"])
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF, "event_records": [row]}
        [visible] = self.direction(calendar, CUTOFF)
        self.assertAlmostEqual(visible["surprise"], -0.3)
        original = row["actual"].copy()
        for altered in ({"value": 2026}, {"unit": "亿元"}, {"period": "2026-11"}):
            with self.subTest(altered=altered):
                row["actual"] = {**original, **altered}
                row["material"]["binding_sha256"] = news_materials.binding_sha256(row, row["material"])
                self.assertEqual(self.direction(calendar, CUTOFF), [])

    def test_typed_core_cpi_separates_measure_and_official_release(self):
        release = "https://www.bls.gov/news.release/archives/cpi_11102026.htm"
        cpi = "Core CPI rose 0.3 percent month over month in October 2026."
        estimate = "Economists forecast core CPI would rise 0.2 percent month over month in October 2026."
        basis = {"unit": "pct", "period": "2026-10", "basis": "mom_sa"}
        actual = {**basis, "value": 0.3}
        expected = {**basis, "value": 0.2, "source_url": FORECAST, "available_at": "2026-12-04T05:10:00+08:00"}
        forecast, _ = self.document("Inflation forecast", estimate, FORECAST, "2026-12-04T05:00:00+08:00")
        row, _ = self.item(url=release, fact=cpi, indicator="us_core_cpi", actual=actual, expectation=expected)
        archived_pdf = {**row, "actual": {**actual, "source_url": release.replace(".htm", ".pdf")}}
        self.assertTrue(news_materials.measurement_identity_valid(archived_pdf))
        row["material"]["documents"].append({"role": "expectation", **forecast})
        row["material"]["binding_sha256"] = news_materials.binding_sha256(row, row["material"])
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF}
        patch_state_dbs._append_event_records(calendar, [row], material_reader=self.read)
        [visible] = self.direction(calendar, CUTOFF)
        self.assertAlmostEqual(visible["surprise"], 0.1)

        dol = "https://www.dol.gov/ui/data.pdf"
        dol_quote = "The advance seasonally adjusted insured unemployment rate was 1.1 percent for the week ending November 21."
        found, _ = self.document("Unemployment Insurance Weekly Claims", dol_quote, dol, row["received_at"])
        probe = {**row, "actual": {**actual, "value": 1.1, "source_url": dol, "received_at": row["received_at"]}}
        probe["material"] = {**row["material"], "documents": [*row["material"]["documents"], {"role": "actual", **found}]}
        probe["material"]["binding_sha256"] = news_materials.binding_sha256(probe, probe["material"])
        self.assertIsNone(events.observed_surprise(probe))
        with self.assertRaises(ValueError):
            patch_state_dbs._append_event_records({"edition_id": EDITION, "as_of_cst": CUTOFF}, [probe], material_reader=self.read)
        self.assertIsNone(events.policy_news({"event_records": [probe]}, CUTOFF, material_reader=self.read)[0]["surprise"])

        for bad_estimate, bad_basis in (
            ("Economists forecast headline CPI would rise 0.2 percent month over month in October 2026.", "mom_sa"),
            ("Economists forecast core CPI would rise 0.2 percent year over year in October 2026.", "yoy"),
            ("Core CPI was 0.2 percent month over month in October 2026.", "mom_sa"),
            ("Economists did not forecast core CPI would rise 0.2 percent month over month in October 2026.", "mom_sa"),
            ("Economists forecast core CPI would rise 0.2 percent month over month in September 2026, while "
             "October 2026 data were unavailable.", "mom_sa"),
        ):
            with self.subTest(bad_estimate=bad_estimate):
                forecast, _ = self.document("Other metric", bad_estimate, FORECAST, "2026-12-04T05:00:00+08:00")
                bad = {**row, "expectation": {**expected, "basis": bad_basis}}
                bad["material"] = {**row["material"], "documents": [row["material"]["documents"][0],
                                                                            {"role": "expectation", **forecast}]}
                bad["material"]["binding_sha256"] = news_materials.binding_sha256(bad, bad["material"])
                self.assertNotIn("expectation", news_materials.checked_material_roles(bad, self.read))
                with self.assertRaises(ValueError):
                    patch_state_dbs._append_event_records({"edition_id": EDITION, "as_of_cst": CUTOFF}, [bad],
                                                          material_reader=self.read)

        for wrong_actual in (
            "Core CPI declined 0.3 percent month over month in October 2026.",
            "Core CPI eased 0.3 percent month over month in October 2026.",
            "Core CPI posted a 0.3 percent decline month over month in October 2026.",
            "Core CPI was unchanged; the gasoline index rose 0.3 percent month over month in October 2026.",
            "Unadjusted core CPI rose 0.3 percent month over month in October 2026.",
            "Core CPI did not rise 0.3 percent month over month in October 2026.",
        ):
            with self.subTest(wrong_actual=wrong_actual):
                bad, _ = self.item(url=release, fact=wrong_actual, indicator="us_core_cpi", actual=actual, expectation=expected)
                bad["material"]["documents"].append(row["material"]["documents"][1])
                bad["material"]["binding_sha256"] = news_materials.binding_sha256(bad, bad["material"])
                self.assertNotIn("primary", news_materials.checked_material_roles(bad, self.read))

        cropped, _ = self.item(url=release, fact="Unadjusted " + cpi, indicator="us_core_cpi", actual=actual, expectation=expected)
        cropped["material"]["documents"][0]["quote"] = cpi
        cropped["material"]["documents"].append(row["material"]["documents"][1])
        cropped["material"]["binding_sha256"] = news_materials.binding_sha256(cropped, cropped["material"])
        self.assertNotIn("primary", news_materials.checked_material_roles(cropped, self.read))

        forecast, _ = self.document("Other metric", "Economists did not forecast core CPI would rise 0.2 percent "
                                    "month over month in October 2026.", FORECAST, "2026-12-04T05:00:00+08:00")
        forecast["quote"] = estimate.removeprefix("Economists ")
        row["material"]["documents"][1] = {"role": "expectation", **forecast}
        row["material"]["binding_sha256"] = news_materials.binding_sha256(row, row["material"])
        self.assertNotIn("expectation", news_materials.checked_material_roles(row, self.read))

    def test_independent_source_review_must_register_each_direction_as_an_inference(self):
        mechanism = "短端预期走高会增加固定息资产的折现压力。"
        stock, bond = "us-stock:ABC", "us-bond:SHORT"
        row, _ = self.item(exposures=[
            {"instrument_id": code, "direction": "down", "mechanism": mechanism, "horizon_sessions": 2,
             "invalidation": "若收益率未同向变动，本次传导不能成立。"} for code in (stock, bond)
        ])
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF, "policy_briefs": [], "events": [], "event_records": [row]}
        path = review_evidence.POLICY_CALENDAR_PATH
        material = news_materials.event_material_paths(calendar)[0].as_posix()
        raw = json.dumps(calendar, ensure_ascii=False).encode()
        docs = {path: raw, material: (self.root / material).read_bytes()}
        candidate = {"edition_id": EDITION, "current_manuscripts": [],
                     "files": {name: sha256(value).hexdigest() for name, value in docs.items()}}
        claim = {"file": path, "source_file": path, "policy_brief_id": f"event:{row['event_id']}:1",
                 "source_url": SOURCE, "verification": "逐段核对官方盖章披露及利率方向的边界。"}
        check = {"files": [path], "source_urls": [SOURCE], "schedule_checks": [],
                 "claims": [{**claim, "kind": "fact", "excerpt": FACT}]}
        with self.assertRaisesRegex(ValueError, "unreviewed directional exposure"):
            review_evidence._validate_claims(check, candidate, "原件复核", docs.__getitem__)
        for code in (stock, bond):
            check["claims"].append({**claim, "kind": "inference", "instrument_id": code, "excerpt": mechanism})
        review_evidence._validate_claims(check, candidate, "原件复核", docs.__getitem__)

    def test_closed_market_next_open_is_separate_from_the_projects_receipt(self):
        record = {
            "status": "confirmed", "published_at": "2026-12-02T16:06:37-05:00",
            "received_at": "2026-12-03T21:46:49.070578+08:00",
            "material": {"verified_at": "2026-12-04T01:49:00+08:00"},
            "affected_markets": ["us_stock"],
            "effect": {"kind": "shock", "effective_at": "2026-12-02T16:06:37-05:00",
                       "expires_at": "2026-12-05T01:00:00+08:00"},
        }
        timing = edition_news_review.event_trade_timing(record)
        self.assertEqual(timing["regular_cash_windows"]["us-stock"], {
            "after_publication": "2026-12-03T09:30:00-05:00",
            "after_project_known": "2026-12-03T12:49:00-05:00",
        })
        self.assertEqual(timing["formal_event_eligible_from"], "2026-12-04T01:49:00+08:00")
        day_only = edition_news_review.event_trade_timing({
            **record, "source_publication_precision": "day", "scheduled_release_at": "2026-12-02T16:05:00-05:00",
        })
        self.assertIsNone(day_only["regular_cash_windows"]["us-stock"]["after_publication"])
        self.assertEqual(day_only["scheduled_release_at"], "2026-12-02T16:05:00-05:00")
        self.assertEqual(day_only["publication_day"], "2026-12-02")
        hk = edition_news_review.event_trade_timing({
            "published_at": "2026-12-03T11:45:00+08:00", "received_at": "2026-12-03T12:15:00+08:00",
            "affected_markets": ["hk_stock"], "status": "confirmed",
        })
        self.assertEqual(hk["regular_cash_windows"]["hk-stock"]["after_project_known"], "2026-12-03T13:00:00+08:00")
        self.assertIsNone(hk["formal_event_eligible_from"])

    def test_official_append_archives_exact_bytes_and_refuses_fabricated_headline(self):
        original, packet = self.item(archive=False)
        shell = {"edition_id": EDITION, "as_of_cst": CUTOFF}
        staged = patch_state_dbs._stage_event_materials(self.root, {"event_materials": [packet]})
        forged = {**original, "headline": "外汇部门已正式禁止原油进口"}
        forged["material"] = original["material"].copy()
        forged["material"]["binding_sha256"] = news_materials.binding_sha256(forged, forged["material"])
        with self.assertRaisesRegex(ValueError, "原件、收件"):
            patch_state_dbs._append_event_records(shell, [forged], material_reader=staged.__getitem__)
        _build_clean_fixture(self.root, edition_id=EDITION, as_of_date=EDITION[:10])
        cal = self.root / "equity/state/policy_calendar.json"
        cal.write_text(json.dumps({
            **shell, "schema_version": "1.0", "horizon_days": 21,
            "policy_briefs": [{"id": "brief", "date_cst": EDITION[:10], "region": "US", "category": "macro_data",
                               "impact_tier": "P1", "authority": "统计部门", "headline": TITLE, "summary": FACT,
                               "market_impact": "按公开价格观察", "affected_markets": ["us_stock"], "source_url": SOURCE}],
            "events": [{"event_id": "future-schedule", "title": "未来统计安排", "date_cst": "2026-12-18",
                        "end_date_cst": "2026-12-18", "date_precision": "exact", "time_cst": "19:30", "region": "US",
                        "category": "macro_data", "impact_tier": "P1", "affected_markets": ["us_stock"],
                        "expected_consensus": "等待数据公布", "market_transmission": "先核对应市场变化",
                        "pre_event_stance": "先核公开结果", "watch_triggers": {
                            "upside_bull": "观察估值变化", "downside_bear": "观察长端利率",
                        }, "monitor_window_min": 60, "source_url": SOURCE}],
        }))
        patch = cal.with_name("_edition_patch.json")
        patch.write_text(json.dumps({
            "edition_id": EDITION, "as_of_date": EDITION[:10], "gold_tier0_locked": True,
            "policy_calendar": {"event_materials": [packet], "event_records_append": [original]},
        }))
        proof_file = self.root / next(iter(staged))
        dry = patch_state_dbs.apply_equity_patch(self.root, dry_run=True)
        self.assertEqual(dry["policy_calendar"]["event_materials_verified"], 1)
        self.assertFalse(proof_file.exists())
        patch_state_dbs.apply_equity_patch(self.root)
        self.assertEqual(proof_file.read_bytes(), next(iter(staged.values())))
        live = json.loads(cal.read_bytes())
        self.assertEqual(self.direction(live, CUTOFF)[0]["event_id"], original["event_id"])
        original_bytes = proof_file.read_bytes()
        patch.write_text(json.dumps({
            "edition_id": EDITION, "policy_calendar": {
                "event_materials": [packet], "event_records_append": [original],
            },
        }))
        self.assertEqual(patch_state_dbs.apply_equity_patch(self.root)["policy_calendar"]["event_records_added"], 0)
        self.assertEqual(proof_file.read_bytes(), original_bytes)

    def test_cross_lingual_v2_gz_cas_and_five_effect_classes(self):
        en_html = (
            b"<html><body><main><h1>FOMC Statement</h1>"
            b"<p>The Committee decided to maintain the target range for the federal funds rate at 4.25 percent.</p>"
            b"</main></body></html>"
        )
        url = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261204a.htm"
        received = "2026-12-04T06:00:19+08:00"
        receipt = {
            "url": url,
            "received_at": received,
            "byte_length": len(en_html),
            "source_sha256": sha256(en_html).hexdigest(),
        }
        cas_rel, gz_bytes = news_materials.encode_material(en_html, receipt, media="html", schema_version=2)
        self.assertTrue(cas_rel.as_posix().startswith("equity/state/event_sources/"))
        self.assertTrue(cas_rel.name.endswith(".json.gz"))
        target = self.root / cas_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(gz_bytes)
        packet_sha = cas_rel.name.removesuffix(".json.gz")

        quote = "The Committee decided to maintain the target range for the federal funds rate at 4.25 percent."
        v2_record = {
            "event_id": "fed-hold-v2",
            "revision": 1,
            "headline": "美联储维持联邦基金利率目标区间不变",
            "summary": "中文摘要不存在于英文原件字节中，跨语种 v2 仅逐字校验原文摘录。",
            "date_cst": "2026-12-04",
            "status": "confirmed",
            "source_kind": "authority",
            "source_url": url,
            "published_at": "2026-12-04T03:00:00+08:00",
            "received_at": received,
            "affected_markets": ["us_stock"],
            "effect": {
                "kind": "macro_surprise",
                "effective_at": "2026-12-04T03:00:00+08:00",
                "expires_at": "2026-12-09T03:00:00+08:00",
            },
            "verification_mode": "cross_lingual_v2",
            "material": {
                "schema_version": 2,
                "verified_at": "2026-12-04T06:00:25+08:00",
                "documents": [{"role": "primary", "receipt_sha256": packet_sha, "quote": quote}],
            },
        }
        v2_record["material"]["binding_sha256"] = news_materials.binding_sha256(v2_record, v2_record["material"])
        self.assertEqual(news_materials.checked_material_roles(v2_record, self.read), frozenset({"primary"}))
        calendar = {"edition_id": EDITION, "as_of_cst": CUTOFF}
        self.assertEqual(patch_state_dbs._append_event_records(calendar, [v2_record], material_reader=self.read), 1)
        self.assertEqual(news_materials.event_material_paths(calendar), [cas_rel])
        [visible] = self.direction(calendar, CUTOFF)
        self.assertEqual(visible["event_id"], "fed-hold-v2")

        # Validate all 5 canonical effect classes
        valid_effects = (
            {"kind": "shock", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": "2026-12-10T03:00:00+08:00"},
            {"kind": "policy", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": None},
            {"kind": "earnings_guidance", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": "2026-12-18T03:00:00+08:00"},
            {"kind": "macro_surprise", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": "2026-12-11T03:00:00+08:00"},
            {"kind": "index_rebalance", "effective_at": "2026-12-04T03:00:00+08:00", "effective_session": "2026-12-18"},
        )
        for eff in valid_effects:
            self.assertIsNone(news_materials.effect_error(eff), eff)
        self.assertEqual(
            news_materials.effect_state(valid_effects[-1], events.cutoff_time("2026-12-18T15:00:00+08:00")),
            "active",
        )
        self.assertEqual(
            news_materials.effect_state(valid_effects[-1], events.cutoff_time("2026-12-19T09:00:00+08:00")),
            "expired",
        )
        for invalid_eff in (
            {"kind": "earnings_guidance", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": None},
            {"kind": "earnings_guidance", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": "2026-12-25T03:00:00+08:00"},
            {"kind": "macro_surprise", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": None},
            {"kind": "macro_surprise", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": "2026-12-20T03:00:00+08:00"},
            {"kind": "index_rebalance", "effective_at": "2026-12-04T03:00:00+08:00", "expires_at": None},
        ):
            self.assertIsNotNone(news_materials.effect_error(invalid_eff), invalid_eff)

    def test_nine_venue_event_trade_timing_and_confounding_events(self):
        multi_record = {
            "event_id": "global-policy-event",
            "status": "confirmed",
            "published_at": "2026-12-08T10:00:00+08:00",
            "received_at": "2026-12-08T10:02:00+08:00",
            "affected_markets": ["a_share", "jp_stock", "uk_stock", "in_stock"],
            "exposures": [
                {"instrument_id": "idx_GDAXI", "direction": "up", "mechanism": "m", "horizon_sessions": 2, "invalidation": "i"},
                {"instrument_id": "idx_TWII", "direction": "up", "mechanism": "m", "horizon_sessions": 2, "invalidation": "i"},
                {"instrument_id": "idx_KS11", "direction": "up", "mechanism": "m", "horizon_sessions": 2, "invalidation": "i"},
            ],
        }
        confounders = [
            {"event_id": "near-confounder", "published_at": "2026-12-08T10:15:00+08:00"},
            {"event_id": "far-event", "published_at": "2026-12-08T12:00:00+08:00"},
        ]
        timing = edition_news_review.event_trade_timing(multi_record, other_events=confounders)
        expected_venues = {"a-share", "jp-stock", "uk-stock", "in-stock", "de-stock", "tw-stock", "kr-stock"}
        self.assertEqual(set(timing["regular_cash_windows"]), expected_venues)
        self.assertEqual(timing["publication_session_phase"]["a-share"], "regular_session")
        self.assertEqual(timing["publication_session_phase"]["jp-stock"], "regular_session")
        self.assertEqual(timing["publication_session_phase"]["uk-stock"], "pre_market")
        self.assertEqual(timing["publication_session_phase"]["in-stock"], "pre_market")
        self.assertFalse(timing["overnight_gap_required"]["a-share"])
        self.assertTrue(timing["overnight_gap_required"]["uk-stock"])
        self.assertEqual(len(timing["confounding_events_within_30m"]), 1)
        self.assertEqual(timing["confounding_events_within_30m"][0]["event_id"], "near-confounder")
        self.assertEqual(timing["confounding_events_within_30m"][0]["delta_minutes"], 15.0)

        # Day-precision confounders and day-precision targets must never cause false 30m matches
        day_confounders = [
            {"event_id": "day-only-midnight", "published_at": "2026-12-08T10:00:00+08:00", "source_publication_precision": "day"},
            {"event_id": "exact-confounder", "published_at": "2026-12-08T10:10:00+08:00"},
        ]
        timing_skip_other = edition_news_review.event_trade_timing(multi_record, other_events=day_confounders)
        self.assertEqual([m["event_id"] for m in timing_skip_other["confounding_events_within_30m"]], ["exact-confounder"])

        day_target = {**multi_record, "source_publication_precision": "day"}
        timing_day_target = edition_news_review.event_trade_timing(day_target, other_events=day_confounders)
        self.assertEqual(timing_day_target["confounding_events_within_30m"], [])


if __name__ == "__main__":
    unittest.main()
