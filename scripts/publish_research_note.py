"""Publish a reviewed, time-stamped cross-market note without advancing a formal edition."""
from __future__ import annotations

import argparse
from base64 import b64decode, b64encode
from datetime import datetime
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if __package__:
    from . import pages_release, state_transaction
    from .gir_core import cas, compliance_firewall
    from .gir_core.json_io import canonical_bytes, sha256_bytes
    from .gir_core.time_cst import parse_iso_aware
    from .reader_edition_language import clean_reader_html
    from .source_links import is_https_source
else:
    import pages_release
    import state_transaction
    from gir_core import cas, compliance_firewall
    from gir_core.json_io import canonical_bytes, sha256_bytes
    from gir_core.time_cst import parse_iso_aware
    from reader_edition_language import clean_reader_html
    from source_links import is_https_source

NOTES = Path("equity/state/research_notes")
EVENT_SOURCES = Path("equity/state/event_sources")
NOTE_CAS_REQUIRED_FROM = "2026-12-17-0000-cross-market"
NOTE_DARK_SHELL_FROM = "2026-12-26-0000-cross-market"
_NOTE_THEME_INIT_SCRIPT = (
    "<script>(function(){try{"
    "var t=localStorage.getItem('gir_theme');"
    "if(!t){t=window.matchMedia&&window.matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light';}"
    "document.documentElement.setAttribute('data-theme',t);"
    "var m=document.querySelector('meta[name=\"theme-color\"]');"
    "if(m){m.setAttribute('content',t==='dark'?'#0f131a':'#f6f3ec');}"
    "var rs=parseFloat(localStorage.getItem('gir_read_scale')||'');"
    "if(isFinite(rs)&&rs>=0.88&&rs<=1.24){document.documentElement.style.setProperty('--read-scale',rs.toFixed(2));}"
    "}catch(e){}})();</script>"
)
_NOTE_MINI_HEADER = (
    '<header class="site-header no-print"><div class="header-inner">'
    '<a class="brand-link" href="../index.html"><span class="brand-text"><span class="brand-title">全球投研</span>'
    '<span class="brand-sub">专项研究</span></span></a>'
    '<nav class="main-nav" aria-label="专项研究快捷导航">'
    '<a class="nav-pill" href="../index.html">总览</a>'
    '<a class="nav-pill" href="../archive.html#research-archive">研报档案</a>'
    '<a class="nav-pill" href="../scorecard.html">记分卡</a>'
    '</nav>'
    '<div class="header-controls">'
    '<div class="ctrl-seg">'
    '<button type="button" class="ctrl-btn" id="font-dec" aria-label="缩小字号">A-</button>'
    '<button type="button" class="ctrl-btn" id="font-inc" aria-label="放大字号">A+</button>'
    '</div>'
    '<button type="button" class="ctrl-btn ctrl-theme" id="theme-toggle" aria-label="切换深浅色模式">深浅</button>'
    '</div></div></header>'
)
_NOTE_MINI_SCRIPT = (
    "<script>(function(){try{"
    "var tb=document.getElementById('theme-toggle');"
    "if(tb){tb.addEventListener('click',function(){"
    "var cur=document.documentElement.getAttribute('data-theme')==='dark'?'light':'dark';"
    "document.documentElement.setAttribute('data-theme',cur);"
    "try{localStorage.setItem('gir_theme',cur);}catch(e){}"
    "var m=document.querySelector('meta[name=\"theme-color\"]');"
    "if(m){m.setAttribute('content',cur==='dark'?'#0f131a':'#f6f3ec');}"
    "});}"
    "function stepScale(d){var cur=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--read-scale'))||1;"
    "var nxt=Math.max(0.88,Math.min(1.24,Math.round((cur+d)*100)/100));"
    "document.documentElement.style.setProperty('--read-scale',nxt.toFixed(2));"
    "try{localStorage.setItem('gir_read_scale',nxt.toFixed(2));}catch(e){}}"
    "var dec=document.getElementById('font-dec'),inc=document.getElementById('font-inc');"
    "if(dec){dec.addEventListener('click',function(){stepScale(-0.08);});}"
    "if(inc){inc.addEventListener('click',function(){stepScale(0.08);});}"
    "}catch(e){}})();</script>"
)
LEGACY_URL_EXEMPT_KEYS = frozenset({
    "2026-12-16-0115-cross-market",
    "2026-12-16-0200-cross-market",
})
MAX_SOURCE_BYTES = 4 * 1024 * 1024
CST = ZoneInfo("Asia/Shanghai")
KEY = re.compile(r"\d{4}-\d{2}-\d{2}-\d{4}-cross-market")
SHA_RE = re.compile(r"[0-9a-f]{64}")
REF = re.compile(r"\[([^\[\]\n]+)\]\((https://[^\s)]+)\)")
TOPICS = {"domestic": "A 股、港股与债市", "funds": "基金与交易安排",
          "us": "美股与全球市场", "gold": "黄金、商品与汇率"}
