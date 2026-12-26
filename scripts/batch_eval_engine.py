#!/usr/bin/env python3
"""Batch Full-Universe Research Evaluation Orchestrator (100% Python Stdlib).

Provides three composable components for daily full-universe (231 stocks / 181+ ETFs) evaluation:
  1. Anti-Anchor State Card Generator (`build_anti_anchor_state_card`, `build_batch_state_cards`):
     Injects ONLY structured numerical/categorical SSOT metrics and strictly strips all prior-round
     prose fields so downstream evaluators cannot anchor on or copy last edition's narrative.
  2. Per-Security Timeout-Isolated Executor (`IsolatedBatchEvaluator`):
     Runs an evaluator callable over a batch with strict per-item timeout and exception isolation
     so a hung or failing security never stalls or poisons sibling items.
  3. Borderline Bull/Bear Divergence Router (`route_borderline_divergence`):
     Partitions completed evaluations into `compliance_blocked`, `borderline_debate` (ranked by
     divergence score with explicit reasons), `auto_pass`, and `failed_isolated`.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from queue import Empty, Queue
import sys
import threading
import time
from typing import Any, Callable, Mapping, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.gir_core import json_io
from scripts.gir_core.time_cst import now_cst_iso


# Prior-round prose / subjective commentary keys strictly stripped from anti-anchor state cards.
PROSE_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "thesis_deep",
    "summary",
    "moat",
    "valuation_anchor",
    "shareholder_flow",
    "financials",
    "previous_prose",
    "prior_prose",
    "prior_conclusion",
    "last_opinion",
    "last_commentary",
    "commentary",
    "editorial_summary",
    "action_prose",
    "note_zh",
    "legal_basis",
    "warning_zh",
    "statutory_basis",
    "risk_boundary",
    "premium_note",
    "catalyst_watch",
    "valuation_caveat_zh",
})

_STRUCTURED_CORE_FIELDS: tuple[str, ...] = (
    "price",
    "pe_ttm",
    "pb",
    "roe_pct",
    "eps_ttm",
    "dividend_yield_pct",
    "fcf_yield_pct",
)

_HIGH_SEVERITY_GUARDRAILS: frozenset[str] = frozenset({
    "cyclical_peak_roe_trap_guard",
    "negative_fcf_guard",
    "roic_below_wacc_guard",
    "interest_coverage_lt_2x_guard",
    "high_goodwill_or_pledge_guard",
    "loss_making_or_extreme_multiple_guard",
    "pseudo_defensive_high_pe_staple_cap",
})

_CRYPTO_BLOCK_GUARDRAILS: frozenset[str] = frozenset({
    "pboc_2026_42_crypto_compliance_block",
})
_DELISTED_BLOCK_GUARDRAILS: frozenset[str] = frozenset({
    "delisted_security_block",
})
_GOLD_BLOCK_GUARDRAILS: frozenset[str] = frozenset({
    "gold_red_light_mutex",
})


def _extract_guardrail_set(obj: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    vs = obj.get("valuation_summary") if isinstance(obj.get("valuation_summary"), Mapping) else {}
    for container in (obj, vs):
        ag = container.get("active_guardrails")
        if isinstance(ag, (list, tuple, set)):
            for g in ag:
                if isinstance(g, str) and g.strip():
                    out.add(g.strip())
        gr = container.get("guardrails")
        if isinstance(gr, Mapping):
            tr = gr.get("triggered")
            if isinstance(tr, (list, tuple, set)):
                for g in tr:
                    if isinstance(g, str) and g.strip():
                        out.add(g.strip())
    return out


def _detect_compliance_block_reason(obj: Mapping[str, Any]) -> str | None:
    """Detect mandatory hard compliance/regulatory blocks with crypto & delisted priority."""
    vs = obj.get("valuation_summary") if isinstance(obj.get("valuation_summary"), Mapping) else {}
    guardrails = _extract_guardrail_set(obj)
    action_signal = str(obj.get("action_signal") or vs.get("action_signal") or "").strip()
    severity = str(obj.get("guardrail_severity") or vs.get("guardrail_severity") or "").strip().lower()
    hard_block = bool(obj.get("hard_block") or vs.get("hard_block"))
    comp_blocked = bool(obj.get("compliance_blocked") or vs.get("compliance_blocked"))
    gold_locked = bool(obj.get("gold_locked"))

    if (guardrails & _CRYPTO_BLOCK_GUARDRAILS) or action_signal == "compliance_blocked_crypto":
        return "pboc_2026_42_crypto_compliance_block"
    if (guardrails & _DELISTED_BLOCK_GUARDRAILS) or action_signal == "delisted_blocked":
        return "delisted_security_block"
    if gold_locked or (guardrails & _GOLD_BLOCK_GUARDRAILS) or action_signal == "gold_red_light_locked_zero_new_buy":
        return "gold_red_light_mutex"
    if severity == "blocked":
        return "guardrail_severity_blocked"
    if comp_blocked:
        return "compliance_blocked"
    if hard_block:
        return "hard_block"
    if str(obj.get("stance") or "").strip() == "compliance_blocked" or str(obj.get("route") or "").strip() == "compliance_blocked":
        return "compliance_blocked"
    return None


def _strip_forbidden_prose(obj: Any) -> Any:
    """Recursively remove every key in `PROSE_FORBIDDEN_KEYS` so zero prior prose survives."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k) in PROSE_FORBIDDEN_KEYS:
                continue
            out[k] = _strip_forbidden_prose(v)
        return out
    if isinstance(obj, list):
        return [_strip_forbidden_prose(item) for item in obj]
    return obj


