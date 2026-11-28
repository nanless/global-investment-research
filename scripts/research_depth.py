"""Validate the visible evidence, arithmetic and falsifier of a daily report."""

from __future__ import annotations

import posixpath
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from urllib.parse import parse_qsl, urlsplit

if __package__:
    from .source_links import is_https_source
else:
    from source_links import is_https_source


RESEARCH_DEPTH_STARTS = "2026-11-29_0730"
DEPTH_TITLE = "## 关键结论与失效条件"
DEPTH_LABELS = ("核心判断", "传导机制", "支持证据", "反面证据", "复算", "失效条件")
_HEADING = re.compile(r"^#{1,6} +\S")
_ROW = re.compile(r"^- \*\*(" + "|".join(DEPTH_LABELS) + r")\*\*[：:]\s*(.*)$")
_LINK = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_INLINE_CODE = re.compile(r"(?<!`)`([^`]+)`(?!`)")
_LINK_LITERAL = re.compile(r"`[^`]+`")
_GOLD_INLINE_HTML = re.compile(r"<(code|strong)>.*?</\1>", re.IGNORECASE)
_HOME_PATH = re.compile(r"/(?:index|default)(?:\.(?:html?|shtml|aspx?|php))?", re.IGNORECASE)
_NUMBER = r"[+\-−]?(?:[0-9]{1,18}(?:\.[0-9]{1,8})?|\.[0-9]{1,8})"
_VALUE = rf"({_NUMBER})(%?)"
_EQUATION = re.compile(rf"{_VALUE}\s*([+\-−*×/÷])\s*{_VALUE}\s*([=≈])\s*{_VALUE}")
_PLACEHOLDER = re.compile(r"\b(?:TODO|TBD)\b|待填写|待补充内容|此处填写|占位符|示例数据", re.IGNORECASE)
_COUNTERPOINT = re.compile(r"削弱|动摇|抵消|制约|上限|下限|边界|反向|反例|限制|风险|不确定|相反|失效|尚不足")
_DEADLINE = re.compile(r"(?<![0-9])([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[ T]+([0-9]{2}:[0-9]{2}))?\s*(?:之前|前|为止)")
_PERIOD = re.compile(
    r"(?:未来|接下来|自本期起|此后|今后)\s*[1-9][0-9]{0,2}\s*(?:个\s*)?"
    r"(?:交易日|工作日|自然日|分钟|小时|天|日|周|月)\s*(?:之?内|期间)"
)
_QUANTITY = (
    rf"{_NUMBER}\s*(?:[%％]|个百分点|个?基点|点|倍|"
    r"[万亿]?(?:元|人民币|美元|港元|日元|欧元|英镑|股|手|吨|盎司|桶)|只|家|项|分钟|小时)"
)
_TRIGGER = re.compile(
    rf"(?:[<>]=?|[≤≥]|降至|升至|跌破|突破|升破|下穿|上穿|低于|高于|小于|大于|回落到|达到|超过|触及)\s*{_QUANTITY}"
    rf"|{_QUANTITY}\s*(?:以上|以下|以内|以外)"
)


def markdown_prose(text: str, *, portal_fences: bool = False) -> str:
    """Remove HTML comments and fenced blocks before looking for editorial prose."""
    text = re.sub(r"<!--.*?(?:-->|\Z)", "", text, flags=re.DOTALL)
    lines = []
    fence = None
    for line in text.splitlines():
        if portal_fences and line.lstrip().startswith("```") and (fence is None or fence.startswith("`")):
            # Both portal renderers toggle code on stripped lines starting with three backticks.
            fence = "```" if fence is None else None
            continue
        match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence is None:
            if match:
                fence = match[1]
            else:
                lines.append(line)
        elif match and match[1].startswith(fence) and not match[2].strip():
            fence = None
    return "\n".join(lines)


def _read_section(markdown: str) -> tuple[dict[str, str], str | None]:
    lines = markdown_prose(markdown, portal_fences=True).splitlines()
    starts = [offset for offset, line in enumerate(lines) if line.rstrip() == DEPTH_TITLE]
    if len(starts) != 1:
        return {}, f"须有唯一可见的 `{DEPTH_TITLE}` 小节"
    rows = {}
    for line in lines[starts[0] + 1:]:
        if _HEADING.match(line):
            break
        if match := _ROW.fullmatch(line):
            label, content = match.groups()
            if label in rows:
                return {}, f"{label}重复"
            rows[label] = content.strip()
    missing = [label for label in DEPTH_LABELS if not rows.get(label)]
    if missing:
        return {}, f"缺少独立的 Markdown 条目 {', '.join(missing)}（格式 `- **条目名**：内容`）"
    return rows, None


def depth_rows(markdown: str) -> dict[str, str]:
    """Return the exact displayed Markdown of the six rows of a complete section."""
    rows, _ = _read_section(markdown)
    return rows


