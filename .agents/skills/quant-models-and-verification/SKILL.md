---
name: quant-models-and-verification
description: "Verify gold and all-asset signals, valuation, timestamped event receipts, regime axes, promotion evidence and intraday data providers."
---

# Quantitative Kernel & Verification (`quant-models-and-verification`)

100% Python 3.12+ stdlib production core. Never bypass gates or fabricate model promotion.

## 1. D1 Dual-Track Signals
- **Gold**: Replay `gold_dual_track.input_receipts` via `gold/dual_track_inputs.py`. Use `verify_gold_execution` in `scripts/gir_core/gold_authorization.py` for timing, positive budgets, halts and final authority. See [gold rules](../../../gold/AGENTS.md).
- **All-Asset (`scripts/models_v2/dual_track_signals.py`)**: Decouples **Layer-0 hard vetoes** (Doc 42 BTC 0%, delisting, `>=+2%` premium, earnings blackout, extreme halts), **Layer-1 left staged value buys**, and **Layer-2 right trend** across 6 markets / 54 sectors / 231 stocks / 181 ETFs / 18 commodities / 12 channels.

## 2. D4 Valuation, Events, Regimes & Promotion Gate
- **8-Paradigm Valuation (`scripts/valuation/engine.py`)**: Reads `equity/state/{stock,etf}_fundamentals.json`; 8 sector paradigms + fixed `40/40/20` (valuation/quality/safety) Z-score clipped to `[-3,+3]`. Report `available_weight`, metric basis, peer group and missing inputs. Retain loss and valuation guardrails in compressed records. Annual cash flow requires matched fiscal year, share class, currency, share evidence and unadjusted price.
- **Event Claim Verifier (`scripts/events/verify_event_claims.py`)**: Enforces anti-lookahead (`known_at <= cutoff`), L1 domain allowlist + SHA-256 cross-lingual excerpt binding against CAS blobs, auto-downgrades `L2_hint` to `vol_only`, and inherits Gold Lock. Verify publication, first receipt and availability as absolute times. Late evidence is inadmissible. A missing receipt cannot support direction.
- **5 Regime Axes (`scripts/models_v2/regime_axes.py`)**: Orthogonal macro axes with zero hardcoded fake constants; defaults to `vol_only`.
- **6-Gate Promotion Gate (`scripts/models_v2/promotion_gate.py`)**: PIT canary, `N_eff >= 20` across `>=2` regimes, CRPS/Brier skill, DM/BH-FDR/DSR multiple-testing control, and transaction-cost survival. Require original evidence and hashes for all six tracks. Compare absolute timestamps, derive sample counts from mature same-date pairs, reject unknown trading costs and test stress stability. Separate model scores, independent rules and available budget. Unpromoted models MUST NOT emit directional recommendations (`publish_site._check_promotion_gate` fails deploy if tampered).

## 3. D5 L1 Providers & Realtime Monitor
- **L1 Registry (`scripts/providers/l1_registry.py`)**: Top-12 keyless official primary sources & 10 sunset L4 endpoints (never scrape L4).
- **Companion Monitor (`scripts/realtime_monitor.py`)**: Separate intraday watcher, no live notifications without authorization (`--doctor`, `--once --dry-run --include-l2`), deduped in `.git/realtime-monitor.sqlite3`, secrets in `~/.config/global-investment-research/notify.json` (`automations/notify.example.json`).
