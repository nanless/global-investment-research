"""Pure-stdlib resilient provider manager with probe-token circuit breaker & negative cache.

Inspired by `daily_stock_analysis` reliability patterns and implemented in 100% Python
standard library for deterministic offline testing and production data-source isolation:
  - `CircuitBreaker`: CLOSED -> OPEN -> HALF_OPEN state machine guarded by a single-use
    `probe_token` so concurrent callers cannot stampede a recovering upstream.
  - Per-source `quarantine_key` isolation: isolating a degraded ticker/endpoint never
    blocks healthy endpoints on the same provider.
  - `BoundedSemaphore` concurrency throttling (global + per-provider ceilings).
  - Short-TTL negative caching for transient errors & rate-limit empty payloads.
  - Explicit semantic distinction between `EMPTY_LEGITIMATE` (e.g., market holiday or
    zero filings — does NOT trip breaker or populate negative cache) and
    `EMPTY_RATE_LIMITED` (HTTP 429 / WAF block / throttled empty body — trips breaker
    and populates short-TTL negative cache).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import threading
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError


class FetchOutcome(str, Enum):
    """Canonical classification of a single resilient provider fetch attempt."""

    SUCCESS = "success"
    EMPTY_LEGITIMATE = "empty_legitimate"
    EMPTY_RATE_LIMITED = "empty_rate_limited"
    ERROR_TRANSIENT = "error_transient"
    ERROR_PERMANENT = "error_permanent"
    CIRCUIT_OPEN = "circuit_open"
    QUARANTINED = "quarantined"


class CircuitState(str, Enum):
    """Three-state circuit breaker lifecycle."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


@dataclass(frozen=True)
class ResilientFetchResult:
    """Structured outcome returned by `ResilientProviderManager.execute`."""

    provider: str
    quarantine_key: str
    outcome: FetchOutcome
    value: Any = None
    error: str | None = None
    from_negative_cache: bool = False
    probe_token_used: str | None = None
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return self.outcome in (FetchOutcome.SUCCESS, FetchOutcome.EMPTY_LEGITIMATE)


