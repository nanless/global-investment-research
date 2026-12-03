from hashlib import sha256
import unittest

from scripts.gir_core.news_materials import binding_sha256, encode_material
from scripts.models_v2.commodity_state_engine import _visible_manufacturing_pmi


PUBLISHED = "2026-11-30T09:30:00+08:00"
RECEIVED = "2026-12-03T03:42:52.545036+08:00"
VERIFIED = "2026-12-03T03:43:00+08:00"
BEFORE = "2026-12-03T03:42:59.999999+08:00"
SOURCE = "https://www.stats.gov.cn/sj/zxfb/202611/t20261130_1965955.html"
TITLE = "2026年11月中国采购经理指数运行情况"
HEADING = "一、中国制造业采购经理指数运行情况"
SENTENCE = "11 月份,制造业采购经理指数( PMI )为 49.4% ,比上月上升 0.1 个百分点。"


def release(**updates):
    return {
        "event_id": "manufacturing-pmi-2026-11", "revision": 1,
        "headline": HEADING, "summary": SENTENCE,
        "source_kind": "authority", "source_url": SOURCE,
        "status": "confirmed", "affected_markets": ["gold"],
        "published_at": PUBLISHED, "received_at": RECEIVED,
        "indicator": "cn_manufacturing_pmi", **updates,
    }


def bind(record, *, title=TITLE, verified_at=VERIFIED):
    raw = (f'<html><head><title>{title} - 国家统计局</title></head>'
           f'<body><h1>{record["headline"]}</h1><p>{record["summary"]}</p>'
           '<p>生产指数为 50.5%。</p><p>新订单指数为 49.4%。</p></body></html>').encode()
    source_digest = sha256(raw).hexdigest()
    path, packet = encode_material(raw, {"url": record["source_url"], "received_at": record["received_at"],
                                        "source_sha256": source_digest, "byte_length": len(raw)}, media="html")
    material = {"schema_version": 1, "verified_at": verified_at,
                "documents": [{"role": "primary", "receipt_sha256": path.stem, "quote": record["summary"]}]}
    material["binding_sha256"] = binding_sha256(record, material)
    return {**record, "material": material}, path, packet, source_digest


class CommodityManufacturingPMITest(unittest.TestCase):
    def test_only_verified_exact_bytes_produce_the_headline_level(self):
        record, path, packet, digest = bind(release())
        calendar = {"event_records": [record]}
        reader = {path: packet}.__getitem__
        self.assertIsNone(_visible_manufacturing_pmi(calendar, BEFORE, material_reader=reader))
        self.assertIsNone(_visible_manufacturing_pmi(calendar, VERIFIED))
        self.assertEqual(_visible_manufacturing_pmi(calendar, VERIFIED, material_reader=reader), {
            "basis": "authority_record", "value": 49.4, "unit": "index_points", "period": "2026-11",
            "source_url": SOURCE, "original_sha256": digest, "original_title": TITLE,
            "published_at": PUBLISHED, "received_at": RECEIVED, "verified_at": VERIFIED,
            "primary_receipt_sha256": path.stem,
        })
        self.assertIsNone(_visible_manufacturing_pmi(calendar, VERIFIED, material_reader=lambda _: packet + b"x"))

    def test_excludes_headlines_and_wrong_issuer_title_month_or_measure(self):
        reader = {}.__getitem__
        self.assertIsNone(_visible_manufacturing_pmi({"policy_briefs": [release()]}, VERIFIED, material_reader=reader))
        fabricated = release(original_sha256="a" * 64, actual={"value": 99, "unit": "index_points", "period": "2026-11"})
        self.assertIsNone(_visible_manufacturing_pmi({"event_records": [fabricated]}, VERIFIED, material_reader=reader))
        bad_rows = (
            (release(source_kind="reporter"), TITLE),
            (release(source_url="https://stats.gov.cn.example/sj/zxfb/202611/t20261130_1965955.html"), TITLE),
            (release(source_url="https://www.stats.gov.cn/xw/tjxw/tzgg/202512/t20251224_1962137.html"), TITLE),
            (release(source_url=SOURCE.replace("20261130_", "20261129_")), TITLE),
            (release(source_url=SOURCE.replace("stats.gov.cn/", "stats.gov.cn:8443/")), TITLE),
            (release(), "2026年10月中国采购经理指数运行情况"),
            (release(indicator="cn_manufacturing_production"), TITLE),
            (release(status="scheduled"), TITLE),
            (release(summary="11月份，制造业生产指数为50.5%。"), TITLE),
        )
        for row, title in bad_rows:
            with self.subTest(row=row, title=title):
                if ":8443" in row["source_url"] or "gov.cn.example" in row["source_url"]:
                    with self.assertRaises(ValueError):
                        bind(row, title=title)
                    continue
                record, path, packet, _ = bind(row, title=title)
                self.assertIsNone(_visible_manufacturing_pmi({"event_records": [record]}, VERIFIED,
                                                            material_reader={path: packet}.__getitem__))

    def test_release_can_have_prior_observation_month_and_expires_from_use(self):
        feb = release(source_url="https://www.stats.gov.cn/sj/zxfbhjd/202603/t20260304_1962699.html",
                      published_at="2026-03-04T09:30:00+08:00", received_at="2026-03-04T10:00:00+08:00",
                      summary="2 月份,制造业采购经理指数( PMI )为 49.0% ,比上月下降 0.3 个百分点。")
        cutoff = "2026-03-04T10:00:00+08:00"
        record, path, packet, _ = bind(feb, title="2026年2月中国采购经理指数运行情况", verified_at=cutoff)
        calendar = {"event_records": [record]}
        reader = {path: packet}.__getitem__
        result = _visible_manufacturing_pmi(calendar, cutoff, material_reader=reader)
        self.assertEqual((result["period"], result["value"]), ("2026-02", 49.0))
        self.assertIsNone(_visible_manufacturing_pmi(calendar, "2026-06-30T10:00:00+08:00", material_reader=reader))

    def test_verified_withdrawal_suppresses_the_previous_level(self):
        old, old_path, old_packet, _ = bind(release())
        withdrawal = f"撤回原公告{HEADING}，后续发布修订数据。"
        now = "2026-12-04T05:00:00+08:00"
        new, new_path, new_packet, _ = bind(release(
            revision=2, status="withdrawn", published_at="2026-12-04T04:00:00+08:00",
            received_at=now, summary=withdrawal,
            amends={"revision": 1, "reference": HEADING, "quote": withdrawal},
        ), verified_at=now)
        calendar = {"event_records": [old, new]}
        reader = {old_path: old_packet, new_path: new_packet}.__getitem__
        self.assertEqual(_visible_manufacturing_pmi(calendar, VERIFIED, material_reader=reader)["value"], 49.4)
        self.assertIsNone(_visible_manufacturing_pmi(calendar, now, material_reader=reader))


if __name__ == "__main__":
    unittest.main()
