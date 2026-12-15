# Research & Red-Team Playbook (10+1 / 5+1)

## 1. Hygiene, Sources & DST
- **Write Guard**: No unapproved shell; growing ledgers/`rsi_metrics.json`/rollovers use `scripts/patch_state_dbs.py` (bare absolute paths). Step 1–4 never touch `.py`/rules; revisions append `_r2`.
- **Same-Timestamp**: Every quote carries source + exact time; closed/pending items state "沿用上一终盘" + plain-Chinese `data_caveats`. Ban cross-timezone lag as onshore premium or post-close back-explanations.
- **Whitelist/Blacklist & DST**: `GLD`/`GDX` close = `StockAnalysis`/`Investing`/Yahoo/Tencent + `SSGA`/`VanEck` NAV; COMEX adds `"official settlement"`; **ban `Barchart`**. Backfill: `site:shfe.com.cn`, `site:lbma.org.uk`, `"基金份额"` for 6 onshore Gold ETFs (`etf_cn`: `518880`/`518800`/`159934`/`159937`/`518660`/`518850`). SHFE night base = prior official settlement. EST=`BJT-13h` (COMEX `02:30`, NY `06:00`); `2027-03-14` → EDT (`-12h`).

## 2. Stage 2A/2B & Holidays
- **10+1 (Primary) / 5+1 (Standalone Fallback)**: Unified Lanes ① (metals/targets/COT/physical), ⑤ (CBs/`DFII10`/`2Y-FF`/FX/VIX/credit/geopolitics/calendar), ⑥ (sentiment/rumors). For standalone research only, 5+1 splits ①→L1(spot/margins)+L3(targets `pt|avg|horizon|stale`/COT/physical), ⑤→L2(macro/VIX)+L4(geopolitics/calendar), plus L5(sentiment).
- **Red Team (after ALL 2A)**: Verify D1 Dual-Track (`evaluate_gold_left_right_gate` 4 modes, `left_base_only` physical-ETF Track A carve-out vs miners/Track B 0% lock) + legacy 4-gate/VIX, timely originals, positive budgets and final caps; unified shifts check macro parity, Gold Lock (`asset_class=="gold" <=> gold_locked=True`), `tax_rules.py`, `policy_calendar.json`. Output **【新增/更新/修正/删除】**.
- **Holidays & Facts**: Weekend/GLOBAL → `XAUT`/`PAXG`, 0% BTC thermometer (`银发〔2026〕42号`), COT, Sunday ME markets, offline demand. Weekday A (US close/half-day), B (CN close: exempts jewelry check), C (single-market). Verify names, calendar and policy changes as of the cutoff.

## 3. Ledgers & Step 5 RSI
- `CHANGELOG.md` (`GOLD_EDITION_CHANGELOG`) & `AUDIT_LOG.md` (`GOLD_EDITION_REVIEW`) via `--prepend-gold-ledgers` / `--archive-gold-ledgers` (`daily/archive/`); `SCORECARD.md` (`GOLD_EDITION_SCORECARD`, zero leaks, tamper-free).
- **RSI Blind Review**: Full 6-dim `/30`, 5-check, and Tier A/B/C rules live in `../../equity-research-editorial-qa/references/rsi_self_review_protocol.md`. Gold specifics: `RSI_PLAYBOOK.md ≤180L` soft/`200L` hard, append via `--append-gold-rsi`, Meta-RSI every 10 runs, never loosen gates or alter `AGENTS.md`/Skills/permissions.
