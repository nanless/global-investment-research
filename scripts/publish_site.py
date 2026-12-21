#!/usr/bin/env python3
"""Validate, commit, and push the pure-web research portal for GitHub Pages."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import errno
import fcntl
from hashlib import sha256
import importlib.util
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar

if __package__:
    from . import edition_research, edition_run, pages_release
    from .gir_core.gold_authorization import GOLD_ACTIVE_TIERS, GOLD_HALT_TIER
    from .gir_core.time_cst import EDITION_REVISION_PATTERN
    from .state_transaction import state_read_lock, state_write_lock
else:
    import edition_research
    import edition_run
    import pages_release
    from gir_core.gold_authorization import GOLD_ACTIVE_TIERS, GOLD_HALT_TIER
    from gir_core.time_cst import EDITION_REVISION_PATTERN
    from state_transaction import state_read_lock, state_write_lock

REPO_ROOT = Path(__file__).resolve().parent.parent
SITE_DIR = REPO_ROOT / "_site"
AUTOMATED_STAGE_PATHS = ("gold", "equity")
CANONICAL_STAGE_PATHS = (
    "AGENTS.md", ".agents", "automations", "gold", "equity",
    "scripts", "tests", "README.md", ".gitignore", ".github",
)
FORBIDDEN_STAGE_SUFFIXES = (".pdf", ".docx", ".artifacts.json")
FORBIDDEN_STAGE_FILENAMES = (
    "_edition_patch.json",
    "_ledger_patch.json",
    "_rsi_patch.json",
    "_audit_patch.json",
    "_rollover_patch.json",
    "_archive_patch.json",
)
TRANSIENT_PATCH_FILES = (
    "equity/state/_edition_patch.json",
    "gold/daily/_ledger_patch.json",
    "gold/daily/_rsi_patch.json",
    "equity/state/_rsi_patch.json",
    "equity/state/_audit_patch.json",
    "equity/state/_rollover_patch.json",
    "gold/daily/_archive_patch.json",
)
STALE_QUOTE_WARN_MINUTES = 45
EXTENDED_EQUITY_STATE_FILES = (
    "equity/state/multi_asset_channels.json",
    "equity/state/etf_universe.json",
    "equity/state/deep_dossiers.json",
    "equity/state/policy_calendar.json",
)
GOLD_MASTER = "黄金跨世纪周期与2026-2030终审研究报告"
CST = timezone(timedelta(hours=8))
GOLD_DAILY_RE = re.compile(rf"^(\d{{4}}-\d{{2}}-\d{{2}})_(\d{{4}})_.*黄金深度研报{EDITION_REVISION_PATTERN}\.md$")
_T = TypeVar("_T")
_TRANSIENT_NET_RE = re.compile(
    r"HTTP 50[0234]|timeout|timed out|connection reset|TLS|EOF|Could not resolve",
    re.IGNORECASE,
)
_NON_FAST_FORWARD_RE = re.compile(
    r"non-fast-forward|fetch first|tip of your current branch is behind|remote contains work that you do not have",
    re.IGNORECASE,
)


class _NonFastForwardError(RuntimeError):
    """Deterministic remote non-fast-forward rejection where the commit never landed."""


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    # Run in the explicitly selected checkout and GitHub repository.
    for key in (
        "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
        "GITHUB_TOKEN", "GH_TOKEN", "GH_REPO",
    ):
        env.pop(key, None)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_SSH_COMMAND"] = (
        "ssh -o BatchMode=yes -o ConnectTimeout=20 "
        "-o ServerAliveInterval=15 -o ServerAliveCountMax=3"
    )
    candidates = (
        str(Path(sys.executable).resolve().parent),
        str(Path.home() / "miniforge3" / "bin"),
        "/opt/homebrew/bin",
        "/usr/local/bin",
    )
    preferred = [p for p in dict.fromkeys(candidates) if os.path.isdir(p)]
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p and p not in preferred]
    env["PATH"] = os.pathsep.join(preferred + existing)
    return env


def _run(
    cmd: list[str], env: dict[str, str], *, cwd: Path | None = None, timeout: int = 240
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd, cwd=cwd or REPO_ROOT, env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
    )


def _checked(result: subprocess.CompletedProcess[str], operation: str) -> str:
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{operation} failed ({result.returncode}): {detail}")
    return result.stdout


def _is_transient_error(exc: BaseException) -> bool:
    return isinstance(exc, subprocess.TimeoutExpired) or (
        isinstance(exc, RuntimeError) and bool(_TRANSIENT_NET_RE.search(str(exc)))
    )


def _is_non_fast_forward_error(exc: BaseException) -> bool:
    return isinstance(exc, RuntimeError) and bool(_NON_FAST_FORWARD_RE.search(str(exc)))


def _retry_transient(fn: Callable[[], _T], *, label: str, attempts: int = 3) -> _T:
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            if attempt >= attempts or not _is_transient_error(exc):
                raise
            delay = 2 ** attempt  # 2s, 4s backoff
            print(
                f"[retry] {label} failed transiently ({attempt}/{attempts}): {exc}; retrying in {delay}s",
                file=sys.stderr,
            )
            time.sleep(delay)
    raise RuntimeError(f"{label} failed after {attempts} attempts")


def _git(env: dict[str, str], *args: str) -> str:
    return _checked(_run(["git", *args], env), f"git {args[0]}")


@contextlib.contextmanager
def _publish_lock(common_git_dir: Path) -> Iterator[None]:
    lock_path = common_git_dir / "publish_site.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


DEFAULT_SITE_PROFILE = "reader"


def _build_and_lint(
    root: Path, output: Path, env: dict[str, str], *, profile: str | None = None,
) -> None:
    effective_profile = profile or DEFAULT_SITE_PROFILE
    for script, args in (
        ("build_site.py", ["--out", str(output), "--profile", effective_profile]),
        ("lint_site.py", [str(output), "--strict", "--profile", effective_profile]),
    ):
        result = _run([sys.executable, "-B", str(root / "scripts" / script), *args], env, cwd=root)
        print(_checked(result, script), end="")
    # Preflight tests the engine; the built revision repeats all six checks on
    # the rendered reports. Missing evidence here cannot fall back to preflight.
    if (root / "scripts/models_v2/promotion_gate.py").is_file():
        mod, _ = _load_promotion_modules(root)
        try:
            manifest = json.loads((output / "manifest.json").read_bytes())
            edition = json.loads((root / "equity/state/market_state.json").read_bytes())["edition_id"]
        except (OSError, ValueError, KeyError) as exc:
            raise RuntimeError("Promotion Gate violation: missing build evidence") from exc
        if not isinstance(manifest, dict) or manifest.get("edition_id") != edition or manifest.get("site_profile") != effective_profile:
            raise RuntimeError("Promotion Gate violation: edition or profile mismatch")
        status = manifest.get("promotion_gate_status") or {}
        if not isinstance(status, dict):
            raise RuntimeError("Promotion Gate violation: invalid status")
        proofs = status.get("evidence_sha256") or {}
        if (not isinstance(proofs, dict) or set(proofs) != set(mod.TRACK_IDS)
                or status.get("tracks_audited") != len(mod.TRACK_IDS)
                or status.get("total_tracks") != len(mod.TRACK_IDS)
                or status.get("tampered_tracks") != []
                or not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in proofs.values())):
            raise RuntimeError("Promotion Gate violation: incomplete reader evidence")


def _check_no_transient_patch_files(root: Path) -> None:
    present = [rel for rel in TRANSIENT_PATCH_FILES if (root / rel).exists()]
    if present:
        raise RuntimeError(
            "Transient patch file(s) exist in working tree; apply or remove them before publishing: "
            + ", ".join(present)
        )


def _parse_gold_as_of(gold: dict) -> datetime | None:
    raw = gold.get("as_of_short")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=CST)
    except ValueError:
        return None


def _parse_equity_as_of(equity: dict) -> datetime | None:
    raw = equity.get("as_of_cst")
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        return dt.astimezone(CST) if dt.tzinfo is not None else dt.replace(tzinfo=CST)
    except ValueError:
        return None


def _warn_stale_as_of(
    gold: dict,
    equity: dict,
    *,
    now: datetime | None = None,
    max_age_minutes: int = STALE_QUOTE_WARN_MINUTES,
) -> list[str]:
    now_cst = (now or datetime.now(CST)).astimezone(CST)
    threshold = timedelta(minutes=max_age_minutes)
    warnings: list[str] = []

    gold_dt = _parse_gold_as_of(gold)
    if gold_dt is not None and (now_cst - gold_dt) > threshold:
        age_min = int((now_cst - gold_dt).total_seconds() // 60)
        warnings.append(
            f"[WARN] Gold snapshot as_of_short ({gold.get('as_of_short')}) is {age_min}m old "
            f"(>{max_age_minutes}m) at publish time."
        )

    equity_dt = _parse_equity_as_of(equity)
    if equity_dt is not None and (now_cst - equity_dt) > threshold:
        age_min = int((now_cst - equity_dt).total_seconds() // 60)
        warnings.append(
            f"[WARN] Equity market_state as_of_cst ({equity.get('as_of_cst')}) is {age_min}m old "
            f"(>{max_age_minutes}m) at publish time."
        )

    for msg in warnings:
        print(msg, file=sys.stderr)
    return warnings


PROMOTION_GATE_CANONICAL_IDS: tuple[str, ...] = (
    "G1_pit_canary",
    "G2_effective_sample_and_regimes",
    "G3_calibration_and_scoring",
    "G4_skill_and_multiple_testing",
    "G5_net_economic_feasibility",
    "G6_stress_and_perturbation_stability",
)
PROMOTION_GATE_SPEC_IDS: tuple[str, ...] = (
    "g1_sample_power",
    "g2_dm_significance",
    "g3_fdr_control",
    "g4_dsr_haircut",
    "g5_net_cost_positive",
    "g6_regime_stability",
)
_PROMOTION_VERDICT_KEYS: frozenset[str] = frozenset({
    "promoted",
    "directional_signal_authorized",
    "direction_mode",
    "tier",
    "promotion_tier",
    "gates",
    "failed_gates",
    "vol_cone_promoted",
    "vol_cone_gates",
    "vol_cone_failed_gates",
})
_GOLD_LOCKED_TRACK_NAMES: frozenset[str] = frozenset({
    "gold",
    "gold_xau",
    "gold_dual_track",
    "gold_mirror_readonly",
    "gold_snapshot",
    "xau",
    "cmd_xau",
})
_AUDIT_SKIP_CHILD_KEYS: frozenset[str] = frozenset({
    "gates",
    "candidate_report",
    "parameters",
    "regime_results",
    "metrics",
    "evidence",
})
_GENERIC_GOVERNANCE_WRAPPER_KEYS: frozenset[str] = frozenset({
    "promotion_gate_status",
    "promotion_governance",
    "regime_axes_summary",
})
_GOLD_SECURITY_BOOL_KEYS: tuple[str, ...] = (
    "new_buy_allowed",
    "gold_new_buy_allowed",
    "red_light_mutex_active",
    "diagnostic_only_under_mutex",
    "tactical_buy_allowed",
    "gold_new_buy_blocked_by_gold_project",
)
_PROMOTION_SECURITY_BOOL_KEYS: tuple[str, ...] = (
    "promoted",
    "directional_signal_authorized",
)


def _finite_float_strict(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if math.isfinite(num) else None
    return None


def _require_optional_bool(
    obj: dict[str, Any],
    key: str,
    *,
    context: str,
    error_prefix: str,
) -> bool | None:
    """Enforce strict Python bool (rejecting 'true'/'false'/1/0) whenever key is present and non-None."""
    if key not in obj or obj[key] is None:
        return None
    val = obj[key]
    if not isinstance(val, bool):
        raise RuntimeError(
            f"{error_prefix} in {context}: '{key}' must be a strict bool "
            f"(got {type(val).__name__} {val!r})."
        )
    return val


def _has_explicit_gold_red_light(gold: dict[str, Any]) -> bool:
    entry_action = str(gold.get("entry_action") or "").strip()
    tier_label = str(gold.get("tier_label") or "").strip()
    tier_code = str(gold.get("tier_code") or "").strip().lower()
    tier1_gates = gold.get("tier1_gates")
    tier1_incomplete = (
        isinstance(tier1_gates, list)
        and len(tier1_gates) > 0
        and (
            len(tier1_gates) != 4
            or any(not isinstance(g, dict) or g.get("passed") is not True for g in tier1_gates)
        )
    )
    tier1_passed = gold.get("tier1_passed")
    tier1_total = gold.get("tier1_total")
    tier1_count_incomplete = (
        isinstance(tier1_passed, int)
        and not isinstance(tier1_passed, bool)
        and isinstance(tier1_total, int)
        and not isinstance(tier1_total, bool)
        and tier1_total > 0
        and tier1_passed < tier1_total
    )
    return (
        "红灯停" in entry_action
        or "红灯停" in tier_label
        or tier_code == GOLD_HALT_TIER.lower()
        or tier1_incomplete
        or tier1_count_incomplete
    )


def _is_gold_red_light(gold: dict[str, Any]) -> bool:
    return _has_explicit_gold_red_light(gold) or gold.get("new_buy_allowed") is False


def _verify_gold_dual_track_under_lock(
    gdt: dict[str, Any], *, gold_red_light: bool, source: str
) -> None:
    ctx = f"{source}.gold_dual_track"
    for key in (*_GOLD_SECURITY_BOOL_KEYS, *_PROMOTION_SECURITY_BOOL_KEYS, "right_buy_allowed", "miners_right_locked"):
        _require_optional_bool(gdt, key, context=ctx, error_prefix="Gold Red-Light Lock violation")
    if not gold_red_light:
        return
    if "red_light_mutex_active" in gdt and gdt["red_light_mutex_active"] is not True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            f"gold_dual_track.red_light_mutex_active={gdt['red_light_mutex_active']!r} "
            "must be strictly True while 红灯停 is active."
        )
    if "diagnostic_only_under_mutex" in gdt and gdt["diagnostic_only_under_mutex"] is not True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            f"gold_dual_track.diagnostic_only_under_mutex={gdt['diagnostic_only_under_mutex']!r} "
            "must be strictly True while 红灯停 is active."
        )
    if gdt.get("tactical_buy_allowed") is True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            "gold_dual_track.tactical_buy_allowed cannot be True while 红灯停 is active."
        )
    if gdt.get("right_buy_allowed") is True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            "gold_dual_track.right_buy_allowed cannot be True while 红灯停 is active."
        )
    if "right_buy_cap_pct" in gdt and gdt["right_buy_cap_pct"] is not None:
        rcap = _finite_float_strict(gdt["right_buy_cap_pct"])
        if rcap is None or abs(rcap) > 1e-12:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.right_buy_cap_pct={gdt['right_buy_cap_pct']!r} must be 0.0 while 红灯停 is active."
            )
    if "miners_right_locked" in gdt and gdt["miners_right_locked"] is not None and gdt["miners_right_locked"] is not True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            f"gold_dual_track.miners_right_locked={gdt['miners_right_locked']!r} must be strictly True while 红灯停 is active."
        )
    if gdt.get("mode") in {"dual_open", "right_probe_only"}:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            f"gold_dual_track.mode={gdt['mode']!r} cannot unlock right-side buys while 红灯停 is active."
        )
    if gdt.get("new_buy_allowed") is True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            "gold_dual_track.new_buy_allowed cannot be True while 红灯停 is active."
        )
    if gdt.get("gold_new_buy_allowed") is True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            "gold_dual_track.gold_new_buy_allowed cannot be True while 红灯停 is active."
        )
    if gdt.get("directional_signal_authorized") is True or gdt.get("promoted") is True:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            "directional/promoted authorization cannot unlock gold new buys while 红灯停 is active."
        )
    if "new_buy_pct" in gdt and gdt["new_buy_pct"] is not None:
        pct = _finite_float_strict(gdt["new_buy_pct"])
        if pct is None or abs(pct) > 1e-12:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.new_buy_pct={gdt['new_buy_pct']!r} must be 0.0 while 红灯停 is active."
            )
    # Fail-closed validation for optional Left-Side Track A physical-gold base fields
    hard_halted = gdt.get("hard_halted")
    if hard_halted is not None and type(hard_halted) is not bool:
        raise RuntimeError(
            f"Gold Red-Light Lock violation in {source}: "
            f"gold_dual_track.hard_halted={hard_halted!r} must be a strict bool."
        )
    status_val = gdt.get("status")
    left_allowed = gdt.get("left_buy_allowed")
    if "left_buy_allowed" in gdt and left_allowed is not None:
        if type(left_allowed) is not bool:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.left_buy_allowed={left_allowed!r} must be a strict bool."
            )
        if hard_halted is True and left_allowed is True:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                "gold_dual_track.left_buy_allowed cannot be True while hard_halted is True."
            )
        if left_allowed is True and status_val is not None and status_val != "ok":
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.left_buy_allowed cannot be True when status={status_val!r}."
            )
    if "left_buy_cap_pct" in gdt and gdt["left_buy_cap_pct"] is not None:
        lcap = _finite_float_strict(gdt["left_buy_cap_pct"])
        if lcap is None or lcap < 0.0 or lcap > 7.0 + 1e-6:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.left_buy_cap_pct={gdt['left_buy_cap_pct']!r} must be in [0.0, 7.0]."
            )
        if hard_halted is True and abs(lcap) > 1e-12:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.left_buy_cap_pct={lcap!r} must be 0.0 while hard_halted is True."
            )
        if left_allowed is False and abs(lcap) > 1e-12:
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.left_buy_cap_pct={lcap!r} must be 0.0 while left_buy_allowed is False."
            )
        if abs(lcap) > 1e-12 and status_val is not None and status_val != "ok":
            raise RuntimeError(
                f"Gold Red-Light Lock violation in {source}: "
                f"gold_dual_track.left_buy_cap_pct={lcap!r} must be 0.0 when status={status_val!r}."
            )
        if "track_a_pct" in gdt and gdt["track_a_pct"] is not None:
            ta_pct = _finite_float_strict(gdt["track_a_pct"])
            if ta_pct is None or lcap > ta_pct + 1e-6:
                raise RuntimeError(
                    f"Gold Red-Light Lock violation in {source}: "
                    f"gold_dual_track.left_buy_cap_pct={lcap!r} exceeds track_a_pct={gdt['track_a_pct']!r}."
                )


def _verify_gold_red_light_lock(
    gold: dict[str, Any], equity: dict[str, Any], *, gold_red_light: bool
) -> None:
    if isinstance(gold, dict):
        for key in (*_GOLD_SECURITY_BOOL_KEYS, *_PROMOTION_SECURITY_BOOL_KEYS):
            _require_optional_bool(
                gold, key, context="gold/data_snapshot.json", error_prefix="Gold Red-Light Lock violation"
            )
        if isinstance(gold.get("gold_dual_track"), dict):
            _verify_gold_dual_track_under_lock(
                gold["gold_dual_track"], gold_red_light=gold_red_light, source="gold/data_snapshot.json"
            )

    if isinstance(equity, dict):
        for key in _GOLD_SECURITY_BOOL_KEYS:
            _require_optional_bool(
                equity, key, context="equity/state/market_state.json", error_prefix="Gold Red-Light Lock violation"
            )
        if isinstance(equity.get("gold_dual_track"), dict):
            _verify_gold_dual_track_under_lock(
                equity["gold_dual_track"], gold_red_light=gold_red_light, source="equity/state/market_state.json"
            )
        markets = equity.get("markets")
        if isinstance(markets, dict) and "gold_mirror_readonly" in markets and markets["gold_mirror_readonly"] is not None:
            gmr = markets["gold_mirror_readonly"]
            if not isinstance(gmr, dict):
                raise RuntimeError(
                    "Gold Red-Light Lock violation: equity/state/market_state.json "
                    f"markets.gold_mirror_readonly must be a JSON object (got {type(gmr).__name__})."
                )
            for key in (*_GOLD_SECURITY_BOOL_KEYS, *_PROMOTION_SECURITY_BOOL_KEYS):
                _require_optional_bool(
                    gmr,
                    key,
                    context="equity/state/market_state.json:markets.gold_mirror_readonly",
                    error_prefix="Gold Red-Light Lock violation",
                )
        cml = equity.get("cross_market_linkages")
        if isinstance(cml, dict):
            acl = cml.get("action_consistency_locks")
            if isinstance(acl, dict):
                _require_optional_bool(
                    acl,
                    "gold_new_buy_blocked_by_gold_project",
                    context="equity/state/market_state.json:cross_market_linkages.action_consistency_locks",
                    error_prefix="Gold Red-Light Lock violation",
                )

    if not gold_red_light:
        return

    if isinstance(gold, dict):
        if gold.get("new_buy_allowed") is True:
            raise RuntimeError(
                "Gold Red-Light Lock violation: gold/data_snapshot.json sets new_buy_allowed=True "
                "while 红灯停/Tier 0 is active."
            )
        if gold.get("gold_new_buy_allowed") is True:
            raise RuntimeError(
                "Gold Red-Light Lock violation: gold/data_snapshot.json sets gold_new_buy_allowed=True "
                "while 红灯停/Tier 0 is active."
            )
        if gold.get("tactical_buy_allowed") is True:
            raise RuntimeError(
                "Gold Red-Light Lock violation: gold/data_snapshot.json sets tactical_buy_allowed=True "
                "while 红灯停/Tier 0 is active."
            )
        if "new_buy_pct" in gold and gold["new_buy_pct"] is not None:
            pct = _finite_float_strict(gold["new_buy_pct"])
            if pct is None or abs(pct) > 1e-12:
                raise RuntimeError(
                    f"Gold Red-Light Lock violation: gold/data_snapshot.json new_buy_pct={gold['new_buy_pct']!r} "
                    "must be 0.0 while 红灯停 is active."
                )
        if gold.get("directional_signal_authorized") is True or gold.get("promoted") is True:
            raise RuntimeError(
                "Gold Red-Light Lock violation: directional/promoted authorization cannot unlock gold new buys "
                "while 红灯停 is active."
            )

    if isinstance(equity, dict):
        if equity.get("gold_new_buy_allowed") is True:
            raise RuntimeError(
                "Gold Red-Light Lock violation: equity/state/market_state.json sets gold_new_buy_allowed=True "
                "while 红灯停 is active."
            )
        if "gold_new_buy_pct" in equity and equity["gold_new_buy_pct"] is not None:
            gpct = _finite_float_strict(equity["gold_new_buy_pct"])
            if gpct is None or abs(gpct) > 1e-12:
                raise RuntimeError(
                    f"Gold Red-Light Lock violation: equity/state/market_state.json "
                    f"gold_new_buy_pct={equity['gold_new_buy_pct']!r} must be 0.0 while 红灯停 is active."
                )
        markets = equity.get("markets")
        if isinstance(markets, dict) and isinstance(markets.get("gold_mirror_readonly"), dict):
            gmr = markets["gold_mirror_readonly"]
            if gmr.get("new_buy_allowed") is not False:
                raise RuntimeError(
                    "Gold Red-Light Lock violation: equity/state/market_state.json "
                    f"markets.gold_mirror_readonly.new_buy_allowed={gmr.get('new_buy_allowed')!r} "
                    "must be strictly False while 红灯停 is active."
                )
            gmr_lamp = str(gmr.get("lamp") or "").strip().lower()
            if gmr_lamp == "green":
                raise RuntimeError(
                    "Gold Red-Light Lock violation: equity/state/market_state.json "
                    "markets.gold_mirror_readonly.lamp cannot be 'green' while 红灯停 is active."
                )
            active_tier_tokens = {
                tok
                for t in GOLD_ACTIVE_TIERS
                for tok in (t.strip().lower(), t.strip().lower().replace(" ", ""))
            }
            gmr_tc = str(gmr.get("tier_code") or "").strip().lower()
            if gmr_tc in active_tier_tokens:
                raise RuntimeError(
                    "Gold Red-Light Lock violation: equity/state/market_state.json "
                    f"markets.gold_mirror_readonly.tier_code={gmr.get('tier_code')!r} "
                    "cannot unlock Tier 1/Tier 2/Tier 3 while 红灯停 is active."
                )
            if "new_buy_pct" in gmr and gmr["new_buy_pct"] is not None:
                mpct = _finite_float_strict(gmr["new_buy_pct"])
                if mpct is None or abs(mpct) > 1e-12:
                    raise RuntimeError(
                        "Gold Red-Light Lock violation: equity/state/market_state.json "
                        f"markets.gold_mirror_readonly.new_buy_pct={gmr['new_buy_pct']!r} "
                        "must be 0.0 while 红灯停 is active."
                    )
            if (
                gmr.get("directional_signal_authorized") is True
                or gmr.get("promoted") is True
                or gmr.get("tactical_buy_allowed") is True
            ):
                raise RuntimeError(
                    "Gold Red-Light Lock violation: equity/state/market_state.json "
                    "markets.gold_mirror_readonly cannot authorize gold buys while 红灯停 is active."
                )
        cml = equity.get("cross_market_linkages")
        if isinstance(cml, dict):
            acl = cml.get("action_consistency_locks")
            if isinstance(acl, dict) and "gold_new_buy_blocked_by_gold_project" in acl:
                if acl["gold_new_buy_blocked_by_gold_project"] is not True:
                    raise RuntimeError(
                        "Gold Red-Light Lock violation: equity/state/market_state.json "
                        "cross_market_linkages.action_consistency_locks.gold_new_buy_blocked_by_gold_project="
                        f"{acl['gold_new_buy_blocked_by_gold_project']!r} must be strictly True while 红灯停 is active."
                    )


def _audit_single_promotion_verdict(
    track_name: str,
    verdict: dict[str, Any],
    *,
    gold_red_light: bool,
    promotion_gate_mod: Any | None = None,
    in_gold_subtree: bool = False,
) -> None:
    ctx = f"track '{track_name}'"
    for key in _GOLD_SECURITY_BOOL_KEYS:
        _require_optional_bool(verdict, key, context=ctx, error_prefix="Gold Red-Light Lock violation")
    promoted_val = _require_optional_bool(
        verdict, "promoted", context=ctx, error_prefix="Promotion Gate violation"
    )
    dir_auth_val = _require_optional_bool(
        verdict, "directional_signal_authorized", context=ctx, error_prefix="Promotion Gate violation"
    )
    vol_cone_promoted_val = _require_optional_bool(
        verdict, "vol_cone_promoted", context=ctx, error_prefix="Promotion Gate violation"
    )

    promoted_flag = promoted_val is True
    dir_auth_flag = dir_auth_val is True
    claims_vol_cone = vol_cone_promoted_val is True

    raw_dir_mode = verdict.get("direction_mode")
    if raw_dir_mode is not None and not isinstance(raw_dir_mode, str):
        raise RuntimeError(
            f"Promotion Gate violation on track '{track_name}': "
            f"direction_mode must be a string (got {type(raw_dir_mode).__name__} {raw_dir_mode!r})."
        )
    dir_mode = str(raw_dir_mode or "").strip().lower()
    non_vol_only_mode = bool(dir_mode) and dir_mode != "vol_only"

    tier = str(verdict.get("tier") or "").strip().lower()
    promotion_tier = str(verdict.get("promotion_tier") or "").strip().lower()
    claims_directional = (
        promoted_flag
        or dir_auth_flag
        or non_vol_only_mode
        or tier == "reader_promoted"
        or promotion_tier == "reader_promoted"
    )

    is_gold_track = (
        in_gold_subtree
        or track_name.strip().lower() in _GOLD_LOCKED_TRACK_NAMES
        or _is_gold_red_light(verdict)
    )
    local_gold_lock = gold_red_light or _is_gold_red_light(verdict)
    if is_gold_track and local_gold_lock:
        if verdict.get("new_buy_allowed") is True:
            raise RuntimeError(
                f"Gold Red-Light Lock violation on track '{track_name}': "
                "new_buy_allowed=True is forbidden while 红灯停 is active."
            )
        if verdict.get("gold_new_buy_allowed") is True:
            raise RuntimeError(
                f"Gold Red-Light Lock violation on track '{track_name}': "
                "gold_new_buy_allowed=True is forbidden while 红灯停 is active."
            )
        if verdict.get("tactical_buy_allowed") is True:
            raise RuntimeError(
                f"Gold Red-Light Lock violation on track '{track_name}': "
                "tactical_buy_allowed=True is forbidden while 红灯停 is active."
            )
        if "new_buy_pct" in verdict and verdict["new_buy_pct"] is not None:
            pct = _finite_float_strict(verdict["new_buy_pct"])
            if pct is None or abs(pct) > 1e-12:
                raise RuntimeError(
                    f"Gold Red-Light Lock violation on track '{track_name}': "
                    f"new_buy_pct={verdict['new_buy_pct']!r} must be 0.0 while 红灯停 is active."
                )
        if claims_directional:
            raise RuntimeError(
                f"Gold Red-Light Lock violation on track '{track_name}': "
                "promoted/directional authorization cannot unlock gold while 红灯停 is active."
            )

    if not claims_directional and not claims_vol_cone:
        return

    if claims_directional:
        if promoted_val is not True:
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': "
                "directional authorization, non-vol_only direction_mode, or reader_promoted tier "
                "requires promoted=True."
            )

        gates = verdict.get("gates")
        if not isinstance(gates, dict) or len(gates) < 6:
            got_len = len(gates) if isinstance(gates, dict) else 0
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': "
                f"all 6 Anti-Goodhart gates must be present and individually passed (got {got_len})."
            )

        gate_keys = set(gates.keys())
        canon_set = set(PROMOTION_GATE_CANONICAL_IDS)
        spec_set = set(PROMOTION_GATE_SPEC_IDS)
        if not (canon_set <= gate_keys or spec_set <= gate_keys):
            if gate_keys & canon_set:
                missing_canon = [g for g in PROMOTION_GATE_CANONICAL_IDS if g not in gate_keys]
                detail = f"missing canonical gate(s): {', '.join(missing_canon)}"
            elif gate_keys & spec_set:
                missing_spec = [g for g in PROMOTION_GATE_SPEC_IDS if g not in gate_keys]
                detail = f"missing required gate(s): {', '.join(missing_spec)}"
            else:
                detail = (
                    "unrecognized gate key schema; must supply all 6 canonical gates "
                    f"{PROMOTION_GATE_CANONICAL_IDS} or spec gates {PROMOTION_GATE_SPEC_IDS}"
                )
            raise RuntimeError(f"Promotion Gate violation on track '{track_name}': {detail}.")

        failed_entries: list[str] = []
        for gname, gval in gates.items():
            if gval is True:
                continue
            if (
                isinstance(gval, dict)
                and gval.get("passed") is True
                and (gval.get("has_nan_inf") is None or gval.get("has_nan_inf") is False)
            ):
                continue
            failed_entries.append(str(gname))
        if failed_entries:
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': cannot authorize promotion or directional "
                f"signals while gate(s) failed: {', '.join(failed_entries)}."
            )

        declared_failed = verdict.get("failed_gates")
        if declared_failed is not None and not (
            isinstance(declared_failed, (list, tuple)) and len(declared_failed) == 0
        ):
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': "
                f"invalid or non-empty failed_gates={declared_failed!r} conflicts with promoted/directional status."
            )

    if claims_vol_cone:
        vc_gates = verdict.get("vol_cone_gates")
        if vc_gates is not None:
            if not isinstance(vc_gates, dict) or not vc_gates:
                raise RuntimeError(
                    f"Promotion Gate violation on track '{track_name}': "
                    "vol_cone_promoted=True requires valid passed vol_cone_gates."
                )
            vc_failed = [
                str(gname)
                for gname, gval in vc_gates.items()
                if not (gval is True or (isinstance(gval, dict) and gval.get("passed") is True))
            ]
            if vc_failed:
                raise RuntimeError(
                    f"Promotion Gate violation on track '{track_name}': cannot authorize vol_cone_promoted "
                    f"while vol_cone gate(s) failed: {', '.join(vc_failed)}."
                )
        declared_vc_failed = verdict.get("vol_cone_failed_gates")
        if declared_vc_failed is not None and not (
            isinstance(declared_vc_failed, (list, tuple)) and len(declared_vc_failed) == 0
        ):
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': "
                f"invalid or non-empty vol_cone_failed_gates={declared_vc_failed!r} conflicts with vol_cone_promoted=True."
            )

    if promotion_gate_mod is None or not promotion_gate_mod.verified_verdict(track_name, verdict):
        raise RuntimeError(f"Promotion Gate violation on track '{track_name}': original candidate evidence required.")
    if isinstance(verdict.get("candidate_report"), dict) and promotion_gate_mod is not None:
        recheck = promotion_gate_mod.evaluate_promotion_gate(verdict["candidate_report"])
        if claims_directional and recheck.get("promoted") is not True:
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': candidate_report failed live 6-gate re-audit "
                f"(failed_gates={recheck.get('failed_gates')!r})."
            )
        if claims_vol_cone and recheck.get("vol_cone_promoted") is not True:
            raise RuntimeError(
                f"Promotion Gate violation on track '{track_name}': candidate_report failed live vol-cone re-audit "
                f"(vol_cone_failed_gates={recheck.get('vol_cone_failed_gates')!r})."
            )


def _detect_nested_gold_red_light(payload: Any, *, max_depth: int = 12, in_gold_subtree: bool = False) -> bool:
    seen_ids: set[int] = set()

    def _scan(node: Any, depth: int, gold_ctx: bool) -> bool:
        if depth > max_depth:
            return False
        if isinstance(node, list):
            nid = id(node)
            if nid in seen_ids:
                return False
            seen_ids.add(nid)
            return any(_scan(item, depth + 1, gold_ctx) for item in node if isinstance(item, (dict, list)))
        if not isinstance(node, dict):
            return False
        nid = id(node)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        if gold_ctx and _is_gold_red_light(node):
            return True
        if _has_explicit_gold_red_light(node):
            return True
        for k, v in node.items():
            if not isinstance(v, (dict, list)):
                continue
            k_low = str(k).strip().lower()
            if k_low in _AUDIT_SKIP_CHILD_KEYS:
                continue
            child_gold = gold_ctx or k_low in {"gold_snapshot", "gold_mirror_readonly"}
            if _scan(v, depth + 1, child_gold):
                return True
        return False

    return _scan(payload, 0, in_gold_subtree)


def _audit_governance_payload(
    payload: Any,
    *,
    source_label: str,
    gold_red_light: bool,
    promotion_gate_mod: Any | None = None,
    max_depth: int = 12,
    in_gold_subtree: bool = False,
) -> int:
    if not isinstance(payload, dict):
        raise RuntimeError(f"Promotion Gate governance payload ({source_label}) must be a JSON object.")

    audited = 0
    root_gold_lock = gold_red_light or _detect_nested_gold_red_light(
        payload, max_depth=max_depth, in_gold_subtree=in_gold_subtree
    )
    seen_ids: set[tuple[int, bool, bool]] = set()

    def _walk(
        node: Any,
        *,
        track_name: str,
        path_label: str,
        depth: int,
        eff_gold_lock: bool,
        gold_ctx: bool,
    ) -> None:
        nonlocal audited
        if depth > max_depth:
            return
        if isinstance(node, list):
            state_key = (id(node), eff_gold_lock, gold_ctx)
            if state_key in seen_ids:
                return
            seen_ids.add(state_key)
            for idx, item in enumerate(node):
                if isinstance(item, dict):
                    item_track = str(item.get("track_id") or item.get("name") or f"{track_name}[{idx}]")
                    item_gold = gold_ctx or (item_track.strip().lower() in _GOLD_LOCKED_TRACK_NAMES)
                    _walk(
                        item,
                        track_name=item_track,
                        path_label=f"{path_label}[{idx}]",
                        depth=depth + 1,
                        eff_gold_lock=eff_gold_lock,
                        gold_ctx=item_gold,
                    )
                elif isinstance(item, list):
                    _walk(
                        item,
                        track_name=track_name,
                        path_label=f"{path_label}[{idx}]",
                        depth=depth + 1,
                        eff_gold_lock=eff_gold_lock,
                        gold_ctx=gold_ctx,
                    )
            return

        if not isinstance(node, dict):
            return

        state_key = (id(node), eff_gold_lock, gold_ctx)
        if state_key in seen_ids:
            return
        seen_ids.add(state_key)

        node_track = str(node.get("track_id") or node.get("name") or track_name)
        node_gold_ctx = gold_ctx or (node_track.strip().lower() in _GOLD_LOCKED_TRACK_NAMES)
        node_gold_red = _is_gold_red_light(node) if node_gold_ctx else _has_explicit_gold_red_light(node)
        local_gold_lock = eff_gold_lock or node_gold_red

        # Enforce strict bools on all security flags at every node in the tree
        for key in _GOLD_SECURITY_BOOL_KEYS:
            _require_optional_bool(node, key, context=path_label, error_prefix="Gold Red-Light Lock violation")
        for key in _PROMOTION_SECURITY_BOOL_KEYS:
            _require_optional_bool(node, key, context=path_label, error_prefix="Promotion Gate violation")

        # Reject non-dict promotion container tampering
        for gov_key in ("promotion_gate_status", "promotion_governance"):
            if gov_key in node and node[gov_key] is not None and not isinstance(node[gov_key], dict):
                raise RuntimeError(
                    f"Promotion Gate violation in {path_label}.{gov_key}: "
                    f"must be a JSON object (got {type(node[gov_key]).__name__})."
                )

        # Audit gold_dual_track and gold_snapshot wherever encountered in the tree
        if "gold_dual_track" in node and node["gold_dual_track"] is not None:
            gdt_val = node["gold_dual_track"]
            if not isinstance(gdt_val, dict):
                raise RuntimeError(
                    f"Gold Red-Light Lock violation in {path_label}.gold_dual_track: "
                    f"must be a JSON object (got {type(gdt_val).__name__})."
                )
            _verify_gold_dual_track_under_lock(
                gdt_val, gold_red_light=local_gold_lock, source=path_label
            )

        if "gold_snapshot" in node and node["gold_snapshot"] is not None:
            sub_gold = node["gold_snapshot"]
            if not isinstance(sub_gold, dict):
                raise RuntimeError(
                    f"Gold Red-Light Lock violation in {path_label}.gold_snapshot: "
                    f"must be a JSON object (got {type(sub_gold).__name__})."
                )
            sub_gold_lock = local_gold_lock or _is_gold_red_light(sub_gold)
            _verify_gold_red_light_lock(sub_gold, {}, gold_red_light=sub_gold_lock)
            local_gold_lock = sub_gold_lock

        has_verdict_key = any(k in node for k in _PROMOTION_VERDICT_KEYS)
        has_gold_buy_key = node_gold_ctx and any(k in node for k in ("new_buy_allowed", "new_buy_pct"))
        if has_verdict_key or has_gold_buy_key or node_gold_red:
            _audit_single_promotion_verdict(
                node_track,
                node,
                gold_red_light=local_gold_lock,
                promotion_gate_mod=promotion_gate_mod,
                in_gold_subtree=node_gold_ctx,
            )
            if has_verdict_key:
                audited += 1

        # Always recurse into nested dict/list children (skipping leaf/detail containers)
        for k, v in node.items():
            if not isinstance(v, (dict, list)):
                continue
            k_str = str(k)
            k_low = k_str.strip().lower()
            if k_low in _AUDIT_SKIP_CHILD_KEYS:
                continue
            child_gold_ctx = node_gold_ctx or (k_low in _GOLD_LOCKED_TRACK_NAMES)
            if k_low in _GENERIC_GOVERNANCE_WRAPPER_KEYS and track_name != source_label:
                child_track = node_track
            else:
                child_track = k_str
            _walk(
                v,
                track_name=child_track,
                path_label=f"{path_label}.{k_str}",
                depth=depth + 1,
                eff_gold_lock=local_gold_lock,
                gold_ctx=child_gold_ctx,
            )

    _walk(
        payload,
        track_name=source_label,
        path_label=source_label,
        depth=0,
        eff_gold_lock=root_gold_lock,
        gold_ctx=in_gold_subtree,
    )
    return audited


def _load_promotion_modules(root: Path | None = None) -> tuple[Any, Any | None]:
    target_root = REPO_ROOT.resolve() if root is None else root.resolve()
    if target_root == REPO_ROOT.resolve():
        if __package__:
            from .models_v2 import promotion_gate, regime_axes
        else:
            from models_v2 import promotion_gate, regime_axes
        return promotion_gate, regime_axes

    scripts_dir = target_root / "scripts"
    models_dir = scripts_dir / "models_v2"
    providers_dir = scripts_dir / "providers"
    promo_path = models_dir / "promotion_gate.py"
    if not promo_path.is_file():
        raise RuntimeError(f"Missing promotion_gate.py in revision root: {promo_path}")

    digest = sha256(str(target_root).encode("utf-8")).hexdigest()[:12]
    pkg_root = f"_gir_rev_{digest}"
    pkg_models = f"{pkg_root}.models_v2"
    pkg_providers = f"{pkg_root}.providers"

    def _make_pkg(name: str, directory: Path) -> types.ModuleType:
        mod = types.ModuleType(name)
        mod.__path__ = [str(directory)]
        mod.__package__ = name
        mod.__file__ = str(directory / "__init__.py")
        return mod

    def _exec_file(mod_name: str, file_path: Path, pkg_name: str) -> Any:
        spec = importlib.util.spec_from_file_location(mod_name, file_path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load revision module: {file_path}")
        mod = importlib.util.module_from_spec(spec)
        mod.__package__ = pkg_name
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        return mod

    prev_dont_write = sys.dont_write_bytecode
    saved_modules = {
        k: v for k, v in sys.modules.items() if k == pkg_root or k.startswith(f"{pkg_root}.")
    }
    sys.dont_write_bytecode = True
    try:
        sys.modules[pkg_root] = _make_pkg(pkg_root, scripts_dir)
        sys.modules[pkg_models] = _make_pkg(pkg_models, models_dir)
        if providers_dir.is_dir():
            sys.modules[pkg_providers] = _make_pkg(pkg_providers, providers_dir)
        promo_mod = _exec_file(f"{pkg_models}.promotion_gate", promo_path, pkg_models)
        regime_path = models_dir / "regime_axes.py"
        regime_mod = (
            _exec_file(f"{pkg_models}.regime_axes", regime_path, pkg_models)
            if regime_path.is_file()
            else None
        )
        return promo_mod, regime_mod
    finally:
        sys.dont_write_bytecode = prev_dont_write
        for k in [k for k in list(sys.modules) if k == pkg_root or k.startswith(f"{pkg_root}.")]:
            sys.modules.pop(k, None)
        sys.modules.update(saved_modules)


def _check_promotion_gate(
    root: Path,
    *,
    governance_payload: dict[str, Any] | None = None,
    gold_snapshot: dict[str, Any] | None = None,
    market_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Audit snapshots, then validate the actual six reports when provided or run directly."""
    direct_audit = governance_payload is None and gold_snapshot is None and market_state is None
    gold: dict[str, Any] = {}
    if isinstance(gold_snapshot, dict):
        gold = gold_snapshot
    else:
        gold_path = root / "gold" / "data_snapshot.json"
        if gold_path.is_file():
            loaded = json.loads(gold_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                gold = loaded

    equity: dict[str, Any] = {}
    if isinstance(market_state, dict):
        equity = market_state
    else:
        ms_path = root / "equity" / "state" / "market_state.json"
        if ms_path.is_file():
            loaded = json.loads(ms_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                equity = loaded

    gold_red_light = _is_gold_red_light(gold)
    _verify_gold_red_light_lock(gold, equity, gold_red_light=gold_red_light)

    promotion_gate_mod: Any | None = None
    regime_axes_mod: Any | None = None
    engine_verified = False
    gold_dual_track_checked = False

    if gold.get("edition_id") and equity.get("edition_id"):
        # Current D1 receipts bind the full history. Rendering shards may include an
        # intraday quote or observations collected after the gold cutoff.
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        from scripts.gir_core.gold_authorization import verify_gold_execution
        try:
            auth = verify_gold_execution(
                gold, edition=equity["edition_id"], cutoff=equity.get("as_of_cst"), root=root,
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError(f"Gold Dual-Track integrity failure: {exc}") from exc
        gold_red_light = not auth["right_authorized"]
        gold_dual_track_checked = True

    if (root / "scripts" / "models_v2" / "promotion_gate.py").is_file():
        promotion_gate_mod, regime_axes_mod = _load_promotion_modules(root)
        empty_eval = promotion_gate_mod.evaluate_promotion_gate({})
        if (
            not isinstance(empty_eval, dict)
            or empty_eval.get("promoted") is not False
            or empty_eval.get("direction_mode") != "vol_only"
            or empty_eval.get("tier") != "shadow_suppressed"
            or set((empty_eval.get("gates") or {}).keys()) != set(PROMOTION_GATE_CANONICAL_IDS)
            or len(empty_eval.get("failed_gates") or []) != 6
        ):
            raise RuntimeError(
                "Promotion Gate integrity failure: empty candidate must fail closed across all 6 gates."
            )
        engine_verified = True

        core_path = root / "equity" / "state" / "klines" / "core.json"
        if core_path.is_file() and gold and equity:
            core_doc = json.loads(core_path.read_text(encoding="utf-8"))
            if isinstance(core_doc, dict):
                if regime_axes_mod is not None:
                    off_path = root / "equity" / "state" / "klines" / "etfs_offshore.json"
                    off_doc = (
                        json.loads(off_path.read_text(encoding="utf-8"))
                        if off_path.is_file()
                        else {}
                    )
                    axes = regime_axes_mod.build_regime_axes_from_repo(
                        root,
                        market_state=equity,
                        gold_snapshot=gold,
                        core_klines=core_doc,
                        etfs_offshore_klines=off_doc if isinstance(off_doc, dict) else {},
                    )
                    if axes.get("promoted") is not False or axes.get("direction_mode") != "vol_only":
                        raise RuntimeError(
                            "Promotion Gate integrity failure: unpromoted regime axes must remain in vol_only mode."
                        )
                    usd_inds = ((axes.get("axes") or {}).get("global_usd_liquidity") or {}).get("indicators") or []
                    btc_ind = next(
                        (i for i in usd_inds if isinstance(i, dict) and i.get("id") == "btc_liquidity_thermometer"),
                        None,
                    )
                    if btc_ind is not None and (
                        btc_ind.get("allocation_pct") != 0.0 or btc_ind.get("read_only") is not True
                    ):
                        raise RuntimeError(
                            "Compliance violation: BTC liquidity thermometer must remain read-only with 0% allocation."
                        )

    tracks_audited = 0
    if direct_audit and engine_verified and equity and root.resolve() == REPO_ROOT.resolve():
        if __package__:
            from .models_v2.global_all_assets import evaluate_global_all_assets
        else:
            from models_v2.global_all_assets import evaluate_global_all_assets
        tracks = evaluate_global_all_assets(root, include_live_fetch=False)["promotion_gate_status"]
        promotion_gate_mod.audit_track_reports(tracks, equity["edition_id"])
        governance_payload = {"promotion_gate_status": tracks}
    if governance_payload is not None:
        tracks_audited += _audit_governance_payload(
            governance_payload,
            source_label="governance_payload",
            gold_red_light=gold_red_light,
            promotion_gate_mod=promotion_gate_mod,
        )

    if equity:
        tracks_audited += _audit_governance_payload(
            equity,
            source_label="equity/state/market_state.json",
            gold_red_light=gold_red_light,
            promotion_gate_mod=promotion_gate_mod,
        )

    if gold:
        tracks_audited += _audit_governance_payload(
            gold,
            source_label="gold/data_snapshot.json",
            gold_red_light=gold_red_light,
            promotion_gate_mod=promotion_gate_mod,
            in_gold_subtree=True,
        )

    gov_file = root / "equity" / "state" / "promotion_governance.json"
    if gov_file.is_file():
        gov_doc = json.loads(gov_file.read_text(encoding="utf-8"))
        tracks_audited += _audit_governance_payload(
            gov_doc,
            source_label="equity/state/promotion_governance.json",
            gold_red_light=gold_red_light,
            promotion_gate_mod=promotion_gate_mod,
        )

    return {
        "engine_verified": engine_verified,
        "gold_red_light": gold_red_light,
        "gold_dual_track_checked": gold_dual_track_checked,
        "tracks_audited": tracks_audited,
    }


def _check_manuscripts(root: Path, env: dict[str, str], expected_edition: str | None = None) -> None:
    _check_no_transient_patch_files(root)
    gold_daily = _latest_daily(root / "gold" / "daily", GOLD_DAILY_RE)
    gold = json.loads((root / "gold" / "data_snapshot.json").read_text(encoding="utf-8"))

    market_state_path = root / "equity" / "state" / "market_state.json"
    if not market_state_path.is_file():
        raise RuntimeError("Missing required equity state file: equity/state/market_state.json")
    equity = json.loads(market_state_path.read_text(encoding="utf-8"))
    equity_edition = equity.get("edition_id") if isinstance(equity, dict) else None
    if not isinstance(equity_edition, str) or not equity_edition.strip():
        raise RuntimeError("equity/state/market_state.json must contain a non-empty edition_id.")

    match = GOLD_DAILY_RE.fullmatch(gold_daily.name)
    assert match is not None
    named_edition = f"{match[1]}_{match[2]}" + (f"_r{match[3]}" if match[3] else "")
    target_edition = equity_edition if expected_edition is None else expected_edition
    if named_edition != target_edition or any(
        not isinstance(item, dict) or item.get("edition_id") != target_edition for item in (gold, equity)
    ):
        raise RuntimeError(f"Gold manuscript, gold snapshot and equity state must match {target_edition}.")
    meta = re.search(r"<!--\s*DAILY_META\s*(\{.*?\})\s*-->", gold_daily.read_text(encoding="utf-8"), re.S)
    if meta is None or json.loads(meta[1]).get("edition_id") != target_edition:
        raise RuntimeError(f"Gold manuscript metadata must match {target_edition}.")
    if target_edition[:15] >= edition_research.FIRST_EDITION:
        edition_research.verify(root, target_edition, state=equity)
    edition_run.check_edition_reviews(target_edition, root=root)
    _warn_stale_as_of(gold, equity)

    for rel in EXTENDED_EQUITY_STATE_FILES:
        state_path = root / rel
        if not state_path.is_file():
            raise RuntimeError(f"Missing required extended equity state file: {rel}")
        try:
            state_obj = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Invalid JSON in {rel}: {exc}") from exc
        if not isinstance(state_obj, dict) or state_obj.get("edition_id") != equity_edition:
            got = state_obj.get("edition_id") if isinstance(state_obj, dict) else None
            raise RuntimeError(
                f"{rel} edition_id ({got!r}) must match equity/state/market_state.json ({equity_edition!r})."
            )

    _check_promotion_gate(root, gold_snapshot=gold, market_state=equity)

    for script, reports in (
        ("gold/lint_readability.py", [str(gold_daily), str(root / "gold" / f"{GOLD_MASTER}.md")]),
        ("equity/lint_equity.py", []),
    ):
        result = _run([sys.executable, "-B", str(root / script), "--strict", *reports], env, cwd=root)
        print(_checked(result, script), end="")
    if target_edition[:15] >= edition_research.CHALLENGERS_FROM:
        challenger_script = root / "scripts" / "equity_challenger_trials.py"
        if challenger_script.is_file():
            result = _run([sys.executable, "-B", str(challenger_script), "check-all"], env, cwd=root)
            print(_checked(result, "scripts/equity_challenger_trials.py"), end="")


@contextlib.contextmanager
def _checkout_revision(revision: str, env: dict[str, str]) -> Iterator[Path]:
    """Read an exact staged or committed tree into an isolated index and directory."""
    with tempfile.TemporaryDirectory(prefix="gir_publish_tree_") as tmp:
        tmp_dir = Path(tmp).resolve()
        source = tmp_dir / "source"
        source.mkdir()
        snapshot_env = dict(env, GIT_INDEX_FILE=str(tmp_dir / "index"))
        _git(snapshot_env, "read-tree", revision)
        _git(snapshot_env, "checkout-index", "--all", "--prefix", f"{source}{os.sep}")
        yield source


def _scoped(path: str, scope: tuple[str, ...] = CANONICAL_STAGE_PATHS) -> bool:
    return any(path == key or path.startswith(f"{key}/") for key in scope)


def _is_forbidden_stage_path(path: str) -> bool:
    low = path.lower()
    name = Path(path).name.lower()
    return name in FORBIDDEN_STAGE_FILENAMES or any(low.endswith(suffix) for suffix in FORBIDDEN_STAGE_SUFFIXES)


def _check_tree_no_forbidden_files(env: dict[str, str], tree: str) -> None:
    files = []
    non_regular = []
    for entry in _git(env, "ls-tree", "-r", "-z", tree).split("\0"):
        if not entry:
            continue
        header, path = entry.split("\t", 1)
        mode = header.split(" ", 1)[0]
        files.append(path)
        if mode not in {"100644", "100755"}:
            non_regular.append(path)
    if non_regular:
        sample = ", ".join(non_regular[:10])
        raise RuntimeError(f"Publication tree inputs must be regular files: {sample}")
    forbidden = [p for p in files if p and _is_forbidden_stage_path(p)]
    if forbidden:
        sample = ", ".join(forbidden[:10])
        raise RuntimeError(
            f"Forbidden binary/receipt file(s) or temporary patch file(s) cannot enter web-only publication commit: {sample}"
        )


def _normalize_explicit_stage_paths(
    raw_paths: list[str], scope: tuple[str, ...]
) -> list[str]:
    normalized: list[str] = []
    repo_resolved = REPO_ROOT.resolve()
    for raw in raw_paths:
        raw_s = raw.strip()
        if not raw_s:
            continue
        candidate = (repo_resolved / raw_s).resolve()
        if not candidate.is_relative_to(repo_resolved):
            raise RuntimeError(f"Explicit --stage path escapes repository root: {raw_s!r}")
        rel = candidate.relative_to(repo_resolved).as_posix()
        if rel in ("", "."):
            raise RuntimeError("Explicit --stage must specify in-scope paths rather than repository root.")
        if _is_forbidden_stage_path(rel):
            raise RuntimeError(f"Forbidden binary/receipt file cannot be staged: {rel}")
        if not _scoped(rel, scope):
            raise RuntimeError(f"Explicit --stage path is outside publication scope: {rel}")
        normalized.append(rel)
    if not normalized:
        raise RuntimeError("Explicit --stage requires at least one valid in-scope path.")
    return normalized


def _publication_tree(
    env: dict[str, str],
    index: Path,
    *,
    automated: bool = False,
    explicit_stage: list[str] | None = None,
    admitted: list[str] | None = None,
) -> tuple[str, bool]:
    _check_no_transient_patch_files(REPO_ROOT)
    if automated:
        edition_run.check_scheduled_runtime(lambda *args: _git(env, *args))
    scope = AUTOMATED_STAGE_PATHS if automated else CANONICAL_STAGE_PATHS
    staged = [p for p in _git(env, "diff", "--cached", "--name-only", "-z", "--no-renames").split("\0") if p]
    if explicit_stage and staged:
        raise RuntimeError("Clear existing staged changes before using explicit --stage.")
    outside = [path for path in staged if not _scoped(path, scope)]
    if outside:
        raise RuntimeError(f"Already staged outside the publication scope: {', '.join(outside)}")
    if automated and staged:
        raise RuntimeError(f"Edition publication requires no staged changes: {', '.join(staged[:5])}.")
    if staged:
        # An explicit index is the user's selection. Preserve unstaged changes.
        print("[git] Using existing in-scope staged changes.")
        tree = _git(env, "write-tree").strip()
        _check_tree_no_forbidden_files(env, tree)
        return tree, False

    if automated:
        if admitted is None or explicit_stage is not None:
            raise RuntimeError("Edition publication requires its frozen file selection.")
        paths = admitted
        for path in paths:
            relative = Path(path)
            if (relative.is_absolute() or relative.as_posix() != path or ".." in relative.parts
                    or not _scoped(path, scope) or path in scope or (REPO_ROOT / relative).is_dir()):
                raise RuntimeError(f"Invalid file in edition publication selection: {path}")
    elif explicit_stage:
        targets = _normalize_explicit_stage_paths(explicit_stage, scope)
        tracked = _git(env, "ls-files", "-z", "--", *targets).split("\0")
        paths = [
            key for key in targets
            if (REPO_ROOT / key).exists() or any(path == key or path.startswith(f"{key}/") for path in tracked)
        ]
        if not paths:
            raise RuntimeError(f"None of the explicit --stage paths exist or are tracked: {', '.join(targets)}")
    else:
        tracked = _git(env, "ls-files", "-z", "--", *scope).split("\0")
        paths = [
            key for key in scope
            if (REPO_ROOT / key).exists() or any(path == key or path.startswith(f"{key}/") for path in tracked)
        ]
        if not paths:
            raise RuntimeError("No publication source paths found in this checkout.")

    temporary = dict(env, GIT_INDEX_FILE=str(index))
    _git(temporary, "read-tree", "HEAD")
    if automated and paths:
        selection = index.with_suffix(".paths")
        selection.write_bytes(b"".join(os.fsencode(path) + b"\0" for path in paths))
        _git(temporary, "--literal-pathspecs", "add", "-A", "--pathspec-file-nul", f"--pathspec-from-file={selection}")
    elif not automated:
        _git(temporary, "add", "-A", "--", *paths)
    tree = _git(temporary, "write-tree").strip()
    if automated:
        changed = _git(temporary, "diff", "--name-only", "--no-renames", "-z", "HEAD", tree)
        if set(filter(None, changed.split("\0"))) - set(paths):
            raise RuntimeError("The resulting tree includes a file outside the frozen publication selection.")
    _check_tree_no_forbidden_files(env, tree)
    return tree, True


def _latest_daily(folder: Path, pattern: re.Pattern[str]) -> Path:
    candidates = []
    seen = set()
    for path in (*folder.glob("*.md"), *folder.glob("archive/*/*.md")):
        match = pattern.fullmatch(path.name)
        if match and path.is_file():
            try:
                datetime.strptime(f"{match[1]} {match[2]}", "%Y-%m-%d %H%M")
            except ValueError as exc:
                raise RuntimeError(f"Invalid report date/time in {path.name}") from exc
            if match[3] and int(match[3]) < 2:
                raise RuntimeError(f"A revised report must use _r2 or a later revision: {path.name}")
            if match[2] not in {"0730", "1130", "1800"}:
                continue
            key = (match[1], int(match[2]), int(match[3] or 1))
            if key in seen:
                raise RuntimeError(f"Duplicate scheduled issue in active reports and archives: {path.name}")
            seen.add(key)
            candidates.append((key, path))
    if not candidates:
        raise RuntimeError(f"No report issue found in {folder.name}/")
    return max(candidates)[1]


def _git_dir(env: dict[str, str], *, common: bool = False) -> Path:
    args = ("--path-format=absolute", "--git-common-dir") if common else ("--absolute-git-dir",)
    return Path(_git(env, "rev-parse", *args).strip())


def _remote_repository(url: str) -> str:
    try:
        return edition_run.github_repository(url)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def _validate_revision(
    revision: str, output: Path, env: dict[str, str], *, edition: str | None = None,
    profile: str | None = None,
) -> None:
    _check_tree_no_forbidden_files(env, revision)
    with _checkout_revision(revision, env) as source:
        _check_manuscripts(source, env, edition)
        _build_and_lint(source, output, env, profile=profile)


def _require_nonregressing_edition(env: dict[str, str], candidate: str, baseline: str) -> None:
    if candidate == baseline:
        return

    def edition_for(tree: str) -> str:
        return pages_release.edition_from_snapshots([
            _git(env, "show", f"{tree}:{path}").encode("utf-8")
            for path in pages_release.EDITION_PATHS
        ])

    old_edition = edition_for(baseline)
    new_edition = edition_for(candidate)
    old_key = edition_run._edition_key(old_edition)
    new_key = edition_run._edition_key(new_edition)
    if old_key is None or new_key is None:
        raise RuntimeError("Publication snapshots must identify valid dated editions.")
    if new_key < old_key:
        raise RuntimeError(f"Publication edition {new_edition} would replace the newer edition {old_edition}.")


def _remote_main(env: dict[str, str]) -> str | None:
    def _fetch() -> str | None:
        result = _run(["git", "ls-remote", "--heads", "origin", "refs/heads/main"], env, timeout=30)
        head = _checked(result, "git ls-remote").strip()
        return head.split()[0] if head else None

    return _retry_transient(_fetch, label="git ls-remote origin/main")


def _require_remote_main(env: dict[str, str], sha: str) -> None:
    if _remote_main(env) != sha:
        raise RuntimeError(f"Remote main no longer points to publication commit {sha}; preserve the newer version.")


def _fetch_remote_main(env: dict[str, str]) -> str:
    remote = _remote_main(env)
    if remote is None:
        raise RuntimeError("Automated publication requires an existing origin/main branch.")
    commit = f"{remote}^{{commit}}"
    if _run(["git", "cat-file", "-e", commit], env, timeout=30).returncode:
        fetch = _run(["git", "fetch", "--no-write-fetch-head", "origin", "main"], env, timeout=60)
        _checked(fetch, "git fetch origin main")
        _git(env, "cat-file", "-e", commit)
    return remote


def _is_ancestor(env: dict[str, str], ancestor: str, descendant: str) -> bool:
    anc = _run(["git", "merge-base", "--is-ancestor", ancestor, descendant], env, timeout=30)
    if anc.returncode == 0:
        return True
    if anc.returncode == 1:
        return False
    detail = (anc.stderr or anc.stdout).strip()
    raise RuntimeError(f"git merge-base failed ({anc.returncode}): {detail}")


def _is_commit_on_remote_main(env: dict[str, str], commit: str) -> bool:
    """Verify the candidate is still reachable even if main moved after the push."""
    return _is_ancestor(env, commit, _fetch_remote_main(env))


def _automated_push_needed(env: dict[str, str], commit: str, *, already_pushed: bool) -> bool:
    remote = _fetch_remote_main(env)
    if _is_ancestor(env, commit, remote):
        return False
    if already_pushed:
        raise RuntimeError(f"Recorded publication commit {commit} is not reachable from remote main.")
    if not _is_ancestor(env, remote, commit):
        raise _NonFastForwardError("Remote main moved ahead of the publication candidate.")

    # Inspect each outgoing commit. A later revert does not remove paths from Git history.
    paths = _git(
        env, "log", "--format=", "--name-only", "--no-renames", "--diff-merges=first-parent",
        "-z", f"{remote}..{commit}", "--",
    ).split("\0")
    outside = sorted({path for path in paths if path and not _scoped(path, AUTOMATED_STAGE_PATHS)})
    if outside:
        raise RuntimeError(f"Outgoing commits include paths outside automated publication scope: {', '.join(outside)}")
    protected = _git(
        env, "log", "--full-history", "--format=", "--name-only", "--no-renames", "--diff-merges=first-parent",
        "-z", f"{remote}..{commit}", "--", *edition_run.SCHEDULED_RUNTIME_PATHS,
    ).split("\0")
    changed_runtime = sorted({path for path in protected if path})
    if changed_runtime:
        raise RuntimeError(f"Outgoing commits change protected automated publication paths: {', '.join(changed_runtime)}")
    edition_run.check_scheduled_runtime(lambda *args: _git(env, *args))
    return True


def _push_verified_commit(
    env: dict[str, str], commit: str, *, already_pushed: bool = False, automated: bool = False,
    before_push: Callable[[str], None] | None = None,
) -> None:
    if not automated and (already_pushed or _remote_main(env) == commit):
        _require_remote_main(env, commit)
        return
    for attempt in (1, 2):
        if automated:
            try:
                if not _automated_push_needed(env, commit, already_pushed=already_pushed):
                    return
            except _NonFastForwardError as exc:
                if attempt == 1:
                    raise
                # The earlier transport failure may have happened after the server accepted the push.
                raise RuntimeError("Remote main changed during an unconfirmed push; preserve its intent.") from exc
        if attempt == 1 and before_push is not None:
            before_push(commit)
        try:
            result = _run(["git", "push", "origin", f"{commit}:refs/heads/main"], env, timeout=120)
            _checked(result, "git push")
            break
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            landed = _is_commit_on_remote_main(env, commit) if automated else _remote_main(env) == commit
            if landed:
                return  # A transport error can occur after origin accepts the ref update.
            if attempt == 1 and _is_non_fast_forward_error(exc):
                raise _NonFastForwardError(str(exc)) from exc
            if attempt == 2 or not _is_transient_error(exc):
                raise
            print(f"[git] Retry push of {commit[:12]} after transient error: {exc}", file=sys.stderr)
            time.sleep(3)
    if automated:
        if not _is_commit_on_remote_main(env, commit):
            raise RuntimeError(f"Publication commit {commit} is not reachable from remote main after pushing.")
    else:
        _require_remote_main(env, commit)


def _push_main(
    env: dict[str, str], output: Path, git_dir: Path,
    *,
    edition: str | None = None,
    before_push: Callable[[str], None] | None = None,
    on_push_rejected: Callable[[str], None] | None = None,
    validated_tree: str | None = None,
    validated_output: Path | None = None,
    profile: str | None = None,
) -> str:
    for attempt in (1, 2):
        remote = None
        try:
            remote = _remote_main(env)
            if remote:
                with state_write_lock(REPO_ROOT):
                    pull = _run(["git", "pull", "--rebase", "--autostash", "origin", "main"], env, timeout=90)
                    _checked(pull, "git pull --rebase")
                if pull.stderr.strip():
                    print(pull.stderr.strip())
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            if any((git_dir / name).exists() for name in ("rebase-merge", "rebase-apply")):
                with state_write_lock(REPO_ROOT):
                    _git(env, "rebase", "--abort")
            if attempt == 2:
                raise
            print(f"[git] Retry after {exc}", file=sys.stderr)
            time.sleep(3)
            continue

        if _git(env, "diff", "--name-only", "--diff-filter=U", "-z"):
            raise RuntimeError("Rebase left unmerged paths. Resolve them before continuing.")
        commit = _git(env, "rev-parse", "HEAD").strip()
        if remote:
            _require_nonregressing_edition(env, commit, remote)
        commit_tree = _git(env, "rev-parse", f"{commit}^{{tree}}").strip()
        prebuilt = validated_output or output
        if (
            validated_tree is not None
            and commit_tree == validated_tree
            and prebuilt.is_dir()
            and (prebuilt / "index.html").is_file()
        ):
            if prebuilt != output:
                _replace_tree_atomic(prebuilt, output)
            print(
                f"[git] Reusing pre-validated tree {commit_tree[:12]} for commit {commit[:12]} "
                f"before push {attempt}/2."
            )
        else:
            print(f"[git] Validating final commit {commit[:12]} before push {attempt}/2.")
            val_kwargs = {"edition": edition}
            if profile is not None:
                val_kwargs["profile"] = profile
            _validate_revision(commit, output, env, **val_kwargs)
            validated_tree = commit_tree
            validated_output = output
        try:
            _push_verified_commit(env, commit, automated=edition is not None, before_push=before_push)
        except _NonFastForwardError as exc:
            # Origin deterministically rejected the ref update (non-fast-forward) and commit never landed.
            if on_push_rejected is not None:
                on_push_rejected(commit)
            if attempt == 2:
                raise
            print(f"[git] Remote main moved ahead (non-fast-forward); rebasing and retrying: {exc}", file=sys.stderr)
            time.sleep(3)
            continue
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            # Uncertain network/transport failure: keep push intent locked when before_push was used.
            if attempt == 2 or before_push is not None:
                raise
            print(f"[git] Retry after {exc}", file=sys.stderr)
            time.sleep(3)
            continue
        print(f"[git] Pushed verified commit {commit[:12]} to origin/main.")
        return commit
    raise RuntimeError("Git push did not complete.")


def _save_json(path: Path, value: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            os.fchmod(file.fileno(), 0o600)
            json.dump(value, file, ensure_ascii=False, indent=2, sort_keys=True)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            os.replace(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def _prepare_commit(
    env: dict[str, str], work: Path, output: Path, *,
    edition: str | None,
    message: str | None,
    automated: bool = False,
    explicit_stage: list[str] | None = None,
    token: str | None = None,
    profile: str | None = None,
) -> tuple[str, Path]:
    current_tree = _git(env, "rev-parse", "HEAD^{tree}").strip()
    admitted = edition_run.publication_paths(token) if token is not None else None
    with state_read_lock(REPO_ROOT):
        tree, automatic = _publication_tree(
            env, work / "publish-index", automated=automated, explicit_stage=explicit_stage, admitted=admitted,
        )
    if token is not None:
        edition_run.check_gold_ledger_history_for_token(token, tree)
    _require_nonregressing_edition(env, tree, current_tree)
    val_kwargs = {"edition": edition}
    if profile is not None:
        val_kwargs["profile"] = profile
    _validate_revision(tree, output, env, **val_kwargs)
    if tree == current_tree:
        return tree, output
    if automated:
        edition_run.check_scheduled_runtime(lambda *args: _git(env, *args))
    if (current_tree if automatic else tree) != _git(env, "write-tree").strip():
        raise RuntimeError("The staged tree changed during validation. Retry with the intended changes.")
    if automatic:
        _git(env, "read-tree", tree)
    now = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    try:
        _git(env, "commit", "-m", message or f"publish: update web research portal {now} CST")
    except (RuntimeError, subprocess.TimeoutExpired):
        if (
            automatic and _git(env, "rev-parse", "HEAD^{tree}").strip() == current_tree
            and _git(env, "write-tree").strip() == tree
        ):
            _git(env, "read-tree", current_tree)
        raise
    if tree != _git(env, "rev-parse", "HEAD^{tree}").strip():
        raise RuntimeError("The committed tree changed during validation. The commit was not pushed.")
    return tree, output


def _push_edition(
    token: str, edition: str, repository: str, env: dict[str, str], *,
    git_dir: Path, common: Path, work: Path, output: Path, message: str | None,
    profile: str | None = None,
) -> tuple[str, Path]:
    intent = edition_run.push_intent_path(common, token)
    pushed = edition_run.publication_commit(token)
    if intent.is_file():
        record = json.loads(intent.read_text(encoding="utf-8"))
        if not isinstance(record, dict) or record.get("edition") != edition or record.get("repository") != repository:
            raise RuntimeError("The saved push intent does not identify this edition and repository.")
        expected = record["sha"]
        if pushed is not None and expected != pushed:
            raise RuntimeError("The saved push intent and recorded publication disagree.")
    else:
        expected = pushed

    def remember(candidate: str) -> None:
        try:
            edition_run.check_publication_candidate(token, sha=candidate, repository=repository)
        except edition_run.PublicationSelectionMismatch:
            # A rebase can incorporate independent work already present on the actual remote.
            remote = _fetch_remote_main(env)
            edition_run.check_publication_candidate(token, sha=candidate, repository=repository, confirmed_upstream=remote)
        _save_json(intent, {"edition": edition, "repository": repository, "sha": candidate})
        edition_run.mark_push_started(token, git_dir=common)

    def forget(_rejected: str) -> None:
        intent.unlink(missing_ok=True)

    if expected is not None:
        head_changed = _git(env, "rev-parse", "HEAD").strip() != expected
        if head_changed and not _is_commit_on_remote_main(env, expected):
            raise RuntimeError(f"Resume the recorded publication commit {expected} before creating another commit.")
        val_kwargs = {"edition": edition}
        if profile is not None:
            val_kwargs["profile"] = profile
        _validate_revision(expected, output, env, **val_kwargs)
        edition_run.check_publication_candidate(token, sha=expected, repository=repository)
        edition_run.mark_push_started(token, git_dir=common)
        try:
            _push_verified_commit(env, expected, already_pushed=pushed is not None or head_changed, automated=True)
            sha = expected
        except _NonFastForwardError:
            if _is_commit_on_remote_main(env, expected):
                sha = expected
            else:
                intent.unlink(missing_ok=True)
                push_kwargs = {}
                if profile is not None:
                    push_kwargs["profile"] = profile
                sha = _push_main(
                    env, output, git_dir, edition=edition,
                    before_push=remember, on_push_rejected=forget,
                    **push_kwargs,
                )
    else:
        prep_kwargs = {}
        push_kwargs = {}
        if profile is not None:
            prep_kwargs["profile"] = profile
            push_kwargs["profile"] = profile
        prepared = _prepare_commit(
            env, work, output, edition=edition, message=message, automated=True, token=token,
            **prep_kwargs,
        )
        validated_tree, validated_output = (
            prepared if isinstance(prepared, tuple) and len(prepared) == 2 else (None, output)
        )
        sha = _push_main(
            env, output, git_dir, edition=edition,
            before_push=remember, on_push_rejected=forget,
            validated_tree=validated_tree, validated_output=validated_output,
            **push_kwargs,
        )
    edition_run.record_push(token, sha=sha, repository=repository)
    intent.unlink(missing_ok=True)
    return sha, intent


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-m", "--message", help="Custom publication commit message.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Validate in temporary storage and preview Git status.")
    mode.add_argument("--check-manuscripts", action="store_true", help="Run both source manuscript lint gates without building or publishing.")
    mode.add_argument("--no-push", action="store_true", help="Validate and commit locally without remote changes.")
    mode.add_argument("--refresh-research", choices=(*edition_research.PHASES, *edition_research.LABELS, "status", "verify"), help="Collect or verify one bounded research task for an edition.")
    parser.add_argument("--retry-research", action="store_true", help="Recheck a specific research task, retaining all prior attempts.")
    parser.add_argument("--research-edition", help="Edition whose research tasks to execute or verify.")
    parser.add_argument("--skip-news-candidates", action="store_true",
                        help="Omit optional editorial news discovery from a research collect or edition call.")
    mode.add_argument("--edition-token", help="Token for an active edition in the publish phase.")
    parser.add_argument(
        "--profile",
        choices=("reader", "lab"),
        default=DEFAULT_SITE_PROFILE,
        help="Target static portal build profile (default: reader).",
    )
    parser.add_argument(
        "--stage",
        nargs="+",
        metavar="PATH",
        help="Explicit in-scope path(s) to stage for manual publication (cannot be combined with --edition-token).",
    )
    args = parser.parse_args(argv)
    if (args.retry_research and not args.refresh_research) or bool(args.refresh_research) != bool(args.research_edition) or (args.refresh_research and (args.stage or args.message)):
        parser.error("Research actions require --research-edition and cannot stage or publish.")
    if args.skip_news_candidates and args.refresh_research not in {"collect", "edition"}:
        parser.error("--skip-news-candidates requires --refresh-research collect or edition.")
    if args.edition_token and args.stage:
        parser.error("--stage cannot be combined with --edition-token.")
    if args.stage and (args.dry_run or args.check_manuscripts):
        parser.error("--stage cannot be combined with --dry-run or --check-manuscripts.")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    env = _clean_env()
    try:
        if args.refresh_research:
            return edition_research.run(args.refresh_research, args.research_edition, REPO_ROOT,
                                        retry=args.retry_research, include_news_candidates=not args.skip_news_candidates)
        if args.check_manuscripts:
            _check_tree_no_forbidden_files(env, "HEAD")
            with state_read_lock(REPO_ROOT):
                _check_manuscripts(REPO_ROOT, env)
            return 0

        token = args.edition_token
        with tempfile.TemporaryDirectory(prefix="gir_publish_") as tmp:
            work = Path(tmp).resolve()
            output = work / "site"
            if args.dry_run:
                with state_read_lock(REPO_ROOT):
                    _check_manuscripts(REPO_ROOT, env)
                    _build_and_lint(REPO_ROOT, output, env, profile=args.profile)
                print(_git(env, "--no-optional-locks", "status", "--short"), end="")
                print("[dry-run] Temporary web portal validated.")
                return 0

            git_dir = _git_dir(env)
            common = _git_dir(env, common=True)
            with _publish_lock(common):
                _recover_preview()
                if _git(env, "symbolic-ref", "--quiet", "--short", "HEAD").strip() != "main":
                    raise RuntimeError("Publication requires branch main.")
                if any((git_dir / name).exists() for name in ("MERGE_HEAD", "rebase-merge", "rebase-apply")):
                    raise RuntimeError("Complete the current Git merge or rebase before publishing.")
                if token is not None and not re.fullmatch(r"[0-9a-f]{32}", token):
                    raise RuntimeError("Invalid edition publication token.")
                if token is None:
                    edition_run.assert_manual_publish_allowed()
                edition = edition_run.publication_context(token) if token is not None else None

                repository = None
                if not args.no_push:
                    push_urls = _git(env, "remote", "get-url", "--push", "--all", "origin").splitlines()
                    if len(push_urls) != 1:
                        raise RuntimeError("Publication requires one origin push URL.")
                    repository = _remote_repository(push_urls[0])
                    origin = _remote_repository(_git(env, "remote", "get-url", "origin").strip())
                    if origin.lower() != repository.lower():
                        raise RuntimeError("The origin fetch and push repositories differ.")

                pushed_sha: str | None = None
                recovering = False
                if token is not None:
                    assert edition is not None and repository is not None
                    recovering = (
                        edition_run.push_intent_path(common, token).is_file()
                        or edition_run.publication_commit(token) is not None
                    )
                    pushed_sha, _ = _push_edition(
                        token, edition, repository, env, git_dir=git_dir, common=common, work=work,
                        output=output, message=args.message, profile=args.profile,
                    )
                else:
                    prepared = _prepare_commit(
                        env, work, output, edition=None, message=args.message,
                        automated=False, explicit_stage=args.stage, profile=args.profile,
                    )
                    validated_tree, validated_output = (
                        prepared if isinstance(prepared, tuple) and len(prepared) == 2 else (None, output)
                    )
                    if not args.no_push:
                        pushed_sha = _push_main(
                            env, output, git_dir,
                            validated_tree=validated_tree, validated_output=validated_output,
                            profile=args.profile,
                        )

                try:
                    if recovering and SITE_DIR.exists():
                        print("[git] Preserved the existing preview during publication recovery.")
                    else:
                        _install_site(output)
                except (OSError, RuntimeError) as exc:
                    if pushed_sha is not None:
                        print(
                            f"[WARN] Remote push succeeded for commit {pushed_sha}, "
                            f"but local preview install to {SITE_DIR} failed: {exc}",
                            file=sys.stderr,
                        )
                    else:
                        raise

                if args.no_push:
                    print("[DONE] Validated the local publication snapshot.")
                else:
                    sha_note = f" ({pushed_sha[:12]})" if pushed_sha else ""
                    print(
                        f"[DONE] Verified web portal source pushed{sha_note}. "
                        "GitHub Pages deploys asynchronously through Actions."
                    )
                return 0
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1


def _exchange_preview(incoming: Path, previous: Path) -> bool:
    """Swap both nonempty directories atomically where the host filesystem supports it."""
    libc = ctypes.CDLL(None, use_errno=True)
    source, target = os.fsencode(incoming), os.fsencode(previous)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rc = libc.renamex_np(source, target, 2)  # RENAME_SWAP
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, source, -100, target, 2)  # AT_FDCWD, RENAME_EXCHANGE
    else:
        return False
    if rc == 0:
        return True
    code = ctypes.get_errno()
    if code in (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP, errno.EXDEV):
        return False
    raise OSError(code, os.strerror(code), str(previous))


_IGNORED_SITE_NAMES = frozenset({".DS_Store"})


def _ignore_site_junk(_src: str, names: list[str]) -> set[str]:
    return {name for name in names if name in _IGNORED_SITE_NAMES}


def _replace_tree_atomic(source: Path, dest: Path) -> None:
    """Copy a validated site tree into a sibling temp dir and atomically swap into dest."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix=f".tmp_swap_{dest.name}_", dir=dest.parent))
    staged, displaced = scratch / "incoming", scratch / "previous"
    installed = False
    try:
        shutil.copytree(source, staged, ignore=_ignore_site_junk)
        if dest.exists() or dest.is_symlink():
            if dest.is_dir() and not dest.is_symlink() and _exchange_preview(staged, dest):
                installed = True
                return
            dest.rename(displaced)
            try:
                staged.rename(dest)
            except BaseException:
                if (displaced.exists() or displaced.is_symlink()) and not (dest.exists() or dest.is_symlink()):
                    try:
                        displaced.rename(dest)
                    except OSError as exc:
                        raise RuntimeError(
                            f"Previous output kept at {displaced} after unable to restore {dest}"
                        ) from exc
                raise
            installed = True
        else:
            staged.rename(dest)
            installed = True
    finally:
        if installed or not (displaced.exists() or displaced.is_symlink()):
            shutil.rmtree(scratch, ignore_errors=True)


def _preview_swap() -> Path:
    return SITE_DIR.parent / f".tmp_gir_preview_{SITE_DIR.name}"


def _preview_digest(folder: Path) -> str | None:
    index = folder / "index.html"
    if folder.is_symlink() or not folder.is_dir() or index.is_symlink() or not index.is_file() or not index.stat().st_size:
        return None
    digest = sha256()
    for path in sorted(folder.rglob("*")):
        if path.name in _IGNORED_SITE_NAMES:
            continue
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            return None
        if path.is_file():
            digest.update(os.fsencode(path.relative_to(folder)) + b"\0")
            digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _recover_preview() -> None:
    # The publisher lock serializes recovery with creation of these sibling directories.
    swap = _preview_swap()
    if not swap.exists() and not swap.is_symlink():
        if SITE_DIR.exists() or SITE_DIR.is_symlink():
            return
        # Older versions used mkdtemp(). Adopt only an identifiable displaced preview.
        backups = [tmp for tmp in SITE_DIR.parent.glob(".tmp_site_*")
                   if re.fullmatch(r"\.tmp_site_[a-z0-9_]{8}", tmp.name)
                   and tmp.is_dir() and not tmp.is_symlink()
                   and {child.name for child in tmp.iterdir() if child.name not in _IGNORED_SITE_NAMES} <= {"previous", "incoming"}
                   and not (tmp / "previous").is_symlink() and (tmp / "previous/index.html").is_file()]
        if not backups:
            return
        if len(backups) != 1:
            raise RuntimeError("Multiple displaced previews found; preserve them and select the prior version.")
        backups[0].rename(swap)
    if swap.is_symlink() or not swap.is_dir() or any(
        child.name not in _IGNORED_SITE_NAMES and (
            child.is_symlink() or not (
                (child.name in {"incoming", "previous"} and child.is_dir())
                or (child.name == "ready.json" and child.is_file())
            )
        ) for child in swap.iterdir()
    ):
        raise RuntimeError(f"Unrecognized preview recovery directory: {swap}")
    previous, incoming, receipt = swap / "previous", swap / "incoming", swap / "ready.json"
    expected = None
    if receipt.is_file():
        expected = json.loads(receipt.read_bytes()).get("tree_sha256")
        if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
            raise RuntimeError(f"Invalid preview recovery receipt: {receipt}")
    if previous.is_dir():
        if not SITE_DIR.exists() and not SITE_DIR.is_symlink():
            if _preview_digest(previous) is None:
                raise RuntimeError(f"Cannot confirm the displaced preview; preserved {swap}")
            previous.rename(SITE_DIR)
        elif expected is None or _preview_digest(SITE_DIR) != expected:
            raise RuntimeError(f"Cannot confirm the installed preview; preserved {swap}")
    elif expected is not None:
        installed = _preview_digest(SITE_DIR)
        if not SITE_DIR.exists() and not SITE_DIR.is_symlink() and _preview_digest(incoming) == expected:
            incoming.rename(SITE_DIR)
        elif installed is None or (installed != expected and _preview_digest(incoming) != expected):
            raise RuntimeError(f"Cannot identify the installed or staged preview; preserved {swap}")
    shutil.rmtree(swap)


def _install_site(output: Path) -> None:
    """Recover the prior preview before copying or installing another validated site."""
    _recover_preview()
    if SITE_DIR.is_symlink() or (SITE_DIR.exists() and not SITE_DIR.is_dir()):
        raise RuntimeError(f"Preview destination must be a regular directory: {SITE_DIR}")
    swap = _preview_swap()
    swap.mkdir(mode=0o700)
    incoming, previous = swap / "incoming", swap / "previous"
    try:
        shutil.copytree(output, incoming, ignore=_ignore_site_junk)
        digest = _preview_digest(incoming)
        if digest is None:
            raise RuntimeError("The validated preview has no readable homepage or contains a non-regular file.")
        _save_json(swap / "ready.json", {"tree_sha256": digest})
        if SITE_DIR.exists():
            if _exchange_preview(incoming, SITE_DIR):
                return
            SITE_DIR.rename(previous)
        incoming.rename(SITE_DIR)
    finally:
        _recover_preview()


if __name__ == "__main__":
    sys.exit(main())