class CircuitBreaker:
    """Thread-safe circuit breaker with single-flight `probe_token` protection in HALF_OPEN."""

    def __init__(
        self,
        *,
        name: str = "default",
        failure_threshold: int = 3,
        recovery_timeout_s: float = 60.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError(f"failure_threshold must be >= 1, got {failure_threshold!r}")
        if recovery_timeout_s <= 0:
            raise ValueError(f"recovery_timeout_s must be > 0, got {recovery_timeout_s!r}")
        self.name = str(name)
        self.failure_threshold = int(failure_threshold)
        self.recovery_timeout_s = float(recovery_timeout_s)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._state: CircuitState = CircuitState.CLOSED
        self._consecutive_failures: int = 0
        self._opened_at: float | None = None
        self._probe_seq: int = 0
        self._active_probe_token: str | None = None
        self._total_successes: int = 0
        self._total_failures: int = 0
        self._total_rejections: int = 0

    @property
    def state(self) -> CircuitState:
        with self._lock:
            return self._state

    @property
    def active_probe_token(self) -> str | None:
        with self._lock:
            return self._active_probe_token

    def allow_request(self) -> tuple[bool, str | None]:
        """Check whether a caller may proceed; returns `(allowed, probe_token)`.

        In `CLOSED`, returns `(True, None)`.
        In `OPEN`, transitions to `HALF_OPEN` once `recovery_timeout_s` has elapsed and
        issues a single unique `probe_token` to the winning caller; all other callers
        receive `(False, None)` while the probe is in flight.
        """
        with self._lock:
            if self._state == CircuitState.CLOSED:
                return True, None
            if self._state == CircuitState.OPEN:
                now = self._clock()
                if self._opened_at is not None and (now - self._opened_at) >= self.recovery_timeout_s:
                    self._state = CircuitState.HALF_OPEN
                    self._probe_seq += 1
                    token = f"{self.name}:probe:{self._probe_seq}"
                    self._active_probe_token = token
                    return True, token
                self._total_rejections += 1
                return False, None
            # HALF_OPEN with an active probe in flight: block concurrent callers!
            self._total_rejections += 1
            return False, None

    def record_success(self, probe_token: str | None = None) -> bool:
        """Record a healthy upstream response (including `EMPTY_LEGITIMATE`).

        When `HALF_OPEN`, only the holder of the active `probe_token` may close the circuit.
        Returns True if the state update was accepted, False if rejected as stale/mismatched.
        """
        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                if not probe_token or probe_token != self._active_probe_token:
                    return False
                self._state = CircuitState.CLOSED
                self._consecutive_failures = 0
                self._opened_at = None
                self._active_probe_token = None
                self._total_successes += 1
                return True
            if self._state == CircuitState.CLOSED:
                self._consecutive_failures = 0
                self._total_successes += 1
                return True
            # OPEN state ignores out-of-band success without a probe token
            return False

    def record_failure(
        self,
        probe_token: str | None = None,
        *,
        counts_as_failure: bool = True,
    ) -> bool:
        """Record a failed attempt (or legitimate empty when `counts_as_failure=False`).

        In `HALF_OPEN`, only the matching `probe_token` may transition state; stale or
        mismatched tokens are ignored to prevent concurrent race corruption.
        """
        if not counts_as_failure:
            return self.record_success(probe_token=probe_token)

        with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                if not probe_token or probe_token != self._active_probe_token:
                    return False
                self._state = CircuitState.OPEN
                self._opened_at = self._clock()
                self._active_probe_token = None
                self._consecutive_failures += 1
                self._total_failures += 1
                return True
            if self._state == CircuitState.CLOSED:
                self._consecutive_failures += 1
                self._total_failures += 1
                if self._consecutive_failures >= self.failure_threshold:
                    self._state = CircuitState.OPEN
                    self._opened_at = self._clock()
                    self._active_probe_token = None
                return True
            # Already OPEN: refresh failure counter only without clobbering active probe semantics
            self._total_failures += 1
            return False

    def reset(self) -> None:
        with self._lock:
            self._state = CircuitState.CLOSED
            self._consecutive_failures = 0
            self._opened_at = None
            self._active_probe_token = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "name": self.name,
                "state": self._state.value,
                "consecutive_failures": self._consecutive_failures,
                "failure_threshold": self.failure_threshold,
                "recovery_timeout_s": self.recovery_timeout_s,
                "probe_in_flight": self._active_probe_token is not None,
                "total_successes": self._total_successes,
                "total_failures": self._total_failures,
                "total_rejections": self._total_rejections,
            }


@dataclass
class _NegativeCacheEntry:
    expires_at: float
    outcome: FetchOutcome
    error: str


