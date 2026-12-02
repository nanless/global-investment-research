# 2026 年 12 月 2 日晚刊原始基线

基线固定于提交 `4be307669227df9aa51eccd3824838b6f0ad988f`。源稿由 Git 原始对象恢复。原网页取自 GitHub Pages 上传的部署包，其中包含 195 个文件。部署成功时间为北京时间 19:56:05。[原始工作流](https://github.com/nanless/global-investment-research/actions/runs/46874957161) · [部署回执](https://api.github.com/repos/nanless/global-investment-research/deployments/8225175983/statuses/23700253400)

完整克隆仓库，并准备原版 `official-pages.zip`。已留存的离线审查包内含该文件及可恢复到原提交的 `source.bundle`。在 GitHub 保留期内也可取回上传包。需要有权读取该公开项目 Actions 工件的 GitHub 登录。

```bash
gh api repos/nanless/global-investment-research/actions/artifacts/15600601729/zip > official-pages.zip
python3 scripts/verify_research_baseline.py --artifact official-pages.zip --replay
```

脚本从 Git 对象逐字校验当班研究哈希表的 174 个文件、独立快照、K 线、原稿和历史子树。在临时克隆检出原提交，再复算六标的五日和二十日共十二组模型、基准及样本数。旧算法按原样重放，历史评分的偏差仍留在旧基线内。SHA-256 校验还覆盖 17 份有校订的首发原稿、38 条人工记分记录和官网原 ZIP 全部文件。固定研究和滚动台账的统计口径分别列在记分卡上。

- `baseline.json` 列出源对象、页面指纹、模型比较值、分母及五个历史样本。包括实际迟发、香港交易所当日行情日报尚未挂网、前日净值、公告接口拒绝访问、历史截点后才公布的上市公司文件。
- `first-publications.json` 按当时提交中的原稿或记分卡原句绑定部署。首次公开时间仅涉及本库成功的 Pages 渠道。
- `gold-outcomes.json` 将 16 条已判定黄金记录按终值日、市场和判定目标归组。各行原字节摘要与基线文件一致。组间可能相关。
- 12 月 1 日历史整站的 56 个子资源及清单包含在原部署包。该日 167 件源材料可从主线历史的同一树恢复。[恢复步骤](../../source-archive/2026-12-01_1130/README.md)
