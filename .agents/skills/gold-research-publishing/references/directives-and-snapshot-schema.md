# Directives Schema, `data_snapshot.json` & Calendar Contract

Synced with `lint_readability.py`, `edition_validation.py`, `chart_input.py`, `build_site.py`. **Zero hardcoded live quotes** (`gold/data_snapshot.json` = SSOT).

## 1. Cutoffs, Calendar & VIX (`edition_validation.py`)
- **Cutoff**: `as_of_short` in `[-5m,+6h]` (`07:25–13:30`/`11:25–17:30`/`17:55–00:00` CST), matching `DAILY_META.timestamp` & `as_of_bjt`.
- **Calendar (`market_calendar.json`)**: `≥30d` horizon (`<60d` INFO), verified `≤90d`; non-weekend `US_EQUITY` exceptions in `vix_session_exceptions`.
- **VIX**: `03:15–09:25`/`09:31–16:15 ET`; intraday valid in same session & `≤30m`, else `vix_live`/`vix_live_as_of` both `null`. `vix_10d_session_closes`=10 `{date,close}` (`VIX_History.csv`). `vix_daily_row_checks[YYYY-MM-DD]`: `published`, `provisional_close`(≤3d resolve, ≤6h re-check), `pending`(4h), `no_row_confirmed`(`*.cboe.com` or CSV `next_published_date>day`).
- **Markers**: `GOLD_EDITION_CHANGELOG <id>`, `GOLD_EDITION_SCORECARD <id>`, `GOLD_EDITION_REVIEW {edition_id,as_of_short,note,sources:{real_yield,rate_spread,vix,ny_close},forecast_review:{status:"settled|none_due|pending_evidence",note,sources}}`.

## 2. 11 `DAILY_*` Directives (`<!-- NAME {...} -->`)
- `DAILY_META`: `edition_id,as_of_short,tag,timestamp,summary,accent,footer_title`(no ver),`kpis`(4–6 `{label,val,sub}`,`sub≤17`).
- `DAILY_VERDICT`: `level(L0|L1|L2),badge`(no `🟢`)`,traffic_light,tier_code,new_buy_allowed,tier1_passed,headline,bullets[],risk_line`.
- `DAILY_SIGNAL_NOISE`: `signals[]`(0–2),`noises[]` (`{head,body}`, counts=intro). `DAILY_PERSONA`: `cards[{group:"A|B|C|D",heading,actions[],subtitle?,avoid?}]`.
- `DAILY_GLOSSARY`/`TRUST_BAR`: `0–1` each (`terms[{term,plain}]`; `items[3]` plain-ZH). `DAILY_LAYER_BADGE`: `label,tone?:"deep|pro"`.
- `DAILY_CHART_TIMELINE`: `title,subtitle,note,y_min<y_max,points[{time,val,val_label,desc,color,label_pos}],ref_lines[],highlight_zones[]`(no `zones`).
- `DAILY_CHART_CROSS`: `items[{label≤8.5,pct,pct_label?,tag?,highlight?}],reverse_items?[]`.
- `DAILY_CHART_SWITCH`: `gauges[{label,value_text,pct∈[0,100]}]`(no `safe_pct`), `checks[4]`(`real_yield,rate_spread,vix,ny_close`), `status_line,status_color`.
- `DAILY_VISUAL`: `type,title,subtitle?,takeaway?,note?`. **Asymmetric**: `waterfall`=`bars[2–8]`+`benchmark.value`; `bar_compare`=`items[≥2]`+`threshold.val`; `anchor_range`=`items[≥1]`(`name,current,anchor_low<=anchor_high`); `flow_chain`=`steps[3–6]`(`title,step?,metric?,desc?,tone?`).
- **Master 7 SVGs (`MASTER_BASELINE`)**: `CHART_1→2→4(frozen)→5→3→7→6`.

## 3. `data_snapshot.json` & Tolerances
- **Keys**: `edition_id,as_of_bjt,as_of_short,daily_alert_level,tier_code,new_buy_allowed==(tier_code!="Tier 0"),tier1_passed,tier1_gates[4],a_class_tranche_split("30% + 45% + 25%")`, D1 fields, `index_matrix`(`XAU→GC→AU0→Au9999→XAG→AG0`), `spot_gold_ny_close_*`, `tier1_gate4_*`, `sge_*`/`shfe_*`, `usd_cny_1630`/`cfets_fixing_date`, `effr_*`, `dfii10_implied_estimate`(same ET day `DGS10`+`T10YIE`), `vix_*`, `btc_usd`(0%), dateless `etf_cn`(`518880`/`159937`/`518660`) & `cross_ratios`, `rmb_channels`, `institutional_targets(pt|avg|horizon|stale)`, `data_caveats[]`(`id,market,category,severity,item,detail,impact,next_review`, opt `release_schedule`).
- **Tolerances**: chg `≤0.05`, round `≤0.5`; wedding 1g/50g `≤0.01`, pct `≤0.15`; gold/oil & /silver `≤0.15`, /plat `≤0.05`, /SPX `≤0.015`.
