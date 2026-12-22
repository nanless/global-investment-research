# 发刊前核对与故障恢复

## 开班与回执

在正式发刊前运行 `python3 scripts/edition_run.py preflight <期号>` 只读检查分支、工作区和期号。手动历史研究与正式定时入口适用条件不同。先单独提交运行代码，再生成并发出内容提交。以独立提交号、部署记录和实际公开文件确认首次发布，修订稿另用修订期号。

关联工作树共享运行库。本机同一用户的独立克隆还按远端仓库标识协调运行状态。已有可信本地库可用 `python3 scripts/edition_run.py import-receipts <运行库路径>` 预览合格的已完成记录，核对仓库和期号后追加 `--apply` 导入脱敏回执。该机制不跨主机。本地完成记录不能替代线上部署凭证。保留原运行库，禁止将运行令牌提交到仓库。

采集阶段用原期号续跑未完成任务。单项重试使用 `python3 scripts/publish_site.py --refresh-research <任务名> --research-edition <期号> --retry-research`，核对新尝试和上一份原件时间。封口后修订另起新刊。数据源失联时披露失联范围、缓存日期和可核对标的，不以缺少公告推断没有事件。

## 两条发布路径

**正式日刊**沿用[操作手册](CODEX_RUNBOOK.md)的四轨顺序。显式期号的 `begin` 仅返回令牌，不自动清锁，`begin --scheduled` 返回含期号和令牌的 JSON，并尝试核对上次部署、回收符合条件的未推送旧锁。两种入口都不能跳过截点校验。先用 `edition_run.py status` 看已有记录，切勿为绕过锁另建克隆。只读预检通过后仍以实际开班取得的锁为准。