BASE = "https://nanless.github.io/global-investment-research/"


def _unique(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError(f"重复字段 {k}")
        result[k] = v
    return result


def load(path):
    return json.loads(path.read_bytes(), object_pairs_hook=_unique)


def encode(doc):
    return (json.dumps(doc, ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2) + "\n").encode()


def digest(doc):
    return sha256(encode(doc)).hexdigest()


def clock(value):
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("专题时间缺少时区")
    return stamp.astimezone(CST)


def _text(value):
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("专题字段缺少有效文字")
    return value


def _is_legacy_sse_feed(url):
    if not is_https_source(url, published_source=False, direct=True):
        return False
    parsed = urlsplit(url)
    return parsed.hostname == "yunhq.sse.com.cn" and parsed.port == 32042


def _source(url, *, legacy=False, require_published=True):
    cleaned = _text(url)
    if is_https_source(cleaned, published_source=require_published, direct=True):
        return cleaned
    if legacy and (
        is_https_source(cleaned, published_source=require_published, direct=False)
        or _is_legacy_sse_feed(cleaned)
    ):
        return cleaned
    raise ValueError("请使用公开的直达 HTTPS 来源")


def validate(draft, now):
    end = clock(draft["cutoff"])
    if end > now:
        raise ValueError("专题截点晚于当前时间")
    key = end.strftime("%Y-%m-%d-%H%M-cross-market")
    is_legacy = key in LEGACY_URL_EXEMPT_KEYS
    require_published = key >= NOTE_CAS_REQUIRED_FROM
    if set(draft["desks"]) != set(TOPICS):
        raise ValueError("请分别核对境内、基金、美股和黄金")
    for field in ("title", "summary", "invalidation"):
        _text(draft[field])
    if len(draft["highlights"]) != 3:
        raise ValueError("首页速览须有三项观察")
    for item in draft["highlights"]:
        for key_name in ("label", "value", "basis"):
            _text(item[key_name])
    for row in draft["desks"].values():
        _text(row["title"])
        _text(row["lead"])
        at = clock(row["as_of"])
        if at > end or not row["sources"] or not row["sections"]:
            raise ValueError("专题缺来源、正文或分项晚于截点")
        urls = set()
        for src in row["sources"]:
            _text(src["name"])
            urls.add(_source(src["url"], legacy=is_legacy, require_published=require_published))
            if clock(src["known_at"]) > at:
                raise ValueError("来源晚于分项截点")
            if "sha256" in src and not re.fullmatch(r"[0-9a-f]{64}", src["sha256"]):
                raise ValueError("原件摘要格式无效")
        plain = [row["lead"]]
        for part in row["sections"]:
            _text(part["title"])
            if not isinstance(part["paragraphs"], list) or not part["paragraphs"]:
                raise ValueError("分项缺正文")
            plain.extend(_text(p) for p in part["paragraphs"])
            if table := part.get("table"):
                cols = table["headers"]
                if not cols or not table["rows"] or any(len(line) != len(cols) for line in table["rows"]):
                    raise ValueError("表头与明细列数不一致")
                plain.extend(_text(cell) for line in [cols, *table["rows"]] for cell in line)
        linked = {url for s in plain for _, url in REF.findall(s)}
        if not linked or linked - urls:
            raise ValueError(f"正文链接须对应有知悉时间的来源：{sorted(linked - urls)}")
    return key


def review_ok(draft, review, now):
    if (review.get("draft_sha256") != digest(draft) or review.get("blocking") != []
            or not isinstance(review.get("checks"), list) or not review["checks"]
            or not clock(draft["cutoff"]) <= clock(review["reviewed_at"]) <= now):
        raise ValueError("复核内容、时间或未结问题不符合发稿条件")
    for item in review["checks"]:
        _text(item)


def rich(text, *, legacy=False, require_published=True):
    result = []
    start = 0
    for match in REF.finditer(text):
        result.append(escape(text[start:match.start()]))
        result.append(f'<a href="{escape(_source(match[2], legacy=legacy, require_published=require_published))}" rel="noreferrer">{escape(match[1])}</a>')
        start = match.end()
    result.append(escape(text[start:]))
    return re.sub(r"\*\*([^*<>]+)\*\*", r"<strong>\1</strong>", "".join(result))


def render(draft):
    title = escape(draft["title"])
    at = clock(draft["cutoff"])
    key_str = at.strftime("%Y-%m-%d-%H%M-cross-market")
    is_legacy = key_str in LEGACY_URL_EXEMPT_KEYS
    require_published = key_str >= NOTE_CAS_REQUIRED_FROM
    use_dark_shell = key_str >= NOTE_DARK_SHELL_FROM
    summary = escape(draft["summary"])
    if use_dark_shell:
        head_open = f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title}</title><meta name="description" content="{summary}">
