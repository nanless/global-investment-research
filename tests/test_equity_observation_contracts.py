import copy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import ah_dividends, edition_disclosures as disclosures, equity_edition_corrections, fund_observations as funds
from scripts.models_v2.global_satellite_valuation import _compute_sync_inav_and_tar as inav
from scripts.models_v2.us_news_liquidity_engine import extract_us_etf_inventory_shocks

ROOT = Path(__file__).resolve().parents[1]


class FundObservationTests(unittest.TestCase):
    def test_catalogue_comparison_remains_display_only_without_model_receipts(self):
        day = "2026-12-02"
        # These concrete examples belong to the snapshot under test, independent fixtures exercise future editions.
        e = {"code": "159509", "channel": "境内QDII", "region":"us", "updated_at": day,
             "premium_note": "12/02 15:00 官收 2.770 元，对比同刻参考净值（IOPV）2.0236 元折溢价 +36.88%"}
        fund = {"code": "513800", "updated_at": day, "premium_note": "12/02 15:00 官收 1.767 元，对比同刻参考净值（IOPV）1.7728 元"}
        catalog = {"qdii_channel_comparison": [{"on_exchange_code": "159509 / 513800"}, {"on_exchange_code": "仅限场外"}]}
        a, b = funds.channels_view(catalog, [e, fund], {}, day)["qdii_channel_comparison"]
        self.assertIn("待核", a["on_exchange_premium_note"])
        self.assertNotIn("+36.88%", a["on_exchange_premium_note"])
        self.assertNotIn("-0.33%", a["on_exchange_premium_note"])
        self.assertAlmostEqual(funds.premium_observation(e, day)["premium_pct"], 36.88, places=2)
        self.assertAlmostEqual(funds.premium_observation(fund, day)["premium_pct"], -0.33, places=2)
        self.assertIn("不适用", b["on_exchange_premium_note"])
        shocks, meta = extract_us_etf_inventory_shocks(
            {"rows": [{"code": "159509", "day": day}]}, [e], {}, {}, False,
            cutoff=f"{day}T18:33:00+08:00",
        )
        self.assertIsNone(meta["159509"]["effective_premium_pct"])
        self.assertIsNone(meta["159509"]["nav"])
        self.assertEqual(shocks, {})
        self.assertIsNone(funds.premium_observation(e, "2026-12-03"))
        old = {"premium_note":"12/02 官收 100.0 元，对比 12/01 官净 99.0 元差幅 +1.01%；折溢价贴近平价"}
        self.assertNotIn("贴近平价", funds.fund_view(old,day)["premium_note"])
        self.assertIsNone(funds.premium_observation(old,day))

    def test_cash_income_units_and_lof_risks_survive_cross_day_migration(self):
        cash = {"code":"511990", "aum":"12/01 官方单位净值 0.2715 元。",
                "premium_note":"12/02 官收 100.000 元，对比 12/01 官净 0.2715 元差幅 +36732.41%。"}
        view = funds.fund_view(cash,"2026-12-02")
        self.assertNotIn("prior_nav_change_pct", view)
        self.assertNotIn("36732",view["premium_note"])
        self.assertIn("百份",view["aum"])
        self.assertEqual(view["income_reference"]["value"],0.2715)
        silver = {"code":"161226","premium_note":"12/02 官收 1.277 元，对比 12/01 官净 1.1501 元差幅 +11.03%；暂停申购且高溢价 +11.03%，叠深市 LOF 拟议退市规则风险。"}
        silver["yield_or_pe"] = "12/02 官收1.277，对照12/01单位净值1.1501元溢价扩至+11.03%"
        view = funds.fund_view(silver,"2026-12-02")
        self.assertEqual(view["yield_or_pe"],view["premium_note"])
        corrected = view["premium_note"]
        for term in ("暂停申购","提案","同刻参考净值与折溢价待核"):
            self.assertIn(term,corrected)
        self.assertNotIn("高溢价 +11.03%",corrected)
        silver["updated_at"] = "2026-12-02"
        html_inputs = funds.channels_view({"channels":[{"id":"commodity_etfs","products":[
            {"metric":"11:30 午收 1.260 元，较 12/01 官净 1.1501 元仍溢价 +9.56% 且暂停申购"},
            {"metric":"白银161226 溢价扩至 +11.03%（停申），豆粕溢价 +7.02%"}]}]},
            [funds.fund_view(silver,"2026-12-02")], {}, "2026-12-02")["channels"][0]["products"]
        self.assertIn("跨日差幅 +9.56%",html_inputs[0]["metric"])
        self.assertIn("暂停申购",html_inputs[0]["metric"])
        self.assertIn("跨日差幅 +11.03%",html_inputs[1]["metric"])
        self.assertIn("豆粕溢价 +7.02%",html_inputs[1]["metric"])
        india = dict(silver,code="164824",premium_note=silver["premium_note"].replace("暂停申购","转为折价"))
        corrected = funds.fund_view(india,"2026-12-02")["premium_note"]
        self.assertIn("提案",corrected)
        self.assertNotIn("暂停申购",corrected)

    def test_hk_and_fx_at_1500(self):
        days = ["2026-11-27","2026-11-30","2026-12-01","2026-12-02"]
        series = lambda prices: {"bars":[[day,1,1,1,p] for day,p in zip(days,prices)]}
        spec = dict(code="159687",channel="境内QDII",proxy_fx_mode="multi_sleeve",country_weights={"HK":1.0})
        core = {"idx_hkHSI": series([100,100,100,110]), "fx_USDCNY":series([7,7,7,8]),"fx_USDHKD":series([7.8]*4)}
        bars = series([10,10,10,10])["bars"]
        anchor = {"close":10,"close_date":days[-1],"nav_fallback":10,"nav_date":"2026-12-01",
                  "nav_anchor_source":"official_prior_nav_reference",
                  "latest_official_reference":{"day":"2026-12-01","value":10,"currency":"CNY","sources":["official"]}}
        normal = inav(spec, bars, core, anchor)
        changed = copy.deepcopy(core)
        changed["idx_hkHSI"]["bars"][-1][-1] = 180
        changed["fx_USDCNY"]["bars"][-1][-1] = 12
        self.assertEqual(inav(spec,bars,changed,anchor),normal)
        half = [{"date_cst":days[-1], "type":"half_day","markets_affected":["hk_stock"]}]
        self.assertAlmostEqual(inav(spec,bars,core,anchor,half)["scenario_inav"],11)
        holidays = [{"date_cst":days[-1], "type":"full_holiday","markets_affected":["hk_stock"]}]
        self.assertEqual(inav(spec,bars,core,anchor,holidays)["scenario_inav"],10)
        for hr, expected in (("14:59", 12), ("16:01", 10)):
            changed["idx_hkHSI"]["intraday_observations"] = [
                {"value":120, "observed_at":f"{days[-1]}T14:59:00+08:00",
                 "received_at":f"{days[-1]}T{hr}:00+08:00"}]
            computed = inav(spec,bars,changed,anchor)
            self.assertAlmostEqual(computed["scenario_inav"],expected)
            self.assertIsNone(computed["fair_inav"])

    def test_verified_zero_requires_observed_matching_nav(self):
        for symbol in ("VGK","VWO","IEMG","VXUS","VT","VWRA","SWDA"):
            spec = {"code":symbol,"channel":"offshore"}
            q = {"close":85.639999,"close_date":"2026-12-01","nav_date":"2026-12-01"}
            self.assertIsNone(inav(spec,[],{},q)["sync_premium_pct"])
            self.assertTrue(inav(spec,[],{},q)["nav_pending"])
            self.assertIsNone(inav(spec,[],{},dict(q,nav_live=q["close"]))["live_premium_pct"])
            confirmed = dict(q,nav_live=q["close"],price_receipts=["independent close"],nav_receipts=["manager NAV"])
            result = inav(spec,[],{},confirmed)
            self.assertEqual(result["live_premium_pct"],0.0)
            self.assertIsNone(result["sync_premium_pct"])

    def test_lot_minimum_and_health_deduction(self):
        vals = {"511360":114.238,"511880":101.023,"511180":11.345,"511380":12.233}
        c = {"catalog": [dict(id="etf_"+code,code=code,currency="CNY",latest_date="2026-12-02",
                              stale=False,latest_close=p) for code,p in vals.items()]}
        channels = {"channels":[{"id":"reverse_repo"},{"id":"convertible_bonds"},{"id":"tax_advantaged_accounts"}]}
        rows = funds.channels_view(channels,[],c,"2026-12-02")["channels"]
        for code,p in vals.items():
            self.assertIn(f"{p*100:,.2f}",rows[0 if code in ("511360","511880") else 1]["min_threshold"])
        missed = funds.channels_view(channels,[],{},"2026-12-02")
        self.assertIn("待核", missed["channels"][0]["min_threshold"])
        for income,months,value in (("salary",12,2400),("salary",0,0),("business",12,None)):
            self.assertEqual(funds.health_deduction(income=income,annual_premium=3000,eligible_months=months),value)