def _safe_float(val: Any) -> float | None:
    return json_io.safe_float(val)


def build_anti_anchor_state_card(
    record: Mapping[str, Any],
    *,
    market_context: Mapping[str, Any] | None = None,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Construct a zero-prose, structured-only anti-anchor state card for a single security.

    Strips all prior-edition narrative fields and attaches a canonical SHA-256 card digest.
    """
    clean = _strip_forbidden_prose(dict(record))
    canonical_id = str(
        clean.get("canonical_id")
        or f"{clean.get('market', 'unknown')}:{clean.get('code', 'unknown')}"
    ).strip()

    core_metrics = {k: _safe_float(clean.get(k)) for k in _STRUCTURED_CORE_FIELDS}
    raw_vs = clean.get("valuation_summary") if isinstance(clean.get("valuation_summary"), dict) else {}
    structured_vs: dict[str, Any] = {}
    for vk in (
        "action_signal",
        "confidence",
        "paradigm_maturity",
        "pillar_count",
        "available_weight",
        "peer_group_size",
        "valuation_sample_size",
        "composite_z",
        "valuation_z",
        "quality_z",
        "safety_z",
        "valuation_z_cap",
        "safety_penalty_z",
        "guardrail_severity",
        "active_guardrails",
        "guardrail_disclosures",
        "sovereign_10y_basis",
        "hard_block",
        "compliance_blocked",
    ):
        if vk in raw_vs and raw_vs[vk] is not None:
            structured_vs[vk] = _strip_forbidden_prose(raw_vs[vk])

    extra_raw = clean.get("extra_verified_metrics") if isinstance(clean.get("extra_verified_metrics"), dict) else {}
    structured_extra = {
        k: v
        for k, v in _strip_forbidden_prose(extra_raw).items()
        if isinstance(v, (int, float, bool)) or (isinstance(v, str) and len(v) <= 48)
    }

    card_body: dict[str, Any] = {
        "schema_version": "1.0.0",
        "anti_anchor_verified": True,
        "canonical_id": canonical_id,
        "market": str(clean.get("market") or "").strip(),
        "code": str(clean.get("code") or "").strip(),
        "name": str(clean.get("name") or "").strip(),
        "sector": clean.get("sector"),
        "valuation_paradigm": clean.get("valuation_paradigm"),
        "as_of_date": str(as_of_date or clean.get("as_of_date") or "")[:10],
        "gold_locked": bool(clean.get("gold_locked")),
        "data_completeness": _safe_float(clean.get("data_completeness")),
        "missing_fields": list(clean.get("missing_fields") or []),
        "metrics": core_metrics,
        "valuation_summary": structured_vs,
        "extra_metrics": structured_extra,
    }
    if clean.get("hard_block") is not None:
        card_body["hard_block"] = bool(clean.get("hard_block"))
    if clean.get("compliance_blocked") is not None:
        card_body["compliance_blocked"] = bool(clean.get("compliance_blocked"))
    if isinstance(clean.get("freshness"), dict):
        card_body["freshness"] = _strip_forbidden_prose(clean["freshness"])
    if isinstance(clean.get("intrinsic_diagnostics"), dict):
        card_body["intrinsic_diagnostics"] = _strip_forbidden_prose(clean["intrinsic_diagnostics"])
    if isinstance(clean.get("forensic_screen"), dict):
        card_body["forensic_screen"] = _strip_forbidden_prose(clean["forensic_screen"])
    if isinstance(clean.get("split_adjustment_pending"), list):
        card_body["split_adjustment_pending"] = list(clean["split_adjustment_pending"])
    if market_context:
        ctx_clean = _strip_forbidden_prose(dict(market_context))
        card_body["market_context"] = {
            k: v
            for k, v in ctx_clean.items()
            if isinstance(v, (int, float, bool, dict, list)) or (isinstance(v, str) and len(v) <= 64)
        }

    digest = sha256(json_io.canonical_bytes(card_body, indent=None, newline=False)).hexdigest()
    card_body["card_sha256"] = digest
    return card_body


def build_batch_state_cards(
    repo_root: Path = REPO_ROOT,
    *,
    markets: Sequence[str] | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Load repository SSOT fundamentals read-only and emit anti-anchor state cards."""
    repo = repo_root.resolve()
    state_dir = repo / "equity/state"
    ms_path = state_dir / "market_state.json"
    market_state = json_io.read_json(ms_path) if ms_path.is_file() else {}
    sf_path = state_dir / "stock_fundamentals.json"
    if sf_path.is_file():
        sf_doc = json_io.read_json(sf_path)
    else:
        from scripts import build_fundamentals_ssot as builder
        sf_doc = builder.build_stock_fundamentals(repo)

    macro_ctx = {
        "edition_id": market_state.get("edition_id"),
        "gold_red_light_active": bool(sf_doc.get("gold_red_light_active")),
        "sovereign_10y_refs_pct": sf_doc.get("sovereign_10y_refs_pct") or {},
    }
    wanted_markets = {str(m).strip().lower() for m in markets} if markets else None
    cards: list[dict[str, Any]] = []
    for rec in sf_doc.get("stocks") or []:
        if wanted_markets and str(rec.get("market") or "").lower() not in wanted_markets:
            continue
        cards.append(
            build_anti_anchor_state_card(
                rec,
                market_context=macro_ctx,
                as_of_date=sf_doc.get("as_of_date"),
            )
        )
        if limit is not None and len(cards) >= max(0, int(limit)):
            break
    return cards


@dataclass(frozen=True)
class IsolatedEvalOutcome:
    """Single-security isolated execution result."""

    canonical_id: str
    status: str  # "ok" | "timeout" | "error"
    elapsed_ms: float
    card_sha256: str
    output: dict[str, Any] | None = None
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "canonical_id": self.canonical_id,
            "status": self.status,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "card_sha256": self.card_sha256,
            "output": self.output,
            "error": self.error,
        }


