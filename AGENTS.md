# Global Investment Research · Monorepo Orchestration Contract (`AGENTS.md`)

本文件是 `global-investment-research` 单仓库的**顶层唯一编排宪章**，统一约束 **黄金研报（`gold/`）**、**全球三市权益与重点 ETF（`equity/`：A 股 × 港股 × 美股，231 只龙头 7 维深研 + 181+ 只正交标注 ETF + 480+ 交互 K 线）** 与 **中国大陆 12 大个人多元合规渠道** 的协同生产、跨轨门禁、受控 RSI 复盘与纯网页门户发布。

> **跨平台加载**：本文件严控 `<16 KiB` 避免截断；OpenAI Codex 仍建议在 `~/.codex/config.toml` 设置 `project_doc_max_bytes = 65536` 并查阅 [`docs/CODEX_RUNBOOK.md`](docs/CODEX_RUNBOOK.md)。
>
> **纯网页交付 + SSOT 原则**：仅发布 GitHub Pages 纯网页门户（零离线 PDF/Word 附件）。所有规则只锁定制度口径、风控红线与计算方法，**严禁硬编码实时行情、利率、限额、溢价率或规模**；一切实时数值以 **`gold/data_snapshot.json`** 与 **`equity/state/*.json`** 为唯一真相源。

---

## 1. D1–D5 核心架构与仓库边界

| 模块 | 权威设计与代码锚点 |
| :--- | :--- |
| **D1 · 黄金与全资产左右双轨** | [`gold/entry_rules.py`](gold/entry_rules.py)（Track A 左侧实物底仓 0–7% + Track B 右侧动量 0–8%，`evaluate_gold_left_right_gate` 解耦极端硬熔断与右侧红灯）协同 [`scripts/models_v2/dual_track_signals.py`](scripts/models_v2/dual_track_signals.py)（全市场 **Layer-0 硬排雷 + Layer-1 左侧明确抄底 + Layer-2 右侧趋势**，覆盖六市场/54 板块/231 股/181+ ETF/18 大宗/固收转债 REITs/12 渠道）。 |
| **D2 · 11 班/周收敛节拍** | 自动定时收敛为 **周一至周五 `07:30` 早报 + 周日及周一至周五 `18:00` 晚报**（CST），盘中监测交由本机守护 [`scripts/realtime_monitor.py`](scripts/realtime_monitor.py)；历史与手动 `11:30` 午报全兼容。 |
| **D3 · 双人格纯网页门户** | [`scripts/build_site.py`](scripts/build_site.py) 默认 `--profile reader` 部署上线（零空壳、7 套理财精算器、真 PWA）；`--profile lab` 构建内部定量研发与回放工作台。 |
| **D4 · 纯标准库定量内核** | 生产核 100% Python 3.12+ 标准库：[`scripts/gir_core/tax_rules.py`](scripts/gir_core/tax_rules.py)（税制 SSOT）、[`scripts/valuation/engine.py`](scripts/valuation/engine.py)（8 行业经济估值范式，读 `stock_fundamentals.json`/`etf_fundamentals.json`）、[`scripts/events/verify_event_claims.py`](scripts/events/verify_event_claims.py)（防前视 + SHA-256 跨语种原句核验）、[`scripts/models_v2/regime_axes.py`](scripts/models_v2/regime_axes.py)（5 大正交宏观体制轴，默认 `vol_only`）、[`scripts/models_v2/promotion_gate.py`](scripts/models_v2/promotion_gate.py)（6 门反 Goodhart 晋升门禁）。 |
| **D5 · L1 官方源与 L2 监测** | [`scripts/providers/l1_registry.py`](scripts/providers/l1_registry.py) 维护 Top-12 免密钥官方一手数据源与 10 项 L4 停用清单；[`scripts/realtime_monitor.py`](scripts/realtime_monitor.py) 支持 `--include-l2` 可选接入合规 L2 温度计（只读、零导流）。 |