<meta name="theme-color" content="#f6f3ec">
<link rel="icon" type="image/svg+xml" href="../assets/favicon.svg">
{_NOTE_THEME_INIT_SCRIPT}
<link rel="stylesheet" href="../assets/app.css"></head><body class="special-report">
{_NOTE_MINI_HEADER}
<main class="special-page">"""
    else:
        head_open = f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title}</title><meta name="description" content="{summary}">
<link rel="stylesheet" href="../assets/app.css"></head><body class="special-report">
<main class="special-page">"""
    pieces = [f"""{head_open}
<nav aria-label="研报导航"><a href="../index.html">全球投研</a><a href="../archive.html">研报档案</a><a href="../scorecard.html">判断复盘</a></nav>
<header id="start"><div>跨市观察　·　北京时间 <time datetime="{at.isoformat()}">{at:%Y年%m月%d日 %H:%M}</time></div>
<h1>{title}</h1><p>{summary}</p><dl>"""]
    for item in draft["highlights"]:
        pieces.append(f'<div><dt>{escape(item["label"])}</dt><dd>{escape(item["value"])}</dd><dt>{escape(item["basis"])}</dt></div>')
    pieces.append('</dl></header><nav aria-label="阅读目录">')
    for key, label in TOPICS.items():
        pieces.append(f'<a href="#{key}">{label}</a>')
    pieces.append('<a href="#criteria">复查条件</a></nav>')
    for i, (key, label) in enumerate(TOPICS.items(), 1):
        section = draft["desks"][key]
        observed = clock(section["as_of"])
        pieces.append(f'<article id="{key}"><div class="stamp">{i:02}　{label}　·　{observed:%m月%d日 %H:%M} 核至</div>'
                      f'<h2>{escape(section["title"])}</h2><p class="lead">{rich(section["lead"], legacy=is_legacy, require_published=require_published)}</p>')
        for part in section["sections"]:
            pieces.append(f'<h3>{escape(part["title"])}</h3>')
            pieces.extend(f'<p>{rich(p, legacy=is_legacy, require_published=require_published)}</p>' for p in part["paragraphs"])
            if table := part.get("table"):
                pieces.append(f'<div class="sheet" role="region" aria-label="{escape(part["title"])}" tabindex="0"><table><thead><tr>')
                pieces.extend(f'<th scope="col">{rich(cell, legacy=is_legacy, require_published=require_published)}</th>' for cell in table["headers"])
                pieces.append("</tr></thead><tbody>")
                for cells in table["rows"]:
                    pieces.append("<tr>" + "".join(f"<td>{rich(cell, legacy=is_legacy, require_published=require_published)}</td>" for cell in cells) + "</tr>")
                pieces.append("</tbody></table></div>")
        pieces.append('<details><summary>查看来源与核对时间（北京时间）</summary><ol>')
        for src in section["sources"]:
            pieces.append(f'<li><a href="{escape(src["url"])}" rel="noreferrer">{escape(src["name"])}</a>　'
                          f'{clock(src["known_at"]):%m月%d日 %H:%M:%S}</li>')
        pieces.append('</ol></details><a href="#start">回到页首 ↑</a></article>')
    pieces.append(f'<article id="criteria"><h2>哪些情况需要重评</h2><p>{escape(draft["invalidation"])}</p>'
                  '<p>这份专题单独记录盘中变化。未收盘数据仍会变化，历史预算仅供复盘，'
                  '不延长此前的交易授权。阅读时请先核对时间、交易状态、费用和已有持仓。</p>'
                  f'<a href="../index.html">返回六市场总览</a></article></main>{_NOTE_MINI_SCRIPT if use_dark_shell else ""}</body></html>\n')
    return clean_reader_html("\n".join(pieces))


