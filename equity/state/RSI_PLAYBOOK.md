# 全球三市（A 股 × 港股 × 美股）投研 RSI 动态经验手册

> **定位**：每次一体化研报（按需触发，参考每周 11 班节拍：周一至周五 `07:30` 早报 + 周日及周一至周五 `18:00` 晚报，兼容手动 `11:30` 午报）**Step 0 必读**的活体进化手册（详规见 `rsi_self_review_protocol.md` 与 `../../AGENTS.md`）。
> **硬上限铁律**：全文严格控制在 **≤180 行**（181–200 行警告阻断 `--strict`，>200 行硬报错）。新增高杠杆教训时同步精炼旧条目，保持轻盈。

---

## 一、三层安全自进化权限边界（摘要 · 详规见 `rsi_self_review_protocol.md`）

| 层级 | 可优化对象 | 权限与强制防退化护栏 |
| :--- | :--- | :--- |
| **Tier A（每刊自动）** | `state/RSI_PLAYBOOK.md`、`state/rsi_metrics.json` | 全自动落盘；手册 ≤180 行；JSON 经 `--append-equity-rsi` 无损追加（Wave 4 紧凑单行 + `review_receipts/` CAS + 跨轨 `gold_source_receipt_sha256` 去重，经 `compact_rsi_metrics.py --verify` 核验；同 `run_id` 新 `candidate_sha256` 归档至 `superseded_reviews`）、`total_score == sum(scores)`、`max_score == 30` |
| **Tier B（按需慎改）** | `equity/edition_plan.py`、`lint_equity.py`、`DAILY_REPORT_SPEC.md` 及站内图表/样式模块 | 仅交互维护会话独立提交（无人值守与正式发刊严禁夹带代码补丁）；限复现确凿 Bug 时 ≤40 行最小补丁（禁放宽红线）；改后必过 `lint_equity.py --strict` + 静态站构建严检 + 单元测试，**任一步失败立即回滚** |
| **Tier C（无人值守永不自改）** | `<REPO_ROOT>/AGENTS.md`、`GEMINI.md`、核心风控红线、统一工作区 Skill（`../../.agents/skills/`）、`../../automations/`、`../../scripts/install_sidecars.py` | 严禁自主/无人值守 RSI 静默修改（仅写提案至第四节待审批）；交互会话中用户明确委派的研报、专题、代码或治理变更，过全部严检与测试后直推并线上验真 |

---

## 二、研究与发布核对（截至第 39 次复核 `2026-12-26_1130_r4` · 新周期 9 / 10）

### 1. 检索白名单、PIT 截点对齐、DAG 波次与原子写盘
- **PIT 截点对齐与黄金只读校验**：运行期已移除挂钟时间窗阻断，但 `lint_equity.py`（Gate C1）与 `patch_state_dbs.py` 仍强制校验黄金 `as_of_short` 与权益 `as_of_cst`/`as_of_full` 落于档期 **`[-5 分钟, +6 小时]`** 且黄金截点 ≤ 权益 ≤6h；`07:30` 美股早刊禁写盘后终盘。
- **原子命令、CLI 参数与 `findings` 回执格式**：
  - 三库与 `policy_calendar.json` 写 `_edition_patch.json` 走 `patch_state_dbs.py --apply`；查库用 `--inspect <target>`（**`--inspect review-candidate` 不接受 `--edition-id` 参数**，自动解析当前期号）；审计/滚存/RSI 分走 `--prepend-equity-audit` / `--rollover-equity-month` / `--append-equity-rsi`；单轮禁并发 >2 个大 `write_file`。
  - **RSI `findings[].evidence` 严格类型校验**：`resolved` 填非空字符串；`deferred_data` 必为 JSON 对象 `{disposition, source(http/https), due_edition(>run_id)}`；`disclosed_caveat` 必为 JSON 对象 `{disposition, opt source, opt due_edition(>run_id)}`。