class NegativeCache:
    """Thread-safe short-TTL negative cache to damp retry storms on failing/rate-limited keys."""

    def __init__(
        self,
        *,
        default_ttl_s: float = 45.0,
        max_entries: int = 1024,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if default_ttl_s <= 0:
            raise ValueError(f"default_ttl_s must be > 0, got {default_ttl_s!r}")
        self.default_ttl_s = float(default_ttl_s)
        self.max_entries = max(16, int(max_entries))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: dict[str, _NegativeCacheEntry] = {}

    def get(self, key: str) -> tuple[FetchOutcome, str] | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self._clock() >= entry.expires_at:
                self._entries.pop(key, None)
                return None
            return entry.outcome, entry.error

    def put(
        self,
        key: str,
        outcome: FetchOutcome,
        error: str,
        *,
        ttl_s: float | None = None,
    ) -> None:
        ttl = self.default_ttl_s if ttl_s is None else float(ttl_s)
        if ttl <= 0:
            return
        with self._lock:
            now = self._clock()
            if len(self._entries) >= self.max_entries:
                expired = [k for k, v in self._entries.items() if now >= v.expires_at]
                for k in expired:
                    self._entries.pop(k, None)
                if len(self._entries) >= self.max_entries:
                    oldest_key = min(self._entries, key=lambda k: self._entries[k].expires_at)
                    self._entries.pop(oldest_key, None)
            self._entries[key] = _NegativeCacheEntry(
                expires_at=now + ttl,
                outcome=outcome,
                error=str(error),
            )

    def invalidate(self, key: str) -> None:
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def size(self) -> int:
        with self._lock:
            now = self._clock()
            return sum(1 for v in self._entries.values() if now < v.expires_at)


@dataclass
class _QuarantineRecord:
    expires_at: float
    reason: str


def classify_http_exception(exc: BaseException) -> FetchOutcome:
    """Classify common stdlib HTTP/network exceptions into rate-limit/transient/permanent."""
    if isinstance(exc, HTTPError):
        code = int(getattr(exc, "code", 0) or 0)
        if code == 429:
            return FetchOutcome.EMPTY_RATE_LIMITED
        if code in (403, 500, 502, 503, 504):
            # 403 on rate-limited WAFs or 5xx upstream outages should back off cleanly
            msg = str(exc).lower()
            if code == 403 and any(tok in msg for tok in ("rate", "limit", "waf", "too many", "throttle")):
                return FetchOutcome.EMPTY_RATE_LIMITED
            return FetchOutcome.ERROR_TRANSIENT
        if 400 <= code < 500:
            return FetchOutcome.ERROR_PERMANENT
        return FetchOutcome.ERROR_TRANSIENT
    if isinstance(exc, (URLError, TimeoutError, ConnectionError, OSError)):
        return FetchOutcome.ERROR_TRANSIENT
    msg = str(exc).lower()
    if "429" in msg or "rate limit" in msg or "too many requests" in msg:
        return FetchOutcome.EMPTY_RATE_LIMITED
    return FetchOutcome.ERROR_TRANSIENT


def default_result_classifier(value: Any) -> FetchOutcome:
    """Classify a returned payload when no custom classifier is provided.

    Note: By default an empty list/dict/None returned cleanly without rate-limit markers
    is classified as `EMPTY_LEGITIMATE` (e.g., holiday/no-records) and never trips the
    circuit breaker. Dicts carrying explicit rate-limit hints are classified as
    `EMPTY_RATE_LIMITED`.
    """
    if value is None:
        return FetchOutcome.EMPTY_LEGITIMATE
    if isinstance(value, dict):
        if value.get("rate_limited") is True or value.get("status") in ("rate_limited", "throttled", 429):
            return FetchOutcome.EMPTY_RATE_LIMITED
        if len(value) == 0:
            return FetchOutcome.EMPTY_LEGITIMATE
        return FetchOutcome.SUCCESS
    if isinstance(value, (list, tuple, set, str, bytes)):
        return FetchOutcome.EMPTY_LEGITIMATE if len(value) == 0 else FetchOutcome.SUCCESS
    return FetchOutcome.SUCCESS


@dataclass
class ResilientProviderConfig:
    """Tunables for `ResilientProviderManager`."""

    global_max_concurrency: int = 8
    per_provider_max_concurrency: int = 3
    failure_threshold: int = 3
    recovery_timeout_s: float = 60.0
    negative_cache_ttl_s: float = 45.0
    rate_limit_negative_ttl_s: float = 90.0
    semaphore_timeout_s: float = 5.0
    provider_concurrency_overrides: dict[str, int] = field(default_factory=dict)


class ResilientProviderManager:
    """Coordinated concurrency, per-key circuit breaking, quarantine & negative caching."""

    def __init__(
        self,
        config: ResilientProviderConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config or ResilientProviderConfig()
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._global_sem = threading.BoundedSemaphore(max(1, int(self.config.global_max_concurrency)))
        self._provider_sems: dict[str, threading.BoundedSemaphore] = {}
        self._breakers: dict[str, CircuitBreaker] = {}
        self._quarantines: dict[str, _QuarantineRecord] = {}
        self._neg_cache = NegativeCache(
            default_ttl_s=self.config.negative_cache_ttl_s,
            clock=self._clock,
        )

    def _provider_semaphore(self, provider: str) -> threading.BoundedSemaphore:
        with self._lock:
            sem = self._provider_sems.get(provider)
            if sem is None:
                limit = int(
                    self.config.provider_concurrency_overrides.get(
                        provider, self.config.per_provider_max_concurrency
                    )
                )
                sem = threading.BoundedSemaphore(max(1, limit))
                self._provider_sems[provider] = sem
            return sem

    def get_breaker(self, quarantine_key: str) -> CircuitBreaker:
        """Return (or lazily initialize) the isolated `CircuitBreaker` for `quarantine_key`."""
        with self._lock:
            brk = self._breakers.get(quarantine_key)
            if brk is None:
                brk = CircuitBreaker(
                    name=quarantine_key,
                    failure_threshold=self.config.failure_threshold,
                    recovery_timeout_s=self.config.recovery_timeout_s,
                    clock=self._clock,
                )
                self._breakers[quarantine_key] = brk
            return brk

    def quarantine(self, quarantine_key: str, *, ttl_s: float, reason: str = "manual_quarantine") -> None:
        """Explicitly quarantine a single `quarantine_key` without affecting sibling keys."""
        if ttl_s <= 0:
            raise ValueError(f"ttl_s must be > 0, got {ttl_s!r}")
        with self._lock:
            self._quarantines[quarantine_key] = _QuarantineRecord(
                expires_at=self._clock() + float(ttl_s),
                reason=str(reason),
            )

    def unquarantine(self, quarantine_key: str) -> None:
        with self._lock:
            self._quarantines.pop(quarantine_key, None)
        self._neg_cache.invalidate(quarantine_key)

    def _active_quarantine_reason(self, quarantine_key: str) -> str | None:
        with self._lock:
            rec = self._quarantines.get(quarantine_key)
            if rec is None:
                return None
            if self._clock() >= rec.expires_at:
                self._quarantines.pop(quarantine_key, None)
                return None
            return rec.reason

    def execute(
        self,
        provider: str,
        quarantine_key: str,
        fn: Callable[[], Any],
        *,
        classify_result: Callable[[Any], FetchOutcome] | None = None,
        classify_exception: Callable[[BaseException], FetchOutcome] | None = None,
        semaphore_timeout_s: float | None = None,
        bypass_negative_cache: bool = False,
    ) -> ResilientFetchResult:
        """Execute `fn` under quarantine, negative cache, circuit breaker & bounded semaphores."""
        t0 = self._clock()
        q_reason = self._active_quarantine_reason(quarantine_key)
        if q_reason is not None:
            return ResilientFetchResult(
                provider=provider,
                quarantine_key=quarantine_key,
                outcome=FetchOutcome.QUARANTINED,
                error=q_reason,
                elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
            )

        if not bypass_negative_cache:
            cached = self._neg_cache.get(quarantine_key)
            if cached is not None:
                c_outcome, c_err = cached
                return ResilientFetchResult(
                    provider=provider,
                    quarantine_key=quarantine_key,
                    outcome=c_outcome,
                    error=c_err,
                    from_negative_cache=True,
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
                )

        breaker = self.get_breaker(quarantine_key)
        allowed, probe_token = breaker.allow_request()
        if not allowed:
            return ResilientFetchResult(
                provider=provider,
                quarantine_key=quarantine_key,
                outcome=FetchOutcome.CIRCUIT_OPEN,
                error=f"Circuit breaker {breaker.state.value} for {quarantine_key}",
                elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
            )

        p_sem: threading.BoundedSemaphore | None = None
        got_global = False
        got_provider = False
        probe_settled = False
        try:
            sem_timeout = (
                self.config.semaphore_timeout_s if semaphore_timeout_s is None else float(semaphore_timeout_s)
            )
            p_sem = self._provider_semaphore(provider)
            got_global = self._global_sem.acquire(timeout=sem_timeout)
            if not got_global:
                breaker.record_failure(probe_token=probe_token)
                probe_settled = True
                return ResilientFetchResult(
                    provider=provider,
                    quarantine_key=quarantine_key,
                    outcome=FetchOutcome.ERROR_TRANSIENT,
                    error="Global concurrency semaphore timeout",
                    probe_token_used=probe_token,
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
                )
            got_provider = p_sem.acquire(timeout=sem_timeout)
            if not got_provider:
                breaker.record_failure(probe_token=probe_token)
                probe_settled = True
                return ResilientFetchResult(
                    provider=provider,
                    quarantine_key=quarantine_key,
                    outcome=FetchOutcome.ERROR_TRANSIENT,
                    error=f"Provider concurrency semaphore timeout for {provider}",
                    probe_token_used=probe_token,
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
                )

            result_classifier = classify_result or default_result_classifier
            exc_classifier = classify_exception or classify_http_exception
            try:
                value = fn()
            except Exception as exc:  # noqa: BLE001
                outcome = exc_classifier(exc)
                err_msg = f"{type(exc).__name__}: {exc}"[:240]
                if outcome == FetchOutcome.EMPTY_LEGITIMATE:
                    breaker.record_success(probe_token=probe_token)
                    probe_settled = True
                    return ResilientFetchResult(
                        provider=provider,
                        quarantine_key=quarantine_key,
                        outcome=FetchOutcome.EMPTY_LEGITIMATE,
                        value=None,
                        error=err_msg,
                        probe_token_used=probe_token,
                        elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
                    )
                breaker.record_failure(probe_token=probe_token, counts_as_failure=True)
                probe_settled = True
                ttl = (
                    self.config.rate_limit_negative_ttl_s
                    if outcome == FetchOutcome.EMPTY_RATE_LIMITED
                    else self.config.negative_cache_ttl_s
                )
                self._neg_cache.put(quarantine_key, outcome, err_msg, ttl_s=ttl)
                return ResilientFetchResult(
                    provider=provider,
                    quarantine_key=quarantine_key,
                    outcome=outcome,
                    value=None,
                    error=err_msg,
                    probe_token_used=probe_token,
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
                )

            outcome = result_classifier(value)
            if outcome in (FetchOutcome.SUCCESS, FetchOutcome.EMPTY_LEGITIMATE):
                breaker.record_success(probe_token=probe_token)
                probe_settled = True
                self._neg_cache.invalidate(quarantine_key)
                return ResilientFetchResult(
                    provider=provider,
                    quarantine_key=quarantine_key,
                    outcome=outcome,
                    value=value,
                    probe_token_used=probe_token,
                    elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
                )

            # Returned payload classified as EMPTY_RATE_LIMITED or ERROR_*
            err_msg = f"Classified as {outcome.value}"
            breaker.record_failure(probe_token=probe_token, counts_as_failure=True)
            probe_settled = True
            ttl = (
                self.config.rate_limit_negative_ttl_s
                if outcome == FetchOutcome.EMPTY_RATE_LIMITED
                else self.config.negative_cache_ttl_s
            )
            self._neg_cache.put(quarantine_key, outcome, err_msg, ttl_s=ttl)
            return ResilientFetchResult(
                provider=provider,
                quarantine_key=quarantine_key,
                outcome=outcome,
                value=value,
                error=err_msg,
                probe_token_used=probe_token,
                elapsed_ms=round((self._clock() - t0) * 1000.0, 3),
            )
        finally:
            if probe_token is not None and not probe_settled:
                breaker.record_failure(probe_token=probe_token, counts_as_failure=True)
            if got_provider and p_sem is not None:
                p_sem.release()
            if got_global:
                self._global_sem.release()

    def health_report(self) -> dict[str, Any]:
        """Return machine-readable status of all isolated breakers, quarantines & neg-cache."""
        with self._lock:
            now = self._clock()
            active_q = {
                k: {"reason": v.reason, "remaining_s": round(max(0.0, v.expires_at - now), 2)}
                for k, v in self._quarantines.items()
                if now < v.expires_at
            }
            breakers = {k: b.snapshot() for k, b in self._breakers.items()}
        return {
            "breakers": breakers,
            "active_quarantines": active_q,
            "negative_cache_entries": self._neg_cache.size(),
            "global_max_concurrency": self.config.global_max_concurrency,
            "per_provider_max_concurrency": self.config.per_provider_max_concurrency,
        }


__all__ = [
    "CircuitBreaker",
    "CircuitState",
    "FetchOutcome",
    "NegativeCache",
    "ResilientFetchResult",
    "ResilientProviderConfig",
    "ResilientProviderManager",
    "classify_http_exception",
    "default_result_classifier",
]
