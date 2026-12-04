from base64 import b64encode
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import ah_dividends, ah_quote_evidence, build_site, equity_valuation_check
from scripts.providers.http import FetchReceipt


DAY = "2026-12-02"
AFTER_CLOSE = "2026-12-02T18:10:00+08:00"
STATE_CUTOFF = "2026-12-02T18:33:00+08:00"
P1 = "  1088 CHINA SHENHUA    HKD   39.88    39.04    39.82           39,222,212"
P2 = "                              39.00    39.00    39.00        1,546,609,499"
P3 = "</font></pre><pre><font size='1'>  1816 CGN POWER        HKD    3.465    3.415    3.47           38,422,953"
P4 = "                               3.41     3.41     3.38          130,785,444"
CODES = ["01088.HK", "01816.HK", "01888.HK"]


def raw_source(*rows, date_header="02 DEC 2026"):
    return ("<html><body>DATE: " + date_header + " (WEDNESDAY)\nDAILY QUOTATIONS\n"
            '<a name = "quotations">QUOTATIONS</a>\n' + "\n".join(rows)
            + '\n<a name = "sales_all">SALES RECORDS FOR ALL STOCKS</a>\n'
            + "\n".join(("  1888 NOT A STOCK ROW HKD 1.0 1.0 1.0 200", "    1.0 1.0 1.0 200"))
            + "</body></html>").encode()


def packet(raw, received_at=AFTER_CLOSE, day=DAY):
    receipt = FetchReceipt(ah_quote_evidence.official_url(day), received_at, sha256(raw).hexdigest(), len(raw))
    return ah_quote_evidence.parsed_receipt(raw, receipt, day, CODES)


