import unittest

from scripts.models_v2.commodity_state_engine import _visible_manufacturing_pmi


PUBLISHED = "2026-11-30T09:30:00+08:00"
RECEIVED = "2026-12-03T03:42:52.545036+08:00"
BEFORE = "2026-12-03T03:42:52.545035+08:00"
SOURCE = "https://www.stats.gov.cn/sj/zxfb/202611/t20261130_1965955.html"
TITLE = "2026年11月中国采购经理指数运行情况"
ORIGINAL = "3fd5a5b7d8e4f6772bf2ff9992e516728f093701c6c7525ad8b1b7ff6f46246b"


def release(**updates):
    return {
        "event_id": "manufacturing-pmi-2026-11",
        "revision": 1,
        "headline": "制造业景气",
        "summary": "生产指数为50.5%，11月制造业采购经理指数为49.4%。",
        "source_kind": "authority",
        "source_url": SOURCE,
        "original_sha256": ORIGINAL,
        "original_title": TITLE,
        "status": "confirmed",
        "affected_markets": ["gold"],
        "published_at": PUBLISHED,
        "received_at": RECEIVED,
        "indicator": "cn_manufacturing_pmi",
        "actual": {"value": 49.4, "unit": "index_points", "period": "2026-11"},
        **updates,
    }


class CommodityManufacturingPMITest(unittest.TestCase):
    def test_uses_structured_headline_only_when_received(self):
        calendar = {"event_records": [release()]}
        self.assertIsNone(_visible_manufacturing_pmi(calendar, BEFORE))
        self.assertEqual(_visible_manufacturing_pmi(calendar, RECEIVED), {
            "basis": "authority_record",
            "value": 49.4,
            "unit": "index_points",
            "period": "2026-11",
            "source_url": SOURCE,
            "original_sha256": ORIGINAL,
            "original_title": TITLE,
            "published_at": PUBLISHED,
            "received_at": RECEIVED,
        })

    def test_never_interprets_free_text_or_another_metric_as_headline_pmi(self):
        self.assertIsNone(_visible_manufacturing_pmi({"policy_briefs": [release()]}, RECEIVED))
        rejected = (
            release(actual=None),
            release(original_sha256=None),
            release(original_title=None),
            release(actual={**release()["actual"], "period": "2026-10", "value": 49.3}),
            release(actual={**release()["actual"], "period": "2023-01", "value": 50.5},
                    original_title="2023年1月中国采购经理指数运行情况"),
            release(source_kind="reporter"),
            release(source_url="https://stats.gov.cn.example/sj/zxfb/202611/t20261130_1965955.html"),
            release(source_url="https://www.stats.gov.cn/xw/tjxw/tzgg/202512/t20251224_1962137.html"),
            release(source_url=SOURCE.replace("20261130_", "20261129_")),
            release(source_url=SOURCE.replace("stats.gov.cn/", "stats.gov.cn:8443/")),
            release(source_url=SOURCE.replace("202611/t20261130_", "202609/t20260930_"),
                    published_at="2026-09-30T09:30:00+08:00",
                    original_title="2026年9月中国采购经理指数运行情况",
                    actual={**release()["actual"], "period": "2026-09"}),
            release(indicator="cn_manufacturing_production"),
            release(status="scheduled"),
            release(actual={**release()["actual"], "unit": "percent_change"}),
            release(actual={**release()["actual"], "period": "2026-12"}),
            release(actual={**release()["actual"], "received_at": "2026-12-03T03:42:52.545037+08:00"}),
        )
        for row in rejected:
            with self.subTest(row=row):
                self.assertIsNone(_visible_manufacturing_pmi({"event_records": [row]}, RECEIVED))

    def test_scheduled_exception_keeps_the_prior_observation_month(self):
        # This fixture uses the bulletin's real identity and a simulated receipt clock.
        original_release = release(
            original_title="2026年2月中国采购经理指数运行情况",
            original_sha256="4196acbb7655a13b10282f8069974b54338140cb8d4e9ace5abace9537613365",
            source_url="https://www.stats.gov.cn/sj/zxfbhjd/202603/t20260304_1962699.html",
            published_at="2026-03-04T09:30:00+08:00",
            received_at="2026-03-04T10:00:00+08:00",
            actual={"value": 49.0, "unit": "index_points", "period": "2026-02"},
        )
        result = _visible_manufacturing_pmi(
            {"event_records": [original_release]}, "2026-03-04T10:00:00+08:00",
        )
        self.assertEqual((result["period"], result["value"]), ("2026-02", 49.0))

    def test_visible_withdrawal_takes_precedence_over_old_measurement(self):
        calendar = {"event_records": [release(), release(
            revision=2, status="withdrawn", received_at="2026-12-03T03:42:53+08:00",
        )]}
        self.assertEqual(_visible_manufacturing_pmi(calendar, RECEIVED)["value"], 49.4)
        self.assertIsNone(_visible_manufacturing_pmi(calendar, "2026-12-03T03:42:53+08:00"))


if __name__ == "__main__":
    unittest.main()
