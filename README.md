# Global Investment Research · 全球大类资产与跨周期投研门户

黄金、A 股、港股与美股日刊，附六市场观察、个人投资渠道、账户试算及交互行情。仅发布网页。

[![Live Portal](https://img.shields.io/badge/Live_Portal-GitHub_Pages-0f766e?style=flat-square)](https://nanless.github.io/global-investment-research/)
[![Cadence](https://img.shields.io/badge/Cadence-On--Demand_CST_Slots-b45309?style=flat-square)](#质量防线与快速上手--quality-gates--quick-start)
[![K-Line Terminal](https://img.shields.io/badge/K--Line_Terminal-480%2B_Instruments-0284c7?style=flat-square)](#核心架构--architecture-d1d5)

**按需刊发**。四轨日刊沿用 11 班/周参考命名（CST 07:30、18:00，兼容手动 11:30）。[跨日即时专题](docs/CODEX_RUNBOOK.md#跨日即时专题)按实际截点独立发布，留日刊原文且不增交易授权。

## 在线门户导航 · Live Portal

| 页面 | 入口 | 核心功能 |
| :--- | :--- | :--- |
| **首页驾驶舱** | [index.html](https://nanless.github.io/global-investment-research/) | Layer 1 宏观条、Layer 2 `3×2` 六市场、观望护栏卡、`#sec-policy-calendar` 精选、钱包试算、自选 X-Ray 透视 `★` |
| **全屏 K 线终端** | [charts.html](https://nanless.github.io/global-investment-research/charts.html) | 480+ 标的静态分片、HiDPI Canvas、策略叠层（`MA`/`BOLL`/`EMA`/安全锚 + 7 常驻/2 条件副图）、10 秒白话体检 |
| **新手指南** | [guide.html](https://nanless.github.io/global-investment-research/guide.html) | 四笔钱框架、7+1 套纯本地家庭理财与外币打平精算器、四灯四色速读、54 词术语速查 |
| **12 渠道 / ETF / 231 股** | [channels.html](https://nanless.github.io/global-investment-research/channels.html) · [etfs.html](https://nanless.github.io/global-investment-research/etfs.html) · [screener.html](https://nanless.github.io/global-investment-research/screener.html) | 12 渠道独立页（含 10 元起 QDII）+ 打新/风控墙、正交 ETF 雷达、27 对 A/H 税后矩阵与 7 维档案 |
| **记分卡 / 档案** | [scorecard.html](https://nanless.github.io/global-investment-research/scorecard.html) · [archive.html](https://nanless.github.io/global-investment-research/archive.html) | 查阅兑现记录、时间凭证、历史日刊与跨日专题 |

## 核心架构 · Architecture (D1–D5)

- **D1** 黄金实物底仓与动量分轨核验。硬暂停、产品资格和账户剩余额度优先于研究评分。
- **D2** 按需启动，分别校验黄金和权益截点。可用 `scripts/realtime_monitor.py` 只读监测。
- **D3** `reader` 发布读者站（WCAG 2.2 AA、4 分片 CI + 夜间 Playwright E2E），`lab` 含来源、研究与精度页。
- **D4** 标准库负责税制、估值、事件原句核验及模型晋升。实审与方向授权分别报告。
- **D5** 20 项 L1 官方源与发现线索分级，披露实收时间、缺数和代理。见[代码与规范索引](docs/INDEX.md)。

## 质量防线与快速上手 · Quality Gates & Quick Start

黄金、权益及站点均须严检 0/0。需 Python 3.12+，其余依赖见[操作手册](docs/CODEX_RUNBOOK.md)。

```bash
python3 -m unittest discover -s tests
python3 scripts/install_sidecars.py --dry-run
python3 scripts/publish_research_note.py --check
python3 -m scripts.gir_core.correction_registry --verify
python3 scripts/compact_rsi_metrics.py --verify
python3 scripts/build_site.py --out _site --profile reader && python3 scripts/lint_site.py _site --strict
python3 scripts/realtime_monitor.py --doctor
```

## 目录与多 Agent / OpenAI Codex 接手 · Cross-Agent Handoff

OpenAI Codex 可在 `~/.codex/config.toml` 设置 `project_doc_max_bytes = 65536`。先读 [AGENTS.md](AGENTS.md)、[gold/AGENTS.md](gold/AGENTS.md)、[equity/AGENTS.md](equity/AGENTS.md)，再按[操作手册](docs/CODEX_RUNBOOK.md)和[72 项验收与恢复说明](docs/EDITION_INTEGRITY.md)执行。

正式日刊先运行 `python3 scripts/edition_run.py preflight <期号>`，再 `begin`、排期、采集、独立复核、黄金与权益依次写入并严检。完成 `--refresh-research edition` 后，依次执行 `fetch_kline_data.py --scope all`、读者站构建与严检、`--refresh-research close`、`--refresh-research verify`、`--inspect review-candidate`。独立盲审通过后执行 `--append-gold-rsi`、`--append-equity-rsi`、`advance publish`、`publish_site.py --edition-token`、`complete`。核对线上文件后再报告上线。

## 免责声明 · Disclaimer

本仓库及在线门户所有研报、数据、图表与测算均基于公开官方与合规披露整理，**仅供研究与教育参考，不构成任何个人投资建议、买卖要约或收益承诺**。
