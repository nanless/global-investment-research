# 多 Agent / OpenAI Codex 接手与发刊实操速查手册（`docs/CODEX_RUNBOOK.md`）

> 本手册专为 **OpenAI Codex**、Claude Code 及其他非 Antigravity 宿主编写，聚焦**冷启动配置、严格无错执行顺序与高频暗礁一键排障**。制度细节与风控口径以 [`../AGENTS.md`](../AGENTS.md)、[`../gold/AGENTS.md`](../gold/AGENTS.md)、[`../equity/AGENTS.md`](../equity/AGENTS.md) 及 [`../equity/GEMINI.md`](../equity/GEMINI.md) 为准。

---

## 1. 冷启动前置配置（缺一不可）

### 1.1 解除 Codex 默认 32 KiB 规则截断
仓库顶层 `AGENTS.md` 约 **48 KB**，大于 Codex CLI 默认的 `project_doc_max_bytes = 32768`。建议在 `~/.codex/config.toml` 中配置：

```toml
project_doc_max_bytes = 65536
```

若未修改该配置，冷启动后**必须先分段读完 `AGENTS.md` 直至第 7 节结尾**，再依次加载 `gold/AGENTS.md`、`equity/AGENTS.md`（指向 `equity/GEMINI.md` 与 `equity/DAILY_REPORT_SPEC.md`）及 `.agents/skills/*/SKILL.md`。

### 1.2 两类任务的环境要求

| 任务类型 | 联网权限 | Git 推送 / `gh` CLI | Sidecar 校验命令 |
| :--- | :---: | :---: | :--- |
| **纯代码/网站/模型研发与单测** | 不需要（全离线可跑） | 仅提交推送时需要 | `python3 scripts/install_sidecars.py --dry-run` |
| **执行早/午/晚全套发刊上线** | **必须开启出网与联网检索** | **必须具备 `git push origin main` 与 `gh auth status` 已登录** | 无 Antigravity 宿主时仅跑 `--dry-run`；切勿改 `automations/permissions.json` 的 56 项清单 |

### 1.3 工具名跨平台映射
历史文档与 [`../automations/unified-edition.prompt.md`](../automations/unified-edition.prompt.md) 中出现的工具名统一映射为当前 Agent 的原生能力：
- `write_file` / `edit_file` → 写文件 / 局部补丁编辑（大 JSON 一律走 `scripts/patch_state_dbs.py` 原子操作，严禁整文件手工覆写）
- `search_web` → 当前平台的联网搜索 / 公开网页抓取
- `invoke_subagent` / `send_message` → 子代理并行委派与通信（强烈建议拆分「10 路调研 + 1 路红队核验 + 1 路独立只读盲审 RSI」）

---

## 2. 日常代码维护验收闭环（离线可跑，与 `.github/workflows/deploy-pages.yml` 对齐）

- **运行环境区分**：日常离线构建、定量回放、单测与 `lint_site.py --strict` 门禁兼容 macOS 自带 `python3`（3.9+）与 Python 3.12+；本机定时发刊模板安装（`scripts/install_sidecars.py`）与 PDF 原件抽取强制要求 **Python 3.12+ 与 PyMuPDF**（CI 固定 `PyMuPDF==1.27.2.3`）。

```bash
# 1. 全量零依赖回归测试（与 GitHub Actions CI 口径一致）
python3 -m unittest discover -s tests

# 2. 校验定时模板完整性（需 Python 3.12+；3.9 环境由 unittest 覆盖模板契约）
python3 scripts/install_sidecars.py --dry-run

# 3. 前端脚本语法校验
node --check scripts/web_assets/app.js && node --check scripts/web_assets/kline.js

# 4. 当期研究回执、四臂对照试验与双轨源稿校验
python3 scripts/edition_research.py --check-current
python3 scripts/equity_challenger_trials.py check-all
python3 scripts/publish_site.py --check-manuscripts

# 5. 本地构建纯网页门户、校验发布清单并执行 S1–S7 严格门禁（必须 0 errors, 0 warnings）
python3 scripts/build_site.py --out _site
python3 scripts/pages_release.py --site _site --commit "$(git rev-parse HEAD)"
python3 scripts/lint_site.py _site --strict
```

> **代码与发刊分离铁律**：`scripts/`、`tests/`、`docs/`、`README.md`、`*.py` 等维护提交必须**单独提交并先推送到 `origin/main`**，再启动或推送定时发刊；`publish_site.py --edition-token` 只允许外发 `gold/` 与 `equity/` 下的内容改动。

---

## 3. 单班发刊严格执行顺序（禁止颠倒）

用 `python3 scripts/install_sidecars.py --render-runbook 1800` 从当班正式提示词生成准确的启动和封存顺序。把 `1800` 换成 `0730` 或 `1130` 即可核对另两班。

阶段 1 把新闻覆盖分派到研究各路。阶段 4 在有需要时追加新闻发现回执。阶段 5 用同一候选核对十四主题，并逐条核查关键异动的原件、比较时段与反证。具体字段和晚到处理见 [班次新闻核查与异动复核](EDITION_NEWS_REVIEW.md)。

