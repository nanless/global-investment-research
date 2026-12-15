# Chart Metadata Schema & 21 Vector SVG Contract (A1–A7 / H1–H7 / U1–U7)

1:1 contract for `report_meta_{a_share,hk_stock,us_stock}.json` & EOF `<!-- DAILY_META_JSON {...} -->` (`build_site.py`).

## 1. Top-Level Fields
- **Daily**: `edition_id` (`YYYY-MM-DD_{0730|1130|1800}[_rN]`, synced w/ Gold+DBs), `edition_type` (`"main"` ≥2 SVGs | `"holiday_watch"` ≥1; legacy `"light"` pre-`2026-11-26_1800`), opt `market`/`as_of_cst`/`lamp`/`score`/`hsahp_index` (HK).
- **`index_matrix[]` (REQUIRED top-level in Daily & `market_state.json`)**: `id,code,name,rank` (asc), pure-ZH `tier_label` (`核心指数`/`主要基准`/`进阶指数`/`辅助观察`; Gold uses 6 `GOLD_LABELS`), `value`, `previous_value` (full precision of verified pre-cutoff observation, reconcile with `klines/core.json`), `change_pct`, `observation_date`, `previous_observation_date`, `comparison_basis` (`previous_close`|`provider_reference` + `comparison_note`), `source_url`, `previous_source_url`.
- **Flagship**: `period_slug` (`YYYY_MM`), `version` (ZH month, no `V9.x`).
- **Shared**: `tag`, `title` (≤27/≤36; 3B WARN >32/>38), `benchmark_time` (EST `+13h`/EDT `+12h`; US `0730` pre-07:30 only), `methodology`, `page_footer`, `footer_note` (state actual right-side authorization separately from any verified Track A cap), `kpis[4]` (`{label,val,sub}` plain ZH), `chart_live` (`as_of_full` starts `YYYY-MM-DD HH:MM` in PIT slot cutoff `[-5m,+6h]`, not wall-clock run block), opt `data_caveats[]` (unique `id` matching `^[a-z0-9][a-z0-9_-]*$`, `market` [`a_share|hk_stock|us_stock|global|multi_asset|all`], `category` [`holiday_thin|provisional_close|delayed_official|source_conflict|partial_data|single_source|publication_exception|other`], `severity` [`info|warn|critical`], `item`, `detail`, `impact`, REQUIRED strictly future `next_review` `YYYY-MM-DD_{0730|1130|1800}`, opt `release_schedule`).
- **Rules**: EOF, strict JSON, no flat/nested mixing; every embedded chart (except `A1`/`A5`) needs its nested key; Gate C2/S6/S7 scan JSON, K-lines, SVGs under Gold Tier 0.

## 2. `chart_live` Keys
- **A**: `as_of_short/full`, `as_of_year_float` (`year+(tm_yday-0.5)/days_in_year`, `±0.004`), `csi300/sse` + `_200w`, `stock_pool_count` (65–85, base `76`), `score`, `tier_short` (`"红灯防守期"`), `status_line1/2`. Nested: `a2` (`indices` `#c2410c`/`#0f766e`; **`futures.ann_disc>0`=贴水, `<0`=升水, `null`=gray**), `a3` (`cold/hot`), `a4` (thru Mar NPC; no gold buy), `a6` (`sectors` len=title count; split total vs subtotal), `a7` (pixels `x∈[34,834],y∈[34,276]`, NEVER PE).
- **H**: `as_of_*`, `hsi/hstech`+`_200d`, `hsahp`, `usd_hkd`, **`hkma_agg_bal_hkd_100m`** (HKD 100M, sole key), `hibor_1m_pct`, `sofr_pct`, `us10y_pct`, `stock_pool_count` (base `75`), `score`, `tier_short`, `status_line1/2`. Nested: `h1–h5`, **`h6`** (REQUIRED `items[[name,finite_pct,route_tag]]` dynamic height + `sector_strip`), `h7` (pixels, A/H PE physics, ban `00011`). `h2` night blind never green; `h4` bullets `≤18`.
- **U**: `as_of_*`, `spx`, `spx_200d`, `spx_high`, `us10y`, `us10y_zone` (`low<4.5%`|`mid`|`high>4.85%`), `stock_pool_count` (base `80`), `score`, `tier_short`, `status_line1/2` (alloc=100%). Nested: `u1–u3` (`u2.zone_label`), `u4` (CST cards ≤18, no bare `10Y`), `u5` (dynamic height), `u6` (11 sectors **1:1 linear**), `u7` (`parity_pe`, pixels, lock `NEM` amber `y` `#D97706` in Gold Tier 0).

## 3. 21-Chart Matrix & `DAILY_VISUAL`
- **A**: `A1`(cycle) `A2`(indices+CFFEX) `A3`(K-shape) `A4`(cal+switch) `A5`(scenarios) `A6`(SW sectors) `A7`(quadrant).
- **H**: `H1`(cycle) `H2`(5 idx+night/SB) `H3`(7.85+HKMA+HIBOR) `H4`(60d+switch) `H5`(scenarios) `H6`(AH+sectors) `H7`(quadrant).
- **U**: `U1`(crises) `U2`(drawdown) `U3`(credit) `U4`(55d+10Y) `U5`(2027 banks) `U6`(11 sec 1:1) `U7`(quadrant+parity).
- **`DAILY_VISUAL` (1–2/ed, `visual_widgets.py`, `viewBox="0 0 640 H"`, Gate 3B/C2 scans strings for bare `P0–P2`/crypto buy/`visual_widgets.py`/Gold lock)**: `type,title`, opt `subtitle,takeaway,note`. **Asymmetric**: `waterfall`=`bars[2–8]` (opt `kind`: `start|add|sub|total|compare`, opt `unit`)+`benchmark.value`; `bar_compare`=`items[≥2]` (opt `min_val`/`max_val`)+`threshold.val`; `anchor_range`=`items[≥1]`(`name,current,anchor_low<=anchor_high`); `flow_chain`=`steps[3–6]`(`title,step?,metric?,desc?,tone?`).
- **SVG**: `font-size 9–12.5`, Okabe-Ito (`g`/`b`/`y`/`r`), no CJK stroke/rotation, `#64748B` pending.