**跨日即时专题**适用于上期封口后新收到的消息。按北京时间实际资料截点标识 `YYYY-MM-DD-HHMM-cross-market`，跨零点用新日期。先按[专题操作步骤](CODEX_RUNBOOK.md#跨日即时专题)预检草稿，独立复核人绑定摘要并核查阻断项。通过 `scripts/publish_research_note.py` 一并生成 `equity/state/research_notes/<标识>.json` 与 `research/<标识>.html`，不得覆盖原版。逐条核对来源原文、交易地日期、时区、币种、单位、时点及缺数。晚于专题截点的材料留给下一次更新。保留四轨日报、黄金与权益快照、冻结证据、评分和签收原文。页面标明专题与所引用日刊各自的时间，不授予新增仓位或交易权限。下一期正式日刊仍从可核的上一期日刊覆盖新闻，不因专题刊发而缩短回溯。

### 专题草稿与复核记录

专题的[预检与写入脚本](../scripts/publish_research_note.py)读取独立 JSON 草稿。每个时刻须带时区。正文引用应指向能核对相应事实的公开 HTTPS 原文。公开资料的公布时间与项目实际知悉时间分开核对。

| 层级 | 字段与条件 |
| --- | --- |
| 草稿 | `cutoff` 不晚于当前时刻。`title`、`summary`、`invalidation` 分别给出标题、摘要和需要重评的条件。`highlights` 恰好三项，逐项填 `label`、`value`、`basis`。 |
| `desks` | `domestic`、`funds`、`us`、`gold` 四部分分别填 `title`、`lead`、`as_of`、`sources` 和 `sections`。各部分截点可不同，均不得晚于 `cutoff`。 |
| `sources` | 每部分至少有一条来源。逐条填写 `name`、`url`、`known_at`。知悉时间不得晚于该部分的 `as_of`。自 `2026-12-17-0000-cross-market`（`NOTE_CAS_REQUIRED_FROM`）起强制每条来源均为直达公开 HTTPS 原件（`published_source=True, direct=True`），且已归档至 `equity/state/event_sources/<sha[:2]>/<sha>.json.gz` 并核验 64 位小写 `sha256`、`url` 与 `received_at <= cutoff`；历史免归档稿仅限此前已刊版本。 |
| `sections` | 各节有 `title` 和非空文字数组 `paragraphs`。可选 `table` 须有 `headers` 与列数与表头一致的 `rows`。每部分在导语、段落或表格内至少用一次 Markdown 链接，链接的 URL 必须逐一出现在本部分来源中。 |

原件取证统一使用 `python3 scripts/events/fetch_event_source.py <URL> [--referer <HTTPS_ORIGIN>] [--media auto|html|text|pdf]`（`--referer` 供官方交易所接口校验来源；自动诊断 RFC 2544 Fake-IP `198.18.0.0/15` 代理污染并按确定性 gzip 写入 `equity/state/event_sources/`）。也可通过 `python3 scripts/publish_research_note.py --archive-sources <PATH>` 批量归档草稿全部来源，并用 `python3 scripts/publish_research_note.py --verify-sources [KEY]` 离线核验 CAS 一致性。脚本在 `--draft`、`--apply`、`--check` 全路径内置 fail-closed `_check_note_compliance`（调用 `compliance_firewall`，按黄金双轨 `auth=None` 与央行 `银发〔2026〕42号` 加密资产红线扫描，违规即拒绝生成）。

预检根据北京时间截点生成分钟级标识，并对规范化后的草稿计算摘要。复核文件的 `draft_sha256` 原样取预检结果。`reviewed_at` 在专题截点与当前时刻之间。`checks` 逐条写明实际核过的对象、依据和发现，`blocking` 有未结项时不写入。完成后，`--check` 重建各稿页面并逐字节核对，检查网页、签收、合规防火墙与 CAS 存档是否一一对应。相同分钟不能覆盖，修订要有新截点。

### 发布后核对与失败恢复

1. 日刊在两轨独立签收后进入 `publish`。记录内容提交号与期号，再用原令牌 `complete` 核对该提交的 Actions 部署、构建清单摘要及 Pages 实际文件。返回 2 表示部署待核，继续查看 `status`，在部署完成后用原令牌重试 `complete`。已有推送意图或回执时保留该尝试，不重复发刊或用 `fail` 清锁。
2. 专题先在 reader 与 lab 两种构建中核对首页、归档与专题正文，分别跑网站严检。面向用户委托的专题与正式日刊，在独立复核及全部严检通过后须自动执行端到端发布闭环，不在中途停问推送或发布权限：`git add`（仅纳入专题 JSON、`research/<标识>.html` 与 `equity/state/event_sources/` CAS 对象，临时草稿与复核 JSON 置仓库外或提交前删除）→ `git commit` → `git push origin main` → `gh run watch`（确认 `deploy-pages.yml` 全绿）→ 当专题比日刊权益截点更新且仍为最新专题时，在对应提交的工作树运行 `python3 scripts/publish_research_note.py --verify-live "$NOTE"`。`--verify-live` 核对线上 `assets/release.json` 的 `commit`、`site_profile`、专题及两个入口的文件摘要、链接与正文。另对照 Actions 构建日志核验清单摘要，并从首页和归档打开正文验读。新日刊或更新专题接替首页入口后，旧稿从归档及当次部署凭证核验。清单中的四轨期号仍指日刊，专题按自身路径和提交核对，不写日刊完成回执。
3. 分别报告已生成、已严检、已推送、部署成功和线上验读结果。若部署或摘要核对失败，保存提交号、失败步骤和差异文件。历史首发按各自版本的主稿和部署证明逐一判断，缺证据的版本单列，禁止借用修订稿的公开时刻。

## 72 项审计的复查索引

编号沿用 2026 年 12 月 15 日审计。下表列出每次发刊要重查的边界。每组记录核查对象、实际覆盖、失败与缺证、适用截点和复查条件。历史样本的数值仅用于回归测试。自动测试通过仍需查看当刊原件，未完成的浏览器测试、独立样本验证和恢复演练分别列为待核。

| 原编号 | 当刊复查内容 | 测试或核查入口 |
| --- | --- | --- |
| 01、15、16、17、18、48、49、71 | 在列表、筛选和详情核对风险拦截。逐股分列行情日、研究日、财报期、年度与滚动盈利、可用权重和缺失项。股息率按同期每股分派与价格计算。核对 A/H 两腿、汇率、税后利差与代理标记。 | [股票](../tests/test_stock_assessment_contract.py)、[年度现金流](../tests/test_annual_cash_flow.py) |
| 03、04、19、60 | 在三种风险偏好下扣除已有风险仓位及挂单，转债全选时也要复算合计上限。核对黄金硬暂停和实际授权、回撤窗口和样本数。 | [钱包](../tests/test_wallet_limits.py)、[黄金授权](../scripts/gir_core/gold_authorization.py) |
| 05、06、20、21、22、23、24、50、70 | 按挂牌地、代码、法律结构、管理人、份额、渠道和币种核对。申购与定投按生效规则合并。分开停复牌、一级申赎、收盘、同日正式净值、历史净值和参考价。按未舍入溢价核边界，结构风险独立拦截，未知总费退出确定性排名。 | [基金](../tests/test_etf_execution_consistency.py) |
| 07、08、09、10、11、25 | 比较网页及 Python 结果。覆盖合同费率、持有期边界、保险保证现价缺失、部分与全部还贷、跨档扣除、税收身份及可抵免额。申报与实缴分开。 | [渠道](../tests/test_channel_calculator_boundaries.py) |
| 27、28、29、30、66、67、68、69 | 核对黄金合约与实物清单、两轨额度与分批比例、双截点、纽约日收与利率窗口、回购条款和图中数字。缺数留空，周均线结论须能重算。原结案保留，勘误另附可知时刻。 | [黄金](../tests/test_gold_execution_receipts.py)、[记分卡](../gold/daily/SCORECARD.md) |
| 12、32、33、34、35、36、37 | 逐轨读取六轨证据，分别列实审、晋升和可执行额度。跨时区按绝对时刻验收，成熟配对样本与损失序列一致。核未知市场成本、改写文字、逐条件反转和追加未来数据对历史结果的影响。 | [晋升](../tests/test_p2_regime_axes_and_promotion_gate.py)、[风险锥](../scripts/models_v2/risk_cones.py)、[公开规则](../scripts/public_rule_audit.py) |
| 38、39、40、41、42、51、52 | 核对分轨时钟、新闻回溯、原件及九个非美基准。利差两端取共同观察日，汇率按对应时刻配对。晚到行情不得改变旧判断。未复权代理收盘、官方收盘与市场阶段分列。 | [新闻](../tests/test_edition_news_review.py)、[利率曲线](../scripts/gir_core/treasury_curve.py)、[行情](../tests/test_kline_fetcher.py) |
| 02、14、43、44、53、54、55、56、62、63、72 | 核对七项宏观观察、缺值状态、观察基准与可买工具、自选跨页一致性、导入失败及清空后刷新、无图页报价、隐藏图加载、离线路径、试算入口、窄屏及键盘。 | [读者交互](../tests/test_reader_interactions.py) |
| 13、26、31、46、47、58、59、61、64 | 核对共享锁、预检、修订版回放、首发时间资格、两轨独立异议、缓存年龄与当期失联。热修路径覆盖中文、改名及删除。测试使用固定日期样本，允许模型未晋升。 | [运行恢复](../tests/test_operational_recovery.py)、[审稿](../tests/test_review_evidence.py)、[兑现](../scripts/published_equity_accuracy.py)、[回放](../scripts/freeze_research_inputs.py) |
| 45、57、65 | 检查混合原件、压缩前摘要、旧格式清单和实际覆盖数。空清单单列。先在隔离副本恢复依赖，再评估回收。 | [归档](../scripts/offload_to_archive_branch.py)、[行情原件](../tests/test_equity_stock_accuracy.py) |

## 读者数据验收

- 账户上限先扣已有仓位与未成交委托。黄金仅按双轨授权取数。股票、转债和多元预算按最保守的组合核对，不能用同一份额度多次配置。空值、非有限数、负数、过期和真正的零分别测试。
- 核对列表、筛选、详情、自选、走势图、钱包和复制内容。观察基准、研究分数和可执行产品分别检验。收益与费用按币种、合同期间、税前税后、分派口径及真实日历对齐。
- 在装有 Playwright、Chromium 和 WebKit 的机器上运行 `GIR_READER_PREVIEW="$PWD/_site" python3 -m unittest -v tests.test_reader_interactions`。按输出记录跳过项。另核对停服后未缓存路径的离线说明、320 像素整页宽度、键盘访问宽表和读屏体验。
- 记分卡按原文兑现与时间凭证分别统计。公开前记录目标、时窗、原句、单位、阈值和条件，缺值单列。历史更正另附依据。黄金新结案的依据栏须保留带时区的可知时刻。

## 归档

混合原件按外层摘要核验，内层按实际格式读取。历史大对象卸载至孤儿分支 `archive/editions`，通过纯 git plumbing 操作而不触碰当前工作树与索引：先用 `python3 scripts/offload_to_archive_branch.py --dry-run` 审计候选并生成计划，用 `--apply` 将历史快照与封存写入 `archive/editions`，用 `--verify-only` 复核归档清单与覆盖数；在独立推送 `archive/editions` 并于隔离副本完成旧刊、测试夹具与公开引用的恢复验证后，方可运行 `--apply --prune --manifest <PATH>` 按清单逐字节 SHA-256 一致性校验执行物理清理。仅本地存在的归档、未知类型或尚有引用的原件不得视作可安全删除。

## 新闻收件及按刊回放

同一刊中，黄金和权益可有不同截点。每条 `policy_calendar.policy_briefs[]` 分开记录官方公布日期与时间、项目首次实收 `received_at`、较晚才获知的 `known_at` 和实际核验时刻 `verified_at`。后三项用带时区的 ISO 时间，只填能证明的时刻。展示采用各时钟的最晚值。如果只有发布时间而缺项目时钟，简报只能从政策日历本身的截点开始展示。发布后独立复核的时间记在审稿回执的 `checked_at`，不要改写首次实收时间。

可合法留存的原件按现有 `policy_calendar.event_materials` 提交。每条简报的 `receipt_sha256` 对应 `news_materials.encode_material` 返回路径的文件名主干，`source_sha256` 为原件字节摘要，`byte_length` 为原件长度。主链接、原件摘要、字节数及实收时刻均须与回执相符。不附原件时仍可成对提供原件摘要与字节数，但无法据此验证完整正文。可选的 `event_claims` 只有在原件回执及时且原文核对通过时才具备方向资格。缺实收证明的正文最多用于波动观察，晚到原件拒绝通过。

已部署主稿及其部署回执共同确定上一次实际发布截点。采集和审查均向前覆盖到该时刻，跳刊和修订稿也要遵守。按盲审候选的 `news_search_floor_cst` 核对 14 个主题的实际覆盖范围，并查看 `news_previous_publication`。若部署回执尚未补齐，先核对实际可证明的上一次刊发，披露仍未覆盖的时段。`complete_queries` 是完整查询数，返回 0 条、取数失败、未查完和查到标题须分开统计。九个非美基准参与自动异动核查。周末仍应检查最近完成的交易日。

封口时保存当期模型输入清单，后续核验沿用当时的清单和摘要。历史回放按期号及修订号精确选择。以下是只读查询例子。

```bash
python3 scripts/freeze_research_inputs.py --replay --edition 2026-12-14_1800 --known-at '2026-12-15T19:10:00+08:00'
python3 scripts/us_factor_replay.py --edition 2026-12-14_1800 --known-at '2026-12-15T19:10:00+08:00'
```

回放分别列出模型与市场观察是否可用。任一缺档时首个命令返回非零状态，不会借用前一期替代。模型可用表示在查询时刻之前已经归档。经济截点见 `as_of_cst`，整组收件时间见 `captured_at`，晚于经济截点的文件见 `post_cutoff_inputs`。能复核文件摘要并不能证明其中每一行都在经济截点前可知。原始封口未绑定模型清单的历史刊，`bound_to_seal` 显示为假。

## 补证、复用与压缩

- `scripts/public_rule_audit.py --edition <期号> --known-at <含时区的时刻>` 只读核对公开原句、首次发布和登记资格。没有持仓、成本和首发后可成交价格的留存，不展示策略净收益。`--observe-current` 仅输出当下诊断，不能当成历史首发凭证。
- 年度自由现金流证据为可选补充，具体字段见 `scripts/gir_core/annual_cash_flow.py`。年度经营现金净流入减当年现金资本开支，按同币种、同一普通股类别及未复权价格计算。季报、跨财年或未经核实的股数不能替代年报分母。原件缺数时仍然留空。
- 当权益审查与黄金审查确实复用同一候选的来源包时，权益复盘补丁使用 `reuse_gold_source_evidence: true`。先验签，再保存对黄金签收记录的摘要引用。两轨保留各自核算、发现、异议及待补事项。历史双份签收按原始字节保留。
- 新增个股行情档案按未压缩原件的摘要寻址，再采用确定性压缩。已有的未压缩对象继续读取，禁止仅因格式不同重写旧档。
- **声明式勘误注册表**：所有历史读者视图勘误与盘后补证清单统一声明于 `equity/state/corrections/*.json`，逐条绑定磁盘原件的 `target_source_sha256` 与清单校验和；离线核验运行 `python3 -m scripts.gir_core.correction_registry --verify`，并由 `lint_site.py` 在站点构建后强制门控。
- **无损 RSI 账本压缩**：`gold/daily/rsi_metrics.json` 与 `equity/state/rsi_metrics.json` 经 `python3 scripts/compact_rsi_metrics.py --verify` 校对无损压缩与跨轨去重（保留近 5 刊内联，历史大块证据分片归档至 `equity/state/review_receipts/<sha[:2]>/<sha>.json.gz`，按原 JSON 字节 SHA-256 逐条可还原）。
