"""Offline Hypothesis Lineage Ledger, AST Factor Hashing & Automatic `m_trials` Accounting.

100% Python 3.12+ pure stdlib (`ast`, `hashlib`, `json`, `pathlib`, `datetime`, `math`).

Prevents p-hacking, silent trial erasure, and over-parameterized factor expression bloat:
  1. `analyze_factor_expression(expr)`: parses Python factor formulas via built-in `ast`,
     enforces a strict math-only safety whitelist (blocking imports/attributes/lambdas),
     computes a canonical whitespace/comment-invariant structural SHA-256 `ast_hash` (plus
     optional alpha-renamed variable-invariant `topology_hash`), and checks complexity caps
     (`max_nodes`, `max_depth`, `max_constants`).
  2. `HypothesisLedger`: append-only tamper-evident SHA-256 hash-chained offline ledger
     tracking every tested hypothesis/variant, preserving exact lineage (`parent_id`),
     auto-accumulating `m_trials` monotonically per family & globally, computing empirical
     `trial_sharpe_std`, and exporting gate-ready summaries for `promotion_gate.py` and
     `scoring.deflated_sharpe_ratio`.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import threading
from typing import Any, Mapping, Sequence


_PATH_LOCKS_GUARD = threading.Lock()
_PATH_LOCKS: dict[str, threading.Lock] = {}


def _process_lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PATH_LOCKS[key] = lock
        return lock


ALLOWED_FUNC_NAMES: frozenset[str] = frozenset({
    "abs",
    "min",
    "max",
    "log",
    "log1p",
    "exp",
    "sqrt",
    "tanh",
    "clip",
    "rank",
    "zscore",
    "ema",
    "sma",
    "std",
    "mean",
    "sum",
    "sign",
    "lag",
    "diff",
    "pct_change",
    "rolling_mean",
    "rolling_std",
    "rolling_max",
    "rolling_min",
    "neutralize",
})

_ALLOWED_AST_TYPES: tuple[type[ast.AST], ...] = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.UAdd,
    ast.USub,
    ast.Not,
    ast.And,
    ast.Or,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
)


def _canonical_ast_sexpr(node: ast.AST, *, var_map: dict[str, str] | None = None) -> str:
    """Serialize an AST node into a deterministic canonical S-expression string."""
    if isinstance(node, ast.Expression):
        return _canonical_ast_sexpr(node.body, var_map=var_map)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, float):
            return f"C({node.value:.12g})"
        return f"C({node.value!r})"
    if isinstance(node, ast.Name):
        if var_map is not None:
            alias = var_map.setdefault(node.id, f"v{len(var_map)}")
            return f"V({alias})"
        return f"V({node.id})"
    if isinstance(node, ast.UnaryOp):
        return f"U({type(node.op).__name__},{_canonical_ast_sexpr(node.operand, var_map=var_map)})"
    if isinstance(node, ast.BinOp):
        op_name = type(node.op).__name__
        left_s = _canonical_ast_sexpr(node.left, var_map=var_map)
        right_s = _canonical_ast_sexpr(node.right, var_map=var_map)
        # Canonicalize commutative operators (Add, Mult) so a + b and b + a share identical hash
        if isinstance(node.op, (ast.Add, ast.Mult)) and left_s > right_s:
            left_s, right_s = right_s, left_s
        return f"B({op_name},{left_s},{right_s})"
    if isinstance(node, ast.BoolOp):
        op_name = type(node.op).__name__
        parts = sorted(_canonical_ast_sexpr(v, var_map=var_map) for v in node.values)
        return f"BOOL({op_name},{','.join(parts)})"
    if isinstance(node, ast.Compare):
        parts = [_canonical_ast_sexpr(node.left, var_map=var_map)]
        for op, comp in zip(node.ops, node.comparators):
            parts.append(type(op).__name__)
            parts.append(_canonical_ast_sexpr(comp, var_map=var_map))
        return f"CMP({','.join(parts)})"
    if isinstance(node, ast.IfExp):
        return (
            f"IF({_canonical_ast_sexpr(node.test, var_map=var_map)},"
            f"{_canonical_ast_sexpr(node.body, var_map=var_map)},"
            f"{_canonical_ast_sexpr(node.orelse, var_map=var_map)})"
        )
    if isinstance(node, ast.Call):
        fn_name = node.func.id if isinstance(node.func, ast.Name) else type(node.func).__name__
        args_s = [_canonical_ast_sexpr(a, var_map=var_map) for a in node.args]
        kw_s = sorted(
            f"{kw.arg}={_canonical_ast_sexpr(kw.value, var_map=var_map)}"
            for kw in node.keywords
            if kw.arg is not None
        )
        return f"CALL({fn_name},{','.join(args_s + kw_s)})"
    return type(node).__name__


def _ast_depth(node: ast.AST) -> int:
    children = list(ast.iter_child_nodes(node))
    if not children:
        return 1
    return 1 + max(_ast_depth(ch) for ch in children)


def analyze_factor_expression(
    expression: str,
    *,
    max_nodes: int = 40,
    max_depth: int = 8,
    max_constants: int = 6,
    allowed_functions: frozenset[str] = ALLOWED_FUNC_NAMES,
) -> dict[str, Any]:
    """Parse a Python factor formula via stdlib `ast`, compute structural hash & enforce complexity caps."""
    if not isinstance(expression, str) or not expression.strip():
        raise ValueError("expression must be a non-empty string")
    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid factor expression syntax: {exc}") from exc

    violations: list[str] = []
    node_count = 0
    constants_count = 0
    free_vars: set[str] = set()
    func_calls: set[str] = set()
    operators: set[str] = set()

    for node in ast.walk(tree):
        if not isinstance(node, _ALLOWED_AST_TYPES):
            violations.append(f"disallowed_ast_node:{type(node).__name__}")
            continue
        if isinstance(node, (ast.Expression, ast.Load)):
            continue
        node_count += 1
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                violations.append(f"non_numeric_constant:{type(node.value).__name__}")
            elif not math.isfinite(float(node.value)):
                violations.append("non_finite_constant")
            else:
                constants_count += 1
        elif isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                violations.append("disallowed_call_target")
            else:
                fn = node.func.id
                func_calls.add(fn)
                if fn not in allowed_functions:
                    violations.append(f"disallowed_function:{fn}")
        elif isinstance(node, ast.Name):
            free_vars.add(node.id)
        elif isinstance(node, (ast.BinOp, ast.UnaryOp, ast.BoolOp)):
            operators.add(type(node.op).__name__)

    # Exclude function names from free_vars
    free_vars -= func_calls
    depth = _ast_depth(tree.body)

    if node_count > int(max_nodes):
        violations.append(f"node_count_exceeded:{node_count}>{int(max_nodes)}")
    if depth > int(max_depth):
        violations.append(f"depth_exceeded:{depth}>{int(max_depth)}")
    if constants_count > int(max_constants):
        violations.append(f"constants_exceeded:{constants_count}>{int(max_constants)}")

    sexpr_exact = _canonical_ast_sexpr(tree, var_map=None)
    sexpr_topo = _canonical_ast_sexpr(tree, var_map={})
    ast_hash = hashlib.sha256(sexpr_exact.encode("utf-8")).hexdigest()
    topology_hash = hashlib.sha256(sexpr_topo.encode("utf-8")).hexdigest()

    return {
        "expression": expression.strip(),
        "canonical_sexpr": sexpr_exact,
        "ast_hash": ast_hash,
        "topology_hash": topology_hash,
        "node_count": node_count,
        "depth": depth,
        "constants_count": constants_count,
        "free_variables": sorted(free_vars),
        "functions_used": sorted(func_calls),
        "operators_used": sorted(operators),
        "limits": {
            "max_nodes": int(max_nodes),
            "max_depth": int(max_depth),
            "max_constants": int(max_constants),
        },
        "complexity_ok": len(violations) == 0,
        "violations": violations,
    }


def _chain_digest(prev_hash: str, payload: Mapping[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(f"{prev_hash}|{raw}".encode("utf-8")).hexdigest()


class HypothesisLedger:
    """Append-only tamper-evident offline hypothesis lineage ledger with automatic `m_trials` accounting."""

    GENESIS_HASH: str = "0" * 64

    def __init__(
        self,
        storage_path: Path | str | None = None,
        *,
        max_nodes: int = 40,
        max_depth: int = 8,
        max_constants: int = 6,
    ) -> None:
        self.storage_path: Path | None = Path(storage_path) if storage_path is not None else None
        self.max_nodes = int(max_nodes)
        self.max_depth = int(max_depth)
        self.max_constants = int(max_constants)
        self._records: list[dict[str, Any]] = []
        self._mem_lock = threading.Lock()
        if self.storage_path is not None and self.storage_path.is_file():
            self._load()

    @staticmethod
    def _parse_lines(raw_text: str) -> list[dict[str, Any]]:
        loaded: list[dict[str, Any]] = []
        for line in raw_text.splitlines():
            s = line.strip()
            if not s:
                continue
            obj = json.loads(s)
            if isinstance(obj, dict):
                loaded.append(obj)
        return loaded

    def _load(self) -> None:
        assert self.storage_path is not None
        with _process_lock_for(self.storage_path):
            with self.storage_path.open("r", encoding="utf-8") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_SH)
                try:
                    self._records = self._parse_lines(fh.read())
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _build_record(
        self,
        *,
        hid: str,
        fam: str,
        track_id: str | None,
        parent_id: str | None,
        ast_info: dict[str, Any] | None,
        clean_sr: float | None,
        metrics: Mapping[str, Any] | None,
        notes: str | None,
        ts: str,
    ) -> dict[str, Any]:
        existing_hashes = {
            r.get("ast_hash")
            for r in self._records
            if r.get("family") == fam and r.get("ast_hash")
        }
        ast_hash = ast_info["ast_hash"] if ast_info else None
        is_duplicate = bool(ast_hash and ast_hash in existing_hashes)

        seq_id = len(self._records) + 1
        prev_hash = self._records[-1]["record_hash"] if self._records else self.GENESIS_HASH

        body: dict[str, Any] = {
            "seq": seq_id,
            "timestamp_utc": ts,
            "hypothesis_id": hid,
            "family": fam,
            "track_id": track_id,
            "parent_id": parent_id,
            "expression": ast_info["expression"] if ast_info else None,
            "ast_hash": ast_hash,
            "topology_hash": ast_info["topology_hash"] if ast_info else None,
            "node_count": ast_info["node_count"] if ast_info else None,
            "depth": ast_info["depth"] if ast_info else None,
            "constants_count": ast_info["constants_count"] if ast_info else None,
            "complexity_ok": ast_info["complexity_ok"] if ast_info else True,
            "complexity_violations": ast_info["violations"] if ast_info else [],
            "is_duplicate_structure": is_duplicate,
            "sharpe_ratio": clean_sr,
            "metrics": dict(metrics) if isinstance(metrics, Mapping) else {},
            "notes": notes,
            "prev_hash": prev_hash,
        }
        record_hash = _chain_digest(prev_hash, body)
        return {**body, "record_hash": record_hash}

    @property
    def records(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._records]

    def register_trial(
        self,
        hypothesis_id: str,
        *,
        expression: str | None = None,
        family: str = "default",
        track_id: str | None = None,
        parent_id: str | None = None,
        sharpe_ratio: float | None = None,
        metrics: Mapping[str, Any] | None = None,
        notes: str | None = None,
        reject_over_complex: bool = False,
        timestamp_utc: str | None = None,
    ) -> dict[str, Any]:
        """Record a tested hypothesis trial, hash its AST structure, and monotonically increment `m_trials`."""
        hid = str(hypothesis_id or "").strip()
        if not hid:
            raise ValueError("hypothesis_id must be a non-empty string")
        fam = str(family or "default").strip() or "default"

        ast_info: dict[str, Any] | None = None
        if expression is not None:
            ast_info = analyze_factor_expression(
                expression,
                max_nodes=self.max_nodes,
                max_depth=self.max_depth,
                max_constants=self.max_constants,
            )
            if reject_over_complex and not ast_info["complexity_ok"]:
                raise ValueError(
                    f"Factor expression rejected by complexity cap: {ast_info['violations']}"
                )

        ts = timestamp_utc or datetime.now(timezone.utc).isoformat()
        clean_sr: float | None = None
        if sharpe_ratio is not None and not isinstance(sharpe_ratio, bool) and math.isfinite(float(sharpe_ratio)):
            clean_sr = round(float(sharpe_ratio), 6)

        if self.storage_path is None:
            with self._mem_lock:
                rec = self._build_record(
                    hid=hid,
                    fam=fam,
                    track_id=track_id,
                    parent_id=parent_id,
                    ast_info=ast_info,
                    clean_sr=clean_sr,
                    metrics=metrics,
                    notes=notes,
                    ts=ts,
                )
                self._records.append(rec)
                return dict(rec)

        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        with _process_lock_for(self.storage_path):
            with self.storage_path.open("a+", encoding="utf-8") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    # Reload latest persisted chain under LOCK_EX so prev_hash & seq never fork
                    fh.seek(0)
                    self._records = self._parse_lines(fh.read())
                    rec = self._build_record(
                        hid=hid,
                        fam=fam,
                        track_id=track_id,
                        parent_id=parent_id,
                        ast_info=ast_info,
                        clean_sr=clean_sr,
                        metrics=metrics,
                        notes=notes,
                        ts=ts,
                    )
                    line = json.dumps(
                        rec, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
                    )
                    fh.seek(0, os.SEEK_END)
                    fh.write(line + "\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                    self._records.append(rec)
                    return dict(rec)
                finally:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def verify_integrity(self) -> dict[str, Any]:
        """Verify the append-only SHA-256 hash chain across all ledger entries."""
        prev = self.GENESIS_HASH
        for idx, rec in enumerate(self._records):
            if rec.get("prev_hash") != prev:
                return {"valid": False, "broken_index": idx, "reason": "prev_hash_mismatch"}
            body = {k: v for k, v in rec.items() if k != "record_hash"}
            expected = _chain_digest(prev, body)
            if rec.get("record_hash") != expected:
                return {"valid": False, "broken_index": idx, "reason": "record_hash_mismatch"}
            prev = expected
        return {
            "valid": True,
            "total_records": len(self._records),
            "head_hash": prev,
        }

    def get_m_trials(self, *, family: str | None = None) -> dict[str, Any]:
        """Return monotonically accumulated trial counts (never drops failed or duplicate attempts)."""
        subset = (
            [r for r in self._records if r.get("family") == family]
            if family is not None
            else list(self._records)
        )
        total = len(subset)
        unique_structs = len({r["ast_hash"] for r in subset if r.get("ast_hash")})
        unique_hypotheses = len({r["hypothesis_id"] for r in subset})
        srs = [
            float(r["sharpe_ratio"])
            for r in subset
            if isinstance(r.get("sharpe_ratio"), (int, float))
            and not isinstance(r.get("sharpe_ratio"), bool)
            and math.isfinite(float(r["sharpe_ratio"]))
        ]
        if len(srs) >= 2:
            m_sr = sum(srs) / float(len(srs))
            var_sr = sum((x - m_sr) ** 2 for x in srs) / float(len(srs) - 1)
            sr_std: float | None = round(math.sqrt(max(0.0, var_sr)), 6)
        else:
            sr_std = None
        return {
            "family": family or "__all__",
            "m_trials": max(1, total) if total > 0 else 0,
            "total_trials": total,
            "unique_ast_structures": unique_structs,
            "unique_hypotheses": unique_hypotheses,
            "complexity_rejected_count": sum(1 for r in subset if not r.get("complexity_ok", True)),
            "trial_sharpe_std": sr_std,
        }

    def export_for_promotion_gate(self, *, family: str | None = None) -> dict[str, Any]:
        """Export auditable `m_trials` / `m_family` / `trial_sharpe_std` payload for `promotion_gate.py`."""
        stats = self.get_m_trials(family=family)
        integrity = self.verify_integrity()
        return {
            "family": stats["family"],
            "m_trials": stats["m_trials"],
            "m_family": max(1, stats["total_trials"]) if stats["total_trials"] > 0 else 0,
            "trial_sharpe_std": stats["trial_sharpe_std"],
            "ledger_integrity_ok": integrity["valid"],
            "ledger_head_hash": integrity.get("head_hash"),
            "total_records_audited": len(self._records),
        }

    def lineage(self, hypothesis_id: str) -> list[dict[str, Any]]:
        """Trace ancestor chain from root hypothesis to `hypothesis_id`."""
        by_id: dict[str, dict[str, Any]] = {}
        for r in self._records:
            by_id[str(r["hypothesis_id"])] = r
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        cur = str(hypothesis_id)
        while cur and cur in by_id and cur not in visited:
            visited.add(cur)
            rec = by_id[cur]
            chain.append(dict(rec))
            cur = str(rec.get("parent_id") or "")
        chain.reverse()
        return chain


__all__ = [
    "ALLOWED_FUNC_NAMES",
    "HypothesisLedger",
    "analyze_factor_expression",
]
