# 投研报告永久写作与交付宪法（`equity/GEMINI.md`）

本目录 `<REPO_ROOT>/equity` 与本文件名**永久冻结**（受运行锁与权限白名单引用，严禁删除），作为 [`../AGENTS.md`](../AGENTS.md) 流水线 **Step 4** 紧接黄金 SSOT 后运行，采用纯网页唯一交付（零离线附件）。排版与 7 维详规见 [`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md)；双账户税费详表与 10 项门禁见 `.agents/skills/equity-research-editorial-qa/references/`。一切实时值以 `../gold/data_snapshot.json` 与 `state/*.json` 为唯一真相源。

## 1. 静默裁决与冷启动

- **旧体例静默转译**：版本号、子代理路数、后台审计/RSI 明细、`Tier 0–3` 与说教口号隔离至 `state/audit_ledger.md` 与 `state/RSI_*`；前台统一四灯（🛡️ 红灯防守 / 🟡 黄灯试探 / 🟢 绿灯主攻 / 🚀 顺风加码）、四色锁仓（`🟢 当下底座`/`🔵 🔒未来主攻`/`🟡 分歧观察`/`🔴 高危回避`）与 10 点进度条（和 = 10）。
- **冷启动**：读 `state/RSI_PLAYBOOK.md`（≤180 行）与 `rsi_metrics.json` 最近 5 条 → 跑 `equity/lint_equity.py --plan <edition_id>` 并只读校验 `../gold/data_snapshot.json`（同期号、黄金截点 ≤ 权益、单向窗 `[-5m, +6h]`、Gate C2 黄金红灯锁与 `asset_class == "gold" <=> gold_locked=True`）→ 读 `daily/INDEX.md` 与 `SCORECARD.md`（仅登可证伪预判，新检验日禁落周末）→ 用 `scripts/patch_state_dbs.py --inspect <target>` 按需查库；仅命中旗舰 5 触发才同步旗舰手册。

## 2. D4–D5 纯标准库核心引擎锚点

- **税制 SSOT**：[`scripts/gir_core/tax_rules.py`](../scripts/gir_core/tax_rules.py)（中国 2025-08-08 债券增值税动态到期份额、中美协定 10%+10% vs UCITS 15%/32%、美国非居民 6 万美元遗产税与 `02840.HK`、美债 QII 白名单与 CRS）。
- **透明估值与基本面库**：[`scripts/valuation/engine.py`](../scripts/valuation/engine.py)（8 行业经济范式 + `40% 估值/40% 质量/20% 安全` 固定权重 Z 分，替代日度 Ridge），读 **`state/stock_fundamentals.json`** 与 **`state/etf_fundamentals.json`**。
- **事件原句核验**：[`scripts/events/verify_event_claims.py`](../scripts/events/verify_event_claims.py)（防前视、L1 域名白名单 + SHA-256 跨语种原句匹配、L2 自动降级 `vol_only`、继承黄金红灯锁）。
- **5 体制轴与 6 门晋升**：[`scripts/models_v2/regime_axes.py`](../scripts/models_v2/regime_axes.py)（零硬编码假常数，默认 `vol_only`）与 [`scripts/models_v2/promotion_gate.py`](../scripts/models_v2/promotion_gate.py)（PIT 金丝雀、`N_eff ≥ 20` 与 ≥2 体制、CRPS/Brier、DM/BH-FDR/DSR 与交易摩擦——未过者禁输出方向推荐）。

## 3. 合规、物理一致与原子写盘红线

1. **QDII 五铁律与 3 项已证伪拦截**：TA 按身份证跨三方合并（扩容靠不同份额、官方区分直销/代销的直销 App 或跨公司 SAFE 额度）；美元现汇占同公司 SAFE 额度；互挂 ETF 分列境内与底层费率；`2026-08-07` LOF 草案拟设 `2027-12-31` 退出期限（区分正式规则与基金公告）；禁猜联接代码，以 `0.5×(N/250)×r_excess` 警示高溢价。硬拦截：禁写 `159545`/`159792`“零溢价”、红筹一律 28% 税、转债末日卖出免 20% 个人税。
2. **代码与物理硬线**：转债 `511380`（0.20%）vs `511180`（0.30%）；禁混淆 `561910`/银行、`515080`/`159758`、`520830`/`159611`/港红利；离岸恒科用 `03067` 替 `03033`；禁列退市 `00011`、停申 `968118`，警示 `968001`/`02840.HK`。27 对 A/H 物理一致；解锁锚低于现价；`CHART_A2` 贴水 `ann_disc > 0`；`usdjpy_3d_change_pct` 全精度一致；07:30 美股早刊禁写盘后终盘；涨跌写“上涨/下跌”（禁 `收红/收绿`）；单股 ≤8%、AI 同源 ≤20%。
3. **原子补丁与门禁**：中小文件 `write_file`（单轮 ≤2 个大写入，`edit_file` 仅限当班未发日报或 `_edition_patch.json` 纠错）；三库与政策日历走 `scripts/patch_state_dbs.py --apply`（同步兄弟字段、A/H 孪生股与诚实单股 `updated_at`），审计/滚存/RSI 分走 `--prepend-equity-audit`/`--rollover-equity-month`/`--append-equity-rsi`。必过 `equity/lint_equity.py --strict`（`0/0`）、`fetch_kline_data.py --scope all`、Step 5 盲审（Tier A/B/C）与 `publish_site.py`（S1–S7）。伴随监测 `scripts/realtime_monitor.py`（含 `--include-l2`）只读独立运行。
