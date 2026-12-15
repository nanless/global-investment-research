# 每日黄金研报目录专属规则（daily/）

本目录存放所有每日早报（07:30）、晚报（18:00）、历史/手动午报（11:30）、周末专项版 Markdown 源稿、面向读者的公开可证伪预测记分卡（`SCORECARD.md`）、编辑宪章 `DAILY_FORMAT_SPEC.md`、迭代账本 `CHANGELOG.md`、独立审计账本 `AUDIT_LOG.md`（支持按月归档至 `archive/{AUDIT_LOG,CHANGELOG}_YYYY_MM.md`）以及 RSI 进化资产（`RSI_PLAYBOOK.md` / `rsi_metrics.json`）。所有面向读者的最终页面由 `scripts/build_site.py` 直接渲染为纯网页响应式静态门户（含 480+ 交互 K 线、对称 `3×2` 六市场驾驶舱与 `#sec-policy-calendar` 前瞻日历，不生成离线二进制文档附件）。以下规则叠加在仓库根编排宪章 `../../AGENTS.md`、子轨规则 `../AGENTS.md` 与外置日历 `../market_calendar.json` 之上。

---

## 1. 五轨时段自动判定、外置日历与永不覆盖命名铁律

依据实际期号（北京时间）与 `../market_calendar.json`（硬底线 30 天 / 核证有效期 90 天）判定刊期及休市叠加模式，**同日早/午/晚刊严禁互相覆盖；同日同班次若需二次修订/重发，须启用 `_r2` 防覆写锁（如 `YYYY-MM-DD_1130_午报_黄金深度研报_r2.md`）；无人值守定时任务常规禁 `edit_file`（仅允许用 `edit_file` 定点修正当班新建且尚未发布的日报 Markdown，或修复 `equity/state/_edition_patch.json` 校验报错）且严禁单轮并行打包 >2 个大型 `write_file`：中小 Markdown 与快照一律用 `write_file` 全量写盘，持续增长的历史双账本（`CHANGELOG.md` / `AUDIT_LOG.md`，`_ledger_patch.json` 须将 `<!-- GOLD_EDITION_CHANGELOG ... -->`/`<!-- GOLD_EDITION_REVIEW ... -->` 置于第 1 行）、跨月归档与 `rsi_metrics.json` 分别写微型补丁 `_ledger_patch.json` / `_archive_patch.json` / `_rsi_patch.json` 并调用预授权 `scripts/patch_state_dbs.py --prepend-gold-ledgers` / `--archive-gold-ledgers` / `--append-gold-rsi` 无损写入（防 300s 超时）**：

