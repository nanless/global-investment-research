"""Bind archived source bytes and independent editorial verification to one event revision."""

from __future__ import annotations

from base64 import b64decode, b64encode
from datetime import datetime, timedelta
from hashlib import sha256
from html.parser import HTMLParser
import json
from math import isfinite
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .json_io import canonical_bytes
from .pdf_text import open_pdf_bytes

if __package__ and "." in __package__:
    from ..source_links import is_policy_event_source
else:
    from source_links import is_policy_event_source


FIRST_EDITION = "2026-12-04_0730"
MATERIALS = Path("equity/state/event_materials")
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_SHOCK_AGE = timedelta(days=7)
_SHA = re.compile(r"[0-9a-f]{64}")
_ROLES = ("primary", "actual", "expectation")
_STATUS_WORDS = {
    "withdrawn": r"withdraw|rescind|revoke|撤回|撤銷|撤销|廢止|废止|终止|終止",
    "cancelled": r"cancel|annul|撤回|撤銷|撤销|取消|作廢|作废|终止|終止",
    "canceled": r"cancel|annul|撤回|撤銷|撤销|取消|作廢|作废|终止|終止",
    "denied": r"denied|not true|false|unfounded|否認|否认|不實|不实|澄清|不予",
    "superseded": r"replace|supersed|correct|修訂|修订|更正|代替|替代|廢止|废止",
    "delayed": r"postpone|delay|reschedul|延期|延後|延后|暫緩|暂缓|推遲|推迟",
}


def _instant(value):
    if not isinstance(value, str) or len(value) <= 10:
        raise ValueError("新闻须记录带时区的精确时间")
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("新闻时间缺少时区")
    return stamp


def _digest(raw):
    return sha256(raw).hexdigest()


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def material_path(value):
    if not _sha(value):
        raise ValueError("新闻原件回执摘要无效")
    return MATERIALS / f"{value}.json"


def _normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


class _VisibleText(HTMLParser):
    _hidden = {"head", "script", "style", "template"}

    def __init__(self):
        super().__init__()
        self.hidden = []
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in self._hidden:
            self.hidden.append(tag)

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

    def handle_data(self, data):
        if not self.hidden:
            self.text.append(data)


def _source_text(raw, media):
    if media == "pdf":
        if not raw.startswith(b"%PDF-"):
            raise ValueError("新闻原件格式与回执不符")
        with open_pdf_bytes(raw) as pdf:
            return _normalize(" ".join(page.get_text() for page in pdf))
    text = raw.decode("utf-8-sig")
    if media == "html" or text.lstrip().startswith("<"):
        parser = _VisibleText()
        parser.feed(text)
        parser.close()
        text = " ".join(parser.text)
    return _normalize(text)


def encode_material(raw, receipt, *, media):
    """Encode a successful FetchReceipt and its bytes without inventing an acquisition clock."""
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_SOURCE_BYTES:
        raise ValueError("新闻原件缺失或超出存档限制")
    if (media not in ("html", "text", "pdf") or not isinstance(receipt, dict)
            or set(receipt) != {"url", "received_at", "source_sha256", "byte_length"}
            or not is_policy_event_source(receipt["url"]) or type(receipt["byte_length"]) is not int
            or receipt["byte_length"] != len(raw) or receipt["source_sha256"] != _digest(raw)):
        raise ValueError("新闻原件收件和字节不符")
    _instant(receipt["received_at"])
    packet = canonical_bytes({"schema_version": 1, "receipt": receipt,
                              "media": media, "body_b64": b64encode(raw).decode("ascii")})
    return material_path(_digest(packet)), packet


def prepare_material(document):
    if not isinstance(document, dict) or set(document) != {"body_b64", "receipt", "media"}:
        raise ValueError("新闻原件须含原始字节、收件和格式")
    body = document["body_b64"]
    if not isinstance(body, str) or len(body) > 2 * MAX_SOURCE_BYTES:
        raise ValueError("新闻原件超出存档限制")
    return encode_material(b64decode(body, validate=True), document["receipt"], media=document["media"])


def binding_sha256(event, material):
    return _digest(canonical_bytes({
        "event": {key: value for key, value in event.items() if key != "material"},
        "material": {key: value for key, value in material.items() if key != "binding_sha256"},
    }))