def _detect_media(raw, requested="auto"):
    mode = str(requested or "auto").strip().lower()
    if mode not in ("auto", "html", "text", "pdf"):
        raise ValueError(f"不支持的原件媒体格式 {requested!r}")
    if mode == "pdf":
        if not raw.startswith(b"%PDF-"):
            raise ValueError("声明为 PDF 的原件缺少 %PDF- 文件头")
        return "pdf"
    if mode in ("html", "text"):
        return mode
    if raw.startswith(b"%PDF-"):
        return "pdf"
    head = raw[:1024].decode("utf-8-sig", errors="replace").lstrip().lower()
    if head.startswith(("<!doctype html", "<html", "<head", "<body", "<main", "<article", "<div", "<table")):
        return "html"
    return "text"


def _index_cas_sources(root):
    """Scan shared `equity/state/event_sources/<sha[:2]>/<sha>.json.gz` CAS and verify every envelope."""
    base = root / EVENT_SOURCES
    by_digest = {}
    if not base.exists():
        return by_digest
    if base.is_symlink() or not base.is_dir():
        raise ValueError("专题原件 CAS 目录无效或为符号链接")
    base_resolved = base.resolve()
    for pattern in ("??/*.json.gz", "??/*.json", "*.json.gz", "*.json"):
        for candidate in sorted(base.glob(pattern)):
            if candidate.is_symlink() or candidate.parent.is_symlink():
                raise ValueError(f"拒绝读取符号链接 CAS 对象 {candidate.name}")
            if not candidate.resolve().is_relative_to(base_resolved):
                raise ValueError(f"CAS 路径越界 {candidate.name}")
            digest = cas.object_digest(candidate)
            if not digest:
                continue
            raw_json = cas.checked_object_bytes(candidate, max_bytes=2 * MAX_SOURCE_BYTES)
            doc = json.loads(raw_json.decode("utf-8"))
            if not isinstance(doc, dict) or "body_b64" not in doc or not isinstance(doc.get("receipt"), dict):
                continue
            receipt = doc["receipt"]
            raw = b64decode(doc["body_b64"], validate=True)
            raw_sha = sha256(raw).hexdigest()
            if receipt.get("source_sha256") != raw_sha or receipt.get("byte_length") != len(raw):
                raise ValueError(f"CAS 原件摘要或字节长度与回执不符 {candidate.name}")
            entry = {
                "packet_sha256": digest,
                "source_sha256": raw_sha,
                "url": receipt.get("url"),
                "received_at": receipt.get("received_at"),
                "byte_length": len(raw),
                "media": doc.get("media", "text"),
                "rel_path": candidate.relative_to(root).as_posix(),
            }
            by_digest.setdefault(digest, []).append(entry)
            if raw_sha != digest:
                by_digest.setdefault(raw_sha, []).append(entry)
    return by_digest