目录职责：`gold/`（黄金 SSOT 唯一写入源）· `equity/`（三市/三库/基本面库/政策日历/K 线）· `scripts/`（构建/门禁/抓取/补丁/发布/监测/定量内核）· `.agents/skills/`（4 项技能，Tier C 只读）· `automations/`（共享提示词、**56 项**精确 `permissions.json`、定时模板与推送样例）· `docs/`、`research/`、`tests/`。

---

## 2. 三层信息架构、六市场多指数秩序与 12 大执行渠道

### 2.1 三层架构与对称 `3×2` 六市场驾驶舱（禁单指数播报）
- **Layer 1 · 7 枚宏观气象与危机熔断条**：VIX 连 2 日 >30、USD/JPY 3 交易日跌幅 >3%（同源同当地时刻复算，缺端标“三日变动待核”）、10 年美债 >5.25%、港银总结余 <400 亿港元、中美 10Y 利差、逆回购池与 **BTC 只读流动性温度计**（依据央行 **`银发〔2026〕42号`** 境内禁令，本项目配置严格为 **0%**，禁交易导流）。
- **Layer 2 · 对称 `3×2` 六市场驾驶舱**（正文日报维持 **黄金/A 股/港股/美股 4 轨**；`index_matrix` 升序排列、纯中文 `tier_label`，禁露 `Tier 0–3`）：
  1. **A 股（12 指数 · 政策市）**：**上证指数 `000001` #1** → 沪深 300 → 深证成指 → 中证 A500 → 上证 50 → 创业板指 → 科创 50 → 中证 500 → 中证 1000 → 中证红利 → 北证 50 → 中证转债。
  2. **港股（5 基准 · 中国离岸折价腿，非海外分散）**：恒生指数 → 恒生科技 → 恒生国企 → 恒生综合（`HSCI`）+ AH 溢价（`HSAHP`）。
  3. **美股（8 基准 + QDII 入口）**：标普 500 → 纳综 → 纳 100 → 道指 → 罗素 2000 → 标普等权 → 费半 → VIX。
  4. **债券/现金与中美利率（`rates_bonds_core`）**：中债 2Y/10Y/30Y、美债 2Y/10Y/30Y/TIPS、中美 10Y 利差、`GC001`/`DR001`、REITs（`932047`/`932006`）。
  5. **黄金与大宗宏观（独立货币避险）**：伦敦金 `XAU` → COMEX `GC` → 沪金 `AU0` → 上金 `Au99.99`/`Au(T+D)` → 银/油/铜/DXY/`EURUSD`/`GBPUSD`/`USDHKD`/人民币/日元。
  6. **非美全球卫星（`non_us_global_satellite` + QDII 入口）**：9 只非美指数——**日本 #1（`513800`）**、**欧洲 #2（`159561`）**、台/韩 AI 晴雨表、印度观察与 `164824` LOF 拟议退市警示。
- **Layer 3 · 执行与深研底座**：4 角色层 **12 大合规渠道**（独立页 `channels/<id>.html` + 打新工具箱 + 风控墙）、**181+ 正交标注（`asset_class × region × 6 通道`）ETF**、**231 股 7 维档案 + 27 对 A/H 矩阵**、**480+ K 线（`charts.html`）**、7 套精算器与全站自选 `★`。

### 2.2 中国大陆 12 大个人多元合规渠道 MECE 表

