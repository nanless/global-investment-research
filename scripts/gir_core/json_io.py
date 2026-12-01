"""Canonical deterministic JSON serialization and numeric helpers."""

from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
from typing import Any


def canonical_dumps(obj: Any, *, indent: int | None = None) -> str:
    """Serialize JSON deterministically, rejecting NaN/Infinity."""
    if indent is None:
        return json.dumps(
            obj,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    return json.dumps(
        obj,
        ensure_ascii=False,
        sort_keys=True,
        indent=indent,
        allow_nan=False,
    )


def canonical_bytes(obj: Any, *, indent: int | None = None, newline: bool = True) -> bytes:
    """Return canonical UTF-8 JSON bytes (optionally newline-terminated)."""
    text = canonical_dumps(obj, indent=indent)
    if newline:
        text += "\n"
    return text.encode("utf-8")


def sha256_bytes(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def sha256_json(obj: Any, *, indent: int | None = None, newline: bool = True) -> str:
    return sha256_bytes(canonical_bytes(obj, indent=indent, newline=newline))


def read_json(path: Path) -> Any:
    return json.loads(path.read_bytes())


def safe_float(value: Any) -> float | None:
    """Parse a finite real number; reject booleans, NaN, and infinities."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return None
        try:
            num = float(cleaned)
        except ValueError:
            return None
    else:
        return None
    return num if math.isfinite(num) else None