def _safe_read_bounded_file(base_dir, raw_path, *, max_bytes, label):
    base_resolved = base_dir.resolve()
    rel_path = Path(raw_path)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise ValueError(f"原件路径越界：{label}")
    cur = base_dir
    for part in rel_path.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"拒绝读取符号链接原件：{label}")
    candidate = base_dir / rel_path
    if candidate.is_symlink():
        raise ValueError(f"拒绝读取符号链接原件：{label}")
    target = candidate.resolve()
    if not target.is_relative_to(base_resolved):
        raise ValueError(f"原件路径越界：{label}")
    if not target.is_file():
        raise ValueError(f"原件文件不存在：{label}")
    size = target.stat().st_size
    if size > max_bytes:
        raise ValueError(f"原件文件超出 {max_bytes} 字节上限：{label}")
    return target.read_bytes()


def _load_archive_entries(source_path):
    source_path = Path(source_path)
    if source_path.is_symlink():
        raise ValueError(f"拒绝读取符号链接归档路径：{source_path}")
    if not source_path.exists():
        raise ValueError(f"归档来源路径不存在：{source_path}")
    if source_path.is_dir():
        base_resolved = source_path.resolve()
        manifest = source_path / "manifest.json"
        if manifest.is_symlink():
            raise ValueError(f"拒绝读取符号链接归档清单：{manifest}")
        if manifest.is_file():
            return _load_archive_entries(manifest)
        entries = []
        for item in sorted(source_path.iterdir()):
            if item.is_symlink():
                raise ValueError(f"拒绝读取符号链接原件：{item.name}")
            if not item.is_file() or item.name.endswith(".meta.json"):
                continue
            if not item.resolve().is_relative_to(base_resolved):
                raise ValueError(f"原件路径越界：{item.name}")
            meta_file = item.with_name(item.name + ".meta.json")
            if meta_file.is_symlink():
                raise ValueError(f"拒绝读取符号链接元数据：{meta_file.name}")
            if meta_file.is_file():
                if meta_file.stat().st_size > MAX_SOURCE_BYTES:
                    raise ValueError(f"原件元数据超出 4 MB 上限：{meta_file.name}")
                if item.stat().st_size > MAX_SOURCE_BYTES:
                    raise ValueError(f"原件文件超出 4 MB 归档上限：{item.name}")
                meta = load(meta_file)
                entries.append({**meta, "_raw_bytes": item.read_bytes()})
            elif item.suffix == ".json":
                if item.stat().st_size > 2 * MAX_SOURCE_BYTES:
                    raise ValueError(f"原件包超出归档上限：{item.name}")
                doc = load(item)
                if isinstance(doc, dict) and "body_b64" in doc:
                    rec = doc.get("receipt") if isinstance(doc.get("receipt"), dict) else doc
                    entries.append({
                        "url": rec.get("url"),
                        "received_at": rec.get("received_at") or rec.get("known_at"),
                        "body_b64": doc["body_b64"],
                        "media": doc.get("media", "auto"),
                        "sha256": rec.get("source_sha256") or rec.get("sha256"),
                    })
        if not entries:
            raise ValueError(f"目录 {source_path} 中未找到 manifest.json 或带元数据的原件")
        return entries

    if not source_path.is_file():
        raise ValueError(f"归档来源须为常规文件或目录：{source_path}")
    if source_path.stat().st_size > 2 * MAX_SOURCE_BYTES:
        raise ValueError(f"原件归档清单超出大小上限：{source_path.name}")
    manifest_doc = load(source_path)
    if isinstance(manifest_doc, list):
        raw_entries = manifest_doc
    elif isinstance(manifest_doc, dict):
        raw_entries = manifest_doc.get("entries") or manifest_doc.get("sources")
    else:
        raw_entries = None
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("原件归档清单须包含非空 entries 或 sources 列表")
    base_dir = source_path.parent
    resolved = []
    for row in raw_entries:
        if not isinstance(row, dict):
            raise ValueError("原件归档条目须为对象")
        entry = dict(row)
        if "_raw_bytes" not in entry and "body_b64" not in entry:
            rel_file = entry.get("path") or entry.get("file") or entry.get("raw")
            if not isinstance(rel_file, str) or not rel_file.strip():
                raise ValueError("原件归档条目须提供 body_b64 或 path/file")
            entry["_raw_bytes"] = _safe_read_bounded_file(
                base_dir, rel_file.strip(), max_bytes=MAX_SOURCE_BYTES, label=rel_file,
            )
        resolved.append(entry)
    return resolved


