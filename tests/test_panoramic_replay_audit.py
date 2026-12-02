import importlib
from importlib.util import cache_from_source
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import panoramic_archive as archive, panoramic_replay_audit as audit
from scripts.state_transaction import state_read_lock


class PanoramicReplayAuditTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve()
        self.root = self.parent / "view"
        self.state = self.root / "equity/state"
        self.state.mkdir(parents=True)
        self.data = self.state / "price.csv"
        self.data.write_text("a,b")
        self.allowed = "equity/state/price.csv"
        self.outside = self.parent / "foreign-rate.csv"
        self.outside.write_text("outside")

    def test_declared_reads_and_actual_import_and_lock(self):
        def evaluate():
            self.assertTrue(sys.dont_write_bytecode)
            importlib.import_module("encodings.koi8_r")
            with state_read_lock(self.root):
                self.assertEqual(list(self.state.iterdir()), [self.data])
                return self.data.read_text()

        original = sys.dont_write_bytecode
        result, paths = archive.audited_model(self.root, evaluate, expected={self.allowed})
        self.assertEqual((result, paths), ("a,b", {self.allowed}))
        self.assertEqual(sys.dont_write_bytecode, original)
        with self.assertRaisesRegex(ValueError, "少于封存"):
            archive.audited_model(self.root, lambda: None, expected={self.allowed})

    def test_escaped_data_and_unbound_code_are_rejected_even_if_model_catches(self):
        trusted = Path(archive.__file__).resolve()
        undeclared = self.state / "same-folder.txt"
        undeclared.write_text("unsealed")
        linked = self.state / "linked.csv"
        linked.symlink_to(self.outside)
        for path in (self.outside, trusted, undeclared, linked):
            def evaluate():
                try:
                    path.read_text()
                except RuntimeError:
                    return 0
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "访问越界"):
                archive.audited_model(self.root, evaluate, expected={self.allowed, "equity/state/linked.csv"})

    def test_platform_pycache_is_allowed_only_for_trusted_source_modules(self):
        trusted = Path(archive.__file__).resolve()
        unknown = self.parent / "outside.py"
        with patch.object(sys, "pycache_prefix", str(self.parent / "compiler")):
            for source, expected in ((trusted, True), (unknown, False)):
                cache = Path(cache_from_source(str(source))).resolve()
                self.assertEqual(audit._python_import_file(cache), expected)
                if expected:
                    cache.parent.mkdir(parents=True)
                    cache.write_bytes(b"ordinary file read is outside the importer")
                    with self.assertRaisesRegex(ValueError, "访问越界"):
                        archive.audited_model(self.root, cache.read_bytes)

    def test_model_cannot_mutate_data_or_directory_or_attempt_network(self):
        new = self.root / "new"
        for action in (
            lambda: self.data.write_text("overwritten"),
            self.data.unlink,
            lambda: self.data.rename(new),
            new.mkdir,
            lambda: self.outside.chmod(0o777),
            lambda: sys.audit("socket.connect", None, None),
        ):
            with self.assertRaisesRegex(ValueError, "访问越界"):
                archive.audited_model(self.root, action)
        self.assertEqual(self.data.read_text(), "a,b")
        self.assertFalse(new.exists())
