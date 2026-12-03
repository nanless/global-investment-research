"""Scope file access auditing to an offline model calculation."""
from __future__ import annotations

import _imp
from importlib.util import source_from_cache
import os
from pathlib import Path
import sys
import sysconfig
from threading import RLock
from zoneinfo import TZPATH


CODE = Path(__file__).resolve().parent
PYTHON_ROOTS = tuple({Path(path).resolve() for name in ("stdlib", "platstdlib", "purelib", "platlib")
                      if (path := sysconfig.get_path(name))})
NATIVE_SUFFIXES = tuple(_imp.extension_suffixes())
IMPORT_MODULES = {"importlib._bootstrap_external", "_frozen_importlib_external", "zipimport"}
LOCK_MODULES = {"scripts.state_transaction", "state_transaction"}
TIME_ROOTS = {
    Path("/usr/share/zoneinfo").resolve(), Path("/usr/lib/zoneinfo").resolve(),
    Path("/usr/share/lib/zoneinfo").resolve(), Path("/etc/zoneinfo").resolve(),
    (Path(sys.prefix) / "share/zoneinfo").resolve(), (Path(sys.prefix) / "share/tzinfo").resolve(),
}
TIME_FILES = {"UTC", "Etc/UTC", "America/New_York", "Asia/Shanghai", "Asia/Hong_Kong",
              "Asia/Tokyo", "Asia/Seoul", "Asia/Taipei", "Asia/Kolkata", "Europe/London",
              "Europe/Paris", "Europe/Berlin", "Europe/Zurich"}
TIME_PATHS = {(Path(root) / zone).resolve() for root in TZPATH if Path(root).resolve() in TIME_ROOTS
              for zone in TIME_FILES}
WRITE_FLAGS = os.O_CREAT | os.O_TRUNC | os.O_APPEND | os.O_EXCL
PROHIBITED = {
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.fork", "os.forkpty",
    "ctypes.dlopen", "os.chdir", "os.fchdir", "os.remove", "os.rename", "os.rmdir", "os.mkdir",
    "os.chmod", "os.chown", "os.chflags", "os.link", "os.symlink", "os.truncate", "os.utime",
    "os.setxattr", "os.removexattr", "shutil.copyfile", "shutil.copymode", "shutil.copystat",
    "tempfile.mkstemp", "tempfile.mkdtemp",
}
_STATE = None
_SERIAL = RLock()


def _in_stack(names):
    frame = sys._getframe(1)
    while frame:
        if frame.f_globals.get("__name__") in names:
            return True
        frame = frame.f_back
    return False


def _code_root(path):
    return path.is_relative_to(CODE) or any(path.is_relative_to(root) for root in PYTHON_ROOTS)


def _python_import_file(path):
    if path.suffix not in {".py", ".pyc"}:
        return False
    if _code_root(path):
        return True
    cache = sys.pycache_prefix
    if path.suffix != ".pyc" or not cache or not path.is_relative_to(Path(cache).resolve()):
        return False
    try:
        source = Path(source_from_cache(str(path))).resolve()
    except (NotImplementedError, ValueError):
        return False
    return source.suffix == ".py" and _code_root(source)


class ReadScope:
    def __init__(self, root, storage, directory, is_data, expected, extra_listing):
        self.root = root
        self.storage = storage
        self.directory = directory
        self.is_data = is_data
        self.expected = expected
        self.extra_listing = extra_listing
        self.reads = set()
        self.denied = set()

    def reject(self, item):
        self.denied.add(str(item))
        raise RuntimeError(f"离线模型尝试访问声明范围以外的资料或修改状态 {item}")

    def data_directory(self, path):
        if not path.is_relative_to(self.root):
            return False
        rel = path.relative_to(self.root)
        if rel in self.extra_listing:
            return True
        if not rel.is_relative_to(self.directory):
            return False
        return self.expected is None or any(Path(name).is_relative_to(rel) for name in self.expected)

    def audit(self, event, args):
        if event in PROHIBITED or event.startswith("socket."):
            self.reject(event)
        if event == "import":
            filename = args[1]
            if filename:
                native = Path(filename).resolve()
                if not (_code_root(native) and str(native).endswith(NATIVE_SUFFIXES)):
                    self.reject(native)
            return
        if event not in {"open", "os.listdir", "os.scandir"}:
            return
        if event == "open":
            flags = args[2]
            if not isinstance(flags, int) or flags & WRITE_FLAGS or flags & os.O_ACCMODE != os.O_RDONLY:
                self.reject(f"{event}(write): {args[0]}")
        if not isinstance(args[0], (str, bytes, os.PathLike)):
            self.reject(f"{event}: unbound file descriptor")
        path = Path(os.path.abspath(os.fsdecode(args[0])))
        resolved = path.resolve()
        if event in {"os.listdir", "os.scandir"}:
            if (resolved == path and self.data_directory(path)) or (_code_root(resolved) and _in_stack(IMPORT_MODULES)):
                return
            self.reject(path)

        if (path == self.root / ".git" or path == self.storage and flags & os.O_DIRECTORY) and _in_stack(LOCK_MODULES):
            return
        if path.is_relative_to(self.root):
            relative = path.relative_to(self.root)
            if resolved == path and self.is_data(relative):
                name = relative.as_posix()
                if self.expected is not None and name not in self.expected:
                    self.reject(path)
                self.reads.add(name)
                return
        if (resolved in TIME_PATHS
                or (_in_stack(IMPORT_MODULES) and _python_import_file(resolved))):
            return
        self.reject(path)


def _dispatch(event, args):
    if _STATE is not None:
        _STATE.audit(event, args)


sys.addaudithook(_dispatch)


def audited_run(root, run, *, storage, directory, is_data, expected=None, extra_listing=()):
    """Run a synchronous calculation, preserving evidence of caught violations."""
    global _STATE
    scope = ReadScope(root, storage, directory, is_data, frozenset(expected) if expected is not None else None,
                      extra_listing)
    with _SERIAL:
        if _STATE is not None:
            _STATE.reject("嵌套模型审计")
        _STATE = scope
        bytecode = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            result = run()
        finally:
            sys.dont_write_bytecode = bytecode
            _STATE = None
            if scope.denied:
                raise ValueError("离线模型访问越界：" + ", ".join(sorted(scope.denied)))
    if scope.expected is not None and scope.reads != scope.expected:
        missing = scope.expected - scope.reads
        raise ValueError("离线模型实际读取少于封存清单：" + ", ".join(sorted(missing)))
    return result, frozenset(scope.reads)