- **K 线先刷、封口前 S1–S7 预检、严格 DAG 波次与 CSIndex 缓冲 URL**：
  - `edition` 前（或最迟 `close` 前）运行 `fetch_kline_data.py --scope all` 确保 480 只 K 线与 `SOX`/`SPX` 交易日历对齐；`build_site.py`/`publish_site.py` CLI 默认 `--profile reader`，**首次 `close` 封存 `evidence.json` 前必先跑 `build_site.py --out _site --profile reader && lint_site.py _site --strict`（S1–S7 全扫）**，涵盖 `correction_registry.py --verify`（Gate S6）、WCAG 2.2 AA + `#sec-do-not-act` + `@layer` CSS + K 线键盘/表格切换（Gate S5）以及统一 `compliance_firewall.py` / `leak_patterns.py`（禁 `*.gz`、`A2/P2级` 信用评级豁免）；
  - **`close` 阶段严守 DAG 波次**：必须先完成 `stock-study` 再运行 `stock-challenger` 与 `challenger-trials`，杜绝逐股输入摘要错配触发 `_r2`；
  - **`market_accuracy_audit.py` CSIndex CDN 缓冲 URL**：`verify_saved_quotes` 支持 `shift_days=(0,1,2,3)` 起始日缓冲参数以绕过中证 CDN 缓存，复核时切勿手工删改该参数。
- **发行人分层、精度与日历铁律**：
  - 写入 `market_state.json` 与日报 `index_matrix.previous_value` 须保留与 `klines/core.json` 完全一致的小数精度（如北证 50 `879.503` 不可截断）；美股 `idx_RUT` 统一锁定 `IWM` 标的口径（`RUT` 指数正文并列）；ETF 严分固定费率 vs 综合费率及月度规模 vs 日度 NAV；境外基金分开总资产/AUM/净资产/每份净值，LSE 美元柜台单绑 LSE API；`IAUM` 核 ID `306979` + SEC 10-Q；美股半日市标 `quote_status="官收"`；周末刊 `## 周末新增与下一交易日预期` 须至少有一行同时含核心事实与非裸首页 HTTPS 直链，日历表禁裸首页。
  - **跨库兄弟字段全域扫雷（Run #30 & #32 固化）**：更新 `multi_asset_channels.json` `headline`/`macro_anchors`/`summary` 时，须同轮联扫顶层 `subtitle`、`beginner_action_lights`、`qdii_channel_comparison`、`risk_warning_wall` 及全部 12 渠道的 `today_alert`/`badge`/`yield_range`/`liquidity`/`products` 倒计时（并核 `market_state.json` 辅助字段如 `us30y_treasury_official_pct`、`macro_index_matrix.*.previous_observation_date`、`policy_radars`）；局部更新 `etf_universe.json` / `deep_dossiers.json` 须同轮联扫兄弟字段（`yield_or_pe`/`aum`/`bear_case`/`action_etf`/停牌相对时间词）与顶层 `as_of_label`；三市日报 `失效条件` 截止时刻须与 `SCORECARD.md` `验真节点` 1:1 对齐，历史复盘直抄 `SCORECARD.md` 终审标签。
- **Wave 4–5 数据切换与专题防火墙**：`sector_drivers_v2.json` 已于 `2026-12-17_0000` 切换为 65 板块；旧 v1 `equity_forward_trial.py` 已冻结，新前瞻试验统一走四臂 v5（`issuer-news-four-arm-v5`）；跨市专题自 `2026-12-17-0000-cross-market` 起强制 CAS 归档（`--archive-sources`/`--verify-sources`）并内置 `compliance_firewall`；`fetch_event_source.py` 支持 `--referer` 与 RFC 2544 Fake-IP `198.18.0.0/15` 诊断。
- **常驻端到端自动交付闭环**：交互会话中完成日刊、跨市专题或代码/规则修改并通过本地严检与测试后，直接自动完成 `git commit → git push → 盯 CI 至绿 → --verify-live / edition_run.py complete <token>`，严禁中途停下询问用户是否推送。

### 2. 全资产左右双轨、税费红线与小白三层写作
- **D1 左右双轨与黄金锁**：右侧红灯下同步呈现 Layer-0 硬排雷 + Layer-1 左侧分批抄底（四大核心市场对称深坑阶梯）+ Layer-2 右侧防守；黄金右侧红灯时全部 13 只涉金 ETF 保持 `asset_class=="gold" <=> gold_locked=True` 且金矿股/矿基严锁 `0%` 禁标绿，仅经 `gold_dual_track_authorization` 核验 `mode=="left_base_only"` 时允许用 `gold_left_track_a_clause_allowed` 受控表述实物金 Track A 左侧底仓上限（`footer_note` 与 `avoid_if` 按门禁要求写清右侧红灯停追涨）；BTC 严守 `银发〔2026〕42号` 中国大陆 0% 只读。
- **物理一致、小额池与税费合规**：
  - 27 对 A/H 仅在同一期间、同一每股盈利、相同股本基础且币种统一时核对 `PE_A / PE_H ≈ 1 + AH 溢价`（倒挂须写明双向分母）；配置求和 100%、10 点条求和 = 10；1 万元小额池单手超 5,000 元须给场外短债/货基或 `R-001` 替代；港股焦点股注一手门槛，港股半日市写明 `12:00` 连续结束及 `12:08–12:10` 收市竞价；非美跨境基严核指数全称（东证 `513800` 勿混称日经 `513520`）；美股禁 `收红`/`翻红`/`翻绿`；行业 `|涨跌幅|≥3%` 异动并列引用官方行业指数读数。
  - 个人养老金严分 `1.2 万` 税前扣除上限与扣除前后实际节税额；到期转债分列最后转股/到期/登记/发款日及二级价分母实算；债基按年报核企业债利息个税与金融同业往来免增值税（`tax_rules.py` 动态到期份额）；转债 **`511180` 0.30%/年** vs **`511380` 0.20%/年**；`008142`/`008143` 同步 2026 费改；QDII 严分场内溢价、官方直销 App 与支付宝限购及 LOF 拟议退市公告；禁推 `968118` 与退市 `00011`，警示 `968001`、`02840.HK` 美国遗产税及 20% 全球申报与 CRS。
