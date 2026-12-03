"""Publish dated research notes and link the nine original pre-schedule documents."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from html import escape, unescape
from pathlib import Path
from urllib.parse import quote

if __package__:
    from .reader_edition_language import clean_reader_html
else:
    from reader_edition_language import clean_reader_html

MIDDAY_SNAPSHOT = Path("research/snapshots/2026-12-01-midday")

# Archive these exact early-format documents at a revision containing all nine.
# Other daily records are published by the regular edition renderer.
LEGACY_REVISION = "50a16297372306ae014045f35064a98c77e10ab6"
LEGACY_SOURCE = [
    "gold/daily/archive_v6/2026-11-23_黄金每日深度研报.md",
    *(
        f"equity/daily/archive/2026-11/{day}_{slot}_{market}{revision}.md"
        for day, slot, revision in (
            ("2026-11-23", "1530", ""),
            ("2026-11-23", "1630", ""),
            ("2026-11-23", "1630", "_r2"),
            ("2026-11-24", "1630", ""),
        )
        for market in ("a_share", "us_stock")
    ),
]


def publish_midday_snapshot(root: Path, site: Path) -> str:
    """Copy the dated portal and verify its frozen files against their inventory."""
    source = root / MIDDAY_SNAPSHOT
    if not source.is_dir():
        return ""
    manifest = (source / "snapshot.json").read_bytes()
    files = json.loads(manifest)["files"]
    actual = {
        file.relative_to(source).as_posix(): file
        for file in source.rglob("*") if file.is_file() and file != source / "snapshot.json"
    }
    if set(actual) != set(files) or not {"index.html", "scorecard.html"} <= set(actual):
        raise ValueError("12 月 1 日午报站点文件与清单不一致")

    destination = site / MIDDAY_SNAPSHOT
    for name, source_file in actual.items():
        contents = source_file.read_bytes()
        if source_file.is_symlink() or sha256(contents).hexdigest() != files[name]:
            raise ValueError(f"12 月 1 日午报站点文件摘要不一致：{name}")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(contents)
    (destination / "snapshot.json").write_bytes(manifest)

    url = MIDDAY_SNAPSHOT.as_posix()
    return (
        '<aside class="callout" aria-label="12 月 1 日午报补发">'
        '<strong>12 月 1 日午报已补发</strong>'
        '<p>打开当班完整站点，查看黄金、A 股、港股、美股研报及对应的市场看板、'
        'K 线、ETF 和渠道。黄金资料截至 15:05，权益正文截至 15:08（北京时间）。'
        '这次按历史快照公开，原定午刊有 18 项发布步骤缺回执。</p>'
        f'<a class="btn btn-primary" href="{url}/index.html" '
        f'data-snapshot-sha256="{sha256(manifest).hexdigest()}">打开 12 月 1 日午报完整站点</a> '
        f'<a class="btn" href="{url}/scorecard.html#edition-coverage">查看当班资料覆盖</a>'
        '</aside>'
    )


def publish(root: Path, site: Path) -> tuple[str, int]:
    folder = site / "research"
    folder.mkdir(exist_ok=True)
    notes = []
    for source in sorted((root / "research").glob("*.html"), reverse=True):
        content = source.read_bytes()
        match = re.search(r"<title>(.*?)</title>", content.decode("utf-8"), re.I | re.S)
        if not match or not re.match(r"^\d{4}-\d{2}-\d{2}-", source.name):
            raise ValueError(f"专项研究缺少日期或标题 {source.name}")
        label = escape(unescape(match[1].strip()))
        notes.append(
            f'<li>{source.name[:10]} · <a href="research/{quote(source.name)}">{label}</a></li>'
        )
        (folder / source.name).write_text(clean_reader_html(content.decode("utf-8")), encoding="utf-8")
    legacy = []
    for rel in LEGACY_SOURCE:
        p = root / rel
        heading = re.search(r"^# (.+)$", p.read_text(encoding="utf-8"), re.M)
        if not heading:
            raise ValueError(f"早期原稿缺少标题 {p.name}")
        ref = f"https://github.com/nanless/global-investment-research/blob/{LEGACY_REVISION}/{quote(rel)}"
        legacy.append(
            f'<li>{escape(p.stem.split("_")[0])} · <a href="{ref}">{escape(heading[1])}</a></li>'
        )
    return (
        '<section class="factor-section" id="research-archive"><h2>专项研究与复核记录</h2>'
        "<p>每份材料使用当时可取得的资料。最近的实测和到期结果见"
        '<a href="equity-accuracy.html">股市判断检验</a>和<a href="non-equity-research.html">非股票研究</a>。</p>'
        "<ul>" + "".join(notes) + "</ul></section>"
        '<details class="factor-section" id="early-reports"><summary>早期格式的原始报告（9 份）</summary>'
        "<p>这些原稿早于现行三班次格式。链接打开存档版本，文内的时间和判断属于原报告。</p>"
        "<ul>" + "".join(legacy) + "</ul></details>",
        len(notes),
    )


def edition_followups(root: Path, day: str, market: str, slot: str) -> str:
    notes = []
    for source in sorted((root / "research").glob(f"{day}-{market}-{slot}-*.html")):
        title = re.search(r"<title>(.*?)</title>", source.read_text(encoding="utf-8"), re.I | re.S)
        if title:
            notes.append(f'<li><a href="../research/{quote(source.name)}">{escape(unescape(title[1]))}</a></li>')
    return (
        '<aside class="callout"><strong>后续核查</strong><ul>' + "".join(notes) + "</ul></aside>"
        if notes else ""
    )