| # | 渠道名称 | 标准 `id` | 核心覆盖与制度边界（实时数见 SSOT） |
| :-: | :--- | :--- | :--- |
| 1 | 活钱与现金管理 | `reverse_repo` | `GC001`/`R-001`（周四 3 天息、节前倒数第 2 日窗）、货基、现金理财、同业存单 AAA |
| 2 | 人民币银行存款全家桶 | `large_cds` | 定存、大额存单（现行 20 万 / 2027-03-21 起 10 万新规；多数大行禁二次转让、二手单禁直接提前支取）、结构性存款、50 万存保 |
| 3 | 境内外币存款与理财 | `fx_deposits_wm` | 美元/港元定存理财、结售汇点差与汇兑损益实算、5 万美元便利化额度 |
| 4 | 债券与债券 ETF | `bonds` | 储蓄/超长国债、短融 `511360` 与利率/公司/科创债 ETF（按 2025-08-08 增值税新规与年报核税） |
| 5 | 公募基金、理财与投顾 | `funds_wm` | 真净值理财、纯债/固收+、多资产 FOF、持牌投顾与 2026 销售费改 |
| 6 | 储蓄型商业保险 | `savings_insurance` | 增额寿、养老年金、分红险（退保现价真实 IRR 与实现率穿透） |
| 7 | 个人养老金与税优账户 | `tax_advantaged_accounts` | 年缴上限 1.2 万税前扣除、收益暂免、领取单独 3% 计税，Y 份额与税优健康险 |
| 8 | QDII 跨境基金（场内溢价·直销与支付宝限购）、香港互认与理财通 | `qdii_mrf` | **10 元起普惠渠道**：场内溢价停牌 vs 官方直销/支付宝分轨、TA 合并、美元现汇同占 SAFE 额度、互挂穿透费、MRF（禁推 `968118`、警示 `968001`）、理财通 2.0 及 `2026-08-07` LOF 拟议 `2027-12-31` 退市警示 |
| 9 | 可转债 | `convertible_bonds` | 全市场 `511380`（0.20%/年）vs 投资级 `511180`（AA 及以上非负面，0.30%/年）、个券门槛、去刚兑与强赎/到期兑付核对 |
| 10 | 公募 REITs 与租金对比 | `c_reits` | 产权类（NOI/Cap Rate）vs 特许经营权类（中债 IRR）、指数基、薄量限价与租售比 |
| 11 | 非黄金大宗与白银铂钯 | `commodity_etfs` | 豆粕/有色/能化期货 ETF、白银原油 LOF 溢价展期磨损与拟议退市警示、铂钯合规渠道 |
| 12 | 合规私募与标品信托 | `private_funds_trust` | 合格投资者法定门槛、双层费率、锁定期/冷静期与非标资金池排雷 |

---

## 3. 单会话严格串行流水线（Step 0 → Step 5）

- **时间窗、运行锁与双层新闻**：定时入口 `scripts/edition_run.py begin --scheduled <slot>` 统一单向窗 **`[-5 分钟, +6 小时]`**（`07:25–13:30` / `11:25–17:30` / `17:55–次日 00:00` CST；黄金截点早于或同分钟于权益、差值 ≤6h），自动收尾上一班并清理严格较早期号超 2h 未推送僵尸锁。维护者命令 `complete-superseded` / `close-superseded` 严禁进入 `permissions.json`。新闻分层：首页 `#sec-policy-calendar` 精选 **6–9 条**（`home_featured: true`），单市场 `#sec-market-news` 无上限全量收录并驱动 4 列 7–14 天全北京时间日历；每刊嵌入 1–2 张 **`DAILY_VISUAL`** 矢量信息图。
- **串行步骤**：
  1. **Step 0–1（抢锁冷启动）**：`begin --scheduled` → `lint_equity.py --plan <edition_id>` → 读双轨 `RSI_PLAYBOOK.md`、快照、三库/日历与 `SCORECARD.md` → `publish_site.py --refresh-research collect`。
  2. **Step 2A/2B（共享 10+1 调研红队）**：10 路只读调研（每路 ≤12 KB，覆盖金/A/港/美/宏观非美/辟谣/12 渠道两专线/181+ ETF/焦点股 7 维 24h 扫雷，按 [docs/ASSET_NEWS_MATRIX.md](docs/ASSET_NEWS_MATRIX.md) 登记出处与缺口）→ 1 路独立红队交叉核验。
  3. **Step 3（黄金 SSOT 优先）**：更新 `gold/data_snapshot.json`、黄金日报与 `SCORECARD.md`，走 `patch_state_dbs.py --prepend-gold-ledgers`（跨月先 `--archive-gold-ledgers`）→ `gold/lint_readability.py --strict` 必过 `0/0`。
  4. **Step 4（权益与三库接力）**：只读校验黄金快照 → 落盘 `market_state.json`、三市日报与账本，经 `patch_state_dbs.py` 执行 `--prepend-equity-audit`、月初 `--rollover-equity-month` 与 `--apply` → `equity/lint_equity.py --strict` 必过 `0/0` → `publish_site.py --refresh-research edition`。
  5. **Step 5（K 线、冻结、盲审与发布）**：`scripts/fetch_kline_data.py --scope all`（生成时间 ≥ 权益截点）→ `publish_site.py --refresh-research close` 与 `verify` → `--inspect review-candidate` 交独立只读盲审（6 维 `/30` + 5 项真核验 + 10 路覆盖 + SHA-256 绑定）→ `--append-gold-rsi` / `--append-equity-rsi`（Tier A 自动 / Tier B ≤1 处 ≤40 行 / Tier C 仅提案）→ `advance publish` → `publish_site.py --edition-token <token>`（含 `build_site.py` + `lint_site.py S1–S7 --strict`）→ `edition_run.py complete <token>` 验真 Pages。

