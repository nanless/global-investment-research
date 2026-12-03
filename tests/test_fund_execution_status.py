from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import fund_execution_status as status


DAY = "2026-12-03"
HALT_URL = "https://etf.sse.com.cn/disclosure/ssenotice/c/c_20261201_10839634.shtml"
HALT = ("<p>根据国泰基金管理有限公司申请，本所于2026年12月1日盘中即时起至收市暂停"
        "纳斯达克100交易型开放式指数证券投资基金（证券代码：513100）交易业务。</p>").encode()


def pcf(switch):
    return ("<SSEPortfolioCompositionFile><FundInstrumentID>513800</FundInstrumentID>"
            "<TradingDay>20261203</TradingDay><PreTradingDay>20261202</PreTradingDay>"
            f"<CreationRedemptionSwitch>{switch}</CreationRedemptionSwitch>"
            "<CreationRedemptionUnit>400000</CreationRedemptionUnit><CreationLimit>10000000</CreationLimit>"
            "</SSEPortfolioCompositionFile>").encode()


class FundExecutionStatusTest(unittest.TestCase):
    def test_primary_permission_switch_preserves_buy_and_redemption_directions(self):
        received = "2026-12-03T20:00:00+08:00"
        for switch, (creation, redemption) in status.SWITCH.items():
            with self.subTest(switch=switch):
                record = status._verified_record(pcf(switch), code="513800", url=status.PCF + "513800",
                                                 received_at=received, kind=status.PRIMARY)
                self.assertIs(record["details"]["creation_allowed"], creation)
                self.assertIs(record["details"]["redemption_allowed"], redemption)
                self.assertNotIn("open_verified", record["details"])
        for payload in (pcf("3").replace(b"513800", b"513300"), pcf("9"),
                        pcf("1").replace(b"20261203", b"20261204"),
                        pcf("1").replace(b"10000000", b"0")):
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                status._verified_record(payload, code="513800", url=status.PCF + "513800",
                                        received_at=received, kind=status.PRIMARY)

    def test_capture_distinguishes_primary_from_the_late_secondary_halt(self):
        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return received.astimezone(tz)

        received = Clock.fromisoformat("2026-12-03T20:00:00.000001+08:00")
        with TemporaryDirectory() as folder:
            root, vault = Path(folder) / "repo", Path(folder) / "private"
            (root / ".git").mkdir(parents=True)
            response = Mock()
            response.status = 200
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.geturl.return_value = status.PCF + "513800"
            response.read.return_value = pcf("1")
            with patch.object(status, "urlopen", return_value=response), patch.object(status, "datetime", Clock):
                primary = status.capture(root, "513800", vault)
                response.geturl.return_value = HALT_URL
                response.read.return_value = HALT
                halted = status.capture(root, "513100", vault, notice_url=HALT_URL)
            self.assertEqual(status.verify_raw(primary, vault), primary)
            self.assertEqual(status.verify_raw(halted, vault), halted)
            self.assertTrue(status.resolve(root, "513800", received)[status.PRIMARY]["creation_allowed"])
            self.assertFalse(status.resolve(root, "513800", received)[status.SECONDARY]["open_verified"])
            self.assertEqual(status.resolve(root, "513100", received)[status.SECONDARY]["status"], "unknown")
            historical = status.resolve(root, "513100", received, session_day="2026-12-01")[status.SECONDARY]
            self.assertEqual(historical["status"], "suspension_recorded")
            self.assertIsNone(historical["effective_start_at"])
            self.assertEqual(historical["effective_start_basis"], "intraday_immediate")
            self.assertEqual(historical["effective_end_at"], "2026-12-01T15:00:00+08:00")
            self.assertEqual(status.resolve(root, "513100", received)[status.PRIMARY]["status"], "unknown")
            self.assertTrue(all(not p.name.endswith(".response") for p in root.rglob("*")))

            response.geturl.return_value = status.PCF + "513800"
            response.read.return_value = pcf("0")
            with patch.object(status, "urlopen", return_value=response), patch.object(status, "datetime", Clock):
                status.capture(root, "513800", vault)
            with self.assertRaisesRegex(ValueError, "状态相互矛盾"):
                status.resolve(root, "513800", received)

            halt_record = next((root / status.DIR / "sse" / "513100").glob("*/*.json"))
            halt_record.write_bytes(b"corrupted after capture")
            before = received - timedelta(microseconds=1)
            self.assertEqual(status.resolve(root, "513100", before, session_day="2026-12-01")[status.SECONDARY]["status"], "unknown")
            with self.assertRaisesRegex(ValueError, "收件摘要不符"):
                status.resolve(root, "513100", received, session_day="2026-12-01")

    def test_official_halt_must_match_the_exact_security_and_source(self):
        for code, url in (("513300", HALT_URL), ("513100", HALT_URL.replace("sse.com.cn", "sse.com.cn.invalid"))):
            with self.subTest(url=url), self.assertRaises(ValueError):
                status._verified_record(HALT, code=code, url=url, received_at="2026-12-03T20:00:00+08:00",
                                        kind=status.SECONDARY)
        ordered = HALT.decode().replace("盘中即时起至收市", "开市起至当日10：30").encode()
        record = status._verified_record(ordered, code="513100", url=HALT_URL,
                                         received_at="2026-12-03T20:00:00+08:00", kind=status.SECONDARY)
        self.assertIsNone(record["details"]["effective_start_at"])
        self.assertEqual(record["details"]["effective_start_basis"], "session_open_unspecified")
        self.assertEqual(record["details"]["effective_end_at"], "2026-12-01T10:30:00+08:00")
