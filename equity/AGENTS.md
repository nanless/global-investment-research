# 权益与多元渠道工作区代理入口（`global-investment-research/equity/AGENTS.md`）

> **跨 Agent（含 OpenAI Codex / Claude Code / Antigravity）统一入口**：本目录的永久权益写作与交付宪法冻结在同级文件 **[`GEMINI.md`](GEMINI.md)**（保留历史文件名以兼容既有测试与自动化脚本）。本文件作为标准 `AGENTS.md` 自动发现入口，与 `GEMINI.md` 保持单源指向，不重复抄写易漂移条款。

---

## 1. 必读契约顺序（进入 `equity/` 时按序加载）

1. 顶层单仓库编排宪章：[`../AGENTS.md`](../AGENTS.md)（三班次 `07:30 / 11:30 / 18:00` CST、三层门户架构、12 大渠道 MECE 目录、多指数优先级与 480+ K 线管线）与跨平台实操速查手册 [`../docs/CODEX_RUNBOOK.md`](../docs/CODEX_RUNBOOK.md)
2. 本工作区永久宪法：[`GEMINI.md`](GEMINI.md)（黄金 SSOT 只读校验、QDII 五大制度铁律、税费与禁列代码红线、原子补丁写盘规则）
3. 排版与 7 维研究详规：[`DAILY_REPORT_SPEC.md`](DAILY_REPORT_SPEC.md)（7 维大盘、4 篇主刊/守望刊结构、21 张矢量图、旗舰手册 5 条更新触发线）
4. 活体避坑手册：[`state/RSI_PLAYBOOK.md`](state/RSI_PLAYBOOK.md) 与 `state/rsi_metrics.json` 最近 5 条记录
5. 工作区技能（如所用 Agent 未自动加载 `.agents/skills/`，请手动读取）：
   - [`../.agents/skills/equity-research-editorial-qa/SKILL.md`](../.agents/skills/equity-research-editorial-qa/SKILL.md)
   - [`../.agents/skills/equity-report-publishing/SKILL.md`](../.agents/skills/equity-report-publishing/SKILL.md)
   - [`../.agents/skills/clear-technical-writing/SKILL.md`](../.agents/skills/clear-technical-writing/SKILL.md)

---

## 2. 不可违背的硬性不变式（高发踩坑速查）

- **唯一真相源（SSOT）**：所有实时价格、利率、限额、溢价率与比例均以 `../gold/data_snapshot.json` 与 `state/*.json` 为准，严禁在规则/文档/脚本中硬编码实时行情数字。
- **跨项目黄金红灯互斥锁**：黄金为红灯停（`new_buy_allowed == false`）时，全站正文、JSON、K 线诊断条、钱包试算器及全部 13 只黄金类 ETF（双向绑定 `asset_class == "gold" <=> gold_locked=True`）与涉金矿股严禁输出任何新增买金指令或标绿。
- **合规防火墙与受限代码**：
  - 依据央行 `银发〔2026〕42号`，比特币/加密仅作 Layer 1 只读流动性温度计，配置严格为 `0%`，禁止交易导流；
  - 严禁列入已退市恒生银行 `00011.HK`（注意 `00011.01–.13` 为恒生行业指数代码，不冲突）；停申 `968118`、派息警示 `968001`、美股信托遗产税警示 `02840.HK`、2026-08-07 LOF 拟议退市警示 `164824`/`161226` 均须在 ±40 字内明示风险；
  - 可转债 ETF 年费严守 `511380`（0.20%/年）vs `511180`（0.30%/年）；港股红筹股息税严禁笼统写“一律 28%”，须按发行人派息公告、登记方式与持有渠道分别核验；
  - `CHART_A2` 期指贴水 `ann_disc` 正数代表年化贴水（折价）、负数代表升水，严禁贴水填负号；
  - 危机熔断 `crisis_correlation_brake.usdjpy_3d_change_pct` 若提供 `usdjpy_3d_evidence`，必须与 `100 × (end.price − start.price) ÷ start.price` 保持全精度一致，否则门户卡片自动退回“三日变动待核”。
- **工具无关原则**：文档中的 `write_file` / `edit_file` / `search_web` / `invoke_subagent` 分别映射为当前 Agent 自身的写文件、局部修改、联网检索与子代理能力；所有大库更新一律通过 `scripts/patch_state_dbs.py` 原子执行，禁止直接手工整文件重写超大 JSON。

---

## 3. 本工作区标准命令行工具链（全部零第三方依赖 Python）

```bash
# 1. 查询当班刊型计划（0730 / 1130 / 1800）
python3 equity/lint_equity.py --plan YYYY-MM-DD_1130

# 2. 只读查库（避免整文件读入撑爆上下文）
python3 scripts/patch_state_dbs.py --inspect channels
python3 scripts/patch_state_dbs.py --inspect etf:513100
python3 scripts/patch_state_dbs.py --inspect stock:a-share:600519
python3 scripts/patch_state_dbs.py --inspect policy-calendar
python3 scripts/patch_state_dbs.py --inspect review-candidate

# 3. 原子合并三库与政策日历 / 无损头插审计账本 / 无损追加 RSI
python3 scripts/patch_state_dbs.py --apply
python3 scripts/patch_state_dbs.py --prepend-equity-audit
python3 scripts/patch_state_dbs.py --append-equity-rsi

# 4. 权益独立全门禁严格校验（必须 0 errors, 0 warnings）
python3 equity/lint_equity.py --strict
```