class IsolatedBatchEvaluator:
    """Concurrent per-item timeout-isolated batch evaluator.

    Runs each card inside a daemon worker thread guarded by an independent queue deadline
    so a hung item times out cleanly in `per_item_timeout_s` without stalling other items
    or blocking process exit.
    """

    def __init__(
        self,
        *,
        per_item_timeout_s: float = 5.0,
        max_workers: int = 8,
    ) -> None:
        if per_item_timeout_s <= 0:
            raise ValueError("per_item_timeout_s must be positive")
        self.per_item_timeout_s = float(per_item_timeout_s)
        self.max_workers = max(1, int(max_workers))

    def _run_one(
        self,
        card: Mapping[str, Any],
        evaluator: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> IsolatedEvalOutcome:
        cid = str(card.get("canonical_id") or "unknown")
        csha = str(card.get("card_sha256") or "")
        result_q: Queue[tuple[str, Any]] = Queue(maxsize=1)
        t0 = time.monotonic()

        def _target() -> None:
            try:
                res = evaluator(dict(card))
                if not isinstance(res, dict):
                    raise TypeError(f"Evaluator must return dict, got {type(res).__name__}")
                result_q.put(("ok", res))
            except Exception as exc:  # noqa: BLE001
                result_q.put(("error", f"{type(exc).__name__}: {exc}"))

        worker = threading.Thread(target=_target, name=f"batch-eval-{cid}", daemon=True)
        worker.start()
        try:
            kind, payload = result_q.get(timeout=self.per_item_timeout_s)
        except Empty:
            elapsed = (time.monotonic() - t0) * 1000.0
            return IsolatedEvalOutcome(
                canonical_id=cid,
                status="timeout",
                elapsed_ms=elapsed,
                card_sha256=csha,
                output=None,
                error=f"TimeoutError: exceeded {self.per_item_timeout_s:.2f}s per-item budget",
            )
        elapsed = (time.monotonic() - t0) * 1000.0
        if kind == "ok":
            return IsolatedEvalOutcome(
                canonical_id=cid,
                status="ok",
                elapsed_ms=elapsed,
                card_sha256=csha,
                output=payload,
                error=None,
            )
        return IsolatedEvalOutcome(
            canonical_id=cid,
            status="error",
            elapsed_ms=elapsed,
            card_sha256=csha,
            output=None,
            error=str(payload),
        )

    def run_batch(
        self,
        cards: Sequence[Mapping[str, Any]],
        evaluator: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> dict[str, Any]:
        """Evaluate all cards with per-item timeout and error isolation."""
        t0 = time.monotonic()
        if not cards:
            return {
                "total": 0,
                "succeeded": 0,
                "timed_out": 0,
                "failed": 0,
                "elapsed_ms": 0.0,
                "results": [],
            }
        workers = min(self.max_workers, len(cards))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(self._run_one, card, evaluator) for card in cards]
            outcomes = [fut.result() for fut in futs]

        elapsed_ms = (time.monotonic() - t0) * 1000.0
        succeeded = sum(1 for o in outcomes if o.status == "ok")
        timed_out = sum(1 for o in outcomes if o.status == "timeout")
        failed = sum(1 for o in outcomes if o.status == "error")
        return {
            "total": len(outcomes),
            "succeeded": succeeded,
            "timed_out": timed_out,
            "failed": failed,
            "elapsed_ms": round(elapsed_ms, 2),
            "results": [o.as_dict() for o in outcomes],
        }


def default_deterministic_evaluator(card: dict[str, Any]) -> dict[str, Any]:
    """Built-in deterministic structured evaluator (zero network, zero prose anchoring)."""
    vs = card.get("valuation_summary") if isinstance(card.get("valuation_summary"), dict) else {}
    comp_z = _safe_float(vs.get("composite_z"))
    val_z = _safe_float(vs.get("valuation_z"))
    qual_z = _safe_float(vs.get("quality_z"))
    safe_z = _safe_float(vs.get("safety_z"))
    guardrails = list(vs.get("active_guardrails") or [])
    block_reason = _detect_compliance_block_reason(card)

    if block_reason is not None:
        stance = "compliance_blocked"
        signals = {
            "valuation": "compliance_blocked",
            "quality": "compliance_blocked",
            "safety": "compliance_blocked",
        }
    else:
        if comp_z is None:
            stance = "insufficient_data"
        elif comp_z >= 0.50:
            stance = "bullish"
        elif comp_z <= -0.50:
            stance = "bearish"
        else:
            stance = "neutral"
        signals = {
            "valuation": "bullish" if (val_z is not None and val_z >= 0.5) else ("bearish" if (val_z is not None and val_z <= -0.5) else "neutral"),
            "quality": "bullish" if (qual_z is not None and qual_z >= 0.5) else ("bearish" if (qual_z is not None and qual_z <= -0.5) else "neutral"),
            "safety": "bullish" if (safe_z is not None and safe_z >= 0.5) else ("bearish" if (safe_z is not None and safe_z <= -0.5) else "neutral"),
        }

    out: dict[str, Any] = {
        "canonical_id": card["canonical_id"],
        "gold_locked": bool(card.get("gold_locked")),
        "compliance_blocked": block_reason is not None,
        "hard_block": bool(card.get("hard_block") or vs.get("hard_block") or block_reason is not None),
        "stance": stance,
        "composite_z": comp_z,
        "valuation_z": val_z,
        "quality_z": qual_z,
        "safety_z": safe_z,
        "active_guardrails": guardrails,
        "guardrail_severity": vs.get("guardrail_severity"),
        "action_signal": vs.get("action_signal"),
        "confidence": vs.get("confidence"),
        "signals": signals,
    }
    if block_reason is not None:
        out["route"] = "compliance_blocked"
        out["block_reason"] = block_reason
    return out


def route_borderline_divergence(
    batch_results: Sequence[Mapping[str, Any]],
    *,
    borderline_z_band: float = 0.35,
    divergence_gap_z: float = 1.2,
) -> dict[str, Any]:
    """Route isolated batch outcomes into compliance lock, borderline debate, auto-pass, or failed.

    Borderline bull/bear divergence triggers when ANY of the following hold on an unlocked security:
      1. Valuation vs Quality/Safety pillar conflict (`abs(val_z - other_z) >= divergence_gap_z`
         with opposite signs).
      2. Explicit multi-view directional disagreement (`bullish` and `bearish` both present in `signals`).
      3. Cheap valuation (`valuation_z >= 0.5`) colliding with high-severity accounting/cycle guardrail.
      4. Composite Z sits inside the borderline band `[-borderline_z_band, +borderline_z_band]`
         while at least one pillar has strong conviction (`|z| >= 0.75`).
    """
    compliance_blocked: list[dict[str, Any]] = []
    failed_isolated: list[dict[str, Any]] = []
    borderline_debate: list[dict[str, Any]] = []
    auto_pass: list[dict[str, Any]] = []

    for item in batch_results:
        cid = str(item.get("canonical_id") or "unknown")
        status = str(item.get("status") or "error")
        out = item.get("output") if isinstance(item.get("output"), dict) else None
        if status != "ok" or out is None:
            failed_isolated.append(
                {
                    "canonical_id": cid,
                    "status": status,
                    "error": item.get("error"),
                }
            )
            continue

        guardrails = sorted(_extract_guardrail_set(out))
        block_reason = _detect_compliance_block_reason(out)
        if block_reason is not None:
            compliance_blocked.append(
                {
                    "canonical_id": cid,
                    "route": "compliance_blocked",
                    "reason": block_reason,
                    "stance": "compliance_blocked",
                }
            )
            continue

        comp_z = _safe_float(out.get("composite_z"))
        val_z = _safe_float(out.get("valuation_z"))
        qual_z = _safe_float(out.get("quality_z"))
        safe_z = _safe_float(out.get("safety_z"))
        sig_map = out.get("signals") if isinstance(out.get("signals"), dict) else {}

        reasons: list[str] = []
        div_score = 0.0

        # Rule 1: Valuation vs Quality/Safety opposite-sign pillar spread
        if val_z is not None:
            for pname, pval in (("quality", qual_z), ("safety", safe_z)):
                if pval is not None and (val_z * pval < 0.0):
                    gap = abs(val_z - pval)
                    if gap >= divergence_gap_z:
                        reasons.append(f"valuation_vs_{pname}_divergence")
                        div_score = max(div_score, gap)

        # Rule 2: Explicit bull vs bear disagreement across sub-signals
        sig_vals = {str(v).lower() for v in sig_map.values() if isinstance(v, str)}
        if "bullish" in sig_vals and "bearish" in sig_vals:
            reasons.append("multi_signal_bull_bear_conflict")
            div_score = max(div_score, 1.5)

        # Rule 3: Cheap valuation colliding with accounting/cyclical-peak guardrail
        severe_hits = sorted(g for g in guardrails if g in _HIGH_SEVERITY_GUARDRAILS)
        if severe_hits and val_z is not None and val_z >= 0.50:
            reasons.append(f"cheap_valuation_vs_guardrail:{','.join(severe_hits)}")
            div_score = max(div_score, 1.4 + 0.2 * len(severe_hits))

        # Rule 4: Composite score inside borderline band with strong single-pillar pull
        pillar_abs = [abs(z) for z in (val_z, qual_z, safe_z) if z is not None]
        if comp_z is not None and abs(comp_z) <= borderline_z_band and pillar_abs and max(pillar_abs) >= 0.75:
            reasons.append("borderline_composite_with_strong_pillar_pull")
            div_score = max(div_score, max(pillar_abs))

        if reasons:
            borderline_debate.append(
                {
                    "canonical_id": cid,
                    "divergence_score": round(div_score, 3),
                    "composite_z": comp_z,
                    "valuation_z": val_z,
                    "quality_z": qual_z,
                    "safety_z": safe_z,
                    "reasons": reasons,
                }
            )
        else:
            auto_pass.append(
                {
                    "canonical_id": cid,
                    "stance": out.get("stance"),
                    "composite_z": comp_z,
                }
            )

    borderline_debate.sort(key=lambda r: (-float(r["divergence_score"]), r["canonical_id"]))
    return {
        "schema_version": "1.0.0",
        "counts": {
            "total": len(batch_results),
            "auto_pass": len(auto_pass),
            "borderline_debate": len(borderline_debate),
            "compliance_blocked": len(compliance_blocked),
            "failed_isolated": len(failed_isolated),
        },
        "borderline_debate": borderline_debate,
        "compliance_blocked": compliance_blocked,
        "failed_isolated": failed_isolated,
        "auto_pass": auto_pass,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Anti-anchor state-card batch evaluator and divergence router.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root directory")
    parser.add_argument("--market", action="append", help="Filter markets (a-share, hk-stock, us-stock)")
    parser.add_argument("--limit", type=int, default=None, help="Optional max securities to evaluate")
    parser.add_argument("--timeout", type=float, default=5.0, help="Per-item timeout in seconds")
    parser.add_argument("--workers", type=int, default=8, help="Concurrent worker count")
    args = parser.parse_args(argv)

    cards = build_batch_state_cards(args.root, markets=args.market, limit=args.limit)
    evaluator = IsolatedBatchEvaluator(per_item_timeout_s=args.timeout, max_workers=args.workers)
    run_res = evaluator.run_batch(cards, default_deterministic_evaluator)
    routed = route_borderline_divergence(run_res["results"])
    print(
        json.dumps(
            {
                "generated_at_cst": now_cst_iso(),
                "cards_generated": len(cards),
                "execution": {k: v for k, v in run_res.items() if k != "results"},
                "routing_counts": routed["counts"],
                "top_borderline_debate": routed["borderline_debate"][:15],
                "compliance_blocked": routed["compliance_blocked"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
