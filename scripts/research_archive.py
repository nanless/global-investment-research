"""Publish dated research notes and link the nine original pre-schedule documents."""

from __future__ import annotations

import re
from html import escape, unescape
from pathlib import Path
from urllib.parse import quote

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
        (folder / source.name).write_bytes(content)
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
