# Pre-Flight 10 Gates (Pure-Web)

Synced w/ `equity/lint_equity.py` (0–5, 3B, C1–C3) & `scripts/lint_site.py` (S1–S7). Log provenance in `state/audit_ledger.md`.

1. **L1 & Gold SSOT (C1/C3)**: Verify quotes/policies/12-ch/181+ ETFs/`policy_calendar` at L1 (`l1_registry.py`); SSE #1; BTC=0% (`银发〔2026〕42号`); shared `edition_id` in `[-5m,+6h]` (`0≤eq−gold≤6h`); Cu `≥3.5%` note; gaps → plain-ZH `data_caveats`.
2. **Math & A/H**: Allocations `=100%` (100k/10k+2 stress); focus `div/price` & PE == `deep_dossiers.json`; 27 A/H obey `PE_A/PE_H≈1+AH_prem`; 4-scenario 10-dots `=10` (no backticks).
3. **Lights & Breakers**: Sync 4-light, 6-dim (no "其余均0"), cap, anti-FOMO, `stock_pool_count`, 1-line chain, unlimited `#sec-market-news` (6–9 `home_featured`), 7–14d CST calendar (no `P0`/`P1`), 1–2 `DAILY_VISUAL`, `🔵🔒 <price`, breakers (`VIX>30×2d`, USD/JPY 3d `>3%` or `三日变动待核`, `US10Y>5.25%`, `HKMA<400亿`), 3s checklist (`≤8%` stock, `≤20%` AI, 2 custom+pre-mortem).
4. **Tax & 3 Myths**: Match `dual_account_tax_and_rules.md`/`tax_rules.py`. Ban: CB last-day tax-free, blanket red-chip 28%, non-QDII HK ETF "zero prem".
5. **Time & Scorecard**: CST primary; US `0730` pre-07:30 only; HK night blind; `上涨/下跌`+sign; US ZH name+≤10-char tag; `SCORECARD.md` weekday falsifiable calls only.
6. **Plain & Zero Leaks**: Gloss `DXY`/`COT`/`CDS`/`ERP`/`IRR`/`IOPV`; intro `≤200`; anti-echo `≤3×`; zero ops tone/internal filenames/versions/RSI/scripts/6 slogans; no bare `ON RRP`/`IOPV`/`bp`/`2Y..30Y`.
7. **3B & 231 Dossiers**: Title ≤27/≤36, 1-line ≤50, para ≤130, bullet ≤160, bold `5–12%`(≥4.5%), table ≤5 cols; flagship App 2 == `stock_pool_count`(76/75/80=231) == `deep_dossiers.json`.
8. **SVGs & Gold Lock (C2/S6/S7)**: Nested overrides (`chart_meta_schema.md`), `A2` discount `>0`, zero SVG collision; Gold Tier 0 bans buy-gold & green gold across MD/JSON/3 DBs (`asset_class=="gold"<=>gold_locked=True`)/K-lines/SVGs/HTML.
9. **Atomic Sync**: `write_file` dailies/INDEX/CHANGELOG/SCORECARD/`market_state.json`; `--apply` DBs/`policy_calendar`/fundamentals (`edition_id`, twins, siblings, honest `updated_at`); `--prepend-equity-audit`; `--rollover-equity-month`.
10. **Deploy**: `lint_{readability,equity}.py --strict` → `publish_site.py --refresh-research edition` → `fetch_kline_data.py --scope all` → `publish_site.py --refresh-research close` → `publish_site.py --refresh-research verify` → `patch_state_dbs.py --inspect review-candidate` → Blind RSI → `--append-gold-rsi` & `--append-equity-rsi` → `edition_run.py advance <token> publish` → `publish_site.py --edition-token <token>` (`--profile reader`, S1–S7) → `edition_run.py complete <token>`.
