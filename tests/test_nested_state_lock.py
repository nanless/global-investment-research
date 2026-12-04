"""Nested local reads must preserve both outer exclusivity and crash recovery."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import unittest


class NestedStateLockTests(unittest.TestCase):
    def exercise(self, code):
        with TemporaryDirectory() as directory:
            program = """from scripts.state_transaction import state_read_lock, state_write_lock, JOURNAL_NAME
from pathlib import Path
from threading import Thread
import os
import sys
root = Path(sys.argv[1])
"""
            subprocess.run([sys.executable, "-B", "-c", program + textwrap.dedent(code), directory],
                           cwd=Path(__file__).resolve().parents[1], check=True, timeout=6)

    def test_writer_can_read_but_other_threads_and_processes_still_contend(self):
        self.exercise("""
            results = []
            def try_writer():
                try:
                    with state_write_lock(root, blocking=False):
                        return True
                except BlockingIOError:
                    return False
            with state_write_lock(root):
                with state_read_lock(root), state_read_lock(root):
                    contender = Thread(target=lambda: results.append(try_writer()))
                    contender.start()
                    contender.join(2)
                    assert results == [False]
                reader, writer = os.pipe()
                ready, signal = os.pipe()
                pid = os.fork()
                if pid == 0:
                    os.close(writer)
                    os.close(ready)
                    os.write(signal, b"1" if try_writer() else b"0")
                    os.close(signal)
                    os.read(reader, 1)
                    # No inherited outer descriptor may pin the parent's lock after its release.
                    os._exit(0 if try_writer() else 2)
                os.close(reader)
                os.close(signal)
                assert os.read(ready, 1) == b"0"
                os.close(ready)
            os.write(writer,b"1")
            os.close(writer)
            assert os.waitpid(pid,0)[1] == 0
            assert try_writer()
        """)

    def test_no_upgrade_no_nested_mutation_and_recovery_still_protects_readers(self):
        self.exercise("""
            for outer in (state_read_lock,state_write_lock):
                with outer(root):
                    with state_read_lock(root):
                        pass
                    try:
                        with state_write_lock(root, blocking=False):
                            pass
                    except RuntimeError:
                        pass
                    else:
                        raise AssertionError("nested write accepted")
            with state_write_lock(root):
                journal = root/JOURNAL_NAME
                journal.write_text("not a complete transaction")
                try:
                    with state_read_lock(root):
                        pass
                except RuntimeError:
                    pass
                else:
                    raise AssertionError("nested read admitted a partial transaction")
                journal.unlink()
            with state_write_lock(root):
                pass
        """)
