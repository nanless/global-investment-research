# 多 Agent / OpenAI Codex 接手与发刊实操手册（`docs/CODEX_RUNBOOK.md`）

> 面向 **OpenAI Codex**、Claude Code 及非 Antigravity 宿主。制度口径见 [`../AGENTS.md`](../AGENTS.md)、[`../gold/AGENTS.md`](../gold/AGENTS.md)、[`../equity/AGENTS.md`](../equity/AGENTS.md) 与 [`../equity/GEMINI.md`](../equity/GEMINI.md)。

## 1. 冷启动与环境边界
- Codex 在 `~/.codex/config.toml` 设 `project_doc_max_bytes = 65536`。先读上述规范和技能。Python 3.12+，CI 固定 PyMuPDF 并验散列；前端需 Node.js，浏览器测试见[验收手册](EDITION_INTEGRITY.md)。
- 发布前确认 `gh auth status`、推送权限与网络。代码和规则单独提交；日刊账本与大库经 `scripts/patch_state_dbs.py` 写入，守 57 项授权边界。

## 2. 本地研发验收
```bash
python3 -m unittest discover -s tests
python3 scripts/install_sidecars.py --dry-run
python3 scripts/publish_research_note.py --check
python3 -m scripts.gir_core.correction_registry --verify
python3 scripts/compact_rsi_metrics.py --verify
python3 scripts/shard_tests.py --verify-partition --total 4 --manifest tests/test_timings.json
node --check scripts/web_assets/app.js && node --check scripts/web_assets/kline.js
python3 scripts/edition_research.py --check-current
python3 scripts/equity_challenger_trials.py check-all
python3 scripts/publish_site.py --check-manuscripts
python3 scripts/build_site.py --out _site --profile reader
python3 scripts/pages_release.py --site _site --profile reader --commit "$(git rev-parse HEAD)"
python3 scripts/lint_site.py _site --profile reader --strict
python3 scripts/build_site.py --out _site_lab --profile lab && python3 scripts/lint_site.py _site_lab --profile lab --strict
```

## 跨日即时专题

根目录按北京时间截点命名 `YYYY-MM-DD-HHMM-cross-market`，备独立 JSON（`DRAFT`、`NOTE`，见[草稿规则](EDITION_INTEGRITY.md#专题草稿与复核记录)）。自 `2026-12-17-0000-cross-market`（`NOTE_CAS_REQUIRED_FROM`）起全源须归档 `equity/state/event_sources/` CAS（`fetch_event_source.py [--referer ...]` 含 Fake-IP `198.18/15` 诊断，配 `--archive-sources`/`--verify-sources`），内置 `compliance_firewall`。预检后交独立审稿填 `REVIEW`（`draft_sha256`、`reviewed_at`、`checks`、空 `blocking`），改稿重检。

```bash
python3 scripts/publish_research_note.py --archive-sources "$DRAFT"
python3 scripts/publish_research_note.py --draft "$DRAFT"
# 独立复核后继续
python3 scripts/publish_research_note.py --draft "$DRAFT" --review "$REVIEW" --apply
python3 scripts/publish_research_note.py --check && python3 scripts/publish_research_note.py --verify-sources "$NOTE"
```

复跑第 2 节双构建严检，留旧专题与四轨签收。交互任务通过复核与严检后自动闭环，不中途停问权限：`git add`（仅专题 JSON/HTML 与 `event_sources/` CAS，临时草稿/复核置仓外或删）→ `git commit` → `git push origin main` → `gh run watch` → `--verify-live "$NOTE"`。

## 3. 单班发刊严格顺序（状态机与哈希锁硬约束）
以下为显式期号示例。替换日期并令 `GOLD_DAILY` 指向本版黄金稿（如修订稿文件名以 `_r2.md` 结尾）。依次执行，任一步失败先停下核查。研究阶段退出 75 时原命令续跑。启动不限挂钟，截点仍在档期 `[-5m,+6h]`，黄金不晚于权益，间隔不超过 6 小时。

```bash
EDITION="YYYY-MM-DD_1800"
python3 scripts/edition_run.py preflight "$EDITION"
TOKEN=$(python3 scripts/edition_run.py begin "$EDITION")
python3 equity/lint_equity.py --plan "$EDITION"
python3 scripts/publish_site.py --refresh-research collect --research-edition "$EDITION"  # 之后完成 10 路调研与独立红队核查
python3 scripts/edition_run.py advance "$TOKEN" gold
# 写黄金快照、稿件和记分卡，跨月先归档
python3 scripts/patch_state_dbs.py --prepend-gold-ledgers
python3 gold/lint_readability.py --strict "${GOLD_DAILY:?请指定本版黄金稿}"
python3 scripts/edition_run.py advance "$TOKEN" equity
# 核黄金快照，写权益数据、三市稿件和补丁，月初处理滚存
python3 scripts/patch_state_dbs.py --prepend-equity-audit && python3 scripts/patch_state_dbs.py --apply
python3 equity/lint_equity.py --strict
python3 scripts/publish_site.py --refresh-research edition --research-edition "$EDITION"
python3 scripts/fetch_kline_data.py --scope all
python3 scripts/build_site.py --out _site --profile reader && python3 scripts/lint_site.py _site --profile reader --strict
python3 scripts/publish_site.py --refresh-research close --research-edition "$EDITION"   # stock-study -> stock-challenger -> challenger-trials
python3 scripts/publish_site.py --refresh-research verify --research-edition "$EDITION"
python3 scripts/patch_state_dbs.py --inspect review-candidate                            # 无 --edition-id，独立盲审后再写两份补丁
python3 scripts/patch_state_dbs.py --append-gold-rsi && python3 scripts/patch_state_dbs.py --append-equity-rsi
python3 scripts/edition_run.py advance "$TOKEN" publish
python3 scripts/publish_site.py --edition-token "$TOKEN"
python3 scripts/edition_run.py complete "$TOKEN"
```

## 4. 高频排障与离线回放
1. 封口后改稿使用下一修订号，保留原 `evidence.json`。核对[新闻回溯与分轨时钟](EDITION_NEWS_REVIEW.md)。
2. **Gate S7 K 线早于截点**：定稿 `market_state.json["as_of_cst"]` → `fetch_kline_data.py --scope all` → 预检 S1–S7 → `close`。
3. **Gate S3/S4 与 `report_meta`**：日报「核心判断」纯白话无反引号/加粗；月初滚存同步三份 `equity/report_meta_{a_share,hk_stock,us_stock}.json` 的 `period_slug`/`version`/`page_footer`/`benchmark_time`/`chart_live.as_of_full`（无 `edition_id`/`as_of_cst`）。
4. 中证指数保留 `market_accuracy_audit.py` 的 `shift_days=(0,1,2,3)`。CI 4 分片（`shard_tests.py` + `tests/test_timings.json`）共享双预构建站（`GIR_TEST_SITE_DIR`=`lab`、`GIR_TEST_READER_SITE_DIR`=`reader`），另有夜间 `.github/workflows/playwright-reader-nightly.yml` 与 `archive/editions`（`offload_to_archive_branch.py`）。
5. `complete` 返回 2 时按[部署恢复流程](EDITION_INTEGRITY.md)重试。仅维护者在证明后续热修提交已上线后使用 `complete-superseded`。
6. **回放**：`edition_research.py --check-archived <EDITION>` 验 CAS；`edition_shadow.py --baseline <sha> --candidate WORKTREE --out <外部目录>` 对比冻结版。
