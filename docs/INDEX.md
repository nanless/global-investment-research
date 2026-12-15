# 文档与规范总索引（`docs/INDEX.md`）

日刊、专题和研究回放共用下列规范。历史审查报告按对应提交查阅，旧样本只用于复算。

## 1. 活跃文档清单

| 文档 | 定位与适用场景 |
| :--- | :--- |
| [`CODEX_RUNBOOK.md`](CODEX_RUNBOOK.md) | OpenAI Codex 环境、离线验收、正式日刊和[跨日即时专题](CODEX_RUNBOOK.md#跨日即时专题)的操作顺序 |
| [`EDITION_INTEGRITY.md`](EDITION_INTEGRITY.md) | 72 项审计复查索引、各版部署回执、新闻时钟、封口回放与归档恢复 |
| [`ASSET_NEWS_MATRIX.md`](ASSET_NEWS_MATRIX.md) | 480 K 线 / 231 股 / 181 ETF / 54 行业 / 12 渠道的标的、新闻源与模型覆盖对照规范及 CLI 核验入口 |
| [`EDITION_NEWS_REVIEW.md`](EDITION_NEWS_REVIEW.md) | 14 个新闻主题与突发异动复核规则、正式事件原件与效期绑定（`policy_calendar.event_materials` / `event_records_append`） |
| [`RESEARCH_EVIDENCE.md`](RESEARCH_EVIDENCE.md) | 研究证据链、公告/财报/GDP/成分换样原件取证、CAS 封存与全景离线回放说明 |
| [`NEWS_INCREMENT_TRIAL.md`](NEWS_INCREMENT_TRIAL.md) | 新闻增量四组同样本前瞻检验与独立归档协议，试验成绩与模型授权分别核验 |

## 2. D1–D5 核心代码锚点与双人格门户边界

| 模块 | 生产代码锚点 | 职责概要 |
| :--- | :--- | :--- |
| **D1 · 左右双轨门控** | [`gold/entry_rules.py`](../gold/entry_rules.py) · [`scripts/gir_core/gold_authorization.py`](../scripts/gir_core/gold_authorization.py) · [`scripts/models_v2/dual_track_signals.py`](../scripts/models_v2/dual_track_signals.py) | 黄金 4 态左右双轨（Track A 0–7% / Track B 0–8%）与全市场 Layer-0 硬排雷 / Layer-1 左侧分批 / Layer-2 右侧趋势 |
| **D2 · 按需发刊与监测** | [`scripts/edition_run.py`](../scripts/edition_run.py) · [`scripts/edition_research.py`](../scripts/edition_research.py) · [`scripts/realtime_monitor.py`](../scripts/realtime_monitor.py) | [即时专题](../scripts/publish_research_note.py)、日刊 39 步 `PHASE_DAG_WAVES`、PIT 因果与 CAS 封存、本机伴随监测与微信推送 |
| **D3 · 双人格纯网页门户** | [`scripts/build_site.py`](../scripts/build_site.py) · [`scripts/pages_release.py`](../scripts/pages_release.py) · [`scripts/lint_site.py`](../scripts/lint_site.py) | **`--profile reader`**（默认上线：零空壳、7+1 精算器、54 术语、真 PWA、480+ K 线）vs **`--profile lab`**（含 `LAB_ONLY_PAGES`：`asset-news.html` / `equity-accuracy.html` / `equity-research.html` / `non-equity-research.html`） |
| **D4 · 纯标准库定量核** | [`scripts/gir_core/tax_rules.py`](../scripts/gir_core/tax_rules.py) · [`scripts/valuation/engine.py`](../scripts/valuation/engine.py) · [`scripts/events/verify_event_claims.py`](../scripts/events/verify_event_claims.py) · [`scripts/models_v2/regime_axes.py`](../scripts/models_v2/regime_axes.py) · [`scripts/models_v2/promotion_gate.py`](../scripts/models_v2/promotion_gate.py) | 税制 SSOT、8 行业估值范式、SHA-256 跨语种原句核验、5 宏观体制轴（默认 `vol_only`）与 6 门反 Goodhart 晋升门禁 |
| **D5 · L1 官方源与审校** | [`scripts/providers/l1_registry.py`](../scripts/providers/l1_registry.py) · [`scripts/market_accuracy_audit.py`](../scripts/market_accuracy_audit.py) · [`scripts/edition_news_review.py`](../scripts/edition_news_review.py) | Top-12 免密钥官方一手源与 10 项 L4 停用清单、行情精度核对（含中证指数 `shift_days` 缓冲）与 14 主题新闻复核 |

> 顶层编排宪章见 [`../AGENTS.md`](../AGENTS.md)；工作区 5 项技能见 `.agents/skills/*/SKILL.md`。
