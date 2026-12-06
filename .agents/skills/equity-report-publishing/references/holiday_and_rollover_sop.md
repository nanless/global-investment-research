# 2026–2027 3-Market Holiday / DST Table & Rollover SOP

## 1. DST ↔ CST & D2 11 Shifts/Week Cadence
- **DST**: EST (`+13h`) `2026-11-01..2027-03-13`; EDT (`+12h`) `2027-03-14..2027-11-07`.
- **US in CST (EST/EDT)**: Pre `17:00/16:00` | Open `22:30/21:30` | Close `05:00/04:00`(+1d) | AH `09:00/08:00`(+1d) | Half-day `02:00/01:00` (SIFMA bond `+1h`; pre-Thanksgiving Wed normal). HK night ends `03:00` (2h/1h gap). Midnight `_r2` cutoff `05:30 CST`.
- **D2 (11/wk)**: Mon–Fri `07:30` (`07:25–13:30`), Sun & Mon–Fri `18:00` (`17:55–00:00`); midday via `realtime_monitor.py`; `1130` manual/historical. Gold ≤ Equity (`≤6h`). Mon `07:30` US = weekly preview `main` (`us_last_cash_session`, T+1 BTC read-only). Sun `18:00` = weekly full-DB calibration (`holiday_watch`, 5d catalysts, 6–10 stock rotation, 12-ch & 181+ ETF check). HKEX pre-open filing window: `18:00–20:00 HKT` prior non-business day.

## 2. 2026.11–2027.11 Holidays (`gold_event_id`) & Modes
- `2026-11-26` Thanksgiving (`us_thanksgiving_2026`) US X (`1800`/`0730` watch); `11-27` Black Fri (`us_black_friday_2026`) US Half `02:00`/b `03:00`.
- `2026-12-24` Xmas Eve (`christmas_eve_2026`) HK Half `12:00`(CAS `12:08–10`), US Half `02:00`; `12-25` (`christmas_day_2026`) HK/US X; `12-31` (`new_years_eve_2026`) HK Half `12:00`, US bond `03:00`.
- `2027-01-01` (`global_new_year_2027`) All X (`0730` US main `12/31`, A/HK reuse; `1800` reuse).
- `2027-02-05..14` CNY (`china_spring_festival_2027`) A X (`02/15` O), HK `05` H/`08–09` X; `03-14`/`11-07` US DST ±1h; `03-26` (`us_good_friday_2027`) HK(`+29`)/US X; `04-05` (`cn_hk_qingming_2027`) A/HK X; `05-01..05` (`cn_labor_day_2027`) A X(`06` O), HK `01` X(`03` O).
- US Single Holidays (`M2` US watch): `2027-01-18` MLK (`us_mlk_day_2027`), `02-15` Pres (`us_presidents_day_cn_reopen_2027`), `05-31`, `06-18`, `07-05`, `09-06`.
- **Modes & `gold_event_id` (`edition_plan.py`)**: Run `lint_equity.py --plan <id>`. M1 open (`main`), M2 partial (`holiday_watch`), M3 all closed (reuse; `weekend_news:true` fresh delta). `gold_event_id` matches `gold/market_calendar.json` dates, markets (`a_share→CN_A_SHARE`, `hk_stock→HK_EQUITY`, `us_stock→US_EQUITY`), `affected_sessions` (never mix US w/ A/HK).

## 3. 5-Step Monthly Rollover SOP
Freeze `equity/`; ban `mv`/`rm`; keep public URLs.
1. `_rollover_patch.json` → `patch_state_dbs.py --rollover-equity-month` (byte-identical flagship+`_latest.md`, updates `period_slug`/`version`/`page_footer`, keeps original chart dates unless refreshed); pair gold `--archive-gold-ledgers`.
2. `lint_equity.py --strict` → `fetch_kline_data.py --scope all` → `publish_site.py --edition-token <token>` (`--profile reader`, S1–S7) → `edition_run.py complete <token>`.
3. Fold >7d links in `daily/INDEX.md` (web/MD only).
4. Update `market_state.json` (`period_slug`, 60d calendar + `gold_event_id`) & patch DBs/fundamentals via `--apply`.
5. `--prepend-equity-audit`; plain-ZH delta in `daily/CHANGELOG.md`.
