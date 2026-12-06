# Global Investment Research · 全球大类资产与跨周期投研门户

**「小白 3 分钟看懂 × 机构级 7 维硬核证据 × 480+ 标的零依赖交互 K 线终端」纯网页全球多资产投研与自动化出版引擎**  
*Beginner-Friendly 3-Minute Clarity × Institutional 7-Dimension Evidence × 480+ Instrument Zero-Dependency Interactive K-Line Terminal*

[![Live Portal](https://img.shields.io/badge/Live_Portal-GitHub_Pages-0f766e?style=flat-square)](https://nanless.github.io/global-investment-research/)
[![Cadence](https://img.shields.io/badge/Cadence-11_Shifts%2FWeek_CST-b45309?style=flat-square)](#节拍与三道质量防线--cadence--quality-gates)
[![K-Line Terminal](https://img.shields.io/badge/K--Line_Terminal-480%2B_Instruments-0284c7?style=flat-square)](#核心架构亮点--architecture-d1d5)
[![Zero Dependencies](https://img.shields.io/badge/Zero_Dependencies-Python_3.12%2B_%2B_Vanilla_JS-2563eb?style=flat-square)](#本地快速上手--quick-start)

> 统一覆盖 **Layer 1 7 枚宏观气象与危机熔断条**（含中美 10Y 利差与遵照央行 `银发〔2026〕42号` 仅作 0% 只读温度计的 BTC）、**Layer 2 对称 `3×2` 六市场驾驶舱**（5 核心：A 股【上证 #1 领衔 12 指数】/ 港股【中国离岸折价腿】/ 美股【8 指数 + QDII 入口】/ 债券现金与中美利率 `rates_bonds_core` / 黄金【独立货币避险】 + 1 非美全球卫星 `non_us_global_satellite`【日/欧/台韩/印】，保持 4 条正文日报轨不变）、**231 只全行业龙头 7 维深研 + 181+ 只正交标注 ETF + 480+ 交互 K 线** 与 **4 角色层中国大陆 12 大合规渠道**。自动发布收敛为 **每周 11 班**（周一至周五 `07:30` 早报 + 周日及周一至周五 `18:00` 晚报 CST；盘中由 `scripts/realtime_monitor.py` 伴随监测，历史与手动 `11:30` 午报全兼容）。

---

## 在线门户导航 · Live Portal

| 页面 | 入口 | 核心功能 |
| :--- | :--- | :--- |
| **首页总控驾驶舱** | [index.html](https://nanless.github.io/global-investment-research/) | Layer 1 7 枚宏观条、Layer 2 `3×2` 六市场卡片、`#sec-policy-calendar` 6–9 条精选新闻、6 市场 K 线切换、钱包试算、自选 `★`、12 渠道与 181+ ETF 概览 |
| **全屏交互 K 线终端** | [charts.html](https://nanless.github.io/global-investment-research/charts.html) | 480+ 标的静态分片、双层 HiDPI Canvas、`MA`/`BOLL`/`EMA`/`安全锚` 与 6 项副图、10 秒白话体检条 |
| **新手 3 分钟指南** | [guide.html](https://nanless.github.io/global-investment-research/guide.html) | 四笔钱框架、7 套纯本地家庭理财与跨境精算器、四灯四色锁仓速读、48 词高频术语速查 |
| **12 大多元渠道** | [channels.html](https://nanless.github.io/global-investment-research/channels.html) | 4 角色层 12 大 MECE 渠道总览 + 独立页 `channels/<id>.html`（含 10 元起 QDII 跨境、香港互认与理财通）+ 打新工具箱 + 风控墙 |
| **181+ ETF & 231 股** | [etfs.html](https://nanless.github.io/global-investment-research/etfs.html) · [screener.html](https://nanless.github.io/global-investment-research/screener.html) | `asset_class × region × 6 通道` ETF 雷达、四色锁仓筛选、27 对 A/H 税后股息矩阵、7 维档案 + 安全锚 K 线弹窗 |
| **记分卡 / 档案 / 逐标的** | [scorecard.html](https://nanless.github.io/global-investment-research/scorecard.html) · [archive.html](https://nanless.github.io/global-investment-research/archive.html) · [asset-news.html](https://nanless.github.io/global-investment-research/asset-news.html) | 公开判断验真、月度历史档案、逐标的新闻覆盖及三类研究页（`equity-research` / `equity-accuracy` / `non-equity-research`） |

---

## 核心架构亮点 · Architecture (D1–D5)

- **D1 · 黄金双轨动态门控（`gold/entry_rules.py`）**：以 2 参数双轨门控——Track A 波动率目标底仓 `0–7%` + Track B 宏观与趋势动量仓（TSMOM 60/120 + DFII10 分位，0–8%）——退役静态 `2.72%` 悬崖，兼容旧四关审计并严格服从 `gold/data_snapshot.json` 黄金红灯互斥锁；境内渠道聚焦合规场内 ETF（`518880`/`159934`/`518660`）、联接（`008142`/`008143`）、四大行实物金条与积存金。
- **D2 · 11 班/周收敛主刊 + 本机实时监测**：常规定时收敛为周一至周五 `07:30` + 周日及周一至周五 `18:00` CST，盘中异动与临近日历由零依赖伴随引擎 `scripts/realtime_monitor.py` + `scripts/wechat_notify.py` 承接（去重库落 `.git/realtime-monitor.sqlite3`，密钥外置 `~/.config/global-investment-research/notify.json`；历史与手动 `11:30` 全兼容）。
- **D3 · 双人格纯网页门户（`--profile reader` / `--profile lab`）**：默认 `--profile reader` 上线 GitHub Pages，实现零空壳、7 套家庭精算器、真 PWA 离线缓存与小白三层结构；`--profile lab` 输出内部定量研发与回放工作台。
- **D4 · 100% 纯标准库透明定量内核**：`scripts/gir_core/tax_rules.py`（中/港/美/UCITS/债/金税制 SSOT）、`scripts/valuation/engine.py`（8 行业经济估值范式，读 `stock_fundamentals.json` 与 `etf_fundamentals.json`）、`scripts/events/verify_event_claims.py`（防前视 + SHA-256 跨语种原句核验）、`scripts/models_v2/regime_axes.py`（5 大正交宏观体制轴，默认 `vol_only`）与 `scripts/models_v2/promotion_gate.py`（6 门反 Goodhart 晋升门禁）。
- **D5 · Top-12 免密钥 L1 官方源与可选 L2 监测**：`scripts/providers/l1_registry.py` 登记 Top-12 免密钥官方一手数据源并下线 10 项 L4 不可用端点；`scripts/realtime_monitor.py --include-l2` 可选启用合规 L2 社区与预测市场只读温度计。

---

## 节拍与三道质量防线 · Cadence & Quality Gates

所有班次执行单向宽限 `[-5 分钟, +6 小时]`（`07:25–13:30` / `11:25–17:30` / `17:55–次日 00:00` CST），经共享 **10+1 并行调研与红队**、黄金 SSOT 优先落盘、权益与三库原子合并、480+ K 线刷新与独立盲审后单提交发布。

| 质量防线 | 严格命令（要求 `0 errors, 0 warnings`） | 核心拦截范围 |
| :--- | :--- | :--- |
| **防线 1 · 黄金源稿** | `python3 gold/lint_readability.py --strict <黄金日报>` | Gates 0–5、`edition_validation.py`、`DAILY_VISUAL` 零碰撞、三档词表、时间窗与日历 |
| **防线 2 · 权益与跨轨** | `python3 equity/lint_equity.py --strict` | Gates 0–5 / 3B / 跨项目 C1–C3、21 图与 `CHART_A2` 符号、三库正交枚举与黄金红灯锁 |
| **防线 3 · 静态门户** | `python3 scripts/lint_site.py _site --strict` | Gates S1–S7 + `svg_geometry.py`：HTML/链接、零离线附件、零内部词与路径泄露、黄金锁、SVG 防撞与 480+ K 线 |

---

## 本地快速上手 · Quick Start

构建、门禁、测试与实时监测均仅用 **Python 3.12+ 标准库**（仅重新抽取境内年报 PDF 原件需 PyMuPDF）。

```bash
python3 -m unittest discover -s tests
python3 scripts/install_sidecars.py --dry-run
python3 scripts/build_site.py --out _site --profile reader     # 内部工作台切换 --profile lab
python3 scripts/lint_site.py _site --strict
python3 -m http.server -d _site 8000
python3 scripts/realtime_monitor.py --doctor                   # 伴随监测体检；演练加 --once --dry-run --include-l2
```

---

## 目录地图 · Repository Map

```text
global-investment-research/
├── AGENTS.md                        # 顶层编排宪章（<16 KiB，涵盖三层架构、12 渠道、D1–D5 与跨轨红线）
├── docs/CODEX_RUNBOOK.md            # 多 Agent / OpenAI Codex 接手与发刊排障速查
├── .agents/skills/                  # 4 项工作区技能（黄金出版 / 权益出版 / 权益审校 / 中文技术写作）
├── automations/                     # unified-edition.prompt.md、56 项 permissions.json、定时模板与推送样例
├── gold/                            # AGENTS.md、entry_rules.py、data_snapshot.json、lint_readability.py、daily/
├── equity/                          # AGENTS.md、GEMINI.md、DAILY_REPORT_SPEC.md、lint_equity.py、state/、daily/
├── scripts/                         # build_site / lint_site / fetch_kline_data / patch_state_dbs / publish_site / edition_run / install_sidecars / realtime_monitor / gir_core / providers / valuation / events / models_v2 / site_builder / web_assets
└── research/ & tests/ & .github/workflows/deploy-pages.yml
```

---

## 多 Agent / OpenAI Codex 接手指南 · Cross-Agent Handoff

本仓库零 IDE 绑定，**OpenAI Codex**、Claude Code 与 Antigravity 均可按统一入口接手：

1. **冷启动**：根目录 [AGENTS.md](AGENTS.md) 已精简至 `<16 KiB`，仍建议在 `~/.codex/config.toml` 配置 `project_doc_max_bytes = 65536`；依次加载 [gold/AGENTS.md](gold/AGENTS.md)、[equity/AGENTS.md](equity/AGENTS.md)（单源指向 `equity/GEMINI.md` 与 `equity/DAILY_REPORT_SPEC.md`）及 **[docs/CODEX_RUNBOOK.md](docs/CODEX_RUNBOOK.md)**。
2. **环境边界**：离线沙箱可跑全量单测、构建与严检；实时发刊需出网、`git push origin main` 与 `gh` CLI 登录。无 Antigravity 宿主统一跑 `python3 scripts/install_sidecars.py --dry-run`，切勿擅改 `automations/permissions.json` 的 56 项授权。
3. **单班发刊严格顺序（禁止颠倒）**：

```bash
TOKEN=$(python3 scripts/edition_run.py begin YYYY-MM-DD_1800)
python3 equity/lint_equity.py --plan YYYY-MM-DD_1800
python3 scripts/publish_site.py --refresh-research collect --research-edition YYYY-MM-DD_1800
# -> 10+1 调研红队 -> 落盘黄金 SSOT/日报/SCORECARD & --prepend-gold-ledgers
python3 scripts/edition_run.py advance "$TOKEN" gold
python3 gold/lint_readability.py --strict gold/daily/YYYY-MM-DD_1800_晚报_黄金深度研报.md
# -> 落盘权益 market_state/三市日报/账本 & --apply 原子合并三库
python3 scripts/edition_run.py advance "$TOKEN" equity
python3 scripts/patch_state_dbs.py --prepend-equity-audit && python3 scripts/patch_state_dbs.py --apply
python3 equity/lint_equity.py --strict
# -> 依次执行 edition -> 480+ K 线刷新 -> close/verify -> 提取候选盲审 -> 落盘双轨 RSI
python3 scripts/publish_site.py --refresh-research edition --research-edition YYYY-MM-DD_1800
python3 scripts/fetch_kline_data.py --scope all
python3 scripts/publish_site.py --refresh-research close --research-edition YYYY-MM-DD_1800
python3 scripts/publish_site.py --refresh-research verify --research-edition YYYY-MM-DD_1800
python3 scripts/patch_state_dbs.py --inspect review-candidate
python3 scripts/patch_state_dbs.py --append-gold-rsi && python3 scripts/patch_state_dbs.py --append-equity-rsi
# -> 发布推送并验真 GitHub Pages
python3 scripts/edition_run.py advance "$TOKEN" publish
python3 scripts/publish_site.py --edition-token "$TOKEN"
python3 scripts/edition_run.py complete "$TOKEN"
```

---

## 免责声明 · Disclaimer

本仓库及在线门户所有研报、数据、图表与情景测算均基于公开官方与合规披露整理，**仅供研究与教育参考，不构成任何个人投资建议、买卖要约或收益承诺**。市场存在利率、汇率、地缘与流动性风险，请独立审慎决策。
