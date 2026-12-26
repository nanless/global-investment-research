"""Declarative TOML Data Contract Verification Engine (100% Pure Python 3.12+ Stdlib).

Uses Python's built-in `tomllib` to validate repository SSOT JSON files against declarative
contracts (default: `contracts/state_core.toml`):
  - Required fields, type checks (`str|int|float|number|bool|list|dict`), non-empty checks
  - Numeric range bounds (`min`/`max`), enum memberships, regex patterns, exact/min lengths
  - Field-level freshness checks via `gir_core.freshness` (relative to edition reference cutoff
    or explicit CLI `--as-of`)
  - Cross-file consistency rules:
      * `equal_field`: edition_id alignment across gold & equity SSOT files
      * `time_delta_hours`: PIT cutoff alignment (e.g. `0 <= equity - gold <= 6h`)
      * `count_match`: declared count field matches actual list/dict length
  - Canonical `iter_json_strings(obj, prefix="")` & `iter_json_dicts(obj, prefix="")` utilities
    shared across linters and contract scans (e.g. forbidden placeholder substrings).

CLI:
    python3 -m scripts.gir_core.data_contracts --verify
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import sys
import tomllib
from typing import Any, Iterable, Mapping

from .freshness import FieldFreshness, aggregate_freshness, assess_freshness, parse_timestamp

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONTRACT_PATH = REPO_ROOT / "contracts" / "state_core.toml"


def iter_json_strings(obj: object, prefix: str = "") -> Iterable[tuple[str, str]]:
    """Canonical recursive iterator yielding `(field_path, string_value)` pairs from JSON data."""
    if isinstance(obj, str):
        yield prefix, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            yield from iter_json_strings(v, sub)
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            yield from iter_json_strings(v, f"{prefix}[{idx}]")


def iter_json_dicts(obj: object, prefix: str = "") -> Iterable[tuple[str, dict[str, Any]]]:
    """Canonical recursive iterator yielding `(field_path, dict_obj)` pairs from JSON data."""
    if isinstance(obj, dict):
        yield prefix, obj
        for k, v in obj.items():
            sub = f"{prefix}.{k}" if prefix else str(k)
            yield from iter_json_dicts(v, sub)
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            yield from iter_json_dicts(v, f"{prefix}[{idx}]")


def resolve_dotted_field(data: Any, dotted_path: str) -> tuple[bool, Any]:
    """Resolve a dot-separated field path inside nested dicts/lists; returns `(found, value)`."""
    cur = data
    for part in dotted_path.split("."):
        if isinstance(cur, Mapping) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return False, None
        else:
            return False, None
    return True, cur


def _matches_type(value: Any, expected: str) -> bool:
    t = expected.strip().lower()
    if t == "str":
        return isinstance(value, str)
    if t == "bool":
        return isinstance(value, bool)
    if t == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "float":
        return isinstance(value, float) and math.isfinite(value)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    if t == "list":
        return isinstance(value, list)
    if t == "dict":
        return isinstance(value, dict)
    raise ValueError(f"Unsupported contract field type: {expected!r}")


def _is_non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return len(value) > 0
    return True


@dataclass(frozen=True)
class ContractViolation:
    """Single contract validation violation or warning."""

    severity: str
    rule: str
    target: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "rule": self.rule,
            "target": self.target,
            "message": self.message,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class ContractReport:
    """Aggregated outcome of running a TOML data contract."""

    contract_path: str
    contract_name: str
    files_checked: int
    cross_rules_checked: int
    errors: tuple[ContractViolation, ...]
    warnings: tuple[ContractViolation, ...]
    freshness: FieldFreshness | None = None

    @property
    def passed(self) -> bool:
        return len(self.errors) == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_path": self.contract_path,
            "contract_name": self.contract_name,
            "passed": self.passed,
            "files_checked": self.files_checked,
            "cross_rules_checked": self.cross_rules_checked,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "errors": [e.to_dict() for e in self.errors],
            "warnings": [w.to_dict() for w in self.warnings],
            "freshness": self.freshness.to_dict() if self.freshness is not None else None,
        }


def load_contract(contract_path: Path | str = DEFAULT_CONTRACT_PATH) -> dict[str, Any]:
    """Load and parse a TOML contract file with Python 3.12+ stdlib `tomllib`."""
    p = Path(contract_path)
    with p.open("rb") as fh:
        return tomllib.load(fh)


def verify_contract(
    contract_path: Path | str = DEFAULT_CONTRACT_PATH,
    *,
    repo_root: Path | str = REPO_ROOT,
    as_of_override: str | None = None,
) -> ContractReport:
    """Validate all files and cross-file invariants declared in a TOML contract."""
    c_path = Path(contract_path)
    root = Path(repo_root)
    spec = load_contract(c_path)
    meta = spec.get("meta", {})
    contract_name = str(meta.get("name") or c_path.stem)

    errors: list[ContractViolation] = []
    warnings: list[ContractViolation] = []
    loaded_files: dict[str, dict[str, Any]] = {}
    file_paths: dict[str, str] = {}

    file_specs = spec.get("files", [])
    for fspec in file_specs:
        fid = str(fspec["id"])
        rel_path = str(fspec["path"])
        file_paths[fid] = rel_path
        full_path = root / rel_path
        if not full_path.exists():
            errors.append(
                ContractViolation("error", "file_exists", rel_path, f"Contract target file missing: {rel_path}")
            )
            continue
        try:
            payload = json.loads(full_path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(
                ContractViolation("error", "json_parse", rel_path, f"Failed to parse JSON: {exc}")
            )
            continue
        if not isinstance(payload, dict):
            errors.append(
                ContractViolation("error", "json_root_object", rel_path, f"Top-level JSON must be an object, got {type(payload).__name__}")
            )
            continue
        loaded_files[fid] = payload

    # Resolve reference `as_of` cutoff for freshness validation
    ref_as_of: str | None = as_of_override
    if ref_as_of is None:
        ref_file_id = meta.get("reference_as_of_file")
        ref_field = meta.get("reference_as_of_field")
        if ref_file_id and ref_field and ref_file_id in loaded_files:
            found, val = resolve_dotted_field(loaded_files[ref_file_id], str(ref_field))
            if found and isinstance(val, str) and val.strip():
                ref_as_of = val.strip()

    freshness_children: list[FieldFreshness] = []

    # Per-file checks
    for fspec in file_specs:
        fid = str(fspec["id"])
        rel_path = str(fspec["path"])
        if fid not in loaded_files:
            continue
        payload = loaded_files[fid]

        # 1. Required fields
        for req_field in fspec.get("required_fields", []):
            found, _ = resolve_dotted_field(payload, str(req_field))
            if not found:
                errors.append(
                    ContractViolation("error", "required_field", f"{rel_path}:{req_field}", f"Missing required field `{req_field}`")
                )

        # 2. Field types
        for fname, expected_type in (fspec.get("field_types") or {}).items():
            found, val = resolve_dotted_field(payload, str(fname))
            if not found:
                continue
            if not _matches_type(val, str(expected_type)):
                errors.append(
                    ContractViolation(
                        "error",
                        "field_type",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}` expected type `{expected_type}`, got `{type(val).__name__}`",
                    )
                )

        # 3. Non-empty fields
        for fname in fspec.get("non_empty_fields", []):
            found, val = resolve_dotted_field(payload, str(fname))
            if not found or not _is_non_empty(val):
                errors.append(
                    ContractViolation("error", "non_empty", f"{rel_path}:{fname}", f"Field `{fname}` must be present and non-empty")
                )

        # 4. Ranges
        for fname, bounds in (fspec.get("ranges") or {}).items():
            found, val = resolve_dotted_field(payload, str(fname))
            if not found:
                continue
            if not _matches_type(val, "number"):
                errors.append(
                    ContractViolation("error", "range_type", f"{rel_path}:{fname}", f"Range field `{fname}` is not a finite number")
                )
                continue
            num = float(val)
            if "min" in bounds and num < float(bounds["min"]):
                errors.append(
                    ContractViolation(
                        "error",
                        "range_min",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}`={num} is below minimum {bounds['min']}",
                    )
                )
            if "max" in bounds and num > float(bounds["max"]):
                errors.append(
                    ContractViolation(
                        "error",
                        "range_max",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}`={num} exceeds maximum {bounds['max']}",
                    )
                )

        # 5. Enums
        for fname, allowed in (fspec.get("enums") or {}).items():
            found, val = resolve_dotted_field(payload, str(fname))
            if not found:
                continue
            if val not in allowed:
                errors.append(
                    ContractViolation(
                        "error",
                        "enum",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}`={val!r} not in allowed enum {list(allowed)!r}",
                    )
                )

        # 6. Regex patterns
        for fname, pattern in (fspec.get("regex_patterns") or {}).items():
            found, val = resolve_dotted_field(payload, str(fname))
            if not found:
                continue
            if not isinstance(val, str) or not re.fullmatch(str(pattern), val):
                errors.append(
                    ContractViolation(
                        "error",
                        "regex",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}`={val!r} does not match pattern `{pattern}`",
                    )
                )

        # 7. Exact / Min collection lengths
        for fname, exact_n in (fspec.get("exact_length") or {}).items():
            found, val = resolve_dotted_field(payload, str(fname))
            if not found or not isinstance(val, (list, dict)):
                errors.append(
                    ContractViolation("error", "exact_length", f"{rel_path}:{fname}", f"Field `{fname}` must be list/dict of length {exact_n}")
                )
            elif len(val) != int(exact_n):
                errors.append(
                    ContractViolation(
                        "error",
                        "exact_length",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}` length {len(val)} != required {exact_n}",
                    )
                )

        for fname, min_n in (fspec.get("min_length") or {}).items():
            found, val = resolve_dotted_field(payload, str(fname))
            if not found or not isinstance(val, (list, dict)):
                errors.append(
                    ContractViolation("error", "min_length", f"{rel_path}:{fname}", f"Field `{fname}` must be list/dict of min length {min_n}")
                )
            elif len(val) < int(min_n):
                errors.append(
                    ContractViolation(
                        "error",
                        "min_length",
                        f"{rel_path}:{fname}",
                        f"Field `{fname}` length {len(val)} < minimum {min_n}",
                    )
                )

        # 8. Forbidden substrings scanned via canonical `iter_json_strings`
        forbidden_tokens = [str(tok) for tok in (fspec.get("forbidden_substrings") or [])]
        if forbidden_tokens:
            for field_path, text_val in iter_json_strings(payload):
                for tok in forbidden_tokens:
                    if tok in text_val:
                        errors.append(
                            ContractViolation(
                                "error",
                                "forbidden_substring",
                                f"{rel_path}:{field_path}",
                                f"Forbidden token {tok!r} found at `{field_path}`",
                            )
                        )

        # 9. Freshness check via `gir_core.freshness`
        fresh_cfg = fspec.get("freshness")
        if fresh_cfg and ref_as_of is not None:
            ts_field = str(fresh_cfg["timestamp_field"])
            found, ts_val = resolve_dotted_field(payload, ts_field)
            ff = assess_freshness(
                ts_val if found else None,
                ref_as_of,
                float(fresh_cfg.get("warn_after_hours", 6.0)),
                float(fresh_cfg.get("error_after_hours", 24.0)),
                field=f"{fid}.{ts_field}",
                future_tolerance_seconds=float(fresh_cfg.get("future_tolerance_seconds", 0.0)),
                date_only_end_of_day=bool(fresh_cfg.get("date_only_end_of_day", False)),
            )
            freshness_children.append(ff)
            if ff.stale:
                errors.append(
                    ContractViolation(
                        "error",
                        "freshness",
                        f"{rel_path}:{ts_field}",
                        f"Freshness check failed ({ff.status}/{ff.reason}): observed={ff.observed_at}, as_of={ff.as_of}, age_hours={ff.age_hours}",
                        ff.to_dict(),
                    )
                )
            elif ff.warn:
                warnings.append(
                    ContractViolation(
                        "warn",
                        "freshness",
                        f"{rel_path}:{ts_field}",
                        f"Freshness warning ({ff.reason}): age_hours={ff.age_hours} > warn_after={ff.warn_after_hours}",
                        ff.to_dict(),
                    )
                )

    # Cross-file rules
    cross_rules = spec.get("cross_file_rules", [])
    for rule in cross_rules:
        r_name = str(rule.get("name") or rule.get("kind") or "cross_rule")
        r_kind = str(rule["kind"])

        if r_kind == "equal_field":
            fname = str(rule["field"])
            fids = [str(x) for x in rule["files"]]
            observed: dict[str, Any] = {}
            missing_fids: list[str] = []
            for fid in fids:
                if fid not in loaded_files:
                    missing_fids.append(fid)
                    continue
                found, val = resolve_dotted_field(loaded_files[fid], fname)
                if not found:
                    missing_fids.append(fid)
                else:
                    observed[fid] = val
            if missing_fids:
                errors.append(
                    ContractViolation(
                        "error",
                        "cross_equal_field",
                        r_name,
                        f"Missing `{fname}` in files: {missing_fids}",
                    )
                )
            elif len(set(observed.values())) > 1:
                errors.append(
                    ContractViolation(
                        "error",
                        "cross_equal_field",
                        r_name,
                        f"Cross-file `{fname}` mismatch: {observed}",
                        {"observed": observed},
                    )
                )

        elif r_kind == "time_delta_hours":
            later_fid, later_field = str(rule["later_file"]), str(rule["later_field"])
            earlier_fid, earlier_field = str(rule["earlier_file"]), str(rule["earlier_field"])
            if later_fid not in loaded_files or earlier_fid not in loaded_files:
                errors.append(
                    ContractViolation("error", "cross_time_delta", r_name, f"Required files missing for `{r_name}`")
                )
                continue
            f1, v1 = resolve_dotted_field(loaded_files[later_fid], later_field)
            f2, v2 = resolve_dotted_field(loaded_files[earlier_fid], earlier_field)
            dt1 = parse_timestamp(v1) if f1 else None
            dt2 = parse_timestamp(v2) if f2 else None
            if dt1 is None or dt2 is None:
                errors.append(
                    ContractViolation(
                        "error",
                        "cross_time_delta",
                        r_name,
                        f"Invalid timestamps for `{r_name}`: {later_fid}.{later_field}={v1!r}, {earlier_fid}.{earlier_field}={v2!r}",
                    )
                )
                continue
            delta_h = (dt1 - dt2).total_seconds() / 3600.0
            min_h = float(rule.get("min_hours", 0.0))
            max_h = float(rule.get("max_hours", 6.0))
            if delta_h < min_h or delta_h > max_h:
                errors.append(
                    ContractViolation(
                        "error",
                        "cross_time_delta",
                        r_name,
                        f"Time delta `{later_fid}.{later_field} - {earlier_fid}.{earlier_field}` = {delta_h:.3f}h outside [{min_h}, {max_h}]h",
                        {"delta_hours": round(delta_h, 4), "min_hours": min_h, "max_hours": max_h},
                    )
                )

        elif r_kind == "count_match":
            fid = str(rule["file"])
            count_field = str(rule["count_field"])
            collection_field = str(rule["collection_field"])
            if fid not in loaded_files:
                continue
            fc, declared = resolve_dotted_field(loaded_files[fid], count_field)
            fl, coll = resolve_dotted_field(loaded_files[fid], collection_field)
            if not fc or not fl or not isinstance(declared, int) or isinstance(declared, bool) or not isinstance(coll, (list, dict)):
                errors.append(
                    ContractViolation(
                        "error",
                        "count_match",
                        r_name,
                        f"Invalid count_match fields in `{fid}`: {count_field}={declared!r}",
                    )
                )
            elif declared != len(coll):
                errors.append(
                    ContractViolation(
                        "error",
                        "count_match",
                        r_name,
                        f"`{fid}` count mismatch: `{count_field}`={declared} != len(`{collection_field}`)={len(coll)}",
                    )
                )
        else:
            errors.append(
                ContractViolation("error", "unknown_cross_rule", r_name, f"Unsupported cross_file_rule kind: {r_kind!r}")
            )

    agg_freshness = (
        aggregate_freshness(freshness_children, field=f"{contract_name}.freshness", as_of=ref_as_of)
        if freshness_children
        else None
    )

    return ContractReport(
        contract_path=str(c_path),
        contract_name=contract_name,
        files_checked=len(file_specs),
        cross_rules_checked=len(cross_rules),
        errors=tuple(errors),
        warnings=tuple(warnings),
        freshness=agg_freshness,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python3 -m scripts.gir_core.data_contracts",
        description="Verify repository JSON state files against declarative TOML data contracts.",
    )
    p.add_argument("--verify", action="store_true", help="Run contract verification and exit 0 on pass, 1 on failure.")
    p.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT_PATH, help="Path to TOML contract file.")
    p.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root directory.")
    p.add_argument("--as-of", dest="as_of", type=str, default=None, help="Optional explicit ISO as_of cutoff for freshness.")
    p.add_argument("--json", dest="as_json", action="store_true", help="Print full verification report as JSON.")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _build_arg_parser().parse_args(argv)
    if not args.verify:
        _build_arg_parser().print_help()
        return 0
    report = verify_contract(args.contract, repo_root=args.root, as_of_override=args.as_of)
    if args.as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report.passed else "FAIL"
        print(
            f"[data_contracts] {status} | contract={report.contract_name} | "
            f"files={report.files_checked} | cross_rules={report.cross_rules_checked} | "
            f"errors={len(report.errors)} | warnings={len(report.warnings)}"
        )
        for err in report.errors:
            print(f"  ERROR [{err.rule}] {err.target}: {err.message}")
        for warn in report.warnings:
            print(f"  WARN  [{warn.rule}] {warn.target}: {warn.message}")
    return 0 if report.passed else 1


__all__ = [
    "ContractReport",
    "ContractViolation",
    "DEFAULT_CONTRACT_PATH",
    "iter_json_dicts",
    "iter_json_strings",
    "load_contract",
    "main",
    "resolve_dotted_field",
    "verify_contract",
]

if __name__ == "__main__":
    sys.exit(main())
