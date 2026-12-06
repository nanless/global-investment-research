# Pure-Web 6-Gate Linter & 640px SVG Engine

> **Retired**: Legacy DOCX / PDF / OOXML compilation is permanently removed (filename kept for link safety). Reports render solely as static HTML/SVG via `scripts/build_site.py`.

## 1. `gold/lint_readability.py --strict` (Gate 0–5 + 4B)
Must exit `0` (`0 errors, 0 warnings`). L0–L1 ends at earliest of `^#\s*第二部分`, `^##\s*专题一`, `^##\s*周末专题`, or `DAILY_LAYER_BADGE(tone:"deep")` (>3,000 chars without match fails).

- **Gate 0**: Valid JSON per `directives-and-snapshot-schema.md`, `chart_input.py`, `visual_widgets.validate_visual_spec()`, `CROSS` `label >9.5` FAIL / `>9.0` WARN (`≤8.5`), `DAILY_META` `sub ≤17.5`, 3-ledger markers.
- **Gate 1 (FAIL)**: Full-doc + JSON ban internal filenames (`*.json`/`*.py`/`AGENTS.md`/`SKILL.md`/`RSI_PLAYBOOK`), `V[2567].\d+`, `Subagent`/`红队`/`法证`, 6 slogans (`小白词典`/`直接抄`/`蠢事`/`1分钟定心丸`/`1 分钟定心丸`/`保命铁律`). L0–L1 bans sell-side jargon (`stop-through`/`IFRS 9`/`HQLA`/`FVOCI`/`ROTCE`/`Call/Put Wall`/`负 Gamma`/`R²=`), uncontextualized names, gambler slang (`梭哈`/`做T`/`短线波段`/`高弹性`), `收红/绿`/`翻红/绿`, `六灯`. No raw HTML (components allow `<br/>`/`<strong>`/`<code>`).
- **Gate 2**: Ban 13 hype words (`神准`/`分毫不差`/`100%胜率`/`100% 胜率`/`无情推翻`/`核雷`/`拉爆`/`血洗`/`焊死`/`史诗级`/`史诗轧空`/`彻底打脸`/`惊天验证`); L0–L1 `!`=`0` (FAIL), total `≤5` (WARN).
- **Gate 3 (FAIL)**: L0–L1 bans `X/6`, `X.5/6`, `／6`.
- **Gate 4 & 4B**: L0–L1 para `≤240`, L2 `≤260` (target `≤220–250`), bold `≤14%`, no backticks on bare numbers. **4B (FAIL)**: 5 guardrails (wallet grams, SHFE night cutoff, 4-scenario 10-dot/no backticks, tense drift, `CCC` vs `HY OAS`) + `svg_geometry` zero overlap on 3 daily SVGs + `DAILY_VISUAL` (7 master).
- **Gate 5**: Snapshot math & `new_buy_allowed`; `edition_validation.py` cutoff/VIX; ban `PARTIAL_ENTRY_CLAIM_RE`; intro signal/noise match; CN-holiday jewelry exempt; calendar `≥30d`/verified `≤90d`; `SCORECARD.md` clean; `RSI_PLAYBOOK.md ≤180/200L`; `rsi_metrics.json` sums.

## 2. 640px Vector Engine & Rollover
`build_site.py --profile reader` + `lint_site.py _site --strict` (S1–S7): `.kpi-strip.cols-4`, `.sn-grid`, popovers; Chart 1 `640×284` pills + 2D avoidance (`2×` dot penalty); Chart 2 back-to-front + `2%/5%/10%` ticks; `DAILY_VISUAL` 4 types; Master 7 SVGs (Chart 3 frozen). Archive: `--archive-gold-ledgers`.