class RetainedEvidenceTests(unittest.TestCase):
    def test_hk_receipt_binds_day_value_and_original_time(self):
        lines = [" 1088 CHINA SHENHUA HKD 33.0 1.0 33.4 1,552"," 32.50 2.0 32.4"]
        raw = {"raw_lines":lines, "sha256":hashlib.sha256("\n".join(lines).encode()).hexdigest()}
        q = dict(code="01088.HK",date="2026-12-02",close=32.5,raw_quote=raw,received_at="2026-12-02T18:05:00+08:00")
        self.assertTrue(ah_dividends.official_hk_visible(q,"2026-12-02T18:33:00+08:00"))
        self.assertFalse(ah_dividends.official_hk_visible(q,"2026-12-02T16:33:00+08:00"))
        midday = dict(q, received_at="2026-12-02T15:00:00+08:00")
        self.assertFalse(ah_dividends.official_hk_visible(midday, "2026-12-02T18:33:00+08:00"))
        half = [{"date_cst":"2026-12-02","type":"half_day","markets_affected":["hk_stock"]}]
        self.assertTrue(ah_dividends.official_hk_visible(midday, "2026-12-02T18:33:00+08:00",half))
        self.assertFalse(ah_dividends.official_hk_visible(dict(q,close=33.0),"2026-12-02T18:33:00+08:00"))

    def test_retry_only_unavailable_issuers_preserves_window_and_sealed_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            edition = "2026-12-02_1800"
            day = edition[:10]
            now = datetime.fromisoformat(day+"T18:11:00+08:00")
            prev = {"edition":edition, "window_start":(now-disclosures.timedelta(days=1)).isoformat(),
                    "window_end":now.isoformat(), "captured_at":now.isoformat(),
                    "rows":[{"key":"a-share:600001","status":"checked","index_urls":["https://a"],"response_hashes":["a"*64],"documents":[]},
                            {"key":"us-stock:ABC","status":"unavailable","issue":"HTTP 403","documents":[]}]}
            folder = root/disclosures.DIR/edition
            folder.mkdir(parents=True)
            raw = disclosures.sec.encoded(prev)
            h = hashlib.sha256(raw).hexdigest()
            (folder/(h+".json")).write_bytes(raw)
            (folder/"latest.json").write_text(json.dumps({"sha256":h}))
            (root/"equity/state/deep_dossiers.json").write_text(json.dumps({"dossiers":{i["key"]:{} for i in prev["rows"]}}))
            seal=root/"equity/state/editorial_forecasts"/edition/"manuscripts.json"
            seal.parent.mkdir(parents=True)
            seal.write_text("{}")
            class Clock(datetime):
                @classmethod
                def now(cls, tz=None):
                    return now + disclosures.timedelta(minutes=2)

            with patch.object(disclosures,"datetime",Clock), \
                 patch.object(disclosures,"_stored_ciks",return_value={"ABC":1}), \
                 patch.object(disclosures._UsIndexes,"sec_document",return_value=b"ok"), \
                 patch.object(disclosures,"usa",return_value=(["https://sec"],["b"*64],[])) as retry, \
                 patch.object(disclosures,"shanghai",side_effect=AssertionError):
                replay=disclosures.capture(root,edition,retry_missing=True)
                self.assertEqual(replay["window_end"],prev["window_end"])
                self.assertEqual(replay["rows"][1]["status"],"checked")
                self.assertEqual(replay["previous_sha256"],h)
                self.assertEqual(retry.call_count,1)
                self.assertEqual(disclosures.read(folder),prev)
                self.assertEqual(disclosures.read(folder,"revision.json")["rows"][1]["response_hashes"],["b"*64])
                self.assertEqual((folder/(h+".json")).read_bytes(),raw)
