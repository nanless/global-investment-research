#!/usr/bin/env python3
"""Compliant zero-dependency WeChat, Feishu, DingTalk, SMTP & OS real-time alert notifier.

Supports 4 official/compliant WeChat channels (wecom_webhook, wxpusher,
pushplus, serverchan Turbo & SC3), Bark, Feishu custom bot webhook, DingTalk
robot webhook, TLS-hardened SMTP email, macOS osascript fallbacks, and
quiet-hours P1/P2 digest queue batching.
Strictly forbids personal-WeChat protocol hooking (itchat/WeChatFerry/ntchat)
and refuses to load any secret config file tracked by git or under gold/equity.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import email.utils
from email.message import EmailMessage
import fcntl
import hashlib
import hmac
import json
import os
import re
import smtplib
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
from urllib.parse import quote_plus, urlsplit, urlunsplit

if __package__:
    from .gir_core.http_transport import build_ssl_context, call_opener
else:
    from gir_core.http_transport import build_ssl_context, call_opener

REPO_ROOT = Path(__file__).resolve().parent.parent
CST = timezone(timedelta(hours=8))

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "global-investment-research" / "notify.json"
DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "global-investment-research"
DEFAULT_OUTBOX_PATH = DEFAULT_STATE_DIR / "notify_outbox.jsonl"
DEFAULT_DEDUPE_PATH = DEFAULT_STATE_DIR / "notify_dedupe.json"
DEFAULT_DIGEST_QUEUE_PATH = DEFAULT_STATE_DIR / "notify_digest_queue.jsonl"
DEFAULT_DOTENV_PATH = REPO_ROOT / ".env.notify"
DEFAULT_DIGEST_FLUSH_TIMES: tuple[str, ...] = ("07:20", "17:50")

SEVERITY_RANK: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}
SUPPORTED_PROVIDERS: tuple[str, ...] = (
    "wecom_webhook",
    "wxpusher",
    "pushplus",
    "serverchan",
    "bark",
    "feishu_webhook",
    "dingtalk_webhook",
    "smtp_email",
    "macos_osascript",
)
_SC3_KEY_RE = re.compile(r"^sctp(\d+)t", re.IGNORECASE)
_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_WEBHOOK_KEY_RE = re.compile(r"([?&](?:key|access_token|sign)=)([^&\s]+)", re.IGNORECASE)
_FEISHU_HOOK_RE = re.compile(r"/hook/([^/?#\s]+)", re.IGNORECASE)
_PLACEHOLDER_RE = re.compile(r"REPLACE_WITH_|REPLACE_ME|YOUR_[A-Z0-9_]+|^\.\.\.$", re.IGNORECASE)
_DEFAULT_URLOPEN = urllib.request.urlopen


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP 3xx redirects so webhook/Bark endpoints cannot redirect to http:// or internal IPs."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect refused ({msg})", headers, fp)

    def http_error_302(self, req, fp, code, msg, headers):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect refused ({msg})", headers, fp)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


@dataclass(frozen=True)
class AlertMessage:
    title: str
    body_md: str
    severity: str = "P1"
    category: str = "market"
    url: str | None = None
    dedupe_key: str | None = None
    bypass_quiet_hours: bool = False

    def normalized_severity(self) -> str:
        sev = str(self.severity or "P1").strip().upper()
        if sev not in SEVERITY_RANK:
            raise ValueError(f"Unsupported severity {self.severity!r}; expected one of {tuple(SEVERITY_RANK)}")
        return sev


@dataclass(frozen=True)
class DeliveryResult:
    provider: str
    status: str  # sent means provider accepted, not that a recipient read or received the alert
    chunks: int
    attempts: int
    http_status: int | None = None
    api_code: int | str | None = None
    receipt: str | None = None
    error: str | None = None
    latency_ms: int = 0
    audit_error: str | None = None


@dataclass
class NotifyConfig:
    providers: dict[str, dict[str, Any]] = field(default_factory=dict)
    quiet_enabled: bool = True
    quiet_start: str = "23:30"
    quiet_end: str = "07:15"
    cooldown_seconds: dict[str, int] = field(
        default_factory=lambda: {"P0": 300, "P1": 900, "P2": 3600}
    )
    outbox_path: Path = DEFAULT_OUTBOX_PATH
    dedupe_path: Path = DEFAULT_DEDUPE_PATH
    digest_queue_path: Path | None = None
    digest_flush_times: tuple[str, ...] = DEFAULT_DIGEST_FLUSH_TIMES
    digest_queue_enabled: bool = True
    config_source: str = "defaults"
    warnings: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.digest_queue_path is None:
            if self.outbox_path != DEFAULT_OUTBOX_PATH:
                self.digest_queue_path = self.outbox_path.with_name("notify_digest_queue.jsonl")
            else:
                self.digest_queue_path = DEFAULT_DIGEST_QUEUE_PATH


def _is_placeholder(val: str) -> bool:
    s = val.strip()
    return not s or bool(_PLACEHOLDER_RE.search(s))


def _is_git_tracked(path: Path) -> bool:
    resolved = path.resolve()
    repo_res = REPO_ROOT.resolve()
    if not resolved.is_relative_to(repo_res):
        return False
    try:
        rel = resolved.relative_to(repo_res).as_posix()
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", "--", rel],
            cwd=REPO_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        return proc.returncode == 0
    except Exception:
        # Fail-closed when git is unavailable for paths inside the repository
        return True


def _validate_secret_config_path(path: Path, *, allow_repo_dotenv: bool = False) -> None:
    resolved = path.resolve()
    repo_res = REPO_ROOT.resolve()
    if resolved.is_relative_to(repo_res):
        rel_parts = resolved.relative_to(repo_res).parts
        if rel_parts and rel_parts[0] in ("gold", "equity"):
            raise ValueError(
                f"Refusing to load notification config inside published data directory: {resolved}"
            )
    if _is_git_tracked(resolved):
        raise ValueError(
            f"Refusing to load git-tracked notification config (secret leak risk): {resolved}"
        )
    if resolved.is_relative_to(repo_res):
        if not (allow_repo_dotenv and resolved.parent == repo_res and resolved.name == ".env.notify"):
            raise ValueError(
                f"Refusing to load notification config inside repository working tree: {resolved}"
            )


def _resolve_git_dir() -> Path:
    """Resolve real .git directory cleanly in both normal repos and git worktrees."""
    dot_git = REPO_ROOT / ".git"
    if dot_git.is_dir():
        return dot_git
    if dot_git.is_file():
        txt = dot_git.read_text(encoding="utf-8", errors="replace").strip()
        if txt.lower().startswith("gitdir:"):
            raw = txt.split(":", 1)[1].strip()
            p = Path(raw)
            return p if p.is_absolute() else (REPO_ROOT / p).resolve()
    return dot_git


def _validate_state_output_path(path: Path, label: str) -> None:
    resolved = path.resolve()
    repo_res = REPO_ROOT.resolve()
    git_dir = _resolve_git_dir().resolve()
    if resolved.is_relative_to(repo_res) and not resolved.is_relative_to(git_dir):
        raise ValueError(
            f"Refusing to write {label} inside repository working tree (use ~/.local/state or temp path): {resolved}"
        )


def _parse_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            out[k] = v
    return out


def _collect_secrets(cfg: NotifyConfig) -> list[str]:
    secrets: list[str] = []
    for pcfg in cfg.providers.values():
        if not isinstance(pcfg, dict):
            continue
        for k in ("webhook_url", "key", "app_token", "token", "sendkey", "device_key", "base_url", "secret", "password", "access_token"):
            val = str(pcfg.get(k) or "").strip()
            if val and not _is_placeholder(val):
                if k == "base_url":
                    if "@" in val:
                        cred_part = val.split("://", 1)[-1].split("@", 1)[0]
                        if cred_part:
                            secrets.append(cred_part)
                            for part in cred_part.split(":"):
                                if len(part) >= 4:
                                    secrets.append(part)
                    continue
                secrets.append(val)
                m = _WEBHOOK_KEY_RE.search(val)
                if m:
                    secrets.append(m.group(2))
                fm = _FEISHU_HOOK_RE.search(val)
                if fm:
                    secrets.append(fm.group(1))
        uids = pcfg.get("uids")
        if isinstance(uids, list):
            for u in uids:
                us = str(u or "").strip()
                if us and not _is_placeholder(us):
                    secrets.append(us)
    return sorted(set(secrets), key=len, reverse=True)


def redact_text(text: str, secrets: list[str]) -> str:
    if not text:
        return text
    out = _WEBHOOK_KEY_RE.sub(
        lambda m: f"{m.group(1)}***{m.group(2)[-4:] if len(m.group(2)) > 4 else '****'}",
        text,
    )
    out = _FEISHU_HOOK_RE.sub(
        lambda m: f"/hook/***{m.group(1)[-4:] if len(m.group(1)) > 4 else '****'}",
        out,
    )
    for sec in secrets:
        if len(sec) < 4:
            continue
        mask = f"***{sec[-4:]}" if len(sec) >= 8 else "****"
        out = out.replace(sec, mask)
    return out


def _open_private(
    path: Path,
    flags: int,
    mode: str = "a+",
    *,
    encoding: str | None = "utf-8",
):
    """Atomically create/open a private state/lock file with 0o600 permissions (no umask race)."""
    fd = os.open(path, flags, 0o600)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        if "b" in mode:
            return os.fdopen(fd, mode)
        return os.fdopen(fd, mode, encoding=encoding)
    except Exception:
        os.close(fd)
        raise


def _apply_env_overrides(cfg: NotifyConfig, env_map: dict[str, str]) -> None:
    if not env_map:
        return
    if env_map.get("GIR_NOTIFY_OUTBOX_PATH"):
        cfg.outbox_path = Path(env_map["GIR_NOTIFY_OUTBOX_PATH"]).expanduser()
    if env_map.get("GIR_NOTIFY_DEDUPE_PATH"):
        cfg.dedupe_path = Path(env_map["GIR_NOTIFY_DEDUPE_PATH"]).expanduser()
    if env_map.get("GIR_NOTIFY_DIGEST_QUEUE_PATH"):
        cfg.digest_queue_path = Path(env_map["GIR_NOTIFY_DIGEST_QUEUE_PATH"]).expanduser()
    qh_env = env_map.get("GIR_NOTIFY_QUIET_HOURS", "").strip()
    if qh_env:
        if qh_env.lower() in ("off", "false", "0", "none"):
            cfg.quiet_enabled = False
        elif "-" in qh_env:
            s, e = [x.strip() for x in qh_env.split("-", 1)]
            if _HHMM_RE.match(s) and _HHMM_RE.match(e):
                cfg.quiet_enabled = True
                cfg.quiet_start, cfg.quiet_end = s, e

    def _ensure_provider(name: str, default_min: str) -> dict[str, Any]:
        return cfg.providers.setdefault(name, {"enabled": False, "min_severity": default_min})

    if env_map.get("GIR_NOTIFY_WECOM_WEBHOOK_URL"):
        p = _ensure_provider("wecom_webhook", "P2")
        p["webhook_url"] = env_map["GIR_NOTIFY_WECOM_WEBHOOK_URL"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_WXPUSHER_APP_TOKEN") and env_map.get("GIR_NOTIFY_WXPUSHER_UIDS"):
        p = _ensure_provider("wxpusher", "P1")
        p["app_token"] = env_map["GIR_NOTIFY_WXPUSHER_APP_TOKEN"].strip()
        p["uids"] = [u.strip() for u in env_map["GIR_NOTIFY_WXPUSHER_UIDS"].split(",") if u.strip()]
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_PUSHPLUS_TOKEN"):
        p = _ensure_provider("pushplus", "P1")
        p["token"] = env_map["GIR_NOTIFY_PUSHPLUS_TOKEN"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_SERVERCHAN_SENDKEY"):
        p = _ensure_provider("serverchan", "P0")
        p["sendkey"] = env_map["GIR_NOTIFY_SERVERCHAN_SENDKEY"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_BARK_DEVICE_KEY"):
        p = _ensure_provider("bark", "P0")
        p["device_key"] = env_map["GIR_NOTIFY_BARK_DEVICE_KEY"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_BARK_URL"):
        p = _ensure_provider("bark", "P0")
        p["base_url"] = env_map["GIR_NOTIFY_BARK_URL"].strip().rstrip("/")
    if env_map.get("GIR_NOTIFY_FEISHU_WEBHOOK_URL"):
        p = _ensure_provider("feishu_webhook", "P1")
        p["webhook_url"] = env_map["GIR_NOTIFY_FEISHU_WEBHOOK_URL"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_FEISHU_SECRET"):
        p = _ensure_provider("feishu_webhook", "P1")
        p["secret"] = env_map["GIR_NOTIFY_FEISHU_SECRET"].strip()
    if env_map.get("GIR_NOTIFY_DINGTALK_WEBHOOK_URL"):
        p = _ensure_provider("dingtalk_webhook", "P1")
        p["webhook_url"] = env_map["GIR_NOTIFY_DINGTALK_WEBHOOK_URL"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_DINGTALK_SECRET"):
        p = _ensure_provider("dingtalk_webhook", "P1")
        p["secret"] = env_map["GIR_NOTIFY_DINGTALK_SECRET"].strip()
    if env_map.get("GIR_NOTIFY_SMTP_HOST"):
        p = _ensure_provider("smtp_email", "P2")
        p["host"] = env_map["GIR_NOTIFY_SMTP_HOST"].strip()
        p["enabled"] = True
    if env_map.get("GIR_NOTIFY_SMTP_PORT"):
        p = _ensure_provider("smtp_email", "P2")
        raw_port = env_map["GIR_NOTIFY_SMTP_PORT"].strip()
        try:
            p["port"] = int(raw_port)
        except ValueError:
            p["port"] = raw_port
    if env_map.get("GIR_NOTIFY_SMTP_USER") or env_map.get("GIR_NOTIFY_SMTP_USERNAME"):
        p = _ensure_provider("smtp_email", "P2")
        p["username"] = (env_map.get("GIR_NOTIFY_SMTP_USER") or env_map.get("GIR_NOTIFY_SMTP_USERNAME") or "").strip()
    if env_map.get("GIR_NOTIFY_SMTP_PASSWORD"):
        p = _ensure_provider("smtp_email", "P2")
        p["password"] = env_map["GIR_NOTIFY_SMTP_PASSWORD"].strip()
    if env_map.get("GIR_NOTIFY_SMTP_FROM"):
        p = _ensure_provider("smtp_email", "P2")
        p["from_addr"] = env_map["GIR_NOTIFY_SMTP_FROM"].strip()
    if env_map.get("GIR_NOTIFY_SMTP_TO"):
        p = _ensure_provider("smtp_email", "P2")
        p["to_addrs"] = [a.strip() for a in env_map["GIR_NOTIFY_SMTP_TO"].split(",") if a.strip()]
    if env_map.get("GIR_NOTIFY_SMTP_TLS"):
        p = _ensure_provider("smtp_email", "P2")
        p["tls_mode"] = env_map["GIR_NOTIFY_SMTP_TLS"].strip().lower()
    if env_map.get("GIR_NOTIFY_SMTP_ALLOW_INSECURE"):
        p = _ensure_provider("smtp_email", "P2")
        p["allow_insecure"] = env_map["GIR_NOTIFY_SMTP_ALLOW_INSECURE"].strip().lower() in ("1", "true", "yes")

    explicit_list = env_map.get("GIR_NOTIFY_PROVIDERS", "").strip()
    if explicit_list:
        allowed = {x.strip() for x in explicit_list.split(",") if x.strip()}
        for pname in SUPPORTED_PROVIDERS:
            if pname in cfg.providers:
                cfg.providers[pname]["enabled"] = pname in allowed
            elif pname in allowed and pname == "macos_osascript":
                cfg.providers[pname] = {"enabled": True, "min_severity": "P1"}


def load_notify_config(
    *,
    config_path: Path | None = None,
    dotenv_path: Path | None = None,
    env: dict[str, str] | None = None,
) -> NotifyConfig:
    """Load notification config with strict ascending precedence: .env.notify < notify.json < os.environ."""
    cfg = NotifyConfig()

    # Layer 1 (lowest precedence): .env.notify
    dotenv_file = dotenv_path if dotenv_path is not None else (DEFAULT_DOTENV_PATH if config_path is None else None)
    if dotenv_file is not None and dotenv_file.is_file():
        _validate_secret_config_path(dotenv_file, allow_repo_dotenv=True)
        dmode = stat.S_IMODE(dotenv_file.stat().st_mode)
        if dmode & 0o077:
            cfg.warnings.append(f"[WARN] {dotenv_file} permissions are {oct(dmode)}; recommend chmod 600.")
        _apply_env_overrides(cfg, _parse_dotenv(dotenv_file))
        cfg.config_source = str(dotenv_file)

    # Layer 2 (middle precedence): external notify.json
    file_path = config_path if config_path is not None else DEFAULT_CONFIG_PATH
    if file_path.is_file():
        _validate_secret_config_path(file_path, allow_repo_dotenv=False)
        mode = stat.S_IMODE(file_path.stat().st_mode)
        if mode & 0o077:
            msg = f"[WARN] {file_path} permissions are {oct(mode)}; recommend chmod 600."
            cfg.warnings.append(msg)
        raw = json.loads(file_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError(f"Invalid JSON object in {file_path}")
        cfg.config_source = str(file_path)
        if isinstance(raw.get("quiet_hours_start"), str) and _HHMM_RE.match(raw["quiet_hours_start"]):
            cfg.quiet_start = raw["quiet_hours_start"]
        if isinstance(raw.get("quiet_hours_end"), str) and _HHMM_RE.match(raw["quiet_hours_end"]):
            cfg.quiet_end = raw["quiet_hours_end"]
        qh = raw.get("quiet_hours")
        if isinstance(qh, dict):
            cfg.quiet_enabled = bool(qh.get("enabled", True))
            if isinstance(qh.get("start"), str) and _HHMM_RE.match(qh["start"]):
                cfg.quiet_start = qh["start"]
            if isinstance(qh.get("end"), str) and _HHMM_RE.match(qh["end"]):
                cfg.quiet_end = qh["end"]
        cd = raw.get("cooldown_seconds")
        if isinstance(cd, dict):
            for sev in SEVERITY_RANK:
                if isinstance(cd.get(sev), (int, float)) and cd[sev] >= 0:
                    cfg.cooldown_seconds[sev] = int(cd[sev])
        if raw.get("outbox_path"):
            cfg.outbox_path = Path(str(raw["outbox_path"])).expanduser()
            if not raw.get("digest_queue_path"):
                cfg.digest_queue_path = cfg.outbox_path.with_name("notify_digest_queue.jsonl")
        if raw.get("dedupe_path"):
            cfg.dedupe_path = Path(str(raw["dedupe_path"])).expanduser()
        if raw.get("digest_queue_path"):
            cfg.digest_queue_path = Path(str(raw["digest_queue_path"])).expanduser()
        if isinstance(raw.get("digest_queue_enabled"), bool):
            cfg.digest_queue_enabled = raw["digest_queue_enabled"]
        if isinstance(raw.get("digest_flush_times"), list):
            valid_times = tuple(
                str(t).strip()
                for t in raw["digest_flush_times"]
                if isinstance(t, str) and _HHMM_RE.match(t.strip())
            )
            if valid_times:
                cfg.digest_flush_times = valid_times
        provs = raw.get("providers")
        if isinstance(provs, dict):
            for pname, pval in provs.items():
                if pname in SUPPORTED_PROVIDERS and isinstance(pval, dict):
                    existing = cfg.providers.get(pname)
                    if isinstance(existing, dict):
                        cfg.providers[pname] = {**existing, **pval}
                    else:
                        cfg.providers[pname] = dict(pval)

    # Layer 3 (highest precedence): process environment
    proc_env = dict(os.environ if env is None else env)
    _apply_env_overrides(cfg, proc_env)

    if cfg.digest_queue_path is None:
        cfg.digest_queue_path = (
            cfg.outbox_path.with_name("notify_digest_queue.jsonl")
            if cfg.outbox_path != DEFAULT_OUTBOX_PATH
            else DEFAULT_DIGEST_QUEUE_PATH
        )

    _validate_state_output_path(cfg.outbox_path, "outbox_path")
    _validate_state_output_path(cfg.dedupe_path, "dedupe_path")
    _validate_state_output_path(cfg.digest_queue_path, "digest_queue_path")
    return cfg


def is_in_quiet_hours(now_cst: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    s_h, s_m = (int(x) for x in start_hhmm.split(":"))
    e_h, e_m = (int(x) for x in end_hhmm.split(":"))
    cur = now_cst.hour * 60 + now_cst.minute
    start = s_h * 60 + s_m
    end = e_h * 60 + e_m
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def chunk_text(text: str, max_bytes: int, max_chars: int | None = None) -> list[str]:
    """Split text into UTF-8 byte-safe, Markdown-aware chunks without breaking multi-byte chars."""
    clean = str(text or "")
    if not clean:
        return [""]

    def _fits(s: str, budget_b: int, budget_c: int | None) -> bool:
        if len(s.encode("utf-8")) > budget_b:
            return False
        if budget_c is not None and len(s) > budget_c:
            return False
        return True

    if _fits(clean, max_bytes, max_chars):
        return [clean]

    reserve_b = 18
    eff_b = max(32, max_bytes - reserve_b)
    eff_c = max(16, max_chars - 12) if max_chars is not None else None

    raw_chunks: list[str] = []
    remaining = clean
    while remaining:
        if _fits(remaining, eff_b, eff_c):
            raw_chunks.append(remaining)
            break
        # Find longest prefix that fits byte & char budgets
        lo, hi = 1, len(remaining) if eff_c is None else min(len(remaining), eff_c)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if _fits(remaining[:mid], eff_b, eff_c):
                lo = mid
            else:
                hi = mid - 1
        cut = lo
        # Prefer paragraph or line break in the latter half of the slice
        cand = remaining[:cut]
        split_at = -1
        for sep in ("\n\n", "\n"):
            idx = cand.rfind(sep)
            if idx >= max(1, cut // 3):
                split_at = idx + len(sep)
                break
        if split_at <= 0:
            split_at = cut
        piece = remaining[:split_at].rstrip()
        if not piece:
            piece = remaining[:cut]
            split_at = cut
        raw_chunks.append(piece)
        remaining = remaining[split_at:].lstrip("\n")

    total = len(raw_chunks)
    if total == 1:
        return raw_chunks
    return [f"[{i}/{total}] {chunk}" for i, chunk in enumerate(raw_chunks, start=1)]


def sanitize_serverchan_title(title: str) -> str:
    single = re.sub(r"\s+", " ", str(title or "")).strip()
    return (single or "投资监测提醒")[:32]


def serverchan_endpoint(sendkey: str) -> str:
    m = _SC3_KEY_RE.match(sendkey.strip())
    if m:
        uid = m.group(1)
        return f"https://{uid}.push.ft07.com/send/{sendkey.strip()}.send"
    return f"https://sctapi.ftqq.com/{sendkey.strip()}.send"


def _wecom_url(pcfg: dict[str, Any]) -> str:
    raw = str(pcfg.get("webhook_url") or pcfg.get("key") or "").strip()
    if "://" in raw and not raw.lower().startswith("https://"):
        raise ValueError("WeCom webhook_url must use https:// (non-HTTPS scheme refused).")
    if raw.lower().startswith("https://"):
        return raw
    return f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={raw}"


def feishu_sign(timestamp: int | str, secret: str) -> str:
    """Compute Feishu/Lark custom bot HMAC-SHA256 signature: base64(hmac(f'{ts}\\n{secret}', b'', sha256))."""
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def dingtalk_sign(timestamp_ms: int | str, secret: str) -> str:
    """Compute DingTalk robot URL-encoded HMAC-SHA256 signature for timestamp (ms) + secret."""
    string_to_sign = f"{timestamp_ms}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), string_to_sign, digestmod=hashlib.sha256).digest()
    return quote_plus(base64.b64encode(digest).decode("utf-8"))


def _feishu_url(pcfg: dict[str, Any]) -> str:
    raw = str(pcfg.get("webhook_url") or "").strip()
    if not raw.lower().startswith("https://"):
        raise ValueError("Feishu webhook_url must use https:// (non-HTTPS scheme refused).")
    return raw


def _dingtalk_url(pcfg: dict[str, Any], now_cst: datetime) -> str:
    raw = str(pcfg.get("webhook_url") or "").strip()
    if not raw.lower().startswith("https://"):
        raise ValueError("DingTalk webhook_url must use https:// (non-HTTPS scheme refused).")
    secret = str(pcfg.get("secret") or "").strip()
    if not secret or _is_placeholder(secret):
        return raw
    ts_ms = str(int(now_cst.timestamp() * 1000))
    sig = dingtalk_sign(ts_ms, secret)
    parsed = urlsplit(raw)
    qs = f"{parsed.query}&timestamp={ts_ms}&sign={sig}" if parsed.query else f"timestamp={ts_ms}&sign={sig}"
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, qs, parsed.fragment))


def _smtp_to_addrs(pcfg: dict[str, Any]) -> list[str]:
    raw = pcfg.get("to_addrs")
    if isinstance(raw, str):
        candidates = [x.strip() for x in raw.split(",")]
    elif isinstance(raw, list):
        candidates = [str(x or "").strip() for x in raw]
    else:
        candidates = []
    return list(dict.fromkeys(addr for addr in candidates if addr and not _is_placeholder(addr)))


def _parse_smtp_settings(pcfg: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    host = str(pcfg.get("host") or "").strip()
    if _is_placeholder(host):
        return None, "missing smtp host"
    raw_port = pcfg.get("port")
    tls_raw = str(pcfg.get("tls_mode") or "").strip().lower()
    if raw_port is None or raw_port == "":
        port = 587 if tls_raw == "starttls" else 465
    elif isinstance(raw_port, bool):
        return None, "invalid smtp port (must be 1-65535)"
    else:
        try:
            port = int(raw_port)
        except (TypeError, ValueError):
            return None, "invalid smtp port (must be 1-65535)"
    if not (1 <= port <= 65535):
        return None, "invalid smtp port (must be 1-65535)"

    tls_mode = tls_raw or ("ssl" if port == 465 else "starttls")
    if tls_mode not in ("ssl", "starttls", "none"):
        return None, "invalid smtp tls_mode (expected ssl, starttls, or none)"
    allow_insecure = bool(pcfg.get("allow_insecure", False))
    if tls_mode == "none" and not allow_insecure:
        return None, "insecure unencrypted SMTP rejected (use tls_mode=ssl/starttls or explicit allow_insecure=true)"

    username = str(pcfg.get("username") or "").strip()
    password = str(pcfg.get("password") or "").strip()
    if _is_placeholder(username):
        username = ""
    if _is_placeholder(password):
        password = ""
    raw_from = str(pcfg.get("from_addr") or username or "")
    if re.search(r"[\r\n]", raw_from):
        return None, "invalid smtp from_addr (contains CR/LF)"
    from_addr = raw_from.strip()
    if _is_placeholder(from_addr):
        return None, "missing smtp from_addr/username"
    raw_to = pcfg.get("to_addrs")
    if isinstance(raw_to, str) and re.search(r"[\r\n]", raw_to):
        return None, "invalid smtp to_addrs (contains CR/LF)"
    if isinstance(raw_to, list) and any(re.search(r"[\r\n]", str(x or "")) for x in raw_to):
        return None, "invalid smtp to_addrs (contains CR/LF)"
    to_addrs = _smtp_to_addrs(pcfg)
    if not to_addrs:
        return None, "missing smtp to_addrs"
    if any(re.search(r"[\r\n]", addr) for addr in to_addrs):
        return None, "invalid smtp to_addrs (contains CR/LF)"
    timeout_raw = pcfg.get("timeout", 15)
    try:
        timeout = max(3, min(60, int(timeout_raw)))
    except (TypeError, ValueError):
        timeout = 15
    return {
        "host": host,
        "port": port,
        "tls_mode": tls_mode,
        "allow_insecure": allow_insecure,
        "username": username,
        "password": password,
        "from_addr": from_addr,
        "to_addrs": to_addrs,
        "subject_prefix": str(pcfg.get("subject_prefix") or "[GIR]").strip(),
        "timeout": timeout,
    }, "ok"


def _wxpusher_destinations(pcfg: dict[str, Any]) -> tuple[list[str], list[int]]:
    raw_uids = pcfg.get("uids")
    raw_topics = pcfg.get("topic_ids")
    uids = list(dict.fromkeys(
        value.strip() for value in (raw_uids if isinstance(raw_uids, list) else [])
        if isinstance(value, str) and not _is_placeholder(value)
    ))
    topics = list(dict.fromkeys(
        value for value in (raw_topics if isinstance(raw_topics, list) else [])
        if type(value) is int and value > 0
    ))
    return uids, topics


def _provider_configured(name: str, pcfg: dict[str, Any]) -> tuple[bool, str]:
    if not pcfg.get("enabled"):
        return False, "disabled"
    if name == "wecom_webhook":
        u = str(pcfg.get("webhook_url") or pcfg.get("key") or "").strip()
        if _is_placeholder(u):
            return False, "missing webhook_url/key"
        if "://" in u and not u.lower().startswith("https://"):
            return False, "webhook_url must use https://"
        return True, "ok"
    if name == "wxpusher":
        tok = str(pcfg.get("app_token") or "").strip()
        uids, topics = _wxpusher_destinations(pcfg)
        return (not _is_placeholder(tok) and bool(uids or topics)), "missing app_token or uids/topic_ids"
    if name == "pushplus":
        tok = str(pcfg.get("token") or "").strip()
        return (not _is_placeholder(tok)), "missing token"
    if name == "serverchan":
        sk = str(pcfg.get("sendkey") or "").strip()
        return (not _is_placeholder(sk)), "missing sendkey"
    if name == "bark":
        dk = str(pcfg.get("device_key") or "").strip()
        if _is_placeholder(dk):
            return False, "missing device_key"
        base = str(pcfg.get("base_url") or "https://api.day.app").strip()
        if not base.lower().startswith("https://"):
            return False, "base_url must use https://"
        return True, "ok"
    if name == "feishu_webhook":
        u = str(pcfg.get("webhook_url") or "").strip()
        if _is_placeholder(u):
            return False, "missing webhook_url"
        if not u.lower().startswith("https://"):
            return False, "webhook_url must use https://"
        return True, "ok"
    if name == "dingtalk_webhook":
        u = str(pcfg.get("webhook_url") or "").strip()
        if _is_placeholder(u):
            return False, "missing webhook_url"
        if not u.lower().startswith("https://"):
            return False, "webhook_url must use https://"
        return True, "ok"
    if name == "smtp_email":
        parsed, reason = _parse_smtp_settings(pcfg)
        return (parsed is not None), reason
    if name == "macos_osascript":
        return (sys.platform == "darwin"), "macOS only"
    return False, "unknown provider"


class _HttpResult(Exception):
    def __init__(self, msg: str, *, retryable: bool, http_status: int | None = None, api_code: Any = None):
        super().__init__(msg)
        self.retryable = retryable
        self.http_status = http_status
        self.api_code = api_code if type(api_code) in (int, str) else None


class Notifier:
    """Zero-dependency compliant multi-channel WeChat/OS alert dispatcher."""

    def __init__(
        self,
        config: NotifyConfig | None = None,
        *,
        dry_run: bool = False,
        now_fn: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.config = config if config is not None else load_notify_config()
        self.dry_run = bool(dry_run)
        self._now_fn = now_fn or (lambda: datetime.now(CST))
        self._sleep_fn = sleep_fn or time.sleep
        self._secrets = _collect_secrets(self.config)

    def _now(self) -> datetime:
        dt = self._now_fn()
        return dt.astimezone(CST) if dt.tzinfo is not None else dt.replace(tzinfo=CST)

    def has_ready_provider(self) -> bool:
        return any(
            _provider_configured(name, self.config.providers.get(name) or {})[0]
            for name in SUPPORTED_PROVIDERS
        )

    def _append_outbox(self, record: dict[str, Any]) -> None:
        path = self.config.outbox_path
        path.parent.mkdir(parents=True, exist_ok=True)
        safe = {key: redact_text(value, self._secrets) if isinstance(value, str) else value for key, value in record.items()}
        with _open_private(path, os.O_CREAT | os.O_APPEND | os.O_RDWR, "a+") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.write(json.dumps(safe, ensure_ascii=False) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _check_and_update_dedupe(self, provider: str, dedupe_key: str, severity: str, *, commit: bool) -> bool:
        """Return True if suppressed by active cooldown window."""
        cooldown = int(self.config.cooldown_seconds.get(severity, 900))
        if cooldown <= 0:
            return False
        path = self.config.dedupe_path
        now_ts = self._now().timestamp()
        compound = f"{provider}:{dedupe_key}"
        lock_path = path.with_name(f".{path.name}.lock")

        if self.dry_run:
            # Strict zero-local-write guarantee in --dry-run (never mkdir, open("a+"), or chmod)
            if not path.is_file():
                return False
            with contextlib.ExitStack() as stack:
                if lock_path.is_file():
                    lock_fh = stack.enter_context(lock_path.open("r", encoding="utf-8"))
                    fcntl.flock(lock_fh, fcntl.LOCK_SH)
                    stack.callback(fcntl.flock, lock_fh, fcntl.LOCK_UN)
                raw = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
            try:
                data = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                return False
            if not isinstance(data, dict):
                return False
            prev = data.get(compound)
            return isinstance(prev, (int, float)) and (now_ts - float(prev)) < cooldown

        path.parent.mkdir(parents=True, exist_ok=True)
        with _open_private(lock_path, os.O_CREAT | os.O_APPEND | os.O_RDWR, "a+") as lock_fh:
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
            try:
                raw = path.read_text(encoding="utf-8").strip() if path.is_file() else ""
                try:
                    data = json.loads(raw) if raw else {}
                except json.JSONDecodeError:
                    if path.is_file():
                        corrupt_path = path.with_name(f"{path.name}.corrupt.{int(now_ts)}")
                        try:
                            os.replace(path, corrupt_path)
                            os.chmod(corrupt_path, 0o600)
                        except OSError:
                            pass
                    data = {}
                if not isinstance(data, dict):
                    data = {}
                # Prune entries >48h old
                data = {k: v for k, v in data.items() if isinstance(v, (int, float)) and (now_ts - float(v)) < 172800}
                prev = data.get(compound)
                if isinstance(prev, (int, float)) and (now_ts - float(prev)) < cooldown:
                    return True
                if commit:
                    data[compound] = now_ts
                    serialized = (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
                    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
                    tmp_path = Path(tmp_name)
                    try:
                        with os.fdopen(fd, "wb") as tmp_fh:
                            tmp_fh.write(serialized)
                            tmp_fh.flush()
                            os.fchmod(tmp_fh.fileno(), 0o600)
                            os.fsync(tmp_fh.fileno())
                        os.replace(tmp_path, path)
                    except Exception:
                        tmp_path.unlink(missing_ok=True)
                        raise
                return False
            finally:
                fcntl.flock(lock_fh, fcntl.LOCK_UN)

    def _http_post_json(self, url: str, payload: dict[str, Any], *, timeout: int = 10) -> tuple[int, dict[str, Any]]:
        if not isinstance(url, str) or not url.strip().lower().startswith("https://"):
            raise ValueError("Outbound notification endpoint must use https:// (non-HTTPS scheme refused).")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/json; charset=utf-8",
                "User-Agent": "GlobalInvestmentResearch-Notifier/1.0",
            },
            method="POST",
        )
        ssl_ctx = build_ssl_context()
        opener = urllib.request.build_opener(
            _NoRedirectHandler,
            urllib.request.HTTPSHandler(context=ssl_ctx),
        )
        open_fn = (
            urllib.request.urlopen
            if urllib.request.urlopen is not _DEFAULT_URLOPEN
            else opener.open
        )
        try:
            with call_opener(
                open_fn, req, timeout=timeout, context=ssl_ctx,
            ) as resp:
                status = int(getattr(resp, "status", 200))
                raw = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            raw_err = (exc.read().decode("utf-8", errors="replace") if exc.fp is not None else "")[:300]
            raise _HttpResult(
                f"HTTP {code}: {raw_err}",
                retryable=(code == 429 or code >= 500),
                http_status=code,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise _HttpResult(f"Network error: {exc}", retryable=True) from exc

        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise _HttpResult(f"Invalid JSON response: {raw[:200]}", retryable=False, http_status=status) from exc
        if not isinstance(parsed, dict):
            parsed = {"raw": parsed}
        return status, parsed

    def _build_chunks_and_payloads(
        self, provider: str, pcfg: dict[str, Any], msg: AlertMessage, now_cst: datetime
    ) -> list[tuple[str, dict[str, Any]]]:
        ts_hhmm = now_cst.strftime("%H:%M")
        sev = msg.normalized_severity()
        stamped_title = f"[{ts_hhmm} {sev}] {msg.title}".strip()
        full_md = f"## {msg.title}\n\n{msg.body_md}".strip()
        if msg.url and msg.url not in full_md:
            full_md = f"{full_md}\n\n详情链接：{msg.url}"

        if provider == "wecom_webhook":
            msgtype = str(pcfg.get("msgtype") or "markdown").strip()
            budget = 1900 if msgtype == "text" else 3800
            chunks = chunk_text(full_md, max_bytes=budget)
            url = _wecom_url(pcfg)
            if msgtype == "text":
                return [(url, {"msgtype": "text", "text": {"content": c}}) for c in chunks]
            return [(url, {"msgtype": "markdown", "markdown": {"content": c}}) for c in chunks]

        if provider == "wxpusher":
            chunks = chunk_text(full_md, max_bytes=28000, max_chars=36000)
            url = "https://wxpusher.zjiecode.com/api/send/message"
            uids, topics = _wxpusher_destinations(pcfg)
            summary = stamped_title[:100]
            content_type = int(pcfg.get("content_type", 3))
            out: list[tuple[str, dict[str, Any]]] = []
            for c in chunks:
                payload: dict[str, Any] = {
                    "appToken": str(pcfg["app_token"]).strip(),
                    "content": c,
                    "summary": summary,
                    "contentType": content_type,
                    "uids": uids,
                    "topicIds": topics,
                    "verifyPayType": 0,
                }
                if msg.url:
                    payload["url"] = msg.url[:1000]
                out.append((url, payload))
            return out

        if provider == "pushplus":
            chunks = chunk_text(full_md, max_bytes=40000, max_chars=18000)
            url = "https://www.pushplus.plus/send"
            out = []
            for c in chunks:
                payload = {
                    "token": str(pcfg["token"]).strip(),
                    "title": stamped_title[:100],
                    "content": c,
                    "template": str(pcfg.get("template") or "markdown"),
                    "channel": str(pcfg.get("channel") or "wechat"),
                }
                if pcfg.get("topic"):
                    payload["topic"] = str(pcfg["topic"])
                out.append((url, payload))
            return out

        if provider == "serverchan":
            sc_body = msg.body_md if msg.body_md else msg.title
            if msg.url and msg.url not in sc_body:
                sc_body = f"{sc_body}\n\n详情链接：{msg.url}"
            chunks = chunk_text(sc_body, max_bytes=28000)
            sendkey = str(pcfg["sendkey"]).strip()
            url = serverchan_endpoint(sendkey)
            sc_title = sanitize_serverchan_title(stamped_title)
            short = re.sub(r"\s+", " ", msg.body_md or msg.title).strip()[:64]
            out = []
            for c in chunks:
                payload = {"title": sc_title, "desp": c, "short": short}
                if not _SC3_KEY_RE.match(sendkey):
                    payload["noip"] = 1
                else:
                    payload["tags"] = f"{sev}|{msg.category}"
                out.append((url, payload))
            return out

        if provider == "bark":
            chunks = chunk_text(msg.body_md or msg.title, max_bytes=3500)
            base = str(pcfg.get("base_url") or "https://api.day.app").strip().rstrip("/")
            if not base.lower().startswith("https://"):
                raise ValueError("Bark base_url must use https://.")
            url = f"{base}/push"
            level = "critical" if sev == "P0" else ("timeSensitive" if sev == "P1" else "active")
            out = []
            for c in chunks:
                payload = {
                    "device_key": str(pcfg["device_key"]).strip(),
                    "title": stamped_title[:100],
                    "body": c,
                    "level": level,
                    "sound": "alarm" if sev == "P0" else "minuet",
                    "group": "GIR-Monitor",
                }
                if sev == "P0":
                    payload["volume"] = 10
                if msg.url:
                    payload["url"] = msg.url[:1000]
                out.append((url, payload))
            return out

        if provider == "feishu_webhook":
            url = _feishu_url(pcfg)
            msg_type = str(pcfg.get("msg_type") or "interactive").strip().lower()
            chunks = chunk_text(full_md, max_bytes=24000)
            secret = str(pcfg.get("secret") or "").strip()
            has_secret = bool(secret and not _is_placeholder(secret))
            ts_str = str(int(now_cst.timestamp()))
            sign_val = feishu_sign(ts_str, secret) if has_secret else ""
            header_template = "red" if sev == "P0" else ("orange" if sev == "P1" else "blue")
            out = []
            for c in chunks:
                if msg_type == "text":
                    payload = {"msg_type": "text", "content": {"text": c}}
                else:
                    payload = {
                        "msg_type": "interactive",
                        "card": {
                            "header": {
                                "title": {"tag": "plain_text", "content": stamped_title[:100]},
                                "template": header_template,
                            },
                            "elements": [{"tag": "markdown", "content": c}],
                        },
                    }
                if has_secret:
                    payload["timestamp"] = ts_str
                    payload["sign"] = sign_val
                out.append((url, payload))
            return out

        if provider == "dingtalk_webhook":
            url = _dingtalk_url(pcfg, now_cst)
            msgtype = str(pcfg.get("msgtype") or "markdown").strip().lower()
            chunks = chunk_text(full_md, max_bytes=18000)
            out = []
            for c in chunks:
                if msgtype == "text":
                    payload = {"msgtype": "text", "text": {"content": c}}
                else:
                    payload = {
                        "msgtype": "markdown",
                        "markdown": {"title": stamped_title[:100], "text": c},
                    }
                out.append((url, payload))
            return out

        raise ValueError(f"Unsupported HTTP provider: {provider}")

    def _validate_api_response(
        self, provider: str, status: int, data: dict[str, Any], payload: dict[str, Any],
    ) -> tuple[Any, str | None]:
        if provider == "wecom_webhook":
            errcode = data.get("errcode")
            if status == 200 and type(errcode) is int and errcode == 0:
                return errcode, "wecom:ok"
            raise _HttpResult(
                f"WeCom error {errcode}: {data.get('errmsg', '')}",
                retryable=(errcode in (-1, 9300000, 45009)),
                http_status=status,
                api_code=errcode,
            )
        if provider == "wxpusher":
            code = data.get("code")
            items = data.get("data") if isinstance(data.get("data"), list) else []
            expected = len(payload["uids"]) + len(payload["topicIds"])
            items_ok = expected > 0 and len(items) == expected and all(
                isinstance(it, dict) and it.get("code") == 1000 for it in items
            )
            if status == 200 and code == 1000 and data.get("success") is True and items_ok:
                receipt = str(items[0].get("messageContentId") or items[0].get("messageId") or "accepted")
                return code, receipt
            raise _HttpResult(
                f"WxPusher error {code}: {data.get('msg', '')}",
                retryable=(code not in (1000, 1001, 1002, 1005)),
                http_status=status,
                api_code=code,
            )
        if provider == "pushplus":
            code = data.get("code")
            if status == 200 and code == 200:
                return code, str(data.get("data") or "ok")
            raise _HttpResult(
                f"PushPlus error {code}: {data.get('msg', '')}",
                retryable=(code == 900),
                http_status=status,
                api_code=code,
            )
        if provider == "serverchan":
            code = data.get("code")
            inner = data.get("data") if isinstance(data.get("data"), dict) else {}
            errno = inner.get("errno", 0)
            if status == 200 and type(code) is int and code == 0 and type(errno) is int and errno == 0:
                return code, str(inner.get("pushid") or "ok")
            raise _HttpResult(
                f"ServerChan error code={code} errno={errno}: {data.get('message') or data.get('info') or ''}",
                retryable=False,
                http_status=status,
                api_code=code,
            )
        if provider == "bark":
            code = data.get("code")
            if status == 200 and code == 200:
                return code, "bark:ok"
            raise _HttpResult(
                f"Bark error {code}: {data.get('message', '')}",
                retryable=(status >= 500 or status == 429),
                http_status=status,
                api_code=code,
            )
        if provider == "feishu_webhook":
            code = data.get("code") if "code" in data else data.get("StatusCode")
            if status == 200 and type(code) is int and code == 0:
                return code, "feishu:ok"
            raise _HttpResult(
                f"Feishu error {code}: {data.get('msg') or data.get('StatusMessage') or ''}",
                retryable=(status == 429 or status >= 500 or code in (9499, 11232)),
                http_status=status,
                api_code=code,
            )
        if provider == "dingtalk_webhook":
            errcode = data.get("errcode")
            if status == 200 and type(errcode) is int and errcode == 0:
                return errcode, "dingtalk:ok"
            raise _HttpResult(
                f"DingTalk error {errcode}: {data.get('errmsg', '')}",
                retryable=(status == 429 or status >= 500 or errcode in (-1, 130101)),
                http_status=status,
                api_code=errcode,
            )
        return None, None

    def _send_smtp_email(self, pcfg: dict[str, Any], msg: AlertMessage, now_cst: datetime) -> DeliveryResult:
        t0 = time.monotonic()
        settings, reason = _parse_smtp_settings(pcfg)
        if settings is None:
            return DeliveryResult("smtp_email", "failed", 0, 0, error=reason)
        sev = msg.normalized_severity()
        ts_hhmm = now_cst.strftime("%H:%M")
        prefix = settings["subject_prefix"]
        subject = f"{prefix} [{ts_hhmm} {sev}] {msg.title}".strip() if prefix else f"[{ts_hhmm} {sev}] {msg.title}".strip()
        subject = re.sub(r"[\r\n]+", " ", subject).strip()
        body = f"{msg.title}\n\n{msg.body_md}".strip()
        if msg.url and msg.url not in body:
            body = f"{body}\n\n详情链接：{msg.url}"

        email_msg = EmailMessage()
        email_msg["Subject"] = subject[:200]
        email_msg["From"] = settings["from_addr"]
        email_msg["To"] = ", ".join(settings["to_addrs"])
        email_msg["Date"] = email.utils.format_datetime(now_cst)
        email_msg.set_content(body, subtype="plain", charset="utf-8")

        tls_mode = settings["tls_mode"]
        ctx = build_ssl_context()
        try:
            if tls_mode == "ssl":
                with smtplib.SMTP_SSL(
                    settings["host"], settings["port"], timeout=settings["timeout"], context=ctx
                ) as client:
                    if settings["username"] and settings["password"]:
                        client.login(settings["username"], settings["password"])
                    client.send_message(email_msg)
            elif tls_mode == "starttls":
                with smtplib.SMTP(settings["host"], settings["port"], timeout=settings["timeout"]) as client:
                    client.ehlo()
                    client.starttls(context=ctx)
                    client.ehlo()
                    if settings["username"] and settings["password"]:
                        client.login(settings["username"], settings["password"])
                    client.send_message(email_msg)
            elif tls_mode == "none" and settings["allow_insecure"]:
                with smtplib.SMTP(settings["host"], settings["port"], timeout=settings["timeout"]) as client:
                    client.ehlo()
                    if settings["username"] and settings["password"]:
                        client.login(settings["username"], settings["password"])
                    client.send_message(email_msg)
            else:
                raise ValueError("Refusing insecure unencrypted SMTP delivery.")
            ms = int((time.monotonic() - t0) * 1000)
            return DeliveryResult(
                "smtp_email",
                "sent",
                1,
                1,
                receipt=f"smtp:{len(settings['to_addrs'])}_recipients",
                latency_ms=ms,
            )
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return DeliveryResult(
                "smtp_email",
                "failed",
                1,
                1,
                error=redact_text(str(exc), self._secrets),
                latency_ms=ms,
            )

    def _send_macos_osascript(self, msg: AlertMessage) -> DeliveryResult:
        t0 = time.monotonic()
        sev = msg.normalized_severity()
        subtitle = f"{sev} · {msg.category}"
        body = re.sub(r"\s+", " ", msg.body_md or msg.title).strip()[:240]
        sound = "Ping" if sev == "P0" else "default"
        script = (
            "on run argv\n"
            "  display notification (item 2 of argv) with title (item 1 of argv) "
            "subtitle (item 3 of argv) sound name (item 4 of argv)\n"
            "end run"
        )
        try:
            proc = subprocess.run(
                ["osascript", "-e", script, "--", msg.title[:100], body, subtitle, sound],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5,
                check=False,
            )
            ms = int((time.monotonic() - t0) * 1000)
            if proc.returncode == 0:
                return DeliveryResult("macos_osascript", "sent", 1, 1, receipt="osascript:ok", latency_ms=ms)
            return DeliveryResult(
                "macos_osascript", "failed", 1, 1, error=redact_text(proc.stderr.strip(), self._secrets), latency_ms=ms
            )
        except Exception as exc:
            ms = int((time.monotonic() - t0) * 1000)
            return DeliveryResult(
                "macos_osascript", "failed", 1, 1, error=redact_text(str(exc), self._secrets), latency_ms=ms
            )

    def _record_dedupe(self, result: DeliveryResult, msg: AlertMessage, severity: str) -> DeliveryResult:
        if result.status == "sent" and msg.dedupe_key:
            try:
                self._check_and_update_dedupe(result.provider, msg.dedupe_key, severity, commit=True)
            except OSError as exc:
                return dataclasses.replace(result, audit_error=redact_text(f"dedupe: {exc}", self._secrets))
        return result

    def _deliver_one(self, provider: str, pcfg: dict[str, Any], msg: AlertMessage, now_cst: datetime) -> DeliveryResult:
        sev = msg.normalized_severity()
        min_sev = str(pcfg.get("min_severity") or "P2").strip().upper()
        if min_sev in SEVERITY_RANK and SEVERITY_RANK[sev] > SEVERITY_RANK[min_sev]:
            return DeliveryResult(provider, "skipped_severity", 0, 0)

        bypass = sev == "P0" or bool(msg.bypass_quiet_hours)
        if self.config.quiet_enabled and not bypass and is_in_quiet_hours(now_cst, self.config.quiet_start, self.config.quiet_end):
            return DeliveryResult(provider, "suppressed_quiet", 0, 0)

        if msg.dedupe_key and not self.dry_run:
            # The cooldown key is independent of the message body and its number of chunks.
            bucket = hashlib.sha256(f"{provider}:{msg.dedupe_key}".encode()).hexdigest()[:2]
            lock_path = self.config.dedupe_path.with_suffix(f".delivery-{bucket}.lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with _open_private(lock_path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                return self._deliver_checked(provider, pcfg, msg, now_cst, sev)
        return self._deliver_checked(provider, pcfg, msg, now_cst, sev)

    def _deliver_checked(self, provider, pcfg, msg, now_cst, sev):
        if msg.dedupe_key:
            if self._check_and_update_dedupe(provider, msg.dedupe_key, sev, commit=False):
                return DeliveryResult(provider, "suppressed_dedupe", 0, 0)

        if provider == "macos_osascript":
            if self.dry_run:
                return DeliveryResult(provider, "dry_run", 1, 0, receipt="dry_run:osascript")
            return self._record_dedupe(self._send_macos_osascript(msg), msg, sev)

        if provider == "smtp_email":
            if self.dry_run:
                return DeliveryResult(provider, "dry_run", 1, 0, receipt="dry_run:smtp_email")
            return self._record_dedupe(self._send_smtp_email(pcfg, msg, now_cst), msg, sev)

        payloads = self._build_chunks_and_payloads(provider, pcfg, msg, now_cst)
        if self.dry_run:
            return DeliveryResult(provider, "dry_run", len(payloads), 0, receipt=f"dry_run:{len(payloads)}_chunks")

        if len(payloads) <= 1:
            return self._send_chunks(provider, msg, sev, payloads)

        # Persist only opaque route/message hashes and acknowledged part numbers.
        # Keep the same confirmation journal across process restarts and changing timestamps in titles.
        route = json.dumps(pcfg, ensure_ascii=False, sort_keys=True)
        version = [provider, route, sev, msg.dedupe_key, msg.title, msg.body_md, msg.url]
        message_id = hashlib.sha256(json.dumps(version, ensure_ascii=False).encode()).hexdigest()
        journal = self.config.dedupe_path.with_suffix(".parts.sqlite3")
        journal.parent.mkdir(parents=True, exist_ok=True)
        parts_lock = journal.with_suffix(f".{message_id[0]}.lock")
        with _open_private(parts_lock, os.O_CREAT | os.O_APPEND | os.O_WRONLY, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if msg.dedupe_key and self._check_and_update_dedupe(provider, msg.dedupe_key, sev, commit=False):
                return DeliveryResult(provider, "suppressed_dedupe", 0, 0)
            if not journal.exists():
                try:
                    jfd = os.open(journal, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    os.close(jfd)
                except FileExistsError:
                    pass
            else:
                try:
                    os.chmod(journal, 0o600)
                except OSError:
                    pass
            with contextlib.closing(sqlite3.connect(journal)) as conn:
                try:
                    os.chmod(journal, 0o600)
                except OSError:
                    pass
                conn.execute("CREATE TABLE IF NOT EXISTS parts (message TEXT, part INTEGER, accepted REAL, "
                             "PRIMARY KEY(message, part))")
                with conn:
                    conn.execute("DELETE FROM parts WHERE accepted < ?", (now_cst.timestamp() - 172800,))
                result = self._send_chunks(provider, msg, sev, payloads, conn=conn, message_id=message_id)
                if result.status == "sent" and not result.audit_error:
                    with conn:
                        conn.execute("DELETE FROM parts WHERE message = ?", (message_id,))
                return result

    def _send_chunks(self, provider, msg, sev, payloads, *, conn=None, message_id=None):
        pacing = {
            "wecom_webhook": 3.2,
            "wxpusher": 1.1,
            "pushplus": 12.5,
            "serverchan": 1.5,
            "bark": 0.5,
            "feishu_webhook": 1.0,
            "dingtalk_webhook": 3.2,
        }.get(provider, 1.0)
        backoffs = (1.0, 2.5, 5.0)
        t0 = time.monotonic()
        total_attempts = 0
        last_status: int | None = None
        last_code: Any = None
        last_receipt: str | None = None

        for idx, (url, payload) in enumerate(payloads):
            if conn is not None and conn.execute("SELECT 1 FROM parts WHERE message=? AND part=?",
                                                (message_id, idx)).fetchone():
                continue
            if idx > 0:
                self._sleep_fn(pacing)
            for attempt in range(1, 4):
                total_attempts += 1
                try:
                    st, data = self._http_post_json(url, payload)
                    last_status = st
                    last_code, last_receipt = self._validate_api_response(provider, st, data, payload)
                    if conn is not None:
                        with conn:
                            conn.execute("INSERT INTO parts VALUES (?, ?, ?)", (message_id, idx, self._now().timestamp()))
                    break
                except _HttpResult as err:
                    last_status = err.http_status
                    last_code = redact_text(err.api_code, self._secrets) if isinstance(err.api_code, str) else err.api_code
                    if not err.retryable or attempt >= 3:
                        ms = int((time.monotonic() - t0) * 1000)
                        return DeliveryResult(
                            provider=provider,
                            status="failed",
                            chunks=len(payloads),
                            attempts=total_attempts,
                            http_status=last_status,
                            api_code=last_code,
                            error=redact_text(str(err), self._secrets),
                            latency_ms=ms,
                        )
                    self._sleep_fn(backoffs[attempt - 1])

        ms = int((time.monotonic() - t0) * 1000)
        result = DeliveryResult(
            provider=provider,
            status="sent",
            chunks=len(payloads),
            attempts=total_attempts,
            http_status=last_status,
            api_code=last_code,
            receipt=redact_text(last_receipt, self._secrets) if last_receipt is not None else None,
            latency_ms=ms,
        )
        return self._record_dedupe(result, msg, sev)

    def send(self, msg: AlertMessage, *, providers: list[str] | None = None) -> list[DeliveryResult]:
        now_cst = self._now()
        sev = msg.normalized_severity()
        targets = providers if providers is not None else list(SUPPORTED_PROVIDERS)
        results: list[DeliveryResult] = []
        body_hash = hashlib.sha256((msg.body_md or "").encode("utf-8")).hexdigest()[:16]

        quiet_queued = False
        for pname in targets:
            if pname not in SUPPORTED_PROVIDERS:
                results.append(DeliveryResult(pname, "failed", 0, 0, error=f"Unsupported provider: {pname}"))
                continue
            pcfg = self.config.providers.get(pname) or {}
            ok, reason = _provider_configured(pname, pcfg)
            if not ok:
                is_security_error = any(tok in reason.lower() for tok in ("https://", "insecure", "tls_mode", "cr/lf"))
                if providers is not None or (pcfg.get("enabled") and is_security_error):
                    results.append(DeliveryResult(pname, "failed", 0, 0, error=f"Provider not ready: {reason}"))
                continue
            try:
                res = self._deliver_one(pname, pcfg, msg, now_cst)
            except Exception as exc:
                res = DeliveryResult(pname, "failed", 0, 1, error=redact_text(str(exc), self._secrets))
            if (
                res.status == "suppressed_quiet"
                and sev in ("P1", "P2")
                and self.config.digest_queue_enabled
                and not quiet_queued
                and not self.dry_run
            ):
                quiet_queued = True
                try:
                    enqueue_digest_item(
                        msg,
                        config=self.config,
                        now_cst=now_cst,
                        dry_run=False,
                        secrets=self._secrets,
                    )
                except OSError as exc:
                    audit_errors = [error for error in (res.audit_error, redact_text(f"digest_queue: {exc}", self._secrets)) if error]
                    res = dataclasses.replace(res, audit_error=" | ".join(audit_errors))
            if not self.dry_run:
                try:
                    self._append_outbox(
                        {
                            "timestamp_cst": now_cst.isoformat(timespec="seconds"),
                            "severity": sev,
                            "category": msg.category,
                            "title": msg.title,
                            "body_sha256": body_hash,
                            "dedupe_key": msg.dedupe_key,
                            **dataclasses.asdict(res),
                        }
                    )
                except OSError as exc:
                    audit_errors = [error for error in (res.audit_error, redact_text(f"outbox: {exc}", self._secrets)) if error]
                    res = dataclasses.replace(res, audit_error=" | ".join(audit_errors))
            results.append(res)
        return results


def is_digest_flush_window(
    now_cst: datetime,
    flush_times: Sequence[str] = DEFAULT_DIGEST_FLUSH_TIMES,
    *,
    window_minutes: int = 10,
) -> bool:
    """Return True if now_cst is within [t, t + window_minutes) of any scheduled flush time (e.g. 07:20/17:50 CST)."""
    dt = now_cst.astimezone(CST) if now_cst.tzinfo is not None else now_cst.replace(tzinfo=CST)
    cur = dt.hour * 60 + dt.minute
    span = max(1, int(window_minutes))
    for hhmm in flush_times:
        if not isinstance(hhmm, str) or not _HHMM_RE.match(hhmm.strip()):
            continue
        h, m = (int(x) for x in hhmm.strip().split(":"))
        target = h * 60 + m
        if (cur - target) % 1440 < span:
            return True
    return False


def read_digest_queue(queue_path: Path) -> list[dict[str, Any]]:
    """Read queued digest items strictly read-only without creating files or directories."""
    if not queue_path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for raw_line in queue_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("title"):
            items.append(obj)
    return items


def enqueue_digest_item(
    msg: AlertMessage,
    *,
    queue_path: Path | None = None,
    config: NotifyConfig | None = None,
    now_cst: datetime | None = None,
    dry_run: bool = False,
    secrets: list[str] | None = None,
) -> dict[str, Any]:
    """Store a quiet-hours P1 or P2 alert into a 0o600 private JSONL queue (strict zero-write in dry_run)."""
    path = (
        queue_path
        if queue_path is not None
        else (config.digest_queue_path if (config is not None and config.digest_queue_path is not None) else DEFAULT_DIGEST_QUEUE_PATH)
    )
    _validate_state_output_path(path, "digest_queue_path")
    now_dt = now_cst if now_cst is not None else datetime.now(CST)
    now_dt = now_dt.astimezone(CST) if now_dt.tzinfo is not None else now_dt.replace(tzinfo=CST)
    sev = msg.normalized_severity()
    sec_list = list(secrets) if secrets is not None else (_collect_secrets(config) if config is not None else [])
    record: dict[str, Any] = {
        "queued_at_cst": now_dt.isoformat(timespec="seconds"),
        "severity": sev,
        "category": msg.category,
        "title": redact_text(msg.title, sec_list),
        "body_md": redact_text(msg.body_md, sec_list),
        "url": redact_text(msg.url, sec_list) if msg.url else None,
        "dedupe_key": msg.dedupe_key,
    }
    if dry_run:
        return {**record, "status": "dry_run_queued"}

    path.parent.mkdir(parents=True, exist_ok=True)
    with _open_private(path, os.O_CREAT | os.O_APPEND | os.O_RDWR, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
    return {**record, "status": "queued"}


def render_digest_summary(items: list[dict[str, Any]], now_cst: datetime) -> AlertMessage:
    """Batch queued quiet-hours P1 & P2 alerts into a single clean summary AlertMessage."""
    now_dt = now_cst.astimezone(CST) if now_cst.tzinfo is not None else now_cst.replace(tzinfo=CST)
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for item in items:
        key = str(item.get("dedupe_key") or item.get("title") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    deduped.sort(key=lambda r: (SEVERITY_RANK.get(str(r.get("severity") or "P2").upper(), 2), str(r.get("queued_at_cst") or "")))
    p1_cnt = sum(1 for r in deduped if str(r.get("severity") or "").upper() == "P1")
    p2_cnt = sum(1 for r in deduped if str(r.get("severity") or "").upper() == "P2")
    other_cnt = len(deduped) - p1_cnt - p2_cnt
    sev = "P1" if (p1_cnt > 0 or other_cnt > 0) else "P2"
    stamp = now_dt.strftime("%Y-%m-%d %H:%M CST")
    title = f"静默时段与常规汇总（共 {len(deduped)} 条：P1 {p1_cnt} / P2 {p2_cnt}）"

    lines = [
        f"- **汇总时间**：{stamp}",
        f"- **条目统计**：共 {len(deduped)} 条（P1 {p1_cnt} 条 / P2 {p2_cnt} 条）",
        "",
    ]
    for idx, item in enumerate(deduped, start=1):
        it_sev = str(item.get("severity") or "P2").upper()
        it_cat = str(item.get("category") or "market")
        it_ts = str(item.get("queued_at_cst") or "")
        it_title = str(item.get("title") or "").strip()
        it_body = re.sub(r"\s+", " ", str(item.get("body_md") or "")).strip()[:220]
        it_url = str(item.get("url") or "").strip()
        lines.append(f"{idx}. **[{it_sev} · {it_cat}] {it_title}**" + (f"（{it_ts}）" if it_ts else ""))
        if it_body and it_body != it_title:
            lines.append(f"   - {it_body}")
        if it_url:
            lines.append(f"   - 链接：{it_url}")

    return AlertMessage(
        title=title,
        body_md="\n".join(lines),
        severity=sev,
        category="digest_summary",
        bypass_quiet_hours=True,
    )


def flush_digest_queue(
    config: NotifyConfig | None = None,
    *,
    queue_path: Path | None = None,
    providers: list[str] | None = None,
    dry_run: bool = False,
    now_cst: datetime | None = None,
    notifier: Notifier | None = None,
) -> dict[str, Any]:
    """Batch and deliver all queued digest items as one summary message; zero disk writes in dry_run."""
    cfg = config if config is not None else (notifier.config if notifier is not None else load_notify_config())
    path = (
        queue_path
        if queue_path is not None
        else (cfg.digest_queue_path if cfg.digest_queue_path is not None else DEFAULT_DIGEST_QUEUE_PATH)
    )
    _validate_state_output_path(path, "digest_queue_path")
    now_dt = now_cst if now_cst is not None else datetime.now(CST)
    now_dt = now_dt.astimezone(CST) if now_dt.tzinfo is not None else now_dt.replace(tzinfo=CST)
    eff_notifier = (
        notifier
        if notifier is not None
        else Notifier(cfg, dry_run=dry_run, now_fn=lambda: now_dt)
    )

    if dry_run or eff_notifier.dry_run:
        items = read_digest_queue(path)
        if not items:
            return {"status": "empty", "queued_count": 0, "flushed_count": 0, "results": []}
        summary_msg = render_digest_summary(items, now_dt)
        results = eff_notifier.send(summary_msg, providers=providers)
        return {
            "status": "dry_run",
            "queued_count": len(items),
            "flushed_count": 0,
            "summary_title": summary_msg.title,
            "summary_body": summary_msg.body_md,
            "results": [dataclasses.asdict(r) for r in results],
        }

    try:
        fh = _open_private(path, os.O_RDWR, "r+b")
    except FileNotFoundError:
        return {"status": "empty", "queued_count": 0, "flushed_count": 0, "results": []}

    with fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            fh.seek(0)
            snapshot_bytes = fh.read()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)

    items: list[dict[str, Any]] = []
    for raw_line in snapshot_bytes.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and obj.get("title"):
            items.append(obj)
    if not items:
        return {"status": "empty", "queued_count": 0, "flushed_count": 0, "results": []}

    # Release LOCK_EX before blocking network delivery so concurrent enqueues never stall.
    summary_msg = render_digest_summary(items, now_dt)
    results = eff_notifier.send(summary_msg, providers=providers)
    delivered = any(r.status == "sent" for r in results)
    if delivered:
        try:
            with _open_private(path, os.O_RDWR, "r+b") as fh2:
                fcntl.flock(fh2, fcntl.LOCK_EX)
                try:
                    fh2.seek(0)
                    current_bytes = fh2.read()
                    if current_bytes.startswith(snapshot_bytes):
                        remaining_bytes = current_bytes[len(snapshot_bytes):]
                    else:
                        sent_lines = set(snapshot_bytes.splitlines(keepends=True))
                        remaining_bytes = b"".join(
                            ln for ln in current_bytes.splitlines(keepends=True)
                            if ln not in sent_lines
                        )
                    fh2.seek(0)
                    fh2.write(remaining_bytes)
                    fh2.truncate(len(remaining_bytes))
                    fh2.flush()
                    os.fsync(fh2.fileno())
                finally:
                    fcntl.flock(fh2, fcntl.LOCK_UN)
        except FileNotFoundError:
            pass
        status = "flushed"
    elif not results:
        status = "no_provider_configured"
    else:
        status = "failed"
    return {
        "status": status,
        "queued_count": len(items),
        "flushed_count": len(items) if delivered else 0,
        "summary_title": summary_msg.title,
        "results": [dataclasses.asdict(r) for r in results],
    }


def run_doctor(cfg: NotifyConfig) -> dict[str, Any]:
    report: dict[str, Any] = {
        "config_source": cfg.config_source,
        "quiet_hours": {"enabled": cfg.quiet_enabled, "start": cfg.quiet_start, "end": cfg.quiet_end},
        "outbox_path": str(cfg.outbox_path),
        "digest_queue_path": str(cfg.digest_queue_path),
        "digest_flush_times": list(cfg.digest_flush_times),
        "warnings": list(cfg.warnings),
        "providers": {},
    }
    for pname in SUPPORTED_PROVIDERS:
        pcfg = cfg.providers.get(pname) or {}
        ready, reason = _provider_configured(pname, pcfg)
        entry: dict[str, Any] = {
            "enabled": bool(pcfg.get("enabled")),
            "ready": ready,
            "min_severity": str(pcfg.get("min_severity") or "P2"),
            "status": "ready" if ready else reason,
        }
        if pname in ("feishu_webhook", "dingtalk_webhook") and pcfg.get("enabled"):
            sec = str(pcfg.get("secret") or "").strip()
            entry["signed"] = bool(sec and not _is_placeholder(sec))
        if pname == "smtp_email" and pcfg.get("enabled"):
            parsed, _ = _parse_smtp_settings(pcfg)
            if parsed is not None:
                entry["host"] = parsed["host"]
                entry["port"] = parsed["port"]
                entry["tls_mode"] = parsed["tls_mode"]
                entry["recipients_count"] = len(parsed["to_addrs"])
        report["providers"][pname] = entry
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Compliant zero-dependency WeChat, Feishu, DingTalk, SMTP & OS alert notifier.")
    p.add_argument("--config", type=Path, default=None, help="External notify.json path (outside git & gold/equity).")
    p.add_argument("--severity", default="P1", choices=tuple(SEVERITY_RANK), help="Alert severity (P0 bypasses quiet hours).")
    p.add_argument("--category", default="market", help="Alert category.")
    p.add_argument("--title", default="", help="Alert title.")
    p.add_argument("--body", default="", help="Alert Markdown body.")
    p.add_argument("--url", default=None, help="Optional detail link.")
    p.add_argument("--dedupe-key", default=None, help="Optional cooldown deduplication key.")
    p.add_argument("--provider", default=None, help="Comma-separated provider subset.")
    p.add_argument("--dry-run", action="store_true", help="Preview routing without sending or writing local state.")
    p.add_argument("--doctor", action="store_true", help="Inspect config safety & ready providers (secrets redacted).")
    p.add_argument("--test", action="store_true", help="Send a safe P2 timestamped connectivity test message.")
    p.add_argument("--flush-digest", action="store_true", help="Batch and send queued quiet-hours/P2 digest items as one summary.")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        cfg = load_notify_config(config_path=args.config)
    except Exception as exc:
        print(f"[FAIL] Config error: {exc}", file=sys.stderr)
        return 2

    for w in cfg.warnings:
        print(w, file=sys.stderr)

    if args.doctor:
        print(json.dumps(run_doctor(cfg), ensure_ascii=False, indent=2))
        return 0

    prov_list = [x.strip() for x in args.provider.split(",") if x.strip()] if args.provider else None
    if args.flush_digest:
        flush_res = flush_digest_queue(cfg, providers=prov_list, dry_run=args.dry_run)
        print(json.dumps(flush_res, ensure_ascii=False, indent=2))
        if flush_res.get("status") == "failed":
            return 1
        return 0

    if args.test:
        now_s = datetime.now(CST).strftime("%Y-%m-%d %H:%M CST")
        msg = AlertMessage(
            title=f"[TEST] 全球投研实时监测连通性测试 ({now_s})",
            body_md="这是一条合规推送连通性自检消息。\n\n- 状态：配置加载正常，脱敏与去重门禁就绪\n- 说明：本通道仅在强信号（P0/P1）时推送，严守防刷屏冷却。",
            severity="P2",
            category="test",
            url="https://nanless.github.io/global-investment-research/",
            bypass_quiet_hours=True,
        )
    else:
        if not args.title:
            print("[FAIL] --title is required unless --doctor, --test, or --flush-digest is set.", file=sys.stderr)
            return 2
        msg = AlertMessage(
            title=args.title,
            body_md=args.body or args.title,
            severity=args.severity,
            category=args.category,
            url=args.url,
            dedupe_key=args.dedupe_key,
        )

    notifier = Notifier(cfg, dry_run=args.dry_run)
    results = notifier.send(msg, providers=prov_list)
    print(json.dumps([dataclasses.asdict(r) for r in results], ensure_ascii=False, indent=2))
    if any(r.status == "failed" for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
