---
name: quant-models-and-verification
description: "Verify gold and all-asset signals, valuation, timestamped event receipts, regime axes, promotion evidence and intraday data providers."
---

# Quantitative Kernel & Verification (`quant-models-and-verification`)

100% Python 3.12+ stdlib core. Never bypass gates or fabricate promotion.

## 1. D1 Dual-Track & Core Guards
- **Gold**: Replay `gold_dual_track.input_receipts` (`gold/dual_track_inputs.py`); enforce timing, budgets, halts & authority via `verify_gold_execution` (`scripts/gir_core/gold_authorization.py`). See [gold rules](../../../gold/AGENTS.md).
- **All-Asset (`scripts/models_v2/dual_track_signals.py`)**: Layer-0 vetoes (Doc 42 BTC 0%, delisting, `>=+2%` premium, earnings blackout, halts), Layer-1 left buys, Layer-2 right trend across 6 markets / 54 sectors / 231 stocks / 181+ ETFs / 18 commodities / 12 channels.
- **Core Guards (`scripts/gir_core/`)**: `compliance_firewall.py` (Gold Dual-Track + Doc 42), `leak_patterns.py` (`*.gz` ban, `A2/P2级` exempt), `deposit_insurance.py` (¥500k + `2027-03-21` 100k CD), `correction_registry.py` (`--verify`), `trial_clock.py` (CST clock).

## 2. D4 Valuation, Risk Cones, FI/Macro, Events, Regimes & Promotion
- **Valuation (`scripts/valuation/engine.py`)**: `equity/state/{stock,etf}_fundamentals.json`; 8 paradigms + `40/40/20` (val/qual/safety) Z-score `[-3,+3]` + **Empirical Bayes shrinkage**. Report `available_weight`, basis, peer group, gaps; keep loss/valuation guardrails. Annual CF requires matched FY, share class, currency, share evidence & unadjusted price.
- **Cones & FI/Macro**: `scripts/models_v2/risk_cones.py` (**DtACI** adaptive conformal + 4-tier ladder + **HARQ** + **VIX Log-OU**); `scripts/models_v2/fixed_income_valuation.py`, `fixed_income_factor_graph.py` + `scripts/fixed_income_panoramic_replay.py` (5-layer FI/CB/REIT valuation & 14-node causal factor graph); `scripts/models_v2/macro_alloc_v2.py` (**ERC+HRP** risk parity, 7-factor **FSCI**, **Shreve-Soner** bands).
- **Events (`scripts/events/`)**: `verify_event_claims.py` (anti-lookahead `known_at<=cutoff`, L1 SHA-256 excerpt binding vs CAS, `L2_hint`→`vol_only`, Gold Lock; late/missing receipts invalid); `fetch_event_source.py` (`--referer` + RFC 2544 `198.18.0.0/15` Fake-IP DNS check).
- **Regimes & Promotion (`scripts/models_v2/regime_axes.py`, `promotion_gate.py`, `promotion_evidence.py`)**: 5 orthogonal axes (`vol_only` default). Full 6-gate directional promotion (PIT canary, `N_eff>=20`/`>=2` regimes, CRPS/Brier, DM/BH-FDR/DSR, cost survival, stress) + **`vol_cone_promoted`** 5-gate volatility-cone path (`G1_pit_canary`, `G2_effective_sample_and_regimes`, `G3_calibration_and_scoring`, `G4_vol_cone_skill_and_fdr`, `G6_perturbation_retention`). `build_promotion_candidate_evidence` enforced fail-closed by `publish_site._check_promotion_gate` keeping `direction_mode="vol_only"`; unpromoted models never emit direction.
- **Trials & Sectors**: **`issuer-news-four-arm-v5`** (`scripts/stock_news_trial.py`, `scripts/news_increment_trial.py`; v1 `scripts/equity_forward_trial.py` frozen `ARCHIVE_FROZEN_V1=True`); `equity/state/sector_drivers_v2.json` (`2026-12-17_0000` cutover, 65 sectors = 54 industries + 11 CSI).

## 3. D5 Providers, Fundamentals & Realtime Monitor
- **Providers (`scripts/providers/l1_registry.py`, `scripts/providers/l1_official_pack.py`)**: **20 official L1 sources** (12 core `L1_OFFICIAL_SOURCES` + 8 extended `L1_EXTENDED_OFFICIAL_SOURCES`: TGA, CFTC Disaggregated COT, BIS SDMX v2, BoJ Stat, SAFE Gold Reserves, IMF DataMapper, PBOC TSF/M2, AMFI India NAV) + 1 L2 (`prediction_market_odds`) + 10 L4 sunsets (`L4_SUNSET_REGISTRY`, never scrape).
- **Fundamentals/NAV**: SEC EDGAR XBRL (`providers/us_fundamentals.py`), A-share CAS/TTM (`providers/ashare_fundamentals.py`, `scripts/cn_annual_evidence.py`), HK CSOP NAV HKEXnews fallback (`scripts/non_equity_hk_nav.py`).
- **Monitor (`scripts/realtime_monitor.py`)**: `--doctor`, `--once --dry-run --include-l2`, Wave 3 `--export-digest`, `--enable-llm`, quiet hours, 9-provider multi-channel notify (no live push unapproved), dedup `.git/realtime-monitor.sqlite3`, secrets `~/.config/global-investment-research/notify.json`.