| 刊物轨道 | 判定条件（北京时间 `+08:00`） | 强制文件名（严格统一） | 唯一行情锚点与 3 张矢量图表分工 |
| :--- | :--- | :--- | :--- |
| **工作日早报** | 周一至周五 `07:30` 档（运行期已取消挂钟阻断；Gate 5 仍校 `as_of_short` 落于 `07:25–13:30` · `[-5 分钟, +6 小时]`） | `YYYY-MM-DD_0730_早报_黄金深度研报.md` | 纽约 06:00 现货终盘（夏令时 05:00）、COMEX 02:30 官结（夏令时 01:30）、国内 02:30 沪金/延期夜盘、隔夜美欧股债油与美联储/白宫动向、07:30 亚盘开盘。<br>**图 1**：隔夜走势折线（`DAILY_CHART_TIMELINE`）；**图 2**：隔夜跨资产分化（`DAILY_CHART_CROSS`）；**图 3**：历史水位尺 + 四步红绿灯（`DAILY_CHART_SWITCH`）。 |
| **工作日午报（手动/历史兼容）** | 手动/历史 `11:30` 档（日常盘中由 `realtime_monitor.py` 承接；Gate 5 校 `as_of_short` 落于 `11:25–17:30` · `[-5 分钟, +6 小时]`） | `YYYY-MM-DD_1130_午报_黄金深度研报.md` | 上金所与沪金 11:30 早盘官收及同刻 `XAU × USD/CNY ÷ 31.1034768` 平价溢价、四大行投资金条与主流品牌金店当日牌价、09:15 CFETS 中间价 / 09:20 央行 OMO / 09:30 统计局或亚太宏数、亚盘美期与美债（标准触发时刻处于美东非 Cboe 现货 VIX 窗；若实际截点不在当日发布窗内或无 ≤30 分钟合格盘口则 `vix_live` 与 `vix_live_as_of` 同时留空）。<br>**图 1**：亚盘早段分时折线；**图 2**：亚盘跨资产与内盘贵金属分化；**图 3**：午盘水位尺 + 四步红绿灯。 |
| **工作日晚报** | 周一至周五 `18:00` 档（Gate 5 校 `as_of_short` 落于 `17:55–次日 00:00` · `[-5 分钟, +6 小时]`） | `YYYY-MM-DD_1800_晚报_黄金深度研报.md` | 上金所 15:30 终盘及日终清算表、上期所 15:00 收盘及当日龙虎榜持仓（16:30–17:30 落地）、A/H 股与金矿/金饰股收盘及盘后财报、16:30 在岸人民币官收（`usd_cny_1630`）、16:00–18:00 伦敦盘与 17:00–18:00 欧洲数据（Ifo/CPI/PMI）。<br>**图 1**：日内亚欧分时折线；**图 2**：亚太与欧盘股汇金矿分化；**图 3**：历史水位尺 + 四步红绿灯。 |
| **周末专项版** | 参考节拍仅发周日 `18:00`（周六休刊，兼容手动 `0730`/`1130`） | 沿用对应班次 `YYYY-MM-DD_{0730_早报,1130_午报,1800_晚报}_黄金深度研报.md`，**在文内主标题注明`（周末专项版）`** | 绝不编造休市盘口（休市市场明标「休市 · 沿用周五终盘（标注时点）」）；重点追踪 7×24 链上黄金（XAUT/PAXG）与 BTC 只读流动性温度计（遵照央行 `银发〔2026〕42号` 中国大陆 0% 严禁配仓，禁买卖/渠道导流）、周五盘后期货持仓周报深拆、菜百/水贝周末线下客流、周日中东股市开盘（沙特 TASI / 埃及 EGX30）与美欧周末政经访谈。<br>**图 1**：本周 5 日复盘折线；**图 2**：全周跨资产累计分化；**图 3**：周末静态水位尺 + 下周四步触发门槛。 |
| **工作日局部休市叠加模式** | 周一至周五遇中美欧英日港印单边法定假日或半日市（如感恩节、黑五、平安夜、圣诞、春节、耶稣受难日、阵亡将士纪念日、六月节等） | 严格沿用当日工作日 `0730_早报` / `1130_午报` / `1800_晚报` 文件名，文内明确标注休市市场与恢复时点 | **A 类（美盘休市/半日市提前收）**：美债/美股/期金报告明标休市或推迟、沿用上一 NY 终盘，半日市（黑五 `11/27`、平安夜 `12/24`）支持 VIX `provisional_close`，聚焦伦敦/上金所/上期所实盘与薄量防插针；**B 类（中国休市）**：上金所/沪金/在岸汇率明标休市且自动放行金店价对齐预警，聚焦 COMEX/伦敦/离岸人民币与海外 ETF；**C 类（欧/英/日/港/印单边休市）**：局部标注休市与恢复时点，其余正常出刊。 |

*注：2026-11-23 旧版历史归档保留于 `daily/archive_v6/`；所有跨市场节假日、半日市、独立 Cboe VIX 例外与北美冬/夏令时切换（如 `2027-03-14`）一律由 `../market_calendar.json` 驱动，禁止硬编码。最新日报由 `scripts/build_site.py` 直接渲染为双端响应式门户网页（含手机端自适应布局、640px 矢量图清晰横滑与站内术语白话浮窗）。*