def archive_sources(root, source_path):
    """Archive research-note primary source bytes into shared `equity/state/event_sources/<sha[:2]>/<sha>.json.gz`."""
    entries = _load_archive_entries(source_path)
    writes = []
    staged_map = {}
    archived = []
    for entry in entries:
        url = _source(entry.get("url"))
        received = clock(entry.get("received_at") or entry.get("known_at"))
        if "_raw_bytes" in entry:
            raw = entry["_raw_bytes"]
        else:
            raw = b64decode(entry["body_b64"], validate=True)
        if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_SOURCE_BYTES:
            raise ValueError("专题原件为空或超出 4 MB 归档上限")
        raw_sha = sha256(raw).hexdigest()
        declared_sha = entry.get("sha256") or entry.get("source_sha256")
        if declared_sha is not None and declared_sha != raw_sha:
            raise ValueError(f"原件摘要不匹配：声明 {declared_sha} != 实算 {raw_sha}")
        media = _detect_media(raw, entry.get("media", "auto"))
        packet = {
            "schema_version": 2,
            "receipt": {
                "url": url,
                "received_at": received.isoformat(),
                "source_sha256": raw_sha,
                "byte_length": len(raw),
            },
            "media": media,
            "body_b64": b64encode(raw).decode("ascii"),
        }
        packet_sha = sha256_bytes(canonical_bytes(packet))
        shard_dir = root / EVENT_SOURCES / packet_sha[:2]
        digest, target, disk_bytes = cas.write_cas_json(shard_dir, packet, compress=True)
        assert digest == packet_sha
        if target.is_symlink():
            raise ValueError(f"拒绝写入符号链接 CAS 目标 {target}")
        if target.exists():
            if target.read_bytes() != disk_bytes:
                raise ValueError(f"禁止覆盖已有 CAS 原件 {target}")
        elif target in staged_map:
            if staged_map[target] != disk_bytes:
                raise ValueError(f"同批归档存在冲突 CAS 目标 {target}")
        else:
            staged_map[target] = disk_bytes
            writes.append((target, disk_bytes))
        archived.append({
            "url": url,
            "source_sha256": raw_sha,
            "packet_sha256": packet_sha,
            "byte_length": len(raw),
            "media": media,
            "rel_path": (EVENT_SOURCES / packet_sha[:2] / f"{packet_sha}.json.gz").as_posix(),
        })
    if writes:
        with state_transaction.state_write_lock(root):
            state_transaction.install_locked(root, writes)
    return archived


def _verify_draft_cas_sources(draft, key, cas_index):
    total = 0
    verified = 0
    missing = []
    raw_cutoff = draft.get("cutoff")
    cutoff_dt = parse_iso_aware(raw_cutoff) if isinstance(raw_cutoff, str) and raw_cutoff.strip() else None
    for desk_name, row in draft["desks"].items():
        for src in row["sources"]:
            total += 1
            digest = src.get("sha256") or src.get("cas_sha256")
            if not isinstance(digest, str) or not SHA_RE.fullmatch(digest):
                missing.append({"desk": desk_name, "url": src["url"], "reason": "missing_sha256"})
                continue
            raw_entries = cas_index.get(digest)
            if not raw_entries:
                missing.append({"desk": desk_name, "url": src["url"], "sha256": digest, "reason": "missing_cas_blob"})
                continue
            entries = raw_entries if isinstance(raw_entries, list) else [raw_entries]
            url_present = [e for e in entries if isinstance(e, dict) and isinstance(e.get("url"), str) and e["url"].strip()]
            if not url_present:
                missing.append({"desk": desk_name, "url": src["url"], "sha256": digest, "reason": "missing_receipt_url"})
                continue
            url_matched = [e for e in url_present if e["url"] == src["url"]]
            if not url_matched:
                missing.append({"desk": desk_name, "url": src["url"], "sha256": digest, "reason": "url_mismatch"})
                continue
            matched_ok = False
            fail_reason = "received_after_cutoff"
            for entry in url_matched:
                rec_raw = entry.get("received_at")
                if rec_raw is not None and cutoff_dt is not None:
                    if not isinstance(rec_raw, str) or not rec_raw.strip():
                        fail_reason = "invalid_received_at"
                        continue
                    try:
                        rec_dt = parse_iso_aware(rec_raw)
                    except ValueError:
                        fail_reason = "invalid_received_at"
                        continue
                    if rec_dt > cutoff_dt:
                        fail_reason = "received_after_cutoff"
                        continue
                matched_ok = True
                break
            if not matched_ok:
                missing.append({"desk": desk_name, "url": src["url"], "sha256": digest, "reason": fail_reason})
                continue
            verified += 1
    return {
        "key": key,
        "cas_required": key >= NOTE_CAS_REQUIRED_FROM,
        "total_sources": total,
        "verified_sources": verified,
        "missing_sources": missing,
    }


