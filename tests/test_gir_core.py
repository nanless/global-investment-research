"""Unit tests for scripts/gir_core shared kernel package."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from scripts.gir_core import (
    CHANNEL_IDS,
    CHANNEL_ROLE_TIERS,
    canonical_bytes,
    cas_path,
    channel_role_tier,
    compress_json_gz,
    edition_window,
    parse_edition_id,
    parse_iso_aware,
    read_cas_json,
    safe_float,
    sha256_bytes,
    write_cas_json,
)


class GirCoreTests(unittest.TestCase):
    def test_canonical_json_and_safe_float(self) -> None:
        raw = canonical_bytes({"b": 1, "a": "中文"})
        self.assertEqual(raw, '{"a":"中文","b":1}\n'.encode("utf-8"))
        with self.assertRaises(ValueError):
            canonical_bytes({"x": float("nan")})
        self.assertEqual(safe_float("1,234.50"), 1234.5)
        self.assertIsNone(safe_float(True))
        self.assertIsNone(safe_float(float("inf")))

    def test_transparent_cas_json_gz_determinism_and_tamper_detection(self) -> None:
        payload = {"edition_id": "2026-12-01_0730", "rows": [{"k": i, "v": i * 1.25} for i in range(50)]}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            digest, gz_target, gz_bytes = write_cas_json(folder, payload, compress=True)
            # Determinism: compressing twice yields identical gzip bytes (mtime=0)
            self.assertEqual(gz_bytes, compress_json_gz(canonical_bytes(payload)))
            self.assertEqual(digest, sha256_bytes(canonical_bytes(payload)))
            self.assertLess(len(gz_bytes), len(canonical_bytes(payload)))

            gz_target.write_bytes(gz_bytes)
            self.assertEqual(cas_path(folder, digest), gz_target)
            self.assertEqual(read_cas_json(folder, digest), payload)

            # Tamper detection on compressed file
            tampered = compress_json_gz(canonical_bytes({**payload, "tampered": True}))
            gz_target.write_bytes(tampered)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                read_cas_json(folder, digest)

            # Backward compatibility with plain .json files
            gz_target.unlink()
            digest_raw, raw_target, raw_bytes = write_cas_json(folder, payload, compress=False)
            self.assertEqual(digest_raw, digest)
            raw_target.write_bytes(raw_bytes)
            self.assertEqual(read_cas_json(folder, digest), payload)

    def test_time_cst_and_taxonomy_invariants(self) -> None:
        day, slot, rev = parse_edition_id("2026-12-01_1800_r2")
        self.assertEqual((day.isoformat(), slot, rev), ("2026-12-01", 1800, 2))
        lo, hi = edition_window("2026-12-01_0730")
        self.assertEqual((hi - lo).total_seconds(), 6 * 3600 + 300)
        with self.assertRaises(ValueError):
            parse_iso_aware("2026-12-01T07:30:00")

        # 12 MECE channels strictly partitioned across the 4 role tiers
        self.assertEqual(len(CHANNEL_IDS), 12)
        self.assertEqual(set(CHANNEL_ROLE_TIERS), set(CHANNEL_IDS))
        self.assertEqual(channel_role_tier("qdii_mrf"), "global_cross_border")
        with self.assertRaises(KeyError):
            channel_role_tier("unknown_channel")


if __name__ == "__main__":
    unittest.main()
