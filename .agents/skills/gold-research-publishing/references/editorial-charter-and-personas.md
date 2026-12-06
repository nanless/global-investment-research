# Editorial Charter, D1 Dual-Track Gate & Gold Channels

> **SSOT**: Rules/methods only; live quotes, rates, and spreads live in `gold/data_snapshot.json`.

## 1. Presentation & Vocab
- **Urgency (no green)**: `L0 #475569` | `L1 #b45309` diamond (watch, NOT buy) | `L2 #b91c1c`; `.sn-grid` (`0–2` signals vs `3–5` noises).
- **3-Layer**: L0 (30s verdict, 4 KPIs, ≤80 chars, RMB/g, `0` `!`) → L1 (100k/10k wallet + A/B/D/C, ≤240/para) → L2 (3 SVGs + 1–2 `DAILY_VISUAL`, ≤220–250/para) → opt L3 (pro verify, 500k derivative floor).
- **Vocab**: T1 free (`ETF`/`VIX`/`GLD`/`GDX`/鹰鸽/提保/轧空/上影线); T2 gloss (`DXY`/`COT`/`CDS`/`CFTC`/`DFII10`/`2Y−FF`/`ON RRP`/`HY/CCC OAS`/`IOPV`/`bp`); T3 per `7-gates-and-ooxml-engine.md`. Tag 【事实/推论/失效边界】; ban cross-timezone premium confusion & post-close back-explanations.

## 2. D1 Dual-Track Gate (`gold/entry_rules.py`) & Risk Floors
Retires `2.72%`/`1.30x` cliffs (`±20%` perturbation-invariant; `NaN`/`Inf` → `0.0%`):
- `s_v(t) = min(1, 15% / max(σ_20d(t), GVZ(t)))`
- **Track A (`0–7%`)**: `w_A(t) = 7% × s_v(t)`
- **Track B (`0–8%`)**: `w_B(t) = 8% × s_v(t) × clip(TSMOM_{60/120}(t), 0, 1) × max(clip((0.90 − q_{10Y}^{PIT}(DFII10_{t-1})) / 0.25, 0, 1), 0.5 × 1{Δ_{60}(DFII10_{t-1}) ≤ −25bp})`
- Cap `0–15%` (target 10%–15%). `data_snapshot.json` (`tier_code`/`new_buy_allowed`) remains Gold Red-Light Lock SSOT (`Tier 0`=`0%` new buys; tranche `30%+45%+25%`; legacy 4-gate kept for audit).
- **Floors**: ① `DFII10` 60d high → halve right-side longs; ② Brent `<80` & `DFII10>2.95%` × 5d → tail-bear 25%–30%; ③ 4-scenario `=100%`, cross-year RMB deducts FX drag.

## 3. Personas & Compliant Gold Tax (`tax_rules.py`)
- **Personas**: A (blocked gates + 100k/10k + 3-step buy); B1(`≤15%` hold)/B2(`>15%`/levered: trim to 10%–15%)/B3(profit: rebalance cap); D(mechanism + official links); C(wedding 1g/50g).
- **Channels**: Bank retail account gold & SGE personal proxy closed `2026-07-24` (NEVER recommend). Use **onshore Gold ETFs (`518880`/`159934`/`518660`, 0% stamp, min-5 & IOPV `<0.3%`)**, **feeder A (`008142`)**, and **Big-4 physical bars**.
- **Tax/Fees**: `公告2025年第11号` (non-inv VAT credit `13%→6%`; jewelry +5% consumption tax; Shuibei non-member bars ~13% VAT). `008142`(A): `0.20%/yr`, 2026 sub cap `0.30%` (10% disc `~0.03%`), 0% redemp `≥1yr`; `008143`(C legacy `0.55%/yr`, `<7d` 1.50%/`7–29d` 0.10%/`≥30d` 0%, sales fee stops >1yr — **NEVER say 0% after 7d**). Alipay: "理财→基金" not "黄金"; 积存金 ~0.50% spread. `02840.HK`=US-situs (`$60k` estate tax; compare `IGLN.L`/`03081.HK`, 20% CN offshore IIT, obey red-light). Big-4 buyback: sealed + invoice/cert + issuing branch (`~2–4 RMB/g`); Shuibei labor: plain `10–20`, heritage `30–50 RMB/g`, no melting 3D hard gold. Daily vs Master: zero copy-paste.