def verify_sources(root, key=None):
    """Verify research-note sources against shared `equity/state/event_sources/` CAS."""
    cas_index = _index_cas_sources(root)
    notes = check(root)
    if key:
        if key not in notes:
            raise ValueError(f"未找到指定专题：{key}")
        report = _verify_draft_cas_sources(notes[key], key, cas_index)
        if report["missing_sources"]:
            raise ValueError(f"专题 {key} 存在未归档或校验失败的原件：{len(report['missing_sources'])} 项")
        return report
    results = []
    for note_key, draft in sorted(notes.items()):
        report = _verify_draft_cas_sources(draft, note_key, cas_index)
        if report["cas_required"] and report["missing_sources"]:
            raise ValueError(
                f"专题 {note_key} (>= {NOTE_CAS_REQUIRED_FROM}) 缺少 CAS 原件归档：{len(report['missing_sources'])} 项"
            )
        results.append(report)
    indexed_packets = {
        item["packet_sha256"]
        for entries in cas_index.values()
        for item in (entries if isinstance(entries, list) else [entries])
    }
    return {
        "cas_required_from": NOTE_CAS_REQUIRED_FROM,
        "cas_objects_indexed": len(indexed_packets),
        "notes": results,
    }


def _check_note_compliance(rendered_html, key):
    """Fail-closed Gold Dual-Track & PBOC Doc 42 Crypto firewall check for post-cutover research notes."""
    if key < NOTE_CAS_REQUIRED_FROM:
        return
    gold_hits = [
        h for h in compliance_firewall.scan_gold_violations(rendered_html, auth=None)
        if not compliance_firewall.is_benign_gold_violation(h)
    ] if hasattr(compliance_firewall, "is_benign_gold_violation") else compliance_firewall.scan_gold_violations(rendered_html, auth=None)
    crypto_hits = compliance_firewall.scan_crypto_violations(rendered_html)
    if gold_hits or crypto_hits:
        details = "; ".join(
            f"{h.get('rule', 'violation')}:{str(h.get('snippet', ''))[:40]}"
            for h in (gold_hits + crypto_hits)[:5]
        )
        raise ValueError(f"专题 {key} 未通过合规防火墙校验（禁止未授权买金或加密资产导流）：{details}")


def install(root, draft, review):
    now = datetime.now(CST)
    key = validate(draft, now)
    review_ok(draft, review, now)
    if key >= NOTE_CAS_REQUIRED_FROM:
        cas_index = _index_cas_sources(root)
        report = _verify_draft_cas_sources(draft, key, cas_index)
        if report["missing_sources"]:
            raise ValueError(
                f"专题 {key} 须先将全部来源原件归档至 {EVENT_SOURCES.as_posix()} CAS（缺失 {len(report['missing_sources'])} 项）"
            )
    rendered = render(draft)
    _check_note_compliance(rendered, key)
    content = rendered.encode()
    receipt = {"draft": draft, "review": review, "page_sha256": sha256(content).hexdigest()}
    writes = [(root / NOTES / f"{key}.json", encode(receipt)),
              (root / "research" / f"{key}.html", content)]
    with state_transaction.state_write_lock(root):
        if any(p.exists() or p.is_symlink() for p, _ in writes):
            raise ValueError("同刻已有专题，禁止覆盖。修订请使用新截点。")
        state_transaction.install_locked(root, writes)
    return key


