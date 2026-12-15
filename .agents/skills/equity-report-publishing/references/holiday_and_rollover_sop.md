# 2026–2027 3-Market Holiday / DST Table & Rollover SOP

## 1. DST ↔ CST & D2 11 Shifts/Week Cadence
- **DST**: EST (`+13h`) `2026-11-01..2027-03-13`; EDT (`+12h`) `2027-03-14..2027-11-07`.
- **US in CST (EST/EDT)**: Pre `17:00/16:00` | Open `22:30/21:30` | Close `05:00/04:00`(+1d) | AH `09:00/08:00`(+1d) | Half-day `02:00/01:00` (SIFMA bond `+1h`; pre-Thanksgiving Wed normal). HK night ends `03:00` (2h/1h gap). Midnight `_r2` cutoff `05:30 CST`.
- **D2 (On-Demand + 11-Slot Reference)**: Wall-clock execution windows are unblocked (`018a0ef`), while **PIT data cutoffs** (`as_of_short`/`as_of_cst`/`as_of_full`) still check slot windows: Mon–Fri `07:30` (`07:25–13:30`), Sun & Mon–Fri `18:00` (`17:55–00:00`), manual `1130` (`11:25–17:30`); Gold ≤ Equity (`≤6h`). Midday via `realtime_monitor.py`. Mon `07:30` US = weekly preview `main` (`us_last_cash_session`, T+1 BTC read-only). Sun `18:00` = weekly full-DB calibration (`holiday_watch`, 5d catalysts, 6–10 stock rotation, 12-ch & 181+ ETF check). HKEX pre-open filing window: `18:00–20:00 HKT` prior non-business day.

## 2. Calendar and modes
Read the current `gold/market_calendar.json`, verify coverage and local holidays, half-days and DST for each venue. Do not project stale dates or assume all markets share a holiday.

- **Modes & `gold_event_id` (`edition_plan.py`)**: Run `lint_equity.py --plan <id>`. M1 open (`main`), M2 partial (`holiday_watch`), M3 all closed (reuse; `weekend_news:true` fresh delta). `gold_event_id` matches `gold/market_calendar.json` dates, markets (`a_share→CN_A_SHARE`, `hk_stock→HK_EQUITY`, `us_stock→US_EQUITY`), `affected_sessions` (never mix US w/ A/HK).

## 3. 5-Step Monthly Rollover SOP
Freeze `equity/`; ban `mv`/`rm`; keep public URLs.
1. `_rollover_patch.json` (`prev_period_slug`, `new_period_slug`, REQUIRED `as_of_full`, opt `as_of_year_float`, `benchmark_time`, `markets`) → `patch_state_dbs.py --rollover-equity-month` (byte-identical flagship+`_latest.md`, updates `report_meta_{a_share,hk_stock,us_stock}.json` `period_slug`/`version`/`page_footer`/`benchmark_time`/`chart_live.as_of_full`, keeps original chart dates unless refreshed); pair gold `--archive-gold-ledgers`.
2. Fold older links in `daily/INDEX.md` without deleting archives.
3. Update `market_state.json` and the calendar. Check state and report dates separately.
4. Run `--prepend-equity-audit`, update `daily/CHANGELOG.md` and use `--apply` for databases.
5. Require `lint_equity.py --strict`, then the full [release sequence](../../../../AGENTS.md), including research, K-lines, reader precheck, seal, verify, independent review and both receipts.
