# 黄金深度研报子轨规则（`gold/AGENTS.md`）

本目录是黄金日报与全景主报告的纯网页生产区（Step 3 率先落盘，零离线附件）。完整 Schema 与门禁见 [`gold-research-publishing`](../.agents/skills/gold-research-publishing/SKILL.md) 与 [`daily/DAILY_FORMAT_SPEC.md`](daily/DAILY_FORMAT_SPEC.md)。本文件禁硬编码实盘数值，实时值以当刊 `data_snapshot.json` 为准，主报告基线见 `master_snapshot.json`。

## 1. SSOT、D1 四态双轨与 PIT 对齐
- **SSOT 与红灯锁**：率先写 `data_snapshot.json`（`edition_id`、`as_of_short`/`as_of_bjt`、精确 6 项 `index_matrix`【`cmd_XAU`→`cmd_GC`→`cmd_AU0`→`cmd_Au9999`→`cmd_XAG`→`cmd_AG0`，`rank` 1..6】、`tier1_gates[4]`、`tier_code`/`new_buy_allowed`、`gold_dual_track`、`sge_same_ts_premium_rmb`、Gate G6 字段【`fair_value_rmb`/`dfii10_implied_estimate`/`gdx_gld_ratio`/`spot_gold_live_change_pct`】、VIX 十日表与 `vix_daily_row_checks`、`DFII10`/`T10YIE`/TIPS 独立观察日、6 支 `etf_cn` 与纯中文 `data_caveats`）。右侧红灯时 Track B 追涨/杠杆/金矿股锁 0%，仅经 [`scripts/gir_core/gold_authorization.py`](../scripts/gir_core/gold_authorization.py) 核验 `left_base_only` 允许受控陈述低费实物金 ETF Track A 底仓上限；BTC 守 `银发〔2026〕42号`（0% 只读）。
- **D1 门控（[`entry_rules.py`](entry_rules.py)）**：Track A 底仓 `0–7%`（`30%+40%+30%`）+ Track B 动量 `0–8%`（`30%+45%+25%`），`evaluate_gold_left_right_gate` 4 态：① `full_red_halt`（双侧未获准或 Layer-0 熔断：VIX≥35 叠 |2Y-EFFR|≥100bp / 同刻溢价≥+25元/克 / `effective_vol_ann_pct`≥55% / 非有限数）双锁 0%；② `left_base_only`（无熔断、正预算、溢价消退与波动恢复且触发 ≥2 项，含回撤或超卖）放行实物金 ETF Track A 受控表述 `gold_left_track_a_clause_allowed`；③ `right_probe_only`；④ `dual_open`。
- **主报告 5 触发与 PIT**：仅命中换档、现货≥3%/料价≥25 元、12 大行/四大央行实质变、深熊/60d 止损、税制渠道大改才同步主报告。`market_calendar.json` ≥30d（核证 90d）。运行期无挂钟窗阻断，但 `gold/edition_validation.py`（Gate 5）仍校 `as_of_short` 落于档期 `[-5m,+6h]`，授权函数独立核双截点同档且相差 0–6h；非 VIX 发布窗 `vix_live`/`vix_live_as_of` 同空。
- **凭证**：按 [每日规范](daily/DAILY_FORMAT_SPEC.md) 留存 `gold_dual_track.input_receipts`，以 `dual_track_inputs.py` 和 `verify_gold_execution` 重放预算与最终授权。四关只是右侧必要条件。缺证据禁止新增，不能靠写零绕过发布核验。

## 2. 编辑、合规与交付门禁
1. **信源与版面**：禁混 02:30 夜盘与 06:00 纽约终盘作国内溢价；美股 ETF 守白名单禁 `Barchart`。落实小白三层、48h 剧本、全量黄金新闻（同步 `policy_calendar.json`/`#sec-market-news`）、`## 关键结论与失效条件`（`research_depth.py` 强检唯一 2 操作数 `复算`）、3 张 640px SVG + 1–2 张 `DAILY_VISUAL` 零碰撞。
2. **渠道与税制（[`tax_rules.py`](../scripts/gir_core/tax_rules.py)）**：左侧仅 `518660`/`518850`。流动性对照 `518880`/`159934`、联接 `008142`/`008143`、金条和积存金另核合同与渠道；禁推已停办零售账户贵金属与 `2026-07-24` 停办的个人上金所代理；`02840.HK` 提示按身份及资产属地核申报与实际应税额。
3. **写盘与发布**：双账本走 `--prepend-gold-ledgers`（跨月先 `--archive-gold-ledgers`），必过 `gold/lint_readability.py --strict`（`0/0`）；Step 5 按 `docs/CODEX_RUNBOOK.md` 完成 `edition` → K 线 → 封口前 S1–S7 → `close/verify` → `--inspect review-candidate` → `--append-gold-rsi` → `--append-equity-rsi`（`RSI_PLAYBOOK.md` ≤180 行）→ 发布验真。