class AHPairOfficialReceiptsTests(unittest.TestCase):
    def test_mainland_valuation_uses_the_timed_close_and_rejects_untimed_exchange_rewrite(self):
        raw = raw_source(P1, P2)
        fields = ["0"] * 31
        fields[2], fields[3], fields[30] = "601088", "39.33", "20261202150000"
        line = f'v_sh601088="{"~".join(fields)}";'
        fingerprint = sha256(line.encode()).hexdigest()
        proof = {"quote_line": line, "received_at": AFTER_CLOSE, "response_sha256": fingerprint,
                 "request_url": "https://qt.gtimg.cn/q=sh601088", "line_sha256": fingerprint}
        stock = {"market": "a-share", "code": "601088", "close_receipt": proof}
        snapshot = {"captured_at": AFTER_CLOSE, "goals": {"a-share": DAY}, "securities": [stock],
                    "ah_hk_closes": packet(raw),
                    "tencent_cash_responses_b64": {fingerprint: b64encode(line.encode()).decode("ascii")}}
        source = ("https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_CP_GPJCTPZ_GPLB_CJGK_MRGK_C"
                  "&SEC_CODE=601088&TX_DATE=20261202")
        row = {"name": "中国神华", "a": "601088", "h": "01088.HK", "exchange_closes": {
            "a": {"code": "601088", "currency": "CNY", "date": DAY, "close": 888, "source_url": source}}}
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            with patch.object(build_site, "REPO_ROOT", root), patch.object(
                equity_valuation_check, "read_snapshot", return_value=snapshot,
            ), patch.object(equity_valuation_check, "select_snapshot", return_value=(None, snapshot)):
                def market_row():
                    return build_site._build_ah_matrix_payload([row], [], fx_date=DAY, as_of_date=DAY,
                        as_of_cst=STATE_CUTOFF, hkd_cny_mid=0.85, edition_id="2026-12-02_1800")[0]

                observed = market_row()
                self.assertEqual(observed["a_price"], "39.33 元")
                self.assertEqual(observed["a_quote_received_at"], AFTER_CLOSE)
                self.assertIsNotNone(observed["ah_premium_pct"])
                proof["quote_line"] = line.replace("39.33", "888")
                proof["line_sha256"] = sha256(proof["quote_line"].encode()).hexdigest()
                self.assertIsNone(market_row()["ah_premium_pct"])
                proof["quote_line"] = line
                proof["line_sha256"] = fingerprint
                proof["received_at"] = "2026-12-02T18:33:00.000001+08:00"
                self.assertEqual(market_row()["a_price"], "—")

    def test_accepts_section_date_and_pagination_and_keeps_the_missing_denominator(self):
        raw = raw_source(P1, P2, P3, P4)
        doc = packet(raw)
        self.assertEqual(doc["rows"]["01816.HK"]["raw_quote"]["original_lines"], [P3, P4])
        self.assertEqual(doc["rows"]["01816.HK"]["close"], 3.41)
        self.assertIsNone(doc["rows"]["01888.HK"])
        self.assertEqual(len(ah_quote_evidence.visible_quotes(doc, DAY, STATE_CUTOFF, [])), 2)
        for content in (raw_source(P1, P2, date_header="01 DEC 2026"), raw.split(b"sales_all", 1)[0]):
            with self.assertRaises(ValueError):
                packet(content)

    def test_late_or_conflicting_evidence_stays_out_of_the_quote(self):
        late = packet(raw_source(P1, P2), "2026-12-03T01:02:30+08:00")
        self.assertEqual(ah_quote_evidence.visible_quotes(late, DAY, STATE_CUTOFF, []), {})
        self.assertEqual(ah_quote_evidence.visible_quotes(late, DAY, "2026-12-03T01:03:00+08:00", [])["01088.HK"]["latest_close"], 39)
        duplicate = packet(raw_source(P1, P2, P1, P2.replace("39.00", "38.00")))
        self.assertIsNone(duplicate["rows"]["01088.HK"])
        premature = packet(raw_source(P1, P2), "2026-12-02T11:30:00+08:00")
        self.assertEqual(ah_quote_evidence.visible_quotes(premature, DAY, STATE_CUTOFF, []), {})
        holiday = [{"markets_affected": ["hk_stock"], "date_cst": DAY, "type": "full_holiday"}]
        self.assertEqual(ah_quote_evidence.visible_quotes(packet(raw_source(P1, P2)), DAY, STATE_CUTOFF, holiday), {})
        malformed = packet(raw_source(P1, P2))
        malformed["rows"]["01088.HK"]["close"] = 88
        self.assertEqual(ah_quote_evidence.visible_quotes(malformed, DAY, STATE_CUTOFF, []), {})

    def test_retained_receipt_is_read_from_snapshot_and_drives_normal_matrix(self):
        raw = raw_source(P1, P2)
        snap = {"ah_hk_closes": packet(raw)}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / equity_valuation_check.DIR
            folder.mkdir(parents=True)
            body = equity_valuation_check.encoded(snap)
            digest = sha256(body).hexdigest()
            (folder / f"{digest}.json").write_bytes(body)
            (folder / "latest.json").write_text(json.dumps({"sha256": digest}))
            with patch.object(build_site, "REPO_ROOT", root):
                row, = build_site._build_ah_matrix_payload(
                    [{"name": "中国神华", "a": "601088", "h": "01088.HK"}], [],
                    fx_date=DAY, as_of_date=DAY, as_of_cst=STATE_CUTOFF, hkd_cny_mid=0.85,
                    edition_id="2026-12-02_1800",
                )
                self.assertEqual((row["h_price"], row["h_quote_received_at"], row["h_quote_provider"]),
                                 ("39 港元", AFTER_CLOSE, "exchange"))
                self.assertEqual(row["h_quote_url"], ah_quote_evidence.official_url(DAY))
            self.assertEqual(ah_dividends.visible_hk_official_quotes(root, date(2026, 12, 1).isoformat(), STATE_CUTOFF, []), {})
            (folder / f"{digest}.json").write_text("{}")
            self.assertEqual(ah_dividends.visible_hk_official_quotes(root, DAY, STATE_CUTOFF, []), {})
