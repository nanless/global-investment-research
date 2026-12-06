# 多 Agent / OpenAI Codex 接手与发刊实操手册（`docs/CODEX_RUNBOOK.md`）

> 面向 **OpenAI Codex**、Claude Code 及非 Antigravity 宿主，聚焦冷启动配置、离线验收闭环、单班发刊严格命令序与高频排障。制度口径见 [`../AGENTS.md`](../AGENTS.md)、[`../gold/AGENTS.md`](../gold/AGENTS.md)、[`../equity/AGENTS.md`](../equity/AGENTS.md) 与 [`../equity/GEMINI.md`](../equity/GEMINI.md)。

## 1. 冷启动与环境边界

- **规则配置**：根目录 `AGENTS.md` 已压至 `<16 KiB`，仍建议在 `~/.codex/config.toml` 设置 `project_doc_max_bytes = 65536`，再按序读 `gold/AGENTS.md`、`equity/AGENTS.md`（指向 `GEMINI.md`/`DAILY_REPORT_SPEC.md`）及 `.agents/skills/*/SKILL.md`。
- **任务边界**：① 纯代码/门户/模型研发与单测**全离线可跑**（Python 3.12+ 零第三方依赖，定时模板跑 `install_sidecars.py --dry-run`，禁改 `automations/permissions.json` 56 项授权）；② 执行发刊上线需**出网、`git push origin main` 与 `gh auth status`**，常规节拍每周 11 班（周一至周五 `07:30` + 周日及周一至周五 `18:00` CST，手动/历史 `11:30` 全兼容）。大库与增长账本一律走 `scripts/patch_state_dbs.py`。

## 2. 离线研发验收闭环（与 CI 对齐）

```bash
python3 -m unittest discover -s tests
python3 scripts/install_sidecars.py --dry-run
node --check scripts/web_assets/app.js && node --check scripts/web_assets/kline.js
python3 scripts/edition_research.py --check-current
python3 scripts/equity_challenger_trials.py check-all
python3 scripts/publish_site.py --check-manuscripts
python3 scripts/build_site.py --out _site --profile reader     # 内部工作台切换 --profile lab
python3 scripts/pages_release.py --site _site --commit "$(git rev-parse HEAD)"
python3 scripts/lint_site.py _site --strict
```

> 代码改动（`scripts/`、`tests/`、`docs/`、`AGENTS.md` 等）须先单独推至 `origin/main`；`publish_site.py --edition-token` 仅允许外发 `gold/` 与 `equity/` 内容。

## 3. 单班发刊严格顺序（状态机与哈希锁硬约束）

可用 `python3 scripts/install_sidecars.py --render-runbook 1800`（或 `0730`）导出精确顺序（手动补发 `1130` 午报沿用同序并传具体期号）；新闻与异动核查见 [`EDITION_NEWS_REVIEW.md`](EDITION_NEWS_REVIEW.md)。

```bash
EDITION="YYYY-MM-DD_1800"
TOKEN=$(python3 scripts/edition_run.py begin "$EDITION")   # 定时用 begin --scheduled <slot>；禁打印/入库 token
python3 equity/lint_equity.py --plan "$EDITION"
python3 scripts/publish_site.py --refresh-research collect --research-edition "$EDITION"

# 黄金 SSOT 优先落盘 -> 权益三市与三库原子合并
python3 scripts/edition_run.py advance "$TOKEN" gold
python3 scripts/patch_state_dbs.py --prepend-gold-ledgers
python3 gold/lint_readability.py --strict gold/daily/${EDITION}_*_黄金深度研报.md
python3 scripts/edition_run.py advance "$TOKEN" equity
python3 scripts/patch_state_dbs.py --prepend-equity-audit
python3 scripts/patch_state_dbs.py --apply
python3 equity/lint_equity.py --strict

# 研究收束 -> 480+ K 线 -> 冻结 -> 候选盲审 -> 双轨 RSI（顺序严禁颠倒）
python3 scripts/publish_site.py --refresh-research edition --research-edition "$EDITION"
python3 scripts/fetch_kline_data.py --scope all
python3 scripts/publish_site.py --refresh-research close --research-edition "$EDITION"
python3 scripts/publish_site.py --refresh-research verify --research-edition "$EDITION"
python3 scripts/patch_state_dbs.py --inspect review-candidate
python3 scripts/patch_state_dbs.py --append-gold-rsi
python3 scripts/patch_state_dbs.py --append-equity-rsi

# 本地严检与正式发布上线
python3 scripts/build_site.py --out _site --profile reader && python3 scripts/lint_site.py _site --strict
python3 scripts/edition_run.py advance "$TOKEN" publish
python3 scripts/publish_site.py --edition-token "$TOKEN"
python3 scripts/edition_run.py complete "$TOKEN"
```

## 4. 高频排障与离线回放

1. **「尚未绑定冻结清单」/「已有盲审签收」**：`--append-*-rsi` 跑在 `close` 前或签收后改稿。回滚未提交 `rsi_metrics.json` 与冻结产物，重跑 `close -> verify` 再盲审。
2. **Gate S7 报 K 线早于截点**：先定稿 `market_state.json["as_of_cst"]`，再跑 `python3 scripts/fetch_kline_data.py --scope all`，最后 `close`。
3. **Gate S3/S4 常见错**：日报「核心判断」纯白话无反引号/内部加粗；更新 `equity/report_meta_a_share.json` 同步 `edition_id` 与 `as_of_cst`。
4. **推送后纯代码/CI 失败需热修**：单推代码修复至 `main` 待部署全绿后关闭旧锁（`<attempt_id>` 见 `edition_run.py status`）：
   ```bash
   python3 scripts/edition_run.py complete-superseded "<edition_id>" "<attempt_id>" "<deployed_40hex_sha>" "<reason>"
   ```
5. **跨宿主渲染与回放**：`install_sidecars.py --render-prompt 1800` 导出解析后提示词，`--status-json` 查本地记录；冻结版对比用 `scripts/edition_shadow.py --baseline <sha> --candidate WORKTREE --out <外部目录>`。