- **零裸缩写/裸期限与 Gate 3B 密度**：表内、图注、`INDEX.md` 及 JSON 禁裸缩写（`CTO`/`BCRED`/`CDS`/`BTC`）与 `_BARE_TENOR_RE` 裸期限（`1M`/`9M`/`2Y`/`3Y`/`5Y`/`10Y`）；`DXY`/`COT`/`CDS`/`ERP`/`IRR`/`PMI`/`LOF`/`REIT`/`QDII`/`CRS`/`CFETS`/`W-8BEN`/`SRF`/`ON RRP` 首现括注；一句话结论 ≤50 字、导语 ≤200 字（>230 WARN）、单段 ≤130 字、列表 ≤160 字、粗体 `5%–12%`（<4.5% 或 >13.5% WARN）。

### 3. 21 张矢量 SVG 图与 480+ 交互 K 线
- **`CHART_A2` 贴水正负号铁律**：`a2.futures` 第 2 项 `ann_f` **正数=年化贴水（折价）**，负数=升水，贴水严禁传负号。
- **单位与几何**：金管局总结余唯一键 `hkma_agg_bal_hkd_100m`（亿港元）；图 A6 标题行业数 == `sectors` 长度；`u4.cards`/`h4.cards` bullet ≤18 汉字等宽；每刊嵌 1–2 张 `DAILY_VISUAL`（`viewBox 640`）；`as_of_year_float` 用闰年感知 `year + (tm_yday - 0.5) / days_in_year`（`±0.004`）。

---

## 三、最近一期判断与跟踪记录

下次正式发刊先核对两融、港银总结余实报、美国常规收盘及境内基金逐只临停、复牌和净值。前收与收盘应采用相同的未复权口径。核对银行信贷、发行人公告和香港除权资料时，缺数与未发生分列。价格条件、完整防守条件和成交结果分别验真。

本期复核编号来自已签收的双轨记录。独立跨市专题按实际时间留痕，不复用旧刊交易预算，不重复计入正式刊复核次数。

### 2026-12-16 早班复盘（第 35 次复核）
- 区分收盘交易价、基金净值和模型日期，日期错位保留缺数；将分红停牌的 3 只基金和高溢价类 21 只分开核对。跟踪跨境基金 10:30 复牌、15 日行业基金正式净值、伦敦美元柜台缺失日线、16 日美东标普收盘条件及沪深融资/香港结余实报。

### 2026-12-15 晚刊修订复盘（第 34 次复核）
- 基金代理指数的前收与收盘都用未复权值。先核定年报或滚动分母，再比较估值。已有股票、转债和未成交委托共占一个上限，公告索引、到账时间和实际首发另存。

### 2026-12-15 晚班复盘（第 33 次复核）
- 两位指数官收与三位行情原值并列说明。港股每手金额要按交易单位变更生效日重算，不能按旧表直接乘现价。基金盘中估值与正式净值分开，更新字段时一并保留原文证据。
- 发前在个股检验刷新后重建基本面并逐股对齐行情日，重跑网页严格预检再封口。次班跟踪港银结余实报、沪市临停及美国申报缺页。账户上限优先于阶梯复评提示。

## 四、待用户审批的 Tier C 架构升级提案（无人值守严禁自动改）

- **当前无待审批提案**。

> *Meta-RSI 跨周期总复盘计数：截至 `2026-12-26_1130_r4` 累计 **39** 次独立复核（新周期 9 / 10，下次总复盘触发点为第 40 刊）。*
