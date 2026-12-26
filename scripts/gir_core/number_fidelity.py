"""Line-Level Number Fidelity (Magnitude-Locked) & Four-Tier Inference Tag Auditor (Pure Stdlib).

Inspired by Vibe-Research fidelity auditing:
  1. `audit_text_number_fidelity(text, source_facts, ...)`:
     - Extracts numbers with attached magnitude/unit tokens (`万亿/亿/百万/万/千/bp/基点/%/倍/美元/元/...`).
     - Enforces **magnitude locking**: catching catastrophic 10^4x unit slips (e.g. writing `12.5 万元`
       when the ground truth is `12.5 亿元`, or `50 亿元` instead of `50 万元`) as explicit
       `magnitude_mismatch` violations even when the leading mantissa matches!
     - Exempts canonical financial terms & identifiers: index names (`沪深300`, `中证A500`, `标普500`),
       regulatory document numbers (`银发〔2026〕42号`, `财税〔2002〕128号`, `央行公告〔2026〕第30号`),
       credit ratings (`A2/P2`, `AAA`), tenor/settlement codes (`10Y`, `T+0`, `GC001`, `Au99.99`),
       ISO dates/times, and stock/ETF tickers.
  2. `audit_inference_tags(claims)`:
     - Validates claims against the four canonical epistemic tiers:
       `已披露证实` / `有依据的推断` / `未核实线索` / `被反证`.
"""

from __future__ import annotations

import math
import re
from typing import Any, Mapping, Sequence

# Four canonical epistemic inference tiers
INFERENCE_TAGS: tuple[str, ...] = (
    "已披露证实",
    "有依据的推断",
    "未核实线索",
    "被反证",
)
INFERENCE_TAG_SET: frozenset[str] = frozenset(INFERENCE_TAGS)

# Magnitude multipliers for Chinese & English financial units
_AMOUNT_UNIT_SCALES: dict[str, float] = {
    "万亿": 1e12,
    "兆": 1e12,
    "亿": 1e8,
    "百万": 1e6,
    "万": 1e4,
    "千": 1e3,
    "trillion": 1e12,
    "bn": 1e9,
    "billion": 1e9,
    "mn": 1e6,
    "million": 1e6,
}

# Built-in exemptions for financial domain identifiers, regulations, indices, ratings, dates, tickers
DEFAULT_FINANCIAL_EXEMPTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Regulatory notices & document numbers
    re.compile(r"(?:银发|财税|金规|金发|国发|证监发|沪证监发)[〔\[（(]\d{4}[〕\]）)]\d+号"),
    re.compile(r"(?:财政部|税务总局|证监会|中国人民银行|央行)[^\n，。；;]{0,16}公告[〔\[（(]?\d{4}[〕\]）)]?年第?\d+号"),
    re.compile(r"公告[〔\[（(]\d{4}[〕\]）)]第?\d+号"),
    re.compile(r"\b(?:S\.|H\.R\.)\s*\d{2,5}\b"),
    re.compile(r"\bSection\s+\d+[a-zA-Z0-9()]*\b", re.IGNORECASE),
    re.compile(r"\bForm\s+\d+[A-Z-]*\b", re.IGNORECASE),
    re.compile(r"\bW-8BEN(?:-[A-Z])?\b", re.IGNORECASE),
    # Index & benchmark names
    re.compile(r"(?:沪深|中证|上证|深证|创业板|科创|北证|标普|纳斯达克|纳指|恒生|罗素|日经|富时|道琼斯)\s*[A-Za-z]?\d{2,4}"),
    re.compile(r"\b(?:S&P|SPX|NDX|CSI|SSE|SZSE|HSI|HSCEI|HSTECH|NIKKEI|FTSE|DAX|CAC|KOSPI|NIFTY|TOPIX)\s*\d{2,4}\b", re.IGNORECASE),
    # Credit ratings, tiers, settlement & market shorthand
    re.compile(r"(?<![A-Za-z0-9_])A2/P2(?![A-Za-z0-9_])"),
    re.compile(r"\b(?:Tier\s*[0-3]|Track\s*[AB]|L[0-4]|T[+-]\d+|D[1-5]|S[1-7]|P[0-3])\b", re.IGNORECASE),
    re.compile(r"\b(?:GC|R-|DR)\d{3}\b"),
    re.compile(r"\bAu\d{2}\.\d{2}\b"),
    re.compile(r"\b\d{1,2}[YM]\b"),
    re.compile(r"\bM[0-3]\b"),
    re.compile(r"(?:第\s*\d+\s*[条章款项批期轮次年日]|前\s*\d+\s*[名家大只])"),
    # ISO dates, Chinese dates, clock times, edition IDs
    re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T_ ]\d{2}:?\d{2}(?::\d{2})?(?:[+-]\d{2}:?\d{2}|Z)?)?"),
    re.compile(r"\d{4}年\d{1,2}月(?:\d{1,2}日)?|\d{1,2}月\d{1,2}日|\d{4}年"),
    re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b"),
    # Tickers: 6-digit CN ETF/A-share/fund codes, 4-5 digit HK codes
    re.compile(r"\b\d{4,5}\.HK\b", re.IGNORECASE),
    re.compile(r"(?<![.\d])\d{6}(?![.\d%万亿])"),
    # List numbering at start of line
    re.compile(r"^\s*(?:\d+[.)、]|[（(]\d+[）)])"),
)