以下手动发刊示例以班次 `EDITION="YYYY-MM-DD_1800"`（`0730` / `1130` / `1800`）为例。**下面每一步的先后顺序均由状态机与哈希锁硬性约束，严禁调换**：

```bash
# 阶段 0：仅手动维护或明确恢复时使用本例。生产定时任务调用 begin --scheduled 所选班次，另行验证时窗及代码基线。
# 开启班次锁（把 TOKEN 存到仓库外临时文件，绝不打印或写入仓库；长流程定期 heartbeat）
TOKEN=$(python3 scripts/edition_run.py begin "$EDITION")
python3 equity/lint_equity.py --plan "$EDITION"

# 阶段研究命令退出 75 表示仍有未完成项，继续同一班次同一阶段。0 表示阶段已完成；1 需查看具体失败回执。
# 阶段 1：公共官源采集（先跑 collect，再做 10+1 并行调研与红队复核）
python3 scripts/publish_site.py --refresh-research collect --research-edition "$EDITION"
# 读库一律按需只读查库，避免整文件撑爆上下文：
# python3 scripts/patch_state_dbs.py --inspect channels|etf:<code>|stock:<market>:<code>|policy-calendar

# 阶段 2：先封账黄金 SSOT（黄金永远先于权益落盘）
python3 scripts/edition_run.py advance "$TOKEN" gold
# -> 更新 gold/data_snapshot.json、当日黄金日报、gold/daily/SCORECARD.md
# -> 用 scripts/patch_state_dbs.py --prepend-gold-ledgers 头插 CHANGELOG/AUDIT_LOG
python3 gold/lint_readability.py --strict gold/daily/${EDITION}_*_黄金深度研报.md
# 若同期刷新黄金全景主报告，一并加到上方命令中校验 0/0

# 阶段 3：再封账权益三市、三库与政策日历（严格只读继承黄金红灯锁）
python3 scripts/edition_run.py advance "$TOKEN" equity
# -> 更新 equity/state/market_state.json（确保 as_of_cst >= collect 完成时刻，且与 policy_calendar.json 一致）
# -> 若更新 A 股旗舰 equity/report_meta_a_share.json，须写入匹配的 edition_id 与 as_of_cst
# -> 写三市日报、INDEX.md、CHANGELOG.md、SCORECARD.md
python3 scripts/patch_state_dbs.py --prepend-equity-audit
python3 scripts/patch_state_dbs.py --apply
python3 equity/lint_equity.py --strict

# 阶段 4：跑完当班研究收束、480+ K 线与冻结封存（必须在盲审签收之前！）
python3 scripts/publish_site.py --refresh-research edition --research-edition "$EDITION"
python3 scripts/fetch_kline_data.py --scope all
python3 scripts/publish_site.py --refresh-research close --research-edition "$EDITION"
python3 scripts/publish_site.py --refresh-research verify --research-edition "$EDITION"
python3 scripts/equity_challenger_trials.py check-all

# 阶段 5：提取冻结后的候选哈希 -> 独立只读盲审 -> 落盘双轨 RSI（必须在 close 之后！）
python3 scripts/patch_state_dbs.py --inspect review-candidate
# -> 将 candidate_sha256 与全量稿件交给独立盲审子代理，获 APPROVE 后生成
#    gold/daily/_rsi_patch.json 与 equity/state/_rsi_patch.json
python3 scripts/patch_state_dbs.py --append-gold-rsi
python3 scripts/patch_state_dbs.py --append-equity-rsi
# -> 如需沉淀新经验，在双轨 RSI_PLAYBOOK.md 追加 1 条（各文件保持 <=180 行）

# 阶段 6：本地构建、S1–S7 严检与正式发布上线
python3 scripts/build_site.py --out _site
python3 scripts/lint_site.py _site --strict
python3 scripts/edition_run.py advance "$TOKEN" publish
python3 scripts/publish_site.py --edition-token "$TOKEN"
python3 scripts/edition_run.py complete "$TOKEN"
```

---

## 4. 高频踩坑与一键排障速查

1. **「本期尚未绑定研究冻结清单」或「该班次已有盲审签收」**
   - 原因：把 `--append-*-rsi` 跑在了 `close`（`freeze`）前面，或签收后又改了稿件/快照。
   - 解法：未提交前若需重做 `freeze`，先 `git checkout HEAD -- gold/daily/rsi_metrics.json equity/state/rsi_metrics.json` 回滚未提交签收草稿，清空未提交的 `frozen_research/editions/$EDITION.json`、`editorial_forecasts/$EDITION/` 与 `market_state.json` 的 `frozen_research_inputs` 指针，重跑 `freeze -> seal-public -> close -> verify`，再重新盲审并追加 RSI。