def amendment_error(previous, item):
    """Check the official identity link before allowing a new version to supersede it."""
    if _instant(item["published_at"]) < _instant(previous["published_at"]):
        return "正式更新的公布时间不得先于原事项"
    original_host = urlsplit(previous["source_url"]).hostname.removeprefix("www.")
    current_host = urlsplit(item["source_url"]).hostname.removeprefix("www.")
    if original_host != current_host:
        return "正式更新须由原发布方核证"
    reference = item.get("amends")
    if (not isinstance(reference, dict) or set(reference) != {"revision", "reference", "quote"}
            or type(reference["revision"]) is not int or reference["revision"] != previous["revision"]
            or not isinstance(reference["reference"], str) or not isinstance(reference["quote"], str)):
        return "正式更新须注明被更新版本和原事项出处"
    title = _normalize(previous["headline"])
    notice = previous.get("official_notice_id")
    accepted = {title} if len(title) >= 12 else set()
    if isinstance(notice, str) and 8 <= len(_normalize(notice)) <= 80 and re.search(r"\d", notice):
        accepted.add(_normalize(notice))
    literal = _normalize(reference["reference"])
    quote = _normalize(reference["quote"])
    if literal not in accepted or literal not in quote or len(quote) > 600:
        return "新原文须逐字引用原公告全称或独立公文编号"
    status_pattern = _STATUS_WORDS.get(item["status"].strip().lower())
    if status_pattern:
        sentences = re.split(r"[。！？!?；;]|\.(?=\s|$)", quote)
        if not any(literal in sentence and re.search(status_pattern, sentence, re.IGNORECASE) for sentence in sentences):
            return "撤回、延期或更正须在同一原句说明针对的事项"
    return None


def is_modern_event(item):
    return ("material" in item or _instant(item["received_at"]).astimezone(
        ZoneInfo("Asia/Shanghai")
    ).date().isoformat() >= FIRST_EDITION[:10])


def needs_amendment(previous, item):
    return (previous is not None and previous["source_kind"] != "reporter"
            and item["source_kind"] != "reporter" and (
                is_modern_event(previous) or is_modern_event(item)
            ))


def material_error(item):
    """Validate content binding without asserting that the referenced bytes are present."""
    material = item.get("material")
    if (not isinstance(material, dict) or set(material) != {
        "schema_version", "verified_at", "documents", "binding_sha256",
    } or type(material["schema_version"]) is not int or material["schema_version"] != 1):
        return "缺少新闻原件收件与编审版本绑定"
    documents = material["documents"]
    if not isinstance(documents, list) or not 1 <= len(documents) <= len(_ROLES):
        return "新闻材料须登记原始文件及核证原句"
    seen = set()
    for proof in documents:
        if (not isinstance(proof, dict) or set(proof) != {"role", "receipt_sha256", "quote"}
                or proof["role"] not in _ROLES or proof["role"] in seen
                or not _sha(proof["receipt_sha256"]) or not isinstance(proof["quote"], str)
                or not 8 <= len(_normalize(proof["quote"])) <= 600):
            return "新闻文档角色、原件摘要或核证原句无效"
        seen.add(proof["role"])
    if "primary" not in seen:
        return "新闻材料缺少主要原件"
    try:
        if _instant(material["verified_at"]) < _instant(item["received_at"]):
            return "核证早于实际收件"
        if material["binding_sha256"] != binding_sha256(item, material):
            return "新闻材料与事件版本摘要不符"
    except (KeyError, ValueError, TypeError):
        return "新闻材料时点或版本摘要无效"
    return None


def effect_error(effect):
    if not isinstance(effect, dict) or set(effect) != {"kind", "effective_at", "expires_at"}:
        return "方向事件须说明冲击或政策的生效与终止"
    if effect["kind"] not in ("shock", "policy"):
        return "方向事件效期类型无效"
    try:
        start = _instant(effect["effective_at"])
        end = _instant(effect["expires_at"]) if effect["expires_at"] is not None else None
    except (TypeError, ValueError, OverflowError):
        return "方向事件效期缺少实际时点"
    if end is not None and end <= start:
        return "方向事件终止必须晚于生效"
    if effect["kind"] == "shock" and (end is None or end - start > MAX_SHOCK_AGE):
        return "突发冲击须有不超过七日的明确效期"
    return None


def effect_state(effect, cutoff):
    if effect_error(effect):
        return "unverified"
    if cutoff < _instant(effect["effective_at"]):
        return "not_yet_effective"
    if effect["expires_at"] is not None and cutoff >= _instant(effect["expires_at"]):
        return "expired"
    return "active"


def read_material(root, path):
    root = root.resolve()
    file = root / path
    if file.is_symlink() or file.resolve() != file or not file.is_file():
        raise ValueError("新闻原件收件须为仓内常规文件")
    if file.stat().st_size > 2 * MAX_SOURCE_BYTES:
        raise ValueError("新闻原件收件超出存档限制")
    return file.read_bytes()


def event_material_paths(calendar):
    """Archive readers use the same paths as live initial publication and direction."""
    return sorted({
        material_path(proof["receipt_sha256"])
        for row in calendar.get("event_records") or ()
        if isinstance(row, dict) and not material_error(row)
        for proof in row["material"]["documents"]
    })