# Number + optional unit extractor (sorted longest unit first to prevent partial matches)
_NUMBER_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_.])"
    r"([+-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)"
    r"\s*"
    r"(万亿元|万亿|兆元|兆|亿元|亿|百万元|百万|万元|万|千元|千|%|％|bp|BP|基点|倍|美元|港元|欧元|日元|人民币|元|billion|million|trillion|bn|mn)?"
    r"(?![A-Za-z0-9_])"
)

_TAG_LINE_RE = re.compile(r"[【\[]([^】\]\n]{2,16})[】\]]")


def _mask_exempt_spans(line: str, extra_patterns: Sequence[re.Pattern[str]] = ()) -> tuple[str, list[str]]:
    """Replace exempted financial tokens with same-length spaces while recording matches."""
    buf = list(line)
    found: list[str] = []
    for pat in (*DEFAULT_FINANCIAL_EXEMPTION_PATTERNS, *extra_patterns):
        for m in pat.finditer(line):
            found.append(m.group(0))
            for idx in range(m.start(), m.end()):
                buf[idx] = " "
    return "".join(buf), found


def _parse_number_unit(raw_num: str, raw_unit: str | None) -> dict[str, Any]:
    val = float(raw_num.replace(",", ""))
    unit = (raw_unit or "").strip()
    low_u = unit.lower()

    if unit in ("%", "％"):
        return {
            "raw_value": val,
            "unit": "%",
            "unit_family": "pct",
            "scale": 1.0,
            "canonical_value": val,
        }
    if low_u == "bp" or unit == "基点":
        return {
            "raw_value": val,
            "unit": "bp",
            "unit_family": "bp",
            "scale": 1.0,
            "canonical_value": val,
        }
    if unit == "倍":
        return {
            "raw_value": val,
            "unit": "倍",
            "unit_family": "multiple",
            "scale": 1.0,
            "canonical_value": val,
        }

    # Strip trailing currency suffix (`元`) to extract pure magnitude prefix
    mag_key = low_u
    if unit.endswith("元") and len(unit) > 1:
        mag_key = unit[:-1]
    elif unit in _AMOUNT_UNIT_SCALES:
        mag_key = unit

    if mag_key in _AMOUNT_UNIT_SCALES:
        scale = _AMOUNT_UNIT_SCALES[mag_key]
        return {
            "raw_value": val,
            "unit": unit,
            "unit_family": "amount",
            "scale": scale,
            "canonical_value": val * scale,
        }

    if unit in ("元", "美元", "港元", "欧元", "日元", "人民币"):
        return {
            "raw_value": val,
            "unit": unit,
            "unit_family": "amount",
            "scale": 1.0,
            "canonical_value": val,
        }

    return {
        "raw_value": val,
        "unit": unit,
        "unit_family": "scalar",
        "scale": 1.0,
        "canonical_value": val,
    }