---

## 2. 收敛主刊（`>= 2026-11-26_1800`）专属内容与小白友好三层标准

- **精炼收敛在线主刊与 D1 双轨并陈**：参考节拍为每周 11 班（周一至周五 `07:30` 早报 + 周日及周一至周五 `18:00` 晚报，手动/历史 `11:30` 午报全兼容），均发布结构紧凑的收敛主刊（配 3 张 640px 标准矢量图 + 1–2 张 `DAILY_VISUAL` 零碰撞矢量信息图，同步维护 6 项 `index_matrix` 多锚点与 `gold_dual_track` 左右双轨：`left_base_only` 放行`518660`/`518850` 低费实物金 ETF 按查验 `input_receipts` 后的有效上限受控表述，权重另列 `gold_left_track_a_clause_allowed`，Track B 与金矿股/矿基仍锁 0%），含 `## 关键结论与失效条件` 六项（`复算` 限唯一 2 操作数行内代码算式）、过去 24 小时核心驱动、A/B/D/C 行动卡与 10 万/1 万元钱包账、关键谣言证伪、**全量重要一手官源政策/地缘要闻覆盖（同步录入 `equity/state/policy_calendar.json`，首页 `#sec-policy-calendar` 精选 6–9 条、黄金单页 `#sec-market-news` 无上限全量呈现，核心走完 5 环传导链）**与 **4 列未来 7–14 天全北京时间财经与政策日历表**（纯中文级别徽章，零裸 `P0`/`P1`），信息密度高、不水字数。
- **小白友好三层递进与全篇零内部词**：按 **「30 秒红绿灯白话结论 → 10 万/1 万元钱包实算与三步怎么买 → 机构级硬核证据与官方自查」** 组织正文；`DXY`/`COT`/`CDS` 及 `DFII10`/`2Y−FF`/`ON RRP`/`HY/CCC OAS`/`IOPV`/`bp` 首次出现必配简短白话括注或交由站内术语浮窗；**全篇（含第二、三部分与全部组件）严禁泄露内部文件名、版本号（`V2.x/V5.x/V6.x/V7.x`）与工程术语（`Subagent`/`红队`/`法证`/`*.py`）**；严禁居高临下说教口号（`小白词典`/`直接抄`/`蠢事`/`1 分钟定心丸`/`保命铁律`），鼓励平等温和的「3 分钟速读结论」「关键词白话速查」；Layer 0–1 零感叹号、全篇 ≤5 个感叹号；加粗密度 ≤14%，裸数字不套反引号。
- **禁止搬运主报告与惰性加载**：切勿把主报告已有的 55 年历史通缩/通胀长河、12 大投行完整目标价长表或全流程开户/回购百科原文复制到日报中，仅在必要时做一句衔接提示；常规班次只需读取 `../master_snapshot.json` 核验主报告 5 大触发条件，仅命中阈值需同步修订主报告时才全量读取主报告 MD。
- **封面 KPI、信号/噪音与可选组件**：`DAILY_META` 支持 **4 张高密度核心 KPI 卡**（`.kpi-strip.cols-4`，兼容 4–6 张），每条 `sub` 严格控制在 **≤17 个汉字当量**；`DAILY_SIGNAL_NOISE` 渲染为 `.sn-grid` 双栏网格（手机端单栏堆叠）；`DAILY_TRUST_BAR` 与 `DAILY_GLOSSARY` 为可选（0–1 次），按需使用不硬塞。

---

## 3. 本目录公开记分卡、双账本、月度归档与 RSI 自进化资产细则

