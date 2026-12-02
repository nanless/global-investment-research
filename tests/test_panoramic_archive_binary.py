from datetime import datetime, timezone
import gzip
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import panoramic_archive as archives


class PanoramicArchiveBinaryTest(unittest.TestCase):
    def test_named_gzip_source_retains_the_read_bytes_and_hash_checks(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            now = datetime.now(timezone.utc)
            closure = archives.Closure(root, now, "test")
            content = b'{"value": 2}'
            name = sha256(content).hexdigest() + ".json.gz"
            source = root / name
            packed = gzip.compress(content, mtime=1700000000)
            source.write_bytes(packed)
            self.assertEqual(closure.source_file(source), {"value": 2})
            self.assertEqual(closure.files[name], packed)
            source.write_bytes(gzip.compress(b'{"value": 3}', mtime=1700000000))
            with self.assertRaisesRegex(ValueError, "CAS SHA-256 mismatch"):
                closure.source_file(source)

    def test_binary_provider_payload_is_preserved_and_symlink_is_rejected(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            closure = archives.Closure(root, datetime.now(timezone.utc), "test")
            raw = gzip.compress(b"Date,10 Yr\n", mtime=1700000000)
            path = root / "instrument.gz"
            path.write_bytes(raw)
            self.assertEqual(closure.bytes(path), raw)
            link = root / "alias.gz"
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                closure.bytes(link)
