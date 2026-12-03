from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from scripts import market_observations as obs


class ObservationsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = json.loads((obs.ROOT / obs.OBSERVATIONS).read_bytes())
        cls.state = json.loads((obs.ROOT / obs.STATE).read_bytes())

    def test_report_snapshot_recomputes_even_after_network_disconnection(self):
        obs.verify_snapshot(self.snapshot)
        for market, rows in obs.SECTORS.items():
            info = self.snapshot["markets"][market]
            self.assertEqual(len(info["sectors"]), len(rows))
            self.assertLessEqual(info["observation_date"], self.snapshot["as_of_cst"][:10])

    def test_csi_query_buffer_excludes_a_nontrading_boundary_echo(self):
        from unittest.mock import patch
        payload = {"data": [
            {"indexCode":"000985","tradeDate":"20250323","close":100},
            {"indexCode":"000985","tradeDate":"20250407","close":100},
            {"indexCode":"000985","tradeDate":"20250408","close":105},
        ]}
        with patch.object(obs, "_download", return_value=json.dumps(payload).encode()) as download:
            item = obs.fetch_series("a_share","000985","2025-04-06","2025-04-08")
        self.assertIn("startDate=20250323",download.call_args[0][0])
        self.assertEqual(item["series"],[["2025-04-07",100],["2025-04-08",105]])

    def test_csi_stale_cdn_cache_bypasses_via_shifted_start(self):
        from unittest.mock import patch
        stale = {"data": [
            {"indexCode": "000300", "tradeDate": "20250407", "close": 100},
        ]}
        fresh = {"data": [
            {"indexCode": "000300", "tradeDate": "20250407", "close": 100},
            {"indexCode": "000300", "tradeDate": "20250408", "close": 105},
        ]}
        with patch.object(obs, "_download", side_effect=[json.dumps(stale).encode(), json.dumps(fresh).encode()]) as dl:
            item = obs.fetch_series("a_share", "000300", "2025-04-06", "2025-04-08")
        self.assertEqual(dl.call_count, 2)
        self.assertIn("startDate=20250322", dl.call_args_list[1][0][0])
        self.assertEqual(item["source_url"], dl.call_args_list[1][0][0])
        self.assertRegex(item["response_sha256"], r"^[a-f0-9]{64}$")
        self.assertIsNotNone(datetime.fromisoformat(item["source_received_at"]).tzinfo)
        self.assertEqual(item["series"], [["2025-04-07", 100], ["2025-04-08", 105]])

    def test_stale_sector_cache_and_benchmark_lag_use_the_correct_day(self):
        previous = {"retrieved_at":"2026-05-06T12:30:00+00:00", "markets":{"a_share":{
            "expected_date":"2026-05-06", "sectors":[{"code":"000986","source_url":"https://source",
                "series":[["2026-05-05",90],["2026-05-06",99]]}]}}}
        cached = obs.cached_sector(previous,"a_share","000986","2026-04-01","2026-05-07")
        self.assertEqual(cached["last_verified_at"],previous["retrieved_at"])
        same_day = obs.cached_sector(previous, "a_share", "000986", "2026-04-01", "2026-05-06")
        self.assertEqual(same_day["last_verified_at"], previous["retrieved_at"])
        self.assertEqual(same_day["source_status"], "沿用此前已核收盘")
        self.assertIsNone(obs.cached_sector(previous,"a_share","000986","2026-04-01","2026-05-05"))
        bench={"code":"000985","series":[["2026-05-05",100],["2026-05-06",104]]}
        more={**cached,"series":cached["series"]+[["2026-05-07",150]]}
        result=obs.summarize_market("a_share",bench,[more],"2026-05-07")
        self.assertEqual(result["sectors"][0]["observation_date"],"2026-05-06")
        self.assertEqual(result["sectors"][0]["change_pct"],10)

    def test_recomputed_values_reject_tampered_records(self):
        for kind in ("spread", "mean", "future", "identity", "duplicate", "wrong_host", "wrong_source_code", "late_receipt"):
            bad = deepcopy(self.snapshot)
            a = bad["markets"]["a_share"]
            if kind == "spread":
                a["dispersion"]["mixed_sessions"] += 1
            elif kind == "mean":
                bad["moving_averages"]["hsi_200d"]["value"] += 5
            elif kind == "future":
                a["sectors"][0]["series"].append(["2099-01-01", 10])
            elif kind == "identity":
                a["sectors"][1]["code"] = a["sectors"][0]["code"]
            elif kind == "wrong_host":
                a["benchmark"]["source_url"] = a["benchmark"]["source_url"].replace("www.csindex.com.cn", "example.invalid")
            elif kind == "wrong_source_code":
                a["benchmark"]["source_url"] = a["benchmark"]["source_url"].replace("000985", "000986")
            elif kind == "late_receipt":
                a["benchmark"].update(source_received_at="2099-01-01T00:00:00+00:00", response_sha256="a" * 64)
            else:
                a["benchmark"]["series"].append(a["benchmark"]["series"][-1])
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                obs.verify_snapshot(bad)

    def test_gaps_never_combine_two_sessions_or_turn_into_zero(self):
        market = "a_share"
        anchors = {"code":"000985","series":[["2026-01-05",100], ["2026-01-06",101], ["2026-01-07",102]]}
        data = [
            {"code":"000986","series":[["2026-01-05",10], ["2026-01-07",11]]},
            {"code":"000987","series":[["2026-01-05",10], ["2026-01-06",10], ["2026-01-07",9]]},
            {"code":"000988","series":[], "source_status":"unavailable"},
        ]
        result = obs.summarize_market(market, anchors, data, "2026-01-07")
        self.assertIsNone(result["sectors"][0]["change_pct"])
        self.assertIsNone(result["sectors"][2]["observation_date"])
        self.assertEqual(result["dispersion"]["covered"],1)
        self.assertEqual(result["dispersion"]["session_count"],0)
        self.assertIsNone(result["dispersion"]["spread_pct"])

    def test_weekly_window_excludes_an_unfinished_week(self):
        first = date(2021, 1, 1)
        weekly = [[(first + timedelta(weeks=i)).isoformat(), 100.0] for i in range(201)]
        wednesday = (date.fromisoformat(weekly[-1][0]) + timedelta(days=5)).isoformat()
        item = {"code":"a", "series": weekly + [[wednesday, 400.0]]}
        result = obs.moving_average(item, "weekly", wednesday)
        self.assertEqual(result["value"],100)
        self.assertEqual(result["sample_end"],weekly[-1][0])
        self.assertEqual(result["close"],400)

    def test_intraday_matrix_does_not_read_later_closes(self):
        early = {"as_of_cst":"2026-11-30T11:30:00+08:00"}
        self.assertEqual(obs._market_days(early),{k:"2026-11-27" for k in obs.SECTORS})
        evening = {"as_of_cst":"2026-11-30T18:00:00+08:00"}
        self.assertEqual(obs._market_days(evening),{"a_share":"2026-11-30","hk_stock":"2026-11-30","us_stock":"2026-11-27"})

    def test_nav_split_uses_only_actions_by_the_cutoff(self):
        rows = [("Ticker Symbol:", "XLK"), ("Date","NAV"), ("05-Dec-2025", "101"), ("04-Dec-2025","200")]
        strings = []
        xml_rows = []
        for i,(a,b) in enumerate(rows,1):
            ac = len(strings)
            strings.append(a)
            if i <= 2:
                bc,typ = len(strings),' t="s"'
                strings.append(b)
            else:
                bc,typ = b,''
            xml_rows.append(f'<row><c r="A{i}" t="s"><v>{ac}</v></c><c r="B{i}"{typ}><v>{bc}</v></c></row>')
        raw = BytesIO()
        with zipfile.ZipFile(raw,"w") as book:
            book.writestr("xl/sharedStrings.xml","<sst>"+"".join(f"<si><t>{s}</t></si>" for s in strings)+"</sst>")
            book.writestr("xl/worksheets/sheet1.xml","<worksheet><sheetData>"+"".join(xml_rows)+"</sheetData></worksheet>")
        self.assertEqual(obs.nav_history(raw.getvalue(), "XLK", "2025-12-04", "2025-12-05"),
                         [["2025-12-04",100],["2025-12-05",101]])
        self.assertEqual(obs.nav_history(raw.getvalue(), "XLK", "2025-12-04", "2025-12-04"),[["2025-12-04",200]])
        with self.assertRaises(ValueError):
            obs.nav_history(raw.getvalue(),"XLF","2025-12-04","2025-12-05")

    def test_reader_view_keeps_signed_state_and_policy_thresholds(self):
        original = deepcopy(self.state)
        merged = obs.merged_market_state(self.state, self.snapshot)
        self.assertEqual(self.state,original)
        self.assertEqual(merged["markets"]["hk_stock"]["fomo_threshold"],self.state["markets"]["hk_stock"]["fomo_threshold"])
        self.assertEqual(obs.check_state_trends(merged,self.snapshot),[])
        trend = self.snapshot["moving_averages"]["hsi_200d"]
        if self.state["markets"]["hk_stock"]["index_matrix"][0]["observation_date"] == trend["observation_date"]:
            self.assertEqual(merged["markets"]["hk_stock"]["hsi_200d"],round(trend["value"],2))
        changed = {**self.state, "edition_id":"another-edition"}
        self.assertEqual(obs.merged_market_state(changed,self.snapshot),changed)

    def test_revision_archive_and_known_at_use_the_actual_capture_time(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state_path = root / obs.STATE
            state_path.parent.mkdir(parents=True)
            state_path.write_text(json.dumps(self.state))
            s1 = deepcopy(self.snapshot)
            self.assertTrue(obs.store_snapshot(root,s1))
            self.assertFalse(obs.store_snapshot(root,s1))
            acquired = datetime.fromisoformat(s1["retrieved_at"])
            with self.assertRaises(ValueError):
                obs.load_vintage(root,(acquired-timedelta(seconds=1)).isoformat())
            s2 = deepcopy(s1)
            s2["retrieved_at"] = (acquired + timedelta(seconds=1)).isoformat()
            a = s2["markets"]["a_share"]
            a["sectors"][0]["series"][-1][1] += 1
            s2["markets"]["a_share"] = obs.summarize_market("a_share",a["benchmark"],a["sectors"],a["expected_date"])
            self.assertTrue(obs.store_snapshot(root,s2))
            self.assertEqual(obs.load_vintage(root,s1["retrieved_at"]),s1)
            self.assertEqual(obs.load_vintage(root),s2)
            with self.assertRaises(ValueError):
                obs.store_snapshot(root,s1)

    def test_replay_holiday_and_last_day_industry_difference(self):
        path = obs.ROOT / "equity/state/market_observations_history/8362c17de91fe7ebf87b39876465b5e207fe0cc90a51876dbae383d2d46c606c.json"
        snapshot = json.loads(path.read_bytes())
        self.assertEqual(snapshot["edition_id"], "2026-11-29_1800_r3")
        result = obs.replay(snapshot, "2026-11-26")
        self.assertEqual(result["markets"]["us_stock"]["observation_date"], "2026-11-25")
        self.assertEqual(result["markets"]["a_share"]["observation_date"], "2026-11-26")
        self.assertEqual([v["dispersion"]["mixed_sessions"] for v in snapshot["markets"].values()], [235, 221, 237])
        self.assertAlmostEqual(snapshot["moving_averages"]["hsi_200d"]["value"], 25002.8168)
