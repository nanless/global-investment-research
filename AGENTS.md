# Global Investment Research · Monorepo Orchestration Contract (`AGENTS.md`)

本文件是 `global-investment-research` 顶层唯一编排宪章，统一约束黄金（`gold/`）、三市权益与重点 ETF（`equity/`：231 股 7 维 + 181+ 正交 ETF + 480+ K 线）与中国大陆 12 大个人合规渠道的协同生产、跨轨门禁、受控 RSI 与纯网页发布。

> **跨平台加载**：严控 `<16 KiB`；OpenAI Codex 建议在 `~/.codex/config.toml` 设置 `project_doc_max_bytes = 65536` 并查阅 [`docs/CODEX_RUNBOOK.md`](docs/CODEX_RUNBOOK.md)。
> **纯网页 + SSOT**：仅发布 GitHub Pages 纯网页门户（零 PDF/Word）；规则仅锁制度、红线与算法，**禁硬编码实时数**，以 `gold/data_snapshot.json` 与 `equity/state/*.json` 为 SSOT。

---

## 1. D1–D5 核心架构与目录边界

| 模块 | 权威设计与代码锚点 |
| :--- | :--- |
| **D1 · 左右双轨** | `gold/entry_rules.py`（Track A 实物底仓 0–7% + Track B 动量 0–8%，`evaluate_gold_left_right_gate` 4 态解耦熔断与红灯）× `scripts/models_v2/dual_track_signals.py`（Layer-0 排雷 / Layer-1 左侧分批 / Layer-2 右侧趋势，覆盖 6 市场/54 板块/231 股/181+ ETF/18 大宗/12 渠道）；行业研究与挑战者自 `2026-12-17_0000` 切换 `sector_drivers_v2.json`（65 板块 = 54 申万/恒生/GICS + 11 中证）。 |
| **D2 · 按需发刊** | 运行期取消挂钟阻断且本机停用自动定时，按需触发；保留 11 班/周参考命名（周一至五 `07:30` + 周日至五 `18:00` CST，兼容 `11:30`）及伴随监测 `scripts/realtime_monitor.py`。 |
| **D3 · 双人格门户** | `scripts/build_site.py` + 模块化 `scripts/site_builder/`（`do_not_act_card.py` 禁手护栏卡、`regime_axes_panel.py` 五轴面板）默认 `--profile reader` 上线（零空壳、7+1 精算器、54 词术语、K 线策略叠层与自选 X-Ray、真 PWA、WCAG 2.2 AA 及 `.github/workflows/playwright-reader-nightly.yml`）；`--profile lab` 构建内部研发台（`asset-news`/`equity-research`/`equity-accuracy`/`non-equity-research`）。 |
| **D4 · 标准库内核** | 100% Python 3.12+ stdlib：`gir_core/{tax_rules.py,compliance_firewall.py,leak_patterns.py,deposit_insurance.py}`（税制/合规防泄露/存保 SSOT）、`gir_core/correction_registry.py --verify`（5 份 SHA-256 声明式勘误）、`valuation/engine.py`（8 范式）、`events/verify_event_claims.py`（PIT+SHA-256）、`models_v2/{regime_axes.py,promotion_gate.py,promotion_evidence.py}`（5 轴默认 `vol_only`、6 门反 Goodhart 晋升与正交 `vol_cone_promoted`）、`compact_rsi_metrics.py --verify`、`offload_to_archive_branch.py`（`archive/editions`）、`shard_tests.py` + `tests/test_timings.json`（4 分片 LPT CI）。 |
| **D5 · L1/L2 信源** | `scripts/providers/l1_registry.py`（20 项免密钥 L1 官方源：12 核心 + 8 扩展，含 `l1_official_pack.py` + 1 项 L2 概率参考 + 10 项 L4 停用）；`realtime_monitor.py --include-l2` 可选只读 L2 温度计。 |