def check(root):
    by_id = {}
    now = datetime.now(CST)
    cas_index = None
    notes_dir = root / NOTES
    research_dir = root / "research"
    for path in sorted(notes_dir.glob("*-cross-market.json")) if notes_dir.is_dir() else ():
        record = load(path)
        draft = record["draft"]
        key = validate(draft, now)
        review_ok(draft, record["review"], now)
        page = research_dir / f"{key}.html"
        rendered = render(draft)
        if (path.stem != key or path.is_symlink() or page.is_symlink()
                or sha256(page.read_bytes()).hexdigest() != record["page_sha256"]
                or rendered.encode() != page.read_bytes()):
            raise ValueError(f"专题与来源记录不一致 {key}")
        _check_note_compliance(rendered, key)
        if key >= NOTE_CAS_REQUIRED_FROM:
            if cas_index is None:
                cas_index = _index_cas_sources(root)
            report = _verify_draft_cas_sources(draft, key, cas_index)
            if report["missing_sources"]:
                raise ValueError(f"专题 {key} 缺少 CAS 原件归档：{len(report['missing_sources'])} 项")
        by_id[key] = draft
    html_stems = {p.stem for p in research_dir.glob("*-cross-market.html")} if research_dir.is_dir() else set()
    if set(by_id) != html_stems:
        raise ValueError("专题页面与证据清单未一一对应")
    return by_id


def front(root, formal_cutoff):
    notes = check(root)
    if not notes:
        return ""
    key = max(notes)
    draft = notes[key]
    at = clock(draft["cutoff"])
    if at <= clock(formal_cutoff):
        return ""
    return (f'<aside class="special-entry"><a href="research/{key}.html"><span>跨市专题 · 北京时间 {at:%m月%d日 %H:%M}</span>'
            f'<strong>{escape(draft["title"])} →</strong></a><p>{escape(draft["summary"])}</p></aside>')


def verify_live(root, key):
    if key not in check(root) or not KEY.fullmatch(key):
        raise ValueError("没有匹配的本地签收稿")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    def fetch(path):
        return pages_release._fetch(BASE + path + "?verify=" + uuid4().hex, 30)
    manifest = json.loads(fetch(pages_release.MANIFEST_PATH), object_pairs_hook=_unique)
    if manifest["commit"] != head or manifest["site_profile"] != "reader":
        raise ValueError("线上版本、构建配置与本地提交不符")
    target = f"research/{key}.html"
    link = f'href="{target}"'.encode()
    for path in (target, "index.html", "archive.html"):
        data = fetch(path)
        if sha256(data).hexdigest() != manifest["files"][path]:
            raise ValueError(f"线上文件校验失败 {path}")
        if path == target and (root / target).read_bytes() != data:
            raise ValueError("线上专题与已审核原文不一致")
        if path != target and link not in data:
            raise ValueError(f"线上入口未指向本期专题 {path}")
    print("已核对线上版本、正文和两个入口", key)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--draft", type=Path)
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--verify-live")
    actions.add_argument("--archive-sources", type=Path)
    actions.add_argument("--verify-sources", nargs="?", const="", default=None)
    parser.add_argument("--review", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.draft:
        draft = load(args.draft)
        key = validate(draft, datetime.now(CST))
        _check_note_compliance(render(draft), key)
        print(key, digest(draft))
        if args.apply:
            if not args.review:
                parser.error("--apply 需要独立复核记录 --review")
            install(ROOT, draft, load(args.review))
    elif args.apply or args.review:
        parser.error("写入参数仅适用于草稿")
    elif args.check:
        print("专题核验通过", len(check(ROOT)))
    elif args.archive_sources is not None:
        archived = archive_sources(ROOT, args.archive_sources)
        print(json.dumps({"archived_count": len(archived), "sources": archived}, ensure_ascii=False, indent=2))
    elif args.verify_sources is not None:
        report = verify_sources(ROOT, args.verify_sources or None)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        verify_live(ROOT, args.verify_live)


if __name__ == "__main__":
    main()