def _read_packet(read, digest):
    packet = read(material_path(digest))
    if not isinstance(packet, bytes) or len(packet) > 2 * MAX_SOURCE_BYTES or _digest(packet) != digest:
        raise ValueError("新闻原件档案摘要不符")
    document = json.loads(packet)
    receipt = document["receipt"]
    raw = b64decode(document["body_b64"], validate=True)
    media = document["media"]
    if encode_material(raw, receipt, media=media)[1] != packet:
        raise ValueError("新闻原件、收件凭证与规范化档案不符")
    return raw, receipt, media


def primary_source_digest(item, read):
    if material_error(item) or read is None:
        return None
    proof = next(row for row in item["material"]["documents"] if row["role"] == "primary")
    try:
        _, receipt, _ = _read_packet(read, proof["receipt_sha256"])
        return receipt["source_sha256"]
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
        return None


def _claims_number(quote, observation):
    value, unit, period = (observation.get(key) for key in ("value", "unit", "period"))
    if type(value) not in (int, float) or not isfinite(value) or not all(
        isinstance(field, str) and field.strip() for field in (unit, period)
    ):
        return False
    units = {
        "pct": ("%", "percent", "per cent"), "%": ("%", "percent", "per cent"),
        "bp": ("bps", "bp", "basis points", "基点"), "index": ("index points", "points", "点"),
        "people": ("people", "persons", "jobs", "人"),
    }.get(_normalize(unit).lower(), (_normalize(unit),))
    bound_unit = "|".join(re.escape(token) for token in units)
    expression = rf"(?<![\d.,])([+-]?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?)\s*(?:{bound_unit})(?![a-zA-Z\d])"
    period = _normalize(period).casefold()
    periods = {period}
    if re.fullmatch(r"\d{4}-\d{2}", period):
        try:
            month = datetime.fromisoformat(period + "-01")
        except ValueError:
            return False
        periods |= {month.strftime("%B %Y").casefold(), f"{month.year}年{month.month}月"}
    elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", period):
        try:
            day = datetime.fromisoformat(period)
        except ValueError:
            return False
        periods |= {f"{day.strftime('%B').casefold()} {day.day}, {day.year}",
                    f"{day.year}年{day.month}月{day.day}日"}
    compact_quote = "".join(quote.casefold().split())
    if not any("".join(term.split()) in compact_quote for term in periods):
        return False
    label = observation.get("source_label")
    if label is not None and (not isinstance(label, str) or _normalize(label) not in quote):
        return False
    amounts = {float(term.replace(",", "")) for term in re.findall(expression, quote, re.IGNORECASE)}
    return amounts == {value}


def checked_material_roles(item, read):
    if material_error(item) or read is None:
        return frozenset()
    material = item["material"]
    received = _instant(item["received_at"])
    published = _instant(item["published_at"])
    if item.get("source_publication_precision") == "day":
        published = published.replace(hour=0, minute=0, second=0, microsecond=0)
    checked = set()
    for proof in material["documents"]:
        role, digest = proof["role"], proof["receipt_sha256"]
        source = (item.get(role) or {}) if role != "primary" else item
        if not isinstance(source, dict) or not isinstance(source.get("source_url"), str):
            continue
        try:
            raw, receipt, media = _read_packet(read, digest)
            acquired = _instant(receipt["received_at"])
            if (receipt["url"] != source["source_url"]
                    or (role == "primary" and acquired != received)
                    or (role == "actual" and not published <= acquired <= received)
                    or (role == "expectation" and not acquired <= _instant(source["available_at"]) < published)):
                continue
            source_text = _source_text(raw, media)
            quote = _normalize(proof["quote"])
            if quote not in source_text:
                continue
            if role == "primary":
                headline, summary = (_normalize(item[key]) for key in ("headline", "summary"))
                if headline not in source_text or summary not in source_text:
                    continue
                if notice := item.get("official_notice_id"):
                    if not isinstance(notice, str) or _normalize(notice) not in source_text:
                        continue
                if "amends" in item:
                    reference = item["amends"]
                    if (not isinstance(reference, dict) or not isinstance(reference.get("quote"), str)
                            or _normalize(reference["quote"]) not in source_text):
                        continue
                if status_pattern := _STATUS_WORDS.get(item["status"].strip().lower()):
                    if not re.search(status_pattern, f"{headline} {summary}", re.IGNORECASE):
                        continue
                actual = item.get("actual")
                if isinstance(actual, dict) and actual.get("source_url", item["source_url"]) == item["source_url"]:
                    if not _claims_number(quote, actual):
                        continue
            elif not _claims_number(quote, source):
                continue
            checked.add(role)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
            continue
    return frozenset(checked)
