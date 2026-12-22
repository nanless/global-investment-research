# 黄金深度研报子轨规则（`gold/AGENTS.md`）

本目录是黄金日报与全景主报告的纯网页生产区（Step 3 率先落盘，零附件）。完整 Schema 见 [`gold-research-publishing`](../.agents/skills/gold-research-publishing/SKILL.md) 与 [`daily/DAILY_FORMAT_SPEC.md`](daily/DAILY_FORMAT_SPEC.md)；禁硬编码实时值，以当刊 `data_snapshot.json` 与 `master_snapshot.json` 为准。

## 1. SSOT、D1 四态双轨与 PIT 对齐
- **SSOT 与红灯锁**：率先落盘 `data_snapshot.json`（Schema、6 项 `index_matrix`、四关、G6 衍生与 `data_caveats` 见 `DAILY_FORMAT_SPEC.md §三`）。右侧红灯时 Track B 追涨/杠杆/金矿股锁 0%，仅经 `scripts/gir_core/gold_authorization.py` 核验 `left_base_only` 允许受控陈述低费实物金 ETF Track A 底仓上限；BTC 守 `银发〔2026〕42号`（0% 只读）。
- **D1 门控（`entry_rules.py`）**：Track A 底仓 `0–7%`（`30%+40%+30%`）+ Track B 动量 `0–8%`（`30%+45%+25%`），`evaluate_gold_left_right_gate` 4 态：① `full_red_halt`（双侧未获准或 Layer-0 熔断：VIX≥35 叠 |2Y-EFFR|≥100bp / 同刻溢价≥+25元/克 / `effective_vol_ann_pct`≥55% / 非有限数）双锁 0%；② `left_base_only`（无硬停、正 Track A 预算，且同时满足 2 项硬前提（溢价 ≤+5 元/克、波动 <45% 且 VIX<30）+ ≥1 项回撤/超卖触发 + `left_score ≥ 55.0`）放行实物金 ETF Track A 受控表述 `gold_left_track_a_clause_allowed`；③ `right_probe_only`；④ `dual_open`。
- **主报告 5 触发、PIT 与凭证**：仅命中换档、现货≥3%/料价≥25 元、12 大行/四大央行实质变、深熊/60d 止损、税制渠道大改才同步主报告。`market_calendar.json` ≥30d（核证 90d）。无挂钟阻断，Gate 5（`edition_validation.py`）校 `as_of_short` 落于 `[-5m,+6h]` 且双截点相差 0–6h；非 VIX 窗 `vix_live*` 同空。留存 `gold_dual_track.input_receipts`，由 `dual_track_inputs.py` 与 `verify_gold_execution` 重放授权；四关仅右侧必要条件，缺证禁新增。

## 2. 编辑、合规与交付门禁
1. **信源、版面与统一防泄露**：禁混 02:30 夜盘与 06:00 纽约终盘作国内溢价；美股 ETF 禁 `Barchart`。落实小白三层、48h 剧本、全量黄金新闻、`## 关键结论与失效条件`（唯一 2 操作数 `复算`）、3 张 640px SVG + 1–2 张 `DAILY_VISUAL`。统一走 `scripts/gir_core/compliance_firewall.py` + `leak_patterns.py`（含 `*.gz` 禁露与 `A2/P2级` 豁免）。
2. **渠道与税制（`tax_rules.py`）**：左侧仅 `518660`/`518850`；`518880`/`159934`、联接 `008142`/`008143`、金条与积存金另核合同渠道；禁推停办零售账户贵金属与 `2026-07-24` 停办的个人上金所代理；`02840.HK` 提示按身份及属地核税负。
3. **写盘、勘误与闭环交付**：双账本走 `--prepend-gold-ledgers`（跨月先 `--archive-gold-ledgers`），必过 `gold/lint_readability.py --strict`（`0/0`）；核验走 `correction_registry.py --verify`（`gold_reader_review.json`）与 `compact_rsi_metrics.py --verify`（`review_receipts/` CAS，`RSI_PLAYBOOK.md` ≤180 行）。Step 5 与交互自动交付闭环见 `../AGENTS.md` §3。