def _normalize_source_facts(
    source_facts: Mapping[str, Any] | Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Normalize source facts into canonical comparable records."""
    out: list[dict[str, Any]] = []

    def _add_fact(name: str, val: Any, unit: str | None = None) -> None:
        if isinstance(val, bool) or val is None:
            return
        if isinstance(val, (int, float)):
            if not math.isfinite(float(val)):
                return
            parsed = _parse_number_unit(str(val), unit)
            out.append({"name": name, **parsed})
        elif isinstance(val, str):
            m = _NUMBER_TOKEN_RE.search(val.strip())
            if m:
                parsed = _parse_number_unit(m.group(1), unit or m.group(2))
                out.append({"name": name, **parsed})

    if isinstance(source_facts, Mapping):
        for k, v in source_facts.items():
            if isinstance(v, Mapping) and "value" in v:
                _add_fact(str(k), v["value"], v.get("unit"))
            else:
                # Infer family hint from conventional suffix (`_pct`, `_bp`)
                inferred_u = "%" if str(k).endswith("_pct") else ("bp" if str(k).endswith("_bp") else None)
                _add_fact(str(k), v, inferred_u)
    else:
        for idx, item in enumerate(source_facts):
            name = str(item.get("name") or f"fact_{idx}")
            _add_fact(name, item.get("value"), item.get("unit"))
    return out


def _close(a: float, b: float, rel_tol: float, abs_tol: float) -> bool:
    return math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)


def _families_compatible(text_fam: str, fact_fam: str) -> bool:
    if text_fam == fact_fam:
        return True
    if "scalar" in (text_fam, fact_fam):
        return True
    if {text_fam, fact_fam} == {"pct", "bp"}:
        return True
    return False


def _compare_canonical(text_tok: dict[str, Any], fact: dict[str, Any], rel_tol: float, abs_tol: float) -> bool:
    tf, ff = text_tok["unit_family"], fact["unit_family"]
    if not _families_compatible(tf, ff):
        return False
    tv, fv = text_tok["canonical_value"], fact["canonical_value"]
    if tf == "pct" and ff == "bp":
        tv = tv * 100.0
    elif tf == "bp" and ff == "pct":
        fv = fv * 100.0
    return _close(tv, fv, rel_tol, abs_tol)


def audit_text_number_fidelity(
    text: str,
    source_facts: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    rel_tol: float = 0.02,
    abs_tol: float = 0.05,
    custom_exemptions: Sequence[str] = (),
) -> dict[str, Any]:
    """Perform line-level magnitude-locked number fidelity audit against authoritative source facts.

    Explicitly differentiates:
      - `magnitude_mismatch`: mantissa matches a ground-truth fact (e.g. 12.5 vs 12.5) OR
        canonical values differ by a clean power-of-10 magnitude factor (10^3, 10^4, 10^8, etc.),
        catching catastrophic 亿/万/万亿 unit errors!
      - `ungrounded_number`: numeric claim does not match any supplied source fact.
    """
    facts = _normalize_source_facts(source_facts)
    extra_pats = tuple(re.compile(p) for p in custom_exemptions)

    violations: list[dict[str, Any]] = []
    exempted: list[dict[str, Any]] = []
    checked_count = 0
    matched_count = 0

    for line_no, line in enumerate(text.splitlines(), start=1):
        masked, ex_tokens = _mask_exempt_spans(line, extra_pats)
        for tok in ex_tokens:
            exempted.append({"line": line_no, "token": tok})

        for m in _NUMBER_TOKEN_RE.finditer(masked):
            raw_num, raw_unit = m.group(1), m.group(2)
            raw_full = m.group(0).strip()
            tok = _parse_number_unit(raw_num, raw_unit)
            checked_count += 1

            # 1. Exact/tolerant canonical match
            if any(_compare_canonical(tok, f, rel_tol, abs_tol) for f in facts):
                matched_count += 1
                continue

            # 2. Detect magnitude-lock failure (e.g. 12.5万 vs 12.5亿, or 50亿 vs 50万)
            mag_hint: dict[str, Any] | None = None
            for f in facts:
                # Same mantissa, different scale (classic 亿/万 slip!)
                if (
                    tok["raw_value"] != 0.0
                    and f["raw_value"] != 0.0
                    and _close(abs(tok["raw_value"]), abs(f["raw_value"]), rel_tol, abs_tol)
                    and tok["scale"] != f["scale"]
                ):
                    mag_hint = f
                    break
                # Or canonical ratio is near a clean decimal-order slip (10^2, 10^3, 10^4, 10^6, 10^8)
                if tok["canonical_value"] != 0.0 and f["canonical_value"] != 0.0:
                    ratio = abs(tok["canonical_value"] / f["canonical_value"])
                    inv_ratio = 1.0 / ratio if ratio > 0 else 0.0
                    for factor in (1e2, 1e3, 1e4, 1e6, 1e8):
                        if _close(ratio, factor, 0.02, 0.0) or _close(inv_ratio, factor, 0.02, 0.0):
                            mag_hint = f
                            break
                    if mag_hint is not None:
                        break

            if mag_hint is not None:
                violations.append(
                    {
                        "line": line_no,
                        "raw": raw_full,
                        "kind": "magnitude_mismatch",
                        "parsed": tok,
                        "expected_fact": mag_hint["name"],
                        "expected_canonical": mag_hint["canonical_value"],
                        "expected_unit": mag_hint["unit"],
                        "line_text": line.strip(),
                        "message_zh": (
                            f"第 {line_no} 行量级错误：`{raw_full}`（规范值 {tok['canonical_value']:g}）"
                            f"与源事实 `{mag_hint['name']}`（规范值 {mag_hint['canonical_value']:g}，"
                            f"单位 `{mag_hint['unit'] or '原值'}`）存在量级偏差，疑似亿/万/万亿写错。"
                        ),
                    }
                )
            else:
                violations.append(
                    {
                        "line": line_no,
                        "raw": raw_full,
                        "kind": "ungrounded_number",
                        "parsed": tok,
                        "expected_fact": None,
                        "expected_canonical": None,
                        "expected_unit": None,
                        "line_text": line.strip(),
                        "message_zh": f"第 {line_no} 行未核实数字：`{raw_full}` 未匹配任何已授权源事实。",
                    }
                )

    return {
        "passed": len(violations) == 0,
        "checked_count": checked_count,
        "matched_count": matched_count,
        "violation_count": len(violations),
        "violations": violations,
        "exempted_tokens": exempted,
    }


def audit_inference_tags(
    claims: Sequence[Mapping[str, Any]] | str,
    *,
    require_evidence_for_confirmed: bool = True,
) -> dict[str, Any]:
    """Validate four-tier inference tags (`已披露证实 / 有依据的推断 / 未核实线索 / 被反证`).

    Accepts either:
      - A sequence of claim dicts: `{"text": ..., "tag": ..., "evidence": ..., "adopted": ...}`
      - Raw text containing bracketed tags like `【已披露证实】...` or `[有依据的推断]...`
    """
    violations: list[dict[str, Any]] = []
    counts: dict[str, int] = {t: 0 for t in INFERENCE_TAGS}

    if isinstance(claims, str):
        total = 0
        for line_no, line in enumerate(claims.splitlines(), start=1):
            for m in _TAG_LINE_RE.finditer(line):
                tag = m.group(1).strip()
                total += 1
                if tag in INFERENCE_TAG_SET:
                    counts[tag] += 1
                else:
                    violations.append(
                        {
                            "line": line_no,
                            "tag": tag,
                            "kind": "invalid_inference_tag",
                            "message_zh": (
                                f"第 {line_no} 行推论标签 `{tag}` 非法，仅允许四档规范标签：{' / '.join(INFERENCE_TAGS)}。"
                            ),
                        }
                    )
        return {
            "passed": len(violations) == 0,
            "total_claims": total,
            "counts_by_tag": counts,
            "violations": violations,
        }

    total = len(claims)
    for idx, item in enumerate(claims):
        tag = str(item.get("tag") or "").strip()
        text = str(item.get("text") or "").strip()
        evidence = item.get("evidence")
        sources = item.get("sources")
        has_evidence = bool(
            (isinstance(evidence, str) and evidence.strip())
            or (isinstance(evidence, Sequence) and not isinstance(evidence, str) and len(evidence) > 0)
            or (isinstance(sources, Sequence) and not isinstance(sources, str) and len(sources) > 0)
        )
        if tag not in INFERENCE_TAG_SET:
            violations.append(
                {
                    "index": idx,
                    "tag": tag,
                    "kind": "invalid_inference_tag",
                    "text": text,
                    "message_zh": f"第 {idx + 1} 条声明标签 `{tag}` 不属于四档规范集合（{' / '.join(INFERENCE_TAGS)}）。",
                }
            )
            continue

        counts[tag] += 1

        if tag == "已披露证实" and require_evidence_for_confirmed and not has_evidence:
            violations.append(
                {
                    "index": idx,
                    "tag": tag,
                    "kind": "confirmed_missing_evidence",
                    "text": text,
                    "message_zh": f"第 {idx + 1} 条标注为`已披露证实`，但缺少出处/证据字段（evidence/sources）。",
                }
            )
        if tag == "被反证" and bool(item.get("adopted", False)):
            violations.append(
                {
                    "index": idx,
                    "tag": tag,
                    "kind": "refuted_claim_adopted",
                    "text": text,
                    "message_zh": f"第 {idx + 1} 条已标注为`被反证`，严禁继续标记 adopted=True 纳入正文结论。",
                }
            )
        if tag == "未核实线索" and bool(item.get("actionable", False)):
            violations.append(
                {
                    "index": idx,
                    "tag": tag,
                    "kind": "unverified_lead_actionable",
                    "text": text,
                    "message_zh": f"第 {idx + 1} 条为`未核实线索`，禁止作为可执行操作建议（actionable=True）。",
                }
            )

    return {
        "passed": len(violations) == 0,
        "total_claims": total,
        "counts_by_tag": counts,
        "violations": violations,
    }


__all__ = [
    "DEFAULT_FINANCIAL_EXEMPTION_PATTERNS",
    "INFERENCE_TAGS",
    "INFERENCE_TAG_SET",
    "audit_inference_tags",
    "audit_text_number_fidelity",
]
