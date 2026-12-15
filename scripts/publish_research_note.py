"""Publish a reviewed, time-stamped cross-market note without advancing a formal edition."""
from __future__ import annotations

import argparse
from datetime import datetime
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

if __package__:
    from . import pages_release, state_transaction
    from .reader_edition_language import clean_reader_html
else:
    import pages_release
    import state_transaction
    from reader_edition_language import clean_reader_html

ROOT = Path(__file__).resolve().parents[1]
NOTES = Path("equity/state/research_notes")
CST = ZoneInfo("Asia/Shanghai")
KEY = re.compile(r"\d{4}-\d{2}-\d{2}-\d{4}-cross-market")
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


def _source(url):
    target = urlsplit(_text(url))
    if (target.scheme != "https" or not target.hostname or target.username is not None
            or target.password is not None or any(c.isspace() for c in url)):
        raise ValueError("请使用公开的 HTTPS 来源")
    return url


def validate(draft, now):
    end = clock(draft["cutoff"])
    if end > now:
        raise ValueError("专题截点晚于当前时间")
    if set(draft["desks"]) != set(TOPICS):
        raise ValueError("请分别核对境内、基金、美股和黄金")
    for field in ("title", "summary", "invalidation"):
        _text(draft[field])
    if len(draft["highlights"]) != 3:
        raise ValueError("首页速览须有三项观察")
    for item in draft["highlights"]:
        for key in ("label", "value", "basis"):
            _text(item[key])
    for row in draft["desks"].values():
        _text(row["title"])
        _text(row["lead"])
        at = clock(row["as_of"])
        if at > end or not row["sources"] or not row["sections"]:
            raise ValueError("专题缺来源、正文或分项晚于截点")
        urls = set()
        for src in row["sources"]:
            _text(src["name"])
            urls.add(_source(src["url"]))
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
    return end.strftime("%Y-%m-%d-%H%M-cross-market")


def review_ok(draft, review, now):
    if (review.get("draft_sha256") != digest(draft) or review.get("blocking") != []
            or not isinstance(review.get("checks"), list) or not review["checks"]
            or not clock(draft["cutoff"]) <= clock(review["reviewed_at"]) <= now):
        raise ValueError("复核内容、时间或未结问题不符合发稿条件")
    for item in review["checks"]:
        _text(item)


def rich(text):
    result = []
    start = 0
    for match in REF.finditer(text):
        result.append(escape(text[start:match.start()]))
        result.append(f'<a href="{escape(_source(match[2]))}" rel="noreferrer">{escape(match[1])}</a>')
        start = match.end()
    result.append(escape(text[start:]))
    return re.sub(r"\*\*([^*<>]+)\*\*", r"<strong>\1</strong>", "".join(result))


def render(draft):
    title = escape(draft["title"])
    at = clock(draft["cutoff"])
    summary = escape(draft["summary"])
    pieces = [f"""<!doctype html>
<html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{title}</title><meta name="description" content="{summary}">
<link rel="stylesheet" href="../assets/app.css"></head><body class="special-report">
<main class="special-page">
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
                      f'<h2>{escape(section["title"])}</h2><p class="lead">{rich(section["lead"])}</p>')
        for part in section["sections"]:
            pieces.append(f'<h3>{escape(part["title"])}</h3>')
            pieces.extend(f'<p>{rich(p)}</p>' for p in part["paragraphs"])
            if table := part.get("table"):
                pieces.append(f'<div class="sheet" role="region" aria-label="{escape(part["title"])}" tabindex="0"><table><thead><tr>')
                pieces.extend(f'<th scope="col">{rich(cell)}</th>' for cell in table["headers"])
                pieces.append("</tr></thead><tbody>")
                for cells in table["rows"]:
                    pieces.append("<tr>" + "".join(f"<td>{rich(cell)}</td>" for cell in cells) + "</tr>")
                pieces.append("</tbody></table></div>")
        pieces.append('<details><summary>查看来源与核对时间（北京时间）</summary><ol>')
        for src in section["sources"]:
            pieces.append(f'<li><a href="{escape(src["url"])}" rel="noreferrer">{escape(src["name"])}</a>　'
                          f'{clock(src["known_at"]):%m月%d日 %H:%M:%S}</li>')
        pieces.append('</ol></details><a href="#start">回到页首 ↑</a></article>')
    pieces.append(f'<article id="criteria"><h2>哪些情况需要重评</h2><p>{escape(draft["invalidation"])}</p>'
                  '<p>这份专题单独记录盘中变化。未收盘数据仍会变化，历史预算仅供复盘，'
                  '不延长此前的交易授权。阅读时请先核对时间、交易状态、费用和已有持仓。</p>'
                  '<a href="../index.html">返回六市场总览</a></article></main></body></html>\n')
    return clean_reader_html("\n".join(pieces))


def install(root, draft, review):
    now = datetime.now(CST)
    key = validate(draft, now)
    review_ok(draft, review, now)
    content = render(draft).encode()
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
    for path in sorted((root / NOTES).glob("*-cross-market.json")):
        record = load(path)
        draft = record["draft"]
        key = validate(draft, now)
        review_ok(draft, record["review"], now)
        page = root / "research" / f"{key}.html"
        if (path.stem != key or path.is_symlink() or page.is_symlink()
                or sha256(page.read_bytes()).hexdigest() != record["page_sha256"]
                or render(draft).encode() != page.read_bytes()):
            raise ValueError(f"专题与来源记录不一致 {key}")
        by_id[key] = draft
    if set(by_id) != {p.stem for p in (root / "research").glob("*-cross-market.html")}:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--draft", type=Path)
    actions.add_argument("--check", action="store_true")
    actions.add_argument("--verify-live")
    parser.add_argument("--review", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.draft:
        draft = load(args.draft)
        key = validate(draft, datetime.now(CST))
        print(key, digest(draft))
        if args.apply:
            if not args.review:
                parser.error("--apply 需要独立复核记录 --review")
            install(ROOT, draft, load(args.review))
    elif args.apply or args.review:
        parser.error("写入参数仅适用于草稿")
    elif args.check:
        print("专题核验通过", len(check(ROOT)))
    else:
        verify_live(ROOT, args.verify_live)


if __name__ == "__main__":
    main()
