# 2026 年 12 月 1 日午班源材料

本目录在 `main` 分支仅保留说明与完整校验清单 [`manifest.json`](./manifest.json)（记录 49 个原有文件的新版本和 116 个新文件及其逐文件 SHA-256，约 37 KB）。全部 167 份原始源材料（29.48 MiB，原目录结构与文件字节完整未改）已无损归档至独立孤儿分支 `archive/editions`（tree `b229d4ac79a3c31f98b7758241360476cf649858`），完整原件同样保存在主线历史提交下；完整克隆后可在仓库根目录执行：

```bash
out=$(mktemp -d)
git archive 1decaa1:research/source-archive/2026-12-01_1130 | tar -xf - -C "$out"
git rev-parse 1decaa1:research/source-archive/2026-12-01_1130
# 预期树摘要 b229d4ac79a3c31f98b7758241360476cf649858
```

采集回执中 19 项成功、2 项失败，另有 18 项定时回执缺失。文件中的时点按原记录保留。冻结、封稿和后续复算各用其实际完成时间。公开的午班整站按历史快照补发。

[午班完整站点](https://nanless.github.io/global-investment-research/research/snapshots/2026-12-01-midday/index.html)
