"""Shared append-only / prepend-only ledger ordering checks."""

from __future__ import annotations

from bisect import bisect_left
from typing import Hashable, Iterable, Sequence, TypeVar

T = TypeVar("T")
H = TypeVar("H", bound=Hashable)


def nonblank_lines(raw: bytes | str) -> list[bytes]:
    """Normalize line endings and return every non-blank line as UTF-8 bytes."""
    data = raw.encode("utf-8") if isinstance(raw, str) else raw
    normalized = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return [line for line in normalized.split(b"\n") if line.strip()]


def preserves_order(old_keys: Iterable[T], new_keys: Iterable[T]) -> bool:
    """Return True iff every element of `old_keys` appears in `new_keys` in order."""
    remaining = iter(new_keys)
    return all(key in remaining for key in old_keys)


def preserves_partitioned_order(
    old_keys: Sequence[H],
    first_keys: Sequence[H],
    second_keys: Sequence[H],
) -> bool:
    """Return True iff `old_keys` partitions cleanly in order across `first_keys` and `second_keys`."""
    first_pos: dict[H, list[int]] = {}
    for idx, key in enumerate(first_keys):
        first_pos.setdefault(key, []).append(idx)
    second_pos: dict[H, list[int]] = {}
    for idx, key in enumerate(second_keys):
        second_pos.setdefault(key, []).append(idx)

    frontier: list[tuple[int, int]] = [(0, 0)]
    for key in old_keys:
        pos1 = first_pos.get(key)
        pos2 = second_pos.get(key)
        if not pos1 and not pos2:
            return False
        candidates: list[tuple[int, int]] = []
        for i1, i2 in frontier:
            if pos1:
                k1 = bisect_left(pos1, i1)
                if k1 < len(pos1):
                    candidates.append((pos1[k1] + 1, i2))
            if pos2:
                k2 = bisect_left(pos2, i2)
                if k2 < len(pos2):
                    candidates.append((i1, pos2[k2] + 1))
        if not candidates:
            return False
        candidates.sort()
        pruned: list[tuple[int, int]] = []
        best_i2 = len(second_keys) + 1
        for i1, i2 in candidates:
            if i2 < best_i2:
                pruned.append((i1, i2))
                best_i2 = i2
        frontier = pruned
    return True


def check_ledger_order(
    old_keys: Iterable[H],
    new_keys: Iterable[H],
    *,
    archived_chrono: Iterable[H] | None = None,
    archived_rev: Iterable[H] | None = None,
    label: str = "ledger",
) -> list[str]:
    """Verify `new_keys` (optionally with archives) preserves `old_keys` order; return errors."""
    old_seq = tuple(old_keys)
    new_seq = tuple(new_keys)
    if preserves_order(old_seq, new_seq):
        return []
    arch_chrono = tuple(archived_chrono) if archived_chrono is not None else None
    arch_rev = tuple(archived_rev) if archived_rev is not None else arch_chrono
    if arch_chrono is not None:
        if (
            preserves_order(old_seq, (*arch_chrono, *new_seq))
            or preserves_partitioned_order(old_seq, new_seq, arch_chrono)
        ):
            return []
    if arch_rev is not None:
        if (
            preserves_order(old_seq, (*new_seq, *arch_rev))
            or preserves_partitioned_order(old_seq, new_seq, arch_rev)
        ):
            return []
    return [f"{label} did not preserve prior ledger entry order"]


__all__ = [
    "check_ledger_order",
    "nonblank_lines",
    "preserves_order",
    "preserves_partitioned_order",
]