2. **Gate S7 报错「K-line generation must be at or after the current edition's market cutoff」**
   - 原因：`market_state.json["as_of_cst"]` 被向后调整后，旧的 `equity/state/klines/manifest.json["generated_at_cst"]` 早于新截点。
   - 解法：先定稿 `as_of_cst`，再跑 `python3 scripts/fetch_kline_data.py --scope all`，最后执行 `close`。
3. **「行业行情与本期权益截点不同」或「较早的采集版本不能覆盖新报告」**
   - 原因：发刊中途误跑了 off-cycle 的 `markets`（生成了晚于 `as_of_cst` 的 `market_observations_history/observation-*.json`）。
   - 解法：发刊中刷新当班行情一律用 `--refresh-research edition-markets`，不要额外跑 `markets --observe`。若已误生成未提交的临时 `observation-*.json`，删掉该未跟踪文件并回滚未提交的 `market_accuracy_audit*.json` 至 `HEAD`，再顺次重跑 `market-study -> market-quotes -> sector-challenger -> funding-challenger -> challenger-trials -> close`。
4. **Gate S3 报错 `scorecard.html: unrendered raw Markdown **bold** / stray backtick`**
   - 原因：日报中「核心判断」那一行里包含了行内 `` `code` `` 或 `**加粗**`，`scorecard.html` 展示封存原句时按纯文本转义。
   - 解法：黄金与三市日报的「核心判断」整行保持纯白话文本，不放反引号和内部加粗符。
5. **Gate S4 报错 `reports/a-share.html` 出现 `aria-label='本期数据未提供'`**
   - 原因：`equity/report_meta_a_share.json` 的 `period_slug >= 2026_12` 时，A1 200 周均线图强制校验 `report_meta_a_share.json` 中的 `edition_id` 与 `as_of_cst` 精确匹配 `market_observations.json`。
   - 解法：更新 A 股旗舰元数据时同步写入当班 `edition_id` 和 `as_of_cst`，并确保 `edition-markets` 已拿到当日中证官收序列。
6. **顶部标牌或横幅残留上一班文案**
   - 发前逐项核对 `equity/state/etf_universe.json` 顶层的 `as_of_label` 与 `gold_lock_notice`、`equity/state/multi_asset_channels.json` 顶层的 `as_of_label` 与 `gold_mutex_note`、`equity/state/policy_calendar.json` 的 `as_of_cst`，确保全部与当前班次一致。
7. **`--append-gold-rsi` / `--append-equity-rsi` 校验报错**
   - 两条轨都须包含完整 `review_closure`（`candidate_sha256`、`checks` 5 项、`research_coverage` 10 路且各绑定唯一已核 `fact`/`calculation`、`schedule_checks` 覆盖近 7 日全部事件、所有已发布 `policy_briefs` 摘要与直链，以及相对 `HEAD` 变动/移除项的 `backfill_rechecks`）。
   - 写补丁前可先对照 `gold/daily/rsi_metrics.json["runs"][-1]` 与 `equity/state/rsi_metrics.json["runs"][-1]` 的结构模板。
8. **推送后 GitHub Actions 因纯代码/环境问题失败，需要补丁提交才能上线**
   - 严禁重复发同班研报提交；应把**仅改 `scripts/` 或 `tests/` 的代码修复提交**推至 `main`，等待新的 `deploy-pages.yml` 全绿部署完成后，执行内置维护命令关闭班次锁：
     ```bash
     python3 scripts/edition_run.py complete-superseded \
       "<edition_id>" "<attempt_id>" "<deployed_40hex_sha>" "<reason>"
     ```
     其中 `<attempt_id>` 可从 `python3 scripts/edition_run.py status` 读取。
9. **定时无人值守改用 Codex 运行**
   - 使用项目配置的 Python 3.12 或更新版本。用 `python3 scripts/install_sidecars.py --render-prompt 0730` 输出已替换解释器、仓库路径及班次的完整提示词，交给实际运行宿主。午班与晚班分别指定 `1130`、`1800`。渲染在本机完成，不安装和启用调度。
   - 用 `python3 scripts/install_sidecars.py --status-json` 分开查看本机 Antigravity 的模板一致性、注册启用、最近定时尝试、同班次最近验真发布及其来源。其他宿主的状态需在相应宿主核查。

## 5. 冻结版本的离线回放与恢复预览

`python3 scripts/edition_shadow.py --baseline <已验证提交> --candidate WORKTREE --out <新的仓库外目录>` 在临时本地仓库用同一批研究输入构建旧版和候选版，分别运行网页严检。用具体候选提交替换 `WORKTREE` 可重复精确的版本比较。打开两份 `site/daily/*-latest.html` 逐市场检查。`replay.json` 保存期号、输入摘要、市场观测原件是否留存、候选实现摘要和构建结果。两个版本均通过构建和网页严检后才比较各市场页面。旧版若没有候选所需的同期原件，保留候选失败日志和不可比较状态。不要补入后来期号的观测。只需恢复旧版预览时省去 `--candidate`。实际恢复上线沿原维护发布流程验证提交和公开页面，班次的历史凭证继续保留。
