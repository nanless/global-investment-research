# Master Research & Sources Playbook (10+1 L1 Operations)

Code SSOTs (never duplicate):
- **Top-12 L1 Providers & 10 L4 Sunsets**: `scripts/providers/l1_registry.py`
- **Tax/Reg**: `scripts/gir_core/tax_rules.py` (`dual_account_tax_and_rules.md`)
- **8-Paradigm Valuation**: `scripts/valuation/engine.py` (40/40/20 val/qual/safety, `[-3,+3]`)
- **Event Verifier**: `scripts/events/verify_event_claims.py` (L1 SHA-256/excerpt/PIT; `L2_hint`→`vol_only`)
- **5 Regime Axes, Dual-Track & 6-Gate Promotion Gate**: `scripts/models_v2/{regime_axes,dual_track_signals,promotion_gate}.py` & `gold/entry_rules.py` (`vol_only` default)

## 1. Sources, Blacklist & 10+1 Lanes
- **4 Tiers**: T1 official (central banks/ministries/exchanges/regulators per `l1_registry.py` & `verify_event_claims.py`) > T2 (`FRED`/`SSGA`/`VanEck`/`iShares`/`StockAnalysis`/`Investing`/`Yahoo`/`markets.ft.com`) > T3 media (Reuters/Bloomberg/WSJ/FT/CLS) > T4 forums/Polymarket/Kalshi (leads only — verify at T1). Resolve conflicts at T1; gaps → plain-ZH `data_caveats`.
- **Hard Rules**: (1) **`.gov.cn` paired query**: pair `site:*.gov.cn` w/ full ZH name + CLS/Xinhua/STCN mirror. (2) **Whitelist/Ban**: US ETFs via `StockAnalysis`/`Investing`/Yahoo+issuer NAV; UCITS via `markets.ft.com`; COMEX `"official settlement"`; LME `17:00` close; SHFE night (`02:30` Au/Ag, `01:00` base, `23:00` ferrous/chem) uses prior settlement; 10 L4 sunset endpoints (`l1_registry.py`) never scraped. **Ban**: `Barchart`, `00011`, `968118`, `158008`/`020035`, closed bank retail gold/SGE proxy (`2026-07-24`); warn `968001`/`02840.HK`. (3) **Macro**: JP CPI `stat.go.jp` (`9162` BOJ vs `6959` West); HKMA balance+T+1/T+2; Fed Net Liq=`WALCL−WTREGEN−RRPONTSYD`; `HY` vs `CCC OAS`; CFFEX Top-20 arb vs shorts; HK placing days & CBBC; verify D1 dual-track (`gold/entry_rules.py`, `dual_track_signals.py`).
- **10+1 Lanes (`≤12 KB`/lane)**: ① Gold | ② A (SSE #1+12 idx/policy/margin/CFFEX) | ③ HK (5 idx/HKMA/`11:15` HIBOR/SB/HKEXnews/Part 851) | ④ US (8 idx/H.4.1·TGA·RRP·SOFR/auctions/`DFII10`·`T10YIE`/HY·CCC/VIX/SEC) | ⑤ Macro/FX/non-US (`USD/JPY`, OAT-Bund, JP CPI, TSMC/KR, EIA, 0% BTC, 14–30d `policy_calendar.json`) | ⑥ Sentiment | ⑦A Onshore 6 ch | ⑦B Cross-border/CB/REITs/commodities/private | ⑧A 181+ ETFs | ⑧B ~16 stocks (Sun 6–10) 7-dim & 24h scan | **2B Red Team**: falsify rumors/suspensions/ex-div/signs → **【新增/更新/修正/删除】**.

## 2. D2 Shifts, Depth & 4 Sweeps
- **D2 Shifts (11/wk + manual `1130`)**: `07:30` (NY/COMEX per local calendars, SHFE `02:30`, no `02:30`/`06:00` prem; US pre-07:30 AH; Mon preview; HK blind; A pre-open) | `18:00` (SGE `15:30` defer, SHFE `15:00`, `16:30` CNY, A `15:00`/CFFEX/margin, HK `16:10`/27 A-H, US pre-mkt+midday sweep) | Sun `18:00` (weekly DB cal) | `11:30` (SGE/A `11:30`, HK `11:15` HIBOR/SB caveat, US prior AH).
- **Depth/Visual**: Gold `≥4,500`, A/HK `≥4,200`, US `≥3,500` (`holiday_watch ≥60%` fresh/`≤35%` clone); **6–9 `home_featured` + unlimited `#sec-market-news`**; 5-ring policy; 1–2 `DAILY_VISUAL`; anti-echo `≤3×`; distinct 10-dots.
- **4 Sweeps**: ① Due backfills; ② 4-pt sync (27 A/H, `≥5%` movers w/ honest `updated_at`, 6 NDX ETFs+`159509`/twins, `qdii_channel_comparison`/`key_2026_rules`); ③ `1800` midday sweep (`午收/11:30/12:00/10:30复牌`); ④ Flagship/master 5-trigger log.

## 3. 收件时间和原件
Apply [the receipt contract](../../../../docs/EDITION_INTEGRITY.md). For each brief keep official publication, `received_at`, `known_at` and `verified_at` separate. Use the latest applicable clock per track. Without project clocks visibility starts at the calendar cutoff. Never backdate from `checked_at`. Match primary URL, `receipt_sha256`, `source_sha256`, `byte_length` and receipt time. Late evidence cannot support direction. A hash without original bytes cannot verify the full text.

## 4. 每篇新刊的论证与失效条件
Each new daily/watch carries a 6-item `## 关键结论与失效条件` block w/ pre-cutoff primary links: **核心判断** · **传导机制** · **支持证据** · **反面证据** · **复算** (`+`/`−`/`×`/`÷` w/ units; `=` exact, `≈` rounded) · **失效条件** (metric/threshold/window; absolute `YYYY-MM-DD HH:MM 前` CST > cutoff). Verify via [rsi_self_review_protocol.md](rsi_self_review_protocol.md#候选版本原文核验和十路调研覆盖).

## 5. 锁稿前复查定时发布的资料
If `>45m` since provisional `as_of`, re-check timed releases (HIBOR, SB, CNY, CFFEX, LBMA, SOFR, adjusted to local sessions and actual publication); `edition_research.py` may attempt `news-candidates-followup.json` at `≥30m` or for missing focus targets during `edition`. Adopting in-window data locks new CST `as_of` (`0 ≤ equity − gold ≤ 6h`) & updates snapshot/prose/charts (post-cutoff → watch-next); before sealing re-run affected checks, after sealing use a new revision.