def _source_document(url: str) -> tuple[str, str, tuple[tuple[str, str], ...]] | None:
    parsed = urlsplit(url)
    query = tuple(sorted(
        (key, value) for key, value in parse_qsl(parsed.query)
        if not key.lower().startswith("utm_") and key.lower() not in {"gclid", "fbclid"}
    ))
    path = posixpath.normpath(parsed.path or "/")
    if not query and (path in ("/", "//") or _HOME_PATH.fullmatch(path)):
        return None
    return parsed.hostname or "", path, query


def _depth_source_documents(text: str) -> dict[str, tuple] | None:
    markup = _LINK_LITERAL.sub(" ", text)
    # Raw HTML wrappers can leave a link clickable on equity pages but suppress it on gold pages.
    if any(_LINK.search(wrapper[0]) for wrapper in _GOLD_INLINE_HTML.finditer(markup)):
        return None
    documents = {}
    for title, url in _LINK.findall(markup):
        if (not title.strip() or any(char in url for char in "()<>")
                or not is_https_source(url, published_source=True, direct=True)):
            return None
        document = _source_document(url)
        if document is None:
            return None
        documents[url] = document
    return documents


def depth_row_urls(row: str) -> set[str]:
    """Return the direct link targets of the rendered citations in a depth row."""
    return set(_depth_source_documents(row) or ())


def _arithmetic_correct(expression: str, *, percentage_point_difference: bool = False) -> bool:
    match = _EQUATION.fullmatch(expression.strip())
    if not match:
        return False
    left, left_pct, op, right, right_pct, relation, result, result_pct = match.groups()
    if op in "+-−":
        if left_pct != right_pct:
            return False
        if result_pct != left_pct and not (left_pct and op in "-−" and percentage_point_difference):
            return False
    left, right, result = (Decimal(value.replace("−", "-")) for value in (left, right, result))
    if op in "*×/÷":
        left = left.scaleb(-2) if left_pct else left
        right = right.scaleb(-2) if right_pct else right
    with localcontext() as ctx:
        ctx.prec = 80
        try:
            if op == "+":
                value = left + right
            elif op in "-−":
                value = left - right
            elif op in "*×":
                value = left * right
            else:
                if right == 0:
                    return False
                value = left / right
            if op in "*×/÷" and result_pct:
                value = value.scaleb(2)
            if relation == "=":
                return value == result
            precision = Decimal(1).scaleb(result.as_tuple().exponent)
            return value.quantize(precision, rounding=ROUND_HALF_UP) == result
        except InvalidOperation:
            return False


def _has_deadline(text: str, cutoff: datetime) -> bool:
    if _PERIOD.search(text):
        return True
    for day, clock in _DEADLINE.findall(text):
        try:
            deadline = datetime.fromisoformat(f"{day}T{clock or '00:00'}")
        except ValueError:
            continue
        if deadline > cutoff:
            return True
    return False


def depth_errors(markdown: str, *, edition_id: str, cutoff: datetime | None = None) -> list[str]:
    """Apply the prospective editorial gate based on the manuscript's own edition."""
    if edition_id[:15] < RESEARCH_DEPTH_STARTS:
        return []
    rows, problem = _read_section(markdown)
    if problem:
        return [problem]
    errors = []
    prose = {label: _LINK.sub("", body) for label, body in rows.items()}
    for label, content in prose.items():
        if sum(char.isalnum() for char in content) < 10 or _PLACEHOLDER.search(content):
            errors.append(f"{label}须写出具体内容")
    comparable = [re.sub(r"[\W_]", "", content).casefold() for content in prose.values()]
    if len(set(comparable)) != len(comparable):
        errors.append("不同条目不得重复同一个判断或观察")
    supporting = _depth_source_documents(rows["支持证据"])
    opposing = _depth_source_documents(rows["反面证据"])
    if supporting is None or opposing is None:
        errors.append("支持证据和反面证据的每个链接均须为有名称的直接 HTTPS 出处")
    elif not supporting or not opposing:
        errors.append("支持证据和反面证据均须附有名称的直接 HTTPS 出处")
    elif set(supporting.values()).intersection(opposing.values()):
        errors.append("支持证据和反面证据不得重复引用同一出处")
    if not _COUNTERPOINT.search(prose["反面证据"]):
        errors.append("反面证据须说明该观察如何削弱判断或限定其适用范围")
    calculation = prose["复算"]
    equations = list(_INLINE_CODE.finditer(calculation))
    if len(equations) != 1 or not _arithmetic_correct(
        equations[0].group(1),
        percentage_point_difference=calculation[equations[0].end():].lstrip().startswith("个百分点"),
    ):
        errors.append("复算须有一条正确的行内算式，如 `3.25 - 3.10 = 0.15` 或 `1 / 3 ≈ 33.3%`")
    cutoff = cutoff.replace(tzinfo=None) if cutoff else datetime.strptime(edition_id[:15], "%Y-%m-%d_%H%M")
    if not _has_deadline(prose["失效条件"], cutoff) or not _TRIGGER.search(prose["失效条件"]):
        errors.append("失效条件须给出待观察指标、带单位的比较阈值及有效观察期限")
    return errors