1. **`SCORECARD.md`（公开可证伪预测记分卡）**：面向读者完全公开透明，每刊发刊同步回验到期预判（`✅ 兑现` / `⚠️ 部分兑现` / `❌ 证伪` / `⚪ 条件未触发`）并追加新追踪项，**历史记录零篡改**；Gate G7 严查逾期 `⏳`（检验时刻 `≤ cutoff - 1h` 须及时结案或注明推迟依据）与表 1/表 2 计数配平，全文严禁出现任何内部工程/RSI/脚本文件名词汇，由 `lint_readability.py` 强制校验。
   - 新刊与同场修订分别在公开记分卡、变更簿、核验账本留同期编号（`GOLD_EDITION_SCORECARD` / `GOLD_EDITION_CHANGELOG` / `GOLD_EDITION_REVIEW`）。结案按 [每日规范](DAILY_FORMAT_SPEC.md) 核原刊时点、区间和证据，计分依据栏单列 `GOLD_SETTLEMENT.known_at`，晚到证据另列，待披露项继续挂账并交下一班。台账格式见[黄金快照契约](../../.agents/skills/gold-research-publishing/references/directives-and-snapshot-schema.md)。
2. **`CHANGELOG.md`（迭代演进总账）**：每发一刊，通过微型补丁 `_ledger_patch.json` + 预授权 `scripts/patch_state_dbs.py --prepend-gold-ledgers` 在文件最顶部无损头插本刊完整相对路径（如 `daily/YYYY-MM-DD_1800_晚报_黄金深度研报.md`）及红队四张清单【新增 / 更新 / 修正 / 删除】；跨月膨胀时写 `_archive_patch.json` 经 `--archive-gold-ledgers` 将上月条目无损归档至 `daily/archive/CHANGELOG_YYYY_MM.md`（归档 + 活跃合并保留全部历史非空行原序）。
3. **`AUDIT_LOG.md`（独立核验与审计账本）**：同样通过 `_ledger_patch.json` + `scripts/patch_state_dbs.py --prepend-gold-ledgers` 无损头插本期 `GOLD_EDITION_REVIEW` 与「三大信任资产」（拦截谣言/误区清单、模型与策略升级清单、细节校准清单及 `0/N` 核心结论影响说明）及一手官方数据库索引；跨月经 `_archive_patch.json` + `--archive-gold-ledgers` 无损归档至 `daily/archive/AUDIT_LOG_YYYY_MM.md`（保留历史非空行原序）；**严禁将版本 Diff 表、子代理调研路数、内部文件名或分析师人名消歧塞入日报正文**。
4. **`RSI_PLAYBOOK.md` 与 `rsi_metrics.json`**：每班次待双轨（Step 3 黄金 + Step 4 权益）均通过 `--strict` 严检，各研究命令附 `--research-edition <期号>`，依次跑完 `publish_site.py --refresh-research edition`、`fetch_kline_data.py --scope all`、封口前 `build_site.py + lint_site.py --strict` 预检与 `--refresh-research close`、`--refresh-research verify` 后进入 **Step 5**，通过 `patch_state_dbs.py --inspect review-candidate` 交 **1 路统一独立只读盲审子代理**联合复盘黄金与三地权益（独立研究不替代联合刊盲审与发布），完成 6 维打分（`/30`，第 4 维聚焦**纯网页视觉清晰度、SVG 零碰撞与小白 3 分钟可读性**）与上期预判验真，自动执行 Tier A 通过 `_rsi_patch.json` + `scripts/patch_state_dbs.py --append-gold-rsi` 无损追加 `rsi_metrics.json` 并滚动精炼 `RSI_PLAYBOOK.md`（软限 **≤180 行** / 硬上限 **200 行**防膨胀，由 `lint_readability.py` 强制校验），Tier B 另行维护（Tier C 含 `../../AGENTS.md` 与 `../AGENTS.md` 仅写提案）。联合刊再独立签收权益，随后复跑双轨 `--strict`，按根契约登记发布阶段并由 `scripts/publish_site.py --edition-token <token>` 统一发布本班次纯网页门户。每满 10 刊汇总 Meta-RSI 趋势并向用户呈报 Tier C 升级提案。