目录：`gold/`（黄金 SSOT 唯一写入）· `equity/`（三市/三库/日历/K 线，`equity/state/{sector_drivers_v2.json,corrections/,event_sources/,review_receipts/}` CAS）· `scripts/`（构建/门禁/抓取/补丁/发布/监测/内核）· `.agents/skills/`（5 项技能，Tier C 只读）· `automations/`（提示词、57 项 `permissions.json`、模板）· `docs/`（[`docs/INDEX.md`](docs/INDEX.md)）、`research/`、`tests/`。

---

## 2. 三层信息架构、六市场秩序与 12 大合规渠道

### 2.1 三层架构与对称 `3×2` 六市场（禁单指数播报）
- **Layer 1 · 7 枚宏观熔断条**：VIX 连 2 日 >30、USD/JPY 3 交易日跌幅 >3%（同源同当地时刻复算，缺端标“三日变动待核”）、10Y 美债 >5.25%、港银总结余 <400 亿港元、中美 10Y 利差、逆回购池、**BTC 0% 只读温度计**（央行 **`银发〔2026〕42号`**，禁配仓与导流）。
- **Layer 2 · `3×2` 六市场**（正文维持金/A/港/美 4 轨；`index_matrix` 升序、纯中文 `tier_label`，禁露 `Tier 0–3`）：
  1. **A 股（12 指数）**：**上证 `000001` #1** → 沪深 300 → 深证成指 → 中证 A500 → 上证 50 → 创业板 → 科创 50 → 中证 500 → 中证 1000 → 中证红利 → 北证 50 → 中证转债。
  2. **港股（5 基准）**：恒指 → 恒科 → 国企 → 恒生综合（`HSCI`）+ AH 溢价（`HSAHP`）。
  3. **美股（8 基准 + QDII）**：标普 500 → 纳综 → 纳 100 → 道指 → 罗素 2000 → 标普等权 → 费半 → VIX。
  4. **债/现与利率（`rates_bonds_core`）**：中债/美债 2Y/10Y/30Y、TIPS、中美 10Y 利差、`GC001`/`DR001`、REITs（`932047`/`932006`）。
  5. **黄金与大宗**：伦敦金 `XAU` → COMEX `GC` → 沪金 `AU0` → 上金 `Au99.99` → 银 `XAG`/`AG0`、油/铜/DXY/主要汇。
  6. **非美全球卫星（`non_us_global_satellite`）**：9 指数——**日本 #1（`513800`）**、**欧洲 #2（`159561`）**、台/韩 AI、印度观察与 `164824` LOF 拟退市警示。
- **Layer 3 · 执行底座**：4 角色层 **12 大合规渠道**（`channels/<id>.html` + 打新 + 风控墙）、**181+ 正交 ETF**、**231 股 7 维 + 27 对 A/H**、**480+ K 线**、7+1 精算器与自选 `★`。

### 2.2 中国大陆 12 大个人合规渠道 MECE 表（实时数见 SSOT）

| # | 渠道 | `id` | 制度边界与核心覆盖 |
| :-: | :--- | :--- | :--- |
| 1 | 活钱与现金 | `reverse_repo` | `GC001`/`R-001`（核占款天数）、货基、现金理财、AAA 存单 |
| 2 | 人民币存款 | `large_cds` | 定存、大额存单（20 万 / 2027-03-21 起 10 万；禁二转/二手提支）、结构性、50 万存保 |
| 3 | 外币存款理财 | `fx_deposits_wm` | 美元/港元定存理财、结售汇点差汇损、5 万美元 SAFE 便利化额度 |
| 4 | 债券与债基 | `bonds` | 储蓄/超长国债、短融 `511360`、利率/信用/科创债 ETF（2025-08-08 增值税新规） |
| 5 | 公募理财投顾 | `funds_wm` | 真净值理财、纯债/固收+、FOF、持牌投顾、2026 销售费改 |
| 6 | 储蓄险 | `savings_insurance` | 增额寿、养老年金、分红险（退保现价 IRR 与实现率） |
| 7 | 个人养老金 | `tax_advantaged_accounts` | EET：年缴 1.2 万税前抵、收益暂免、领取单独 3% 计税，Y 份额与税优险 |
| 8 | QDII/互认/理财通 | `qdii_mrf` | 场内溢价 vs 直销/支付宝限额、TA 合并、美元同占 SAFE、互挂费；MRF 禁 `968118` 警 `968001`；理财通 2.0 及 `2026-08-07` LOF 拟 `2027-12-31` 退市警示 |
| 9 | 可转债 | `convertible_bonds` | `511380`（0.20%）vs `511180`（AA 非负面 0.30%）、去刚兑与强赎/到期 |
| 10 | 公募 REITs | `c_reits` | 产权（NOI/Cap Rate）vs 特许经营权（中债 IRR）、薄量限价 |
| 11 | 非金大宗银铂钯 | `commodity_etfs` | 豆粕/有色/能化 ETF、白银原油 LOF 溢价展期与退市警示、铂钯合规 |
| 12 | 私募与标品信托 | `private_funds_trust` | 合格投资者门槛、双层费率、锁定期/冷静期与非标排雷 |

