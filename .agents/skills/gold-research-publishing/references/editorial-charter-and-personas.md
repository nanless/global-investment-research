# Editorial Charter, D1 Dual-Track Gate & Gold Channels

> **SSOT**: Rules/methods only; live quotes, rates, and spreads live in `gold/data_snapshot.json`.

## 1. Presentation & Vocab
- **Urgency (no green)**: `L0 #475569` | `L1 #b45309` diamond (watch, NOT buy) | `L2 #b91c1c`; `.sn-grid` (`0–2` signals vs `3–5` noises).
- **3-Layer**: L0 (30s verdict, 4 KPIs, ≤80 chars, RMB/g, `0` `!`) → L1 (100k/10k wallet + A/B/D/C, ≤240/para) → L2 (3 SVGs + 1–2 `DAILY_VISUAL`, ≤220–250/para) → opt L3 (pro verify, check instrument-specific eligibility).
- **Vocab**: T1 free (`ETF`/`VIX`/`GLD`/`GDX`/鹰鸽/提保/轧空/逼空/上影线); T2 gloss (`DXY`/`COT`/`CDS`/`CFTC`/`DFII10`/`2Y−FF`/`ON RRP`/`HY/CCC OAS`/`IOPV`/`bp`); T3 per `pure-web-gates-and-svg-engine.md`. Tag 【事实/推论/失效边界】; ban cross-timezone premium confusion & post-close back-explanations.

## 2. D1 Dual-Track Gate (`gold/entry_rules.py`) & Risk Floors
Model budgets precede executable permission. Non-finite input cannot authorize additions.
- `s_v(t) = min(1, 15% / max(σ_20d(t), GVZ(t)))`
- **Track A (`0–7%`)**: `w_A(t) = 7% × s_v(t)`
- **Track B (`0–8%`)**: `w_B(t) = 8% × s_v(t) × clip(TSMOM_{60/120}(t), 0, 1) × max(clip((0.90 − q_{10Y}^{PIT}(DFII10_{t-1})) / 0.25, 0, 1), 0.5 × 1{Δ_{60}(DFII10_{t-1}) ≤ −25bp})`
- Follow [the dual-track contract](../../../../gold/AGENTS.md). Split approved Track A 30/40/30 and Track B 30/45/25. Never apply the theoretical 15% combined ceiling as a target. The four gates remain necessary for Track B. Require current receipts, positive budget, positive momentum and macro inputs, and no halt. Give four scenarios totaling 100%, including currency risk.

## 3. Personas and channel evidence

- A covers no holdings. B covers current exposure, leverage and gains. D explains the mechanism with primary links. C compares wedding costs at 1 g and 50 g. Deduct holdings and open orders first.
- Under `left_base_only`, only `518660` and `518850` qualify. Use the verified cap in a separate bounded sentence. No benchmarks, miners, leverage, feeders, bank gold or jewelry inherit it.
- Verify `008142` and `008143` by current contract, share class, holding period and sales channel. Check physical backing, buyback eligibility, outlet, assay and charges. For `02840.HK`, separate estate filing exposure from actual tax. Compare eligible routes only. See [tax and fee checks](../../equity-research-editorial-qa/references/dual_account_tax_and_rules.md).