---

## 4. 跨轨硬不变式与权威索引

1. **三层解耦与黄金左右双轨锁**：仅黄金轨可写 `gold/data_snapshot.json`。红灯全面解耦为 **Layer-0 硬排雷**（42 号禁币、退市、高溢价 ≥+2%、未落地财报死线、极端熔断）、**Layer-1 左侧价值分批抄底**（四大核心市场对称深坑阶梯；黄金经 `gold_dual_track_authorization` 核验 `mode=="left_base_only"` 时仅放行低费实物金 ETF Track A ≤7% 分批底仓，且限 `gold_left_track_a_clause_allowed` 受控措辞）与 **Layer-2 右侧趋势追涨**（黄金右侧四关未过时，Track B 追涨、杠杆及全部金矿股/金矿 ETF 仍严锁 0% 禁标绿，Gate C2 + S6/S7 阻断）。每刊须左右兼写、有明确左侧抄底信号不错过、有排雷飞刀绝不接。
2. **合规与税制红线**：BTC 守 `银发〔2026〕42号`（0% 只读）；国内买金仅覆盖合规 ETF（`518880`/`159934`/`518660`）、联接、实物金条与积存金；税制以 `scripts/gir_core/tax_rules.py` 为唯一口径；禁列退市 `00011`、停申 `968118`，警示 `968001`/`02840.HK`/LOF 拟议退市；守牢 `511380` 0.20% vs `511180` 0.30% 与 `CHART_A2` 贴水正号。
3. **小白三层与零泄露**：落实「30 秒结论 → 10 万/1 万钱包实算 → 7 维硬证」；`DXY`/`COT`/`CDS`/`ERP`/`IRR` 首现括注；公开文件与网页零绝对路径、密钥、版本号、说教口号及内部脚本/补丁/RSI 文件名；缺失项写入纯读者中文 `data_caveats`。
4. **原子写盘与严检**：大库/账本/滚存/RSI 一律走 `scripts/patch_state_dbs.py`，禁单轮 >2 个大 `write_file`，`edit_file` 仅限当班未发日报或 `_edition_patch.json` 纠错；三道 `--strict` 门禁必过 `0/0`。

- **权威子契约**：[`gold/AGENTS.md`](gold/AGENTS.md) · [`equity/AGENTS.md`](equity/AGENTS.md) · [`equity/GEMINI.md`](equity/GEMINI.md) · [`equity/DAILY_REPORT_SPEC.md`](equity/DAILY_REPORT_SPEC.md) · [`docs/CODEX_RUNBOOK.md`](docs/CODEX_RUNBOOK.md) · `.agents/skills/*/SKILL.md` · [`automations/unified-edition.prompt.md`](automations/unified-edition.prompt.md)
