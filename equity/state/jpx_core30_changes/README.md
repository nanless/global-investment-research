# 日本 TOPIX Core30 年度样本调整

JPX 于 2025 年和 2026 年的 10 月 7 日分别发布年度调整。附件第一页的 Core30 表列明，2025 年 10 月 31 日生效的变更有一只调入、一只调出；2026 年 10 月 30 日生效的变更有四只调入、五只调出。两年合计十一项变更。其他 TOPIX 规模系列、宽基 TOPIX 的历史权重、年度调整以外的临时变更不在此次覆盖范围。

`reviews.json` 记录两个官方公告、两个附件的 URL、实际收件时刻、字节数和 SHA-256，还记录进出清单的独立摘要。JPX 保留指数的相关传播权，仓库保存核查结果和原件指针。原始 HTML、PDF 及具体证券代码可用本地研究入口核对。公开资料的用途见 [JPX 网站与指数使用条款](https://www.jpx.co.jp/english/term-of-use/)。

公告只给日本当地的发布日期。以公开日期回放时，在东京该日结束后纳入公告，并按生效交易日 09:00 开市切换显示状态。使用 `--archive-known` 可限制为项目当时已经实际取得的资料。本批材料于 2026 年 12 月 2 日回填。

以下命令在仓库根目录运行。`verify-manifest` 无需联网，也不需要 PDF 解析库。首次在另一台机器上独立验真时，用已装 PyMuPDF 的 Python 执行 `capture` 下载官方原件到本机专用缓存，然后执行 `verify`。若官页已经更改字节，程序保留旧凭证，新字节单独登记。缺少旧原件时只能用此前保留的同摘要副本复核旧版。

```bash
python3 -m scripts.providers.jpx_core30_history verify-manifest
python3 -m scripts.providers.jpx_core30_history capture
python3 -m scripts.providers.jpx_core30_history verify
python3 -m scripts.providers.jpx_core30_history show --as-of 2026-10-30T09:00:00+09:00 --show-codes
```

默认本地缓存为 `~/.cache/global-investment-research/jpx-core30`，可通过 `--cache-dir` 指定已有的私有目录。年度更换原件可从 [JPX 2025 年公告](https://www.jpx.co.jp/english/news/6030/20251007-01.html) 和 [JPX 2026 年公告](https://www.jpx.co.jp/english/news/6030/20261007-01.html) 查找。
