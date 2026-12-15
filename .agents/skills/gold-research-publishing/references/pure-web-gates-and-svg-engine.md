# Pure-Web 6-Gate Linter & 640px SVG Engine

> Pure-web static HTML/SVG pipeline (`scripts/build_site.py`); zero DOCX/PDF/OOXML.

## 1. `gold/lint_readability.py --strict` (Gates 0–5, 4B, G2–G7, S2)
Must exit `0` (`0 errors, 0 warnings`). L0–L1 ends at earliest of `^#\s*第二部分`, `^##\s*专题一`, `^##\s*周末专题`, or `DAILY_LAYER_BADGE(tone:"deep")` (>3,000 chars without match fails).

- **Gate 0**: Valid JSON per `directives-and-snapshot-schema.md`, `DAILY_META.edition_id/as_of_short/timestamp`, `_check_report_structure`, `chart_input.py`, `visual_widgets.validate_visual_spec()`, `CROSS` `label >9.5` FAIL / `>9.0` WARN (`≤8.5`), `DAILY_META` `sub ≤17.5` (`≤17` target), intro signal/noise count match (`_check_directive_item_counts`), 3-ledger markers.
- **Gate 1 (FAIL)**: Full-doc + JSON ban internal filenames (`*.json`/`*.py`/`*.sqlite3`/`AGENTS.md`/`SKILL.md`/`GEMINI.md`/`DAILY_REPORT_SPEC.md`/`DAILY_FORMAT_SPEC.md`/`RSI_PLAYBOOK`/`unified-edition.prompt.md`), `V[2567].\d+`, `Subagent`/`红队`/`法证`, bare `P0/P1/P2`, deprecated `.pdf/.docx`/`/releases/download/` dead links, and 6 slogans (`小白词典`/`直接抄`/`蠢事`/`1分钟定心丸`/`1 分钟定心丸`/`保命铁律`). L0–L1 bans sell-side jargon (`stop-through`/`IFRS 9`/`HQLA`/`FVOCI`/`ROTCE`/`Call/Put Wall`/`负 Gamma`/`R²=`), uncontextualized names, gambler slang (`梭哈`/`做T`/`短线波段`/`高弹性`), `收红/绿`/`翻红/绿`, `六灯`. No raw HTML (components allow `<br/>`/`<strong>`/`<code>`).
- **Gate 2**: Ban 13 hype words (`神准`/`分毫不差`/`100%胜率`/`100% 胜率`/`无情推翻`/`核雷`/`拉爆`/`血洗`/`焊死`/`史诗级`/`史诗轧空`/`彻底打脸`/`惊天验证`); L0–L1 `!`=`0` (FAIL), total `≤5` (WARN).
- **Gate 3 (FAIL)**: L0–L1 bans `X/6`, `X.5/6`, `／6`.
- **Gate 4 & 4B**: L0–L1 para `≤240`, L2 `≤260` (target `≤220–250`), bold `≤14%`, bare-number backtick WARN. **4B (FAIL)**: `scripts/research_depth.py` (`## 关键结论与失效条件` 6 bullets, single strict 2-operand `复算` `a op b =/≈ c`, non-homepage HTTPS links outside `<code>`/`<strong>`, `_COUNTERPOINT` in 反面证据), G2–G7/S2 guardrails (wallet grams, SHFE `02:30`/`01:00`/`23:00`, G3 10-dot/no backticks FAIL, tense drift, S2 `CCC` vs `HY OAS`), `svg_geometry` zero overlap on 3 daily SVGs + `DAILY_VISUAL` (7 master).
- **Gate 5 & G6/G7**: Snapshot math + Gate G6 (`fair_value_rmb`, `dfii10_implied_estimate`, `gdx_gld_ratio`, `spot_gold_live_change_pct`); `index_matrix` exact 6 IDs (`cmd_XAU..cmd_AG0`); `edition_validation.py` `as_of_short` `[-5m,+6h]` & VIX; Tier 0 prose/widget mutex + `gold_left_track_a_clause_allowed` carve-out + ban `PARTIAL_ENTRY_CLAIM_RE`; PBOC Doc 42 crypto firewall; CN-holiday jewelry exempt; calendar `≥30d`/verified `≤90d`; `SCORECARD.md` clean + G7 overdue `⏳` (`≤cutoff-1h`) & Table 1/2 reconciliation; `CHANGELOG.md` leak/G2 check; `RSI_PLAYBOOK.md ≤180/200L` (with `Tier B`/`Tier C`); `rsi_metrics.json` sums & no `status=="open"`.

## 2. 640px Vector Engine & Rollover
`build_site.py --profile reader` + `lint_site.py _site --strict` (S1–S7): `.kpi-strip.cols-4`, `.sn-grid`, popovers; Chart 1 `640×284` pills + 2D avoidance (`2×` dot penalty); Chart 2 back-to-front + `2%/5%/10%` ticks; `DAILY_VISUAL` 4 types; Master 7 SVGs (`CHART_4` / Fig 3 frozen; `CHART_3` dynamic CN tax channels). Archive: `--archive-gold-ledgers`.