---

## 3. 单会话串行流水线（Step 0 → Step 5）

[跨日即时专题](docs/EDITION_INTEGRITY.md#两条发布路径)按北京时间截点命名：用 `scripts/publish_research_note.py` 预检独立草稿（内置 `compliance_firewall` 阻断；`NOTE_CAS_REQUIRED_FROM` 自 `2026-12-17-0000-cross-market` 起全源强制 `event_sources/` CAS 归档，`fetch_event_source.py --referer` + Fake-IP `198.18.0.0/15` 诊断，`--archive-sources`/`--verify-sources`），审稿人绑定摘要后同时落盘 `equity/state/research_notes/<key>.json` 与 `research/<key>.html`，`reader`/`lab` 双配置严检，全闭环执行 **`git add → commit → push → 盯紧 GitHub Actions (deploy-pages.yml) 至绿灯 → publish_research_note.py --verify-live <key>`**。专题不改日刊、签收、交易权限或新闻起点，亦不入无人值守白名单。以下步骤适用于正式联合日刊。

- **PIT 与双层新闻**：无挂钟阻断，仍严控 PIT 与截点对齐（0 ≤ 权益 − 黄金 ≤ 6h，`as_of_*` 落于档期 `[-5m,+6h]`，`evidence.json` 封口不可变；`complete-superseded`/`close-superseded` 禁入白名单）。首页 `#sec-policy-calendar` 6–9 条 `home_featured: true`，单市 `#sec-market-news` 无上限；每刊 1–2 张 `DAILY_VISUAL`。
- **执行边界与交互闭环铁律**：正式发刊、历史研究与维护边界详见 [`docs/EDITION_INTEGRITY.md`](docs/EDITION_INTEGRITY.md)（开班 `edition_run.py preflight <id>`；`begin <id>`/`begin --scheduled <slot>` 令牌不入库不展示，跨克隆共享运行库）。**交互会话中用户明确下达的研报、专题、代码或规则任务，通过全部本地严检、独立复核与测试后，必须直接自动完成 `git add → git commit → git push → 盯紧 GitHub Actions 至绿灯 → 线上验真（--verify-live / complete <token>）`，严禁中途停下二次询问是否提交或推送；仅无人值守定时模板受 `permissions.json` 白名单约束**（无人值守禁越权预检、修代码、导回执、清锁、删原件、启定时或推送通知）。
- **串行步骤**（`--refresh-research` 均附 `--research-edition <id>`，退出 75 同刊同阶段续跑）：
  1. **Step 0–1**：`begin` → `lint_equity.py --plan <id>` → 读双 `RSI_PLAYBOOK.md`、快照/三库/日历/`SCORECARD.md` → `publish_site.py --refresh-research collect`（`PHASE_DAG_WAVES` 并行）。
  2. **Step 2A/2B**：10 路只读调研（≤12 KB/路，`news_candidates.py` 74 信源【33 Feeds + 41 检索】与 `issuer-news-four-arm-v5`，按 [`docs/ASSET_NEWS_MATRIX.md`](docs/ASSET_NEWS_MATRIX.md) 登记出处与缺口）→ 1 路红队交叉核验；按 `news_previous_publication`/`news_search_floor_cst` 覆盖 14 主题及异动，失联/漏查/零命中分列。
  3. **Step 3（黄金 SSOT）**：`advance <token> gold` → 写 `gold/data_snapshot.json`、黄金日报、`SCORECARD.md` → `--prepend-gold-ledgers`（跨月先 `--archive-gold-ledgers`）→ `gold/lint_readability.py --strict`（`0/0`）。
  4. **Step 4（权益与三库）**：`advance <token> equity` → 只读核金快照 → 写 `market_state.json`、三市日报与账本 → `--prepend-equity-audit` / 月初 `--rollover-equity-month` / `--apply` → `equity/lint_equity.py --strict`（`0/0`）→ `--refresh-research edition`（含 `market_accuracy_audit.py`）。
  5. **Step 5（K 线、预检、冻结、盲审与发布）**：`fetch_kline_data.py --scope all`（生成 ≥ 权益截点）→ 封口前 `build_site.py --out _site --profile reader && lint_site.py _site --strict` → `--refresh-research close`（`stock-study`→`stock-challenger`→`challenger-trials`）& `verify` → `--inspect review-candidate`（无 `--edition-id`）交盲审 → `--append-{gold,equity}-rsi`（先金后股）→ `advance <token> publish` → `publish_site.py --edition-token <token>`（含 `equity_challenger_trials.py check-all` + S1–S7）→ `complete <token>`。已推待验用原令牌复核，禁重推；封口改稿加修订号。

---

## 4. 跨轨硬不变式与子契约

1. **三层解耦与黄金双轨锁**：仅黄金轨写 `gold/data_snapshot.json`。红灯解耦为 **Layer-0 硬排雷**、**Layer-1 左侧分批抄底**（`gold_dual_track_authorization` 核验 `left_base_only` 仅放行 `518660`/`518850` 低费实物金 ETF，按凭证复算 Track A 上限，限 `gold_left_track_a_clause_allowed` 受控表述）与 **Layer-2 右侧追涨**（四关、正预算、时效、原件缺一或硬停时 Track B/杠杆/金矿股锁 0% 禁标绿，Gate C2 + S6/S7 阻断）。
2. **合规与税制红线**：BTC 守 `银发〔2026〕42号`（0% 只读）；流动性对照/联接/金条/积存金/现货期货不继承左侧授权；税制唯一口径 `tax_rules.py`；禁列 `00011`/`968118`，警示 `968001`/`02840.HK`/LOF 拟退市；`511380` 0.20% vs `511180` 0.30%；`CHART_A2` 贴水正号。
3. **小白三层与零泄露**：30 秒结论 → 10 万/1 万实算 → 7 维硬证；`DXY`/`COT`/`CDS`/`ERP`/`IRR` 首现括注；公开文件零绝对路径/密钥/版本号/口号/内部文件名/`*.gz`（`compliance_firewall.py` + `leak_patterns.py`）；缺失入纯中文 `data_caveats`。
4. **研究、试算与执行**：模型按六轨验原证并分列实审/晋升数；独立规则、研究分数与执行权限分离；先扣存量与挂单，共用额度取最保守组合，无授权/零预算不列新增金额；列表/详情/筛选/图表/自选/钱包/复制同口径。
5. **可证伪记录**：黄金计分结案以 `GOLD_SETTLEMENT` 绑定最晚可知时刻，权益以 `PUBLIC_FORECAST` 绑定原句；原文兑现、事前样本与缺证分列；无成交/持仓/成本不推定净收益。
6. **原子写盘与严检**：大库/黄金双账本/权益审计/滚存/RSI 追加必走 `patch_state_dbs.py`，单轮 ≤2 大 `write_file`，`edit_file` 仅限当班未发稿或 `_edition_patch.json` 纠错；三道 `--strict` 必过 `0/0`。

- **权威子契约**：`gold/AGENTS.md` · `equity/AGENTS.md` · `equity/GEMINI.md` · `equity/DAILY_REPORT_SPEC.md` · `docs/CODEX_RUNBOOK.md` · `docs/INDEX.md` · `.agents/skills/*/SKILL.md` · `automations/unified-edition.prompt.md`
