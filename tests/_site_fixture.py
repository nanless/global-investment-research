"""Session-scoped shared read-only static site fixture for fast test execution.

When ``GIR_TEST_SITE_DIR`` points to a valid prebuilt site directory (for example
the single ``_site`` built once in CI before sharded test runs), read-only HTML
and manifest assertion tests reuse it at 0.0s build cost.

Otherwise ``get_shared_readonly_site()`` builds ``_site`` ONCE per Python test
process into an ``atexit``-cleaned temporary directory and caches it for every
read-only test in the same process.

Tests that mutate inputs, patch ``EQUITY_DIR``/``GOLD_DIR``, or write into an
output directory MUST continue creating their own isolated ``TemporaryDirectory``
and MUST NEVER write to the directory returned here.
"""

from __future__ import annotations

import atexit
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Keep a single canonical module instance whether imported as `tests._site_fixture` or `_site_fixture`.
sys.modules.setdefault("tests._site_fixture", sys.modules[__name__])
sys.modules.setdefault("_site_fixture", sys.modules[__name__])

ENV_SITE_DIR = "GIR_TEST_SITE_DIR"
ENV_SITE_LINTED = "GIR_TEST_SITE_LINTED"

_REQUIRED_MARKERS: tuple[str, ...] = (
    "index.html",
    "manifest.json",
    "charts.html",
    "etfs.html",
    "channels.html",
    "screener.html",
    "guide.html",
)

_LOCK = threading.Lock()
_CACHED_SITE_DIR: Path | None = None
_OWNED_TEMP_DIR: Path | None = None
_CACHED_LINT_RC: dict[Path, int] = {}
_ATEXIT_REGISTERED = False


def _is_valid_prebuilt_site(candidate: Path) -> bool:
    if not candidate.is_dir():
        return False
    return all((candidate / marker).is_file() for marker in _REQUIRED_MARKERS)


def _env_prebuilt_site() -> Path | None:
    raw = os.environ.get(ENV_SITE_DIR, "").strip()
    if not raw:
        return None
    candidate = Path(raw).expanduser().resolve()
    return candidate if _is_valid_prebuilt_site(candidate) else None


def _cleanup_owned_temp_dir() -> None:
    global _OWNED_TEMP_DIR
    owned = _OWNED_TEMP_DIR
    _OWNED_TEMP_DIR = None
    if owned is not None:
        shutil.rmtree(owned, ignore_errors=True)


def get_prebuilt_site_if_available() -> Path | None:
    """Return the prebuilt or already-cached read-only site dir without triggering a build."""
    env_dir = _env_prebuilt_site()
    if env_dir is not None:
        return env_dir
    with _LOCK:
        if _CACHED_SITE_DIR is not None and _is_valid_prebuilt_site(_CACHED_SITE_DIR):
            return _CACHED_SITE_DIR
    return None


def get_shared_readonly_site() -> Path:
    """Return a shared read-only built site directory.

    - If ``GIR_TEST_SITE_DIR`` points to a valid prebuilt site, returns it immediately (0.0s).
    - Otherwise builds the live site ONCE per Python process into an ``atexit``-cleaned
      temporary directory and returns the cached path on subsequent calls.
    """
    global _CACHED_SITE_DIR, _OWNED_TEMP_DIR, _ATEXIT_REGISTERED

    env_dir = _env_prebuilt_site()
    if env_dir is not None:
        return env_dir

    with _LOCK:
        env_dir = _env_prebuilt_site()
        if env_dir is not None:
            return env_dir
        if _CACHED_SITE_DIR is not None and _is_valid_prebuilt_site(_CACHED_SITE_DIR):
            return _CACHED_SITE_DIR

        from scripts import build_site

        tmp_root = Path(tempfile.mkdtemp(prefix="gir_shared_readonly_site_")).resolve()
        out_dir = tmp_root / "site"
        try:
            build_site.build_site(out_dir)
        except BaseException:
            shutil.rmtree(tmp_root, ignore_errors=True)
            raise

        _OWNED_TEMP_DIR = tmp_root
        _CACHED_SITE_DIR = out_dir.resolve()
        if not _ATEXIT_REGISTERED:
            atexit.register(_cleanup_owned_temp_dir)
            _ATEXIT_REGISTERED = True
        return _CACHED_SITE_DIR


def verify_shared_site_strict_lint(site_dir: Path | None = None) -> int:
    """Run ``lint_site --strict`` at most once per process for a read-only site directory.

    When ``GIR_TEST_SITE_DIR`` matches ``site_dir`` AND ``GIR_TEST_SITE_LINTED=1`` was set
    by CI immediately after ``scripts/lint_site.py _site --strict`` passed, returns ``0``
    without redundantly re-linting the identical immutable directory.
    """
    target = (site_dir if site_dir is not None else get_shared_readonly_site()).resolve()
    env_dir = _env_prebuilt_site()
    if (
        env_dir is not None
        and target == env_dir
        and os.environ.get(ENV_SITE_LINTED, "").strip().lower() in {"1", "true", "yes"}
    ):
        return 0

    with _LOCK:
        cached = _CACHED_LINT_RC.get(target)
        if cached is not None:
            return cached
        from scripts import lint_site

        rc = int(lint_site.main([str(target), "--strict"]))
        _CACHED_LINT_RC[target] = rc
        return rc


def reset_shared_site_cache() -> None:
    """Clear in-process caches and clean any fixture-owned temp dir (for unit tests)."""
    global _CACHED_SITE_DIR
    with _LOCK:
        _CACHED_SITE_DIR = None
        _CACHED_LINT_RC.clear()
        _cleanup_owned_temp_dir()


def strict_reader_fixture() -> tuple[Path, dict, int]:
    """One isolated reader build and strict lint per test process, for read-only assertions."""
    from scripts import build_site, lint_site
    with _READER_LOCK:
        global _READER_FIXTURE
        if _READER_FIXTURE is None:
            base = Path(tempfile.mkdtemp(prefix="gir-reader-tests-"))
            atexit.register(shutil.rmtree, base, ignore_errors=True)
            site = base / "reader"
            summary = build_site.build_site(site, profile="reader")
            rc = lint_site.main([str(site), "--strict", "--profile", "reader"])
            _READER_FIXTURE = site, summary, rc
        site, summary, rc = _READER_FIXTURE
        return site, dict(summary), rc


_READER_LOCK = threading.Lock()
_READER_FIXTURE: tuple[Path, dict, int] | None = None
