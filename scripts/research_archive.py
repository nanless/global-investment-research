"""Publish dated research notes and link the nine original pre-schedule documents."""

from __future__ import annotations

import json
import re
from datetime import datetime
from hashlib import sha256
from html import escape, unescape
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

if __package__:
    from .reader_edition_language import clean_reader_html
else:
    from reader_edition_language import clean_reader_html

MIDDAY_SNAPSHOT = Path("research/snapshots/2026-12-01-midday")
CST = ZoneInfo("Asia/Shanghai")
MARKET_NAMES = {"gold": "黄金", "a-share": "A 股", "hk-stock": "港股", "us-stock": "美股", "non-equity": "跨市场与投资渠道"}
MARKET_UPDATE = re.compile(r'<meta name="gir-market-update" content="([^"]+)"\s*/?>')
DESCRIPTION = re.compile(r'<meta name="description" content="([^"]+)"\s*/?>')
AFTERNOON_REVIEW = re.compile(r"(\d{4}-\d{2}-\d{2})-afternoon-(gold|a-share|hk-stock|us-stock|non-equity)\.html")
REVIEWED_MARKET_UPDATES_FROM = datetime(2026, 12, 4, 12, tzinfo=CST)
FLAGSHIP_REVIEW = {
    "a-share": "政策表述、正式生效、公司资本支出和现金流分别核对。大盘与行业按成分和权重，公司估值按可比较的经营与资本结构更新。盘后公告的价格反应从下一场常规交易检查。",
    "hk-stock": "区分港股现金收盘、夜盘和境外挂牌。创新药等公司分查研究进展、审批、各地权益和回款。宽基或行业的价格与公司反应按同一会话比较。",
    "us-stock": "收入、营业利润、经营现金流和全年指引各自核对。价格按盘前、常规、盘后和隔夜分别记录。证词、正式监管决定和许可证分别对应风险、制度状态和经营条件。",
    "gold": "对齐现货、期货、国内料价和人民币汇率的报价时刻，再核对美元、实际利率和风险资产。盘中报价衡量冲击，长期配置比较对齐价格口径。",
}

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


def _market_update(text):
    match = MARKET_UPDATE.search(text)
    if match is None:
        return None
    market, stamp = match[1].split(" ", 1)
    instant = datetime.fromisoformat(stamp)
    description = DESCRIPTION.search(text)
    if market not in MARKET_NAMES or instant.utcoffset() is None or not description:
        raise ValueError("市场复核缺少明确市场、时间或摘要")
    return market, instant.astimezone(CST), unescape(description[1])


def _reviewed_report(root, path):
    content = path.read_bytes()
    text = content.decode("utf-8")
    match = AFTERNOON_REVIEW.fullmatch(path.name)
    update = _market_update(text)
    if match or (update and update[1] >= REVIEWED_MARKET_UPDATES_FROM):
        if not update:
            raise ValueError(f"下午研究缺少市场和实收日期 {path.name}")
        market, instant, _ = update
        day = instant.date().isoformat()
        if match and match.groups() != (day, market):
            raise ValueError(f"下午研究的市场和日期与地址不符 {path.name}")
        review = root / "research" / "report_reviews" / f"{day}.json"
        if not review.is_file():
            raise ValueError(f"下午研究缺少独立复核凭证 {path.name}")
        record = json.loads(review.read_bytes())
        if (instant.isoformat() != record.get("research_cutoff")
                or sha256(content).hexdigest() != record.get("reviewed_pages", {}).get(path.name)):
            raise ValueError(f"下午研究的市场、时点或正文与复核凭证不符 {path.name}")
    return text


def latest_market_updates(root, cutoffs, *, now=None):
    now = datetime.now(CST) if now is None else now
    updates = {}
    for page in sorted((root / "research").glob("*.html")):
        text = _reviewed_report(root, page)
        record = _market_update(text)
        if record is None:
            continue
        market, instant, description = record
        if instant > now:
            raise ValueError(f"市场复核时间晚于当前时钟：{page.name}")
        cutoff = cutoffs.get(market)
        if cutoff and datetime.fromisoformat(cutoff) >= instant:
            continue
        if market not in updates or instant > updates[market][0]:
            updates[market] = instant, page.name, description
    return updates


def render_market_updates(updates, *, base_prefix="", market=None):
    rows = []
    for key, label in MARKET_NAMES.items():
        if key not in updates or (market and market != key):
            continue
        stamp, page, description = updates[key]
        href = f"{base_prefix}research/{quote(page)}"
        when = stamp.strftime("%m 月 %d 日 %H:%M")
        rows.append(f'<li><a href="{href}">{label} · {when} 核查</a>。{escape(description)}</li>')
    if not rows:
        return ""
    return ('<aside class="callout" aria-label="最新的市场核查"><strong>最新核查 · 北京时间</strong>'
            '<ul>' + "".join(rows) + '</ul></aside>')


def flagship_review_html(updates, market):
    methods = FLAGSHIP_REVIEW[market]
    return (render_market_updates(updates, base_prefix="../", market=market)
            + '<aside class="callout"><strong>评估方法与资料时点</strong>'
            f'<p>{escape(methods)}手册的历史情景按各自注明的日期阅读。</p></aside>')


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
        text = _reviewed_report(root, source)
        match = re.search(r"<title>(.*?)</title>", text, re.I | re.S)
        if not match or not re.match(r"^\d{4}-\d{2}-\d{2}-", source.name):
            raise ValueError(f"专项研究缺少日期或标题 {source.name}")
        label = escape(unescape(match[1].strip()))
        record = _market_update(text)
        date_label = record[1].date().isoformat() if record else source.name[:10]
        notes.append(
            f'<li>{date_label} · <a href="research/{quote(source.name)}">{label}</a></li>'
        )
        (folder / source.name).write_text(clean_reader_html(text), encoding="utf-8")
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
