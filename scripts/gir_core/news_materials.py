"""Bind archived source bytes and independent editorial verification to one event revision."""

from __future__ import annotations

from base64 import b64decode, b64encode
from bisect import bisect_left, bisect_right
from datetime import date, datetime, timedelta
import gzip
from hashlib import sha256
from html.parser import HTMLParser
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re
import unicodedata
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

from .cas import compress_json_gz
from .json_io import canonical_bytes
from .pdf_text import open_pdf_bytes

if __package__ and "." in __package__:
    from ..source_links import is_policy_event_source
else:
    from source_links import is_policy_event_source


FIRST_EDITION = "2026-12-04_0730"
MATERIALS = Path("equity/state/event_materials")
EVENT_SOURCES = Path("equity/state/event_sources")
MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_V2_SOURCE_BYTES = 4 * 1024 * 1024
MAX_SHOCK_AGE = timedelta(days=7)
MAX_EARNINGS_GUIDANCE_AGE = timedelta(days=16)
MAX_MACRO_SURPRISE_AGE = timedelta(days=9)
ALLOWED_EFFECT_KINDS = frozenset({
    "shock",
    "policy",
    "earnings_guidance",
    "macro_surprise",
    "index_rebalance",
})
_SHA = re.compile(r"[0-9a-f]{64}")
_ROLES = ("primary", "actual", "expectation")
_STATUS_WORDS = {
    "withdrawn": r"\b(?:withdraw\w*|withdrew|rescind\w*|revok\w*)\b|撤回|撤銷|撤销|廢止|废止|终止|終止",
    "cancelled": r"\b(?:cancel\w*|annul\w*)\b|撤回|撤銷|撤销|取消|作廢|作废|终止|終止",
    "denied": r"\b(?:denied|denies|deny|refut\w*|not true|false|unfounded)\b|否認|否认|不實|不实|不予",
    "superseded": r"\b(?:replac\w*|supersed\w*|correct(?:s|ed|ion)?)\b|修訂|修订|更正|代替|替代|廢止|废止",
    "delayed": r"\b(?:postpon\w*|delay\w*|reschedul\w*)\b|延期|延後|延后|暫緩|暂缓|推遲|推迟",
}
_STATUS_WORDS["canceled"] = _STATUS_WORDS["cancelled"]
_SENTENCE = re.compile(r"[。！？!?；;]|\.(?=\s|$)")
_NON_OPERATIVE_PREFIX = re.compile(
    r"(?:\b(?:not|never|no|without|may|might|could|would|propos\w*|consider\w*|rumou?r\w*|reportedly|if)\b"
    r"|\b(?:refus\w*|request\w*|recommend\w*|petition\w*|seek\w*|ask\w*)\s+(?:the agency\s+)?to\b"
    r"|n['’]t\b|未曾?|并未|並未|尚未|从未|從未|没有|沒有|不会|不會|不予|不属於|不属于|不构成|不構成|"
    r"不|无|無|拟|擬|可能|考虑|考慮|计划|計畫|网传|網傳|传闻|傳聞|误传|誤傳|如果|若|"
    r"拒绝|拒絕|请求|請求|申请|申請|驳回|駁回|建议|建議|拟议|擬議|提请|提請)"
    r"[^，,。！？!?；;:：]{0,48}$", re.IGNORECASE,
)
_NON_OPERATIVE_SUFFIX = re.compile(
    r"^\s*(?:\b(?:rumou?r\w*|report\w*|proposal\w*|was false|is false|is unfounded)\b|传闻|傳聞|消息不实|消息不實|预案|預案)",
    re.IGNORECASE,
)
_CONTINUES = re.compile(
    r"\b(?:proceeds?|will proceed|will go ahead|remains? in effect) as (?:planned|scheduled)\b|"
    r"\bremains? (?:in effect|scheduled)\b|(?:仍|继续|繼續)?按原(?:定)?(?:计划|計劃|安排)(?:执行|執行|进行|進行|实施|實施)",
    re.IGNORECASE,
)
_REPORTED_CLAUSE = re.compile(
    r"(?:以下|上述|所謂|所谓)[^。！？]{0,24}(?:谣言|謠言|传闻|傳聞|引语|引語)|"
    r"\b(?:false claims?|unfounded reports?|rumou?rs? (?:that|claim\w*)|unverified reports?|falsely report\w*|incorrectly assert\w*)\b|"
    r"\brumou?r(?:ed|s)?\s*[:：]",
    re.IGNORECASE,
)
_CPI_SOURCE = r"/news\.release/(?:archives/cpi_\d{8}\.(?:htm|pdf)|cpi(?:\.nr0)?\.htm|pdf/cpi\.pdf)"
_INFLATION_BASES = frozenset({"yoy", "mom_sa"})
_INDICATOR_LABELS = {
    "us_cpi": r"\b(?:headline CPI|headline consumer prices?|all items (?:index|CPI)|consumer price index for all urban consumers)\b|美国总体CPI|美国整体消费者物价指数",
    "us_core_cpi": r"\b(?:core CPI|core consumer price(?:s| index)|all items (?:less|excluding) food and energy)\b|美国核心CPI|不含食品和能源的消费者物价指数",
    "us_core_pce": r"\b(?:core PCE(?: price index)?|PCE price index excluding food and energy)\b|美国核心PCE|不含食品和能源的个人消费支出价格指数",
    "in_rbi_policy_repo_rate": r"\bpolicy repo rate\b|印度央行政策回购利率",
}
_MEASUREMENT_BASES = {
    "yoy": r"\b(?:yoy|y/y|year[ -](?:over[ -]|on[ -])year|12[ -]month(?:s)?|annual inflation)\b|同比|年增率",
    "mom_sa": r"\b(?:m/m|mom|month[ -](?:over[ -]|on[ -])month|on a seasonally adjusted basis)\b|环比|環比|经季节调整|經季節調整",
}
_FORECAST_WORDS = re.compile(r"\b(?:forecast\w*|expect\w*|consensus|nowcast\w*|project\w*|predict\w*|estimate\w*)\b|预期|預期|预计|預計", re.I)
_MEASUREMENT_CLAUSE = re.compile(r"[。！？!?；;]|\.(?=\s|$)|,?\s+\b(?:while|whereas|although|but)\b|而|但", re.I)
_UNADJUSTED = re.compile(r"\b(?:unadjusted|not seasonally adjusted|before seasonal adjustment|nsa)\b|未经季节调整|未經季節調整|未季调|未季調", re.I)
_OTHER_MEASUREMENT = re.compile(r"\b(?:gasoline|shelter|energy|food) (?:price|index)|\bunemployment rate\b|失业率|失業率|汽油价格|汽油價格", re.I)
_DECLINE = re.compile(
    r"\b(?:fell|fall|declin\w*|drop\w*|decreas\w*|contract\w*|shrank|eas\w*|slip\w*|retreat\w*|"
    r"edged lower|moved lower|down)\s+(?:by\s+)?$|(?:下降|下跌|减少|減少|回落|下滑)\s*$", re.I,
)
_DECLINE_AFTER_AMOUNT = re.compile(r"^\s*(?:declin\w*|drop\w*|decreas\w*|fall|dip\w*)\b|^\s*(?:下降|下跌|减少|減少|回落|下滑)", re.I)
_BOUND_ONLY = re.compile(r"\b(?:at least|at most|more than|less than|above|below|under|up to|between)\s*$|至少\s*$|至多\s*$", re.I)
_MEASUREMENT_NEGATION = re.compile(
    r"\b(?:unavailable|not (?:available|reported|released|published|ris\w*|increas\w*|declin\w*|fall|fell)|"
    r"no data|was incorrectly reported)\b|没有(?:上升|下跌|公布)|沒有(?:上升|下跌|公布)|尚未(?:公布|發布)", re.I,
)


def _instant(value):
    if not isinstance(value, str) or len(value) <= 10:
        raise ValueError("新闻须记录带时区的精确时间")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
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


def source_cas_path(value):
    if not _sha(value):
        raise ValueError("新闻原件回执摘要无效")
    return EVENT_SOURCES / value[:2] / f"{value}.json.gz"


def _normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).split())


def _quote_statements(text, quote):
    """Return every full sentence span from the source that contains the checked excerpt."""
    boundaries = [0, *(match.end() for match in _SENTENCE.finditer(text)), len(text)]
    for match in re.finditer(re.escape(quote), text):
        start = boundaries[bisect_right(boundaries, match.start()) - 1]
        end = boundaries[bisect_left(boundaries, match.end())]
        yield text[max(start, match.start() - 220):min(end, match.end() + 220)].strip()


def _operative_status(text, status, reference=None):
    pattern = _STATUS_WORDS[status]
    for clause in _SENTENCE.split(text):
        if (reference is not None and reference not in clause) or _REPORTED_CLAUSE.search(clause):
            continue
        if status != "denied" and _CONTINUES.search(clause):
            continue
        for match in re.finditer(pattern, clause, re.IGNORECASE):
            prefix, suffix = clause[:match.start()], clause[match.end():]
            if not _NON_OPERATIVE_PREFIX.search(prefix) and not _NON_OPERATIVE_SUFFIX.search(suffix):
                return True
    return False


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


def encode_material(raw, receipt, *, media, schema_version=1):
    """Encode a successful FetchReceipt and its bytes without inventing an acquisition clock."""
    if type(schema_version) is not int or schema_version not in (1, 2):
        raise ValueError("新闻原件归档版本无效")
    limit = MAX_V2_SOURCE_BYTES if schema_version == 2 else MAX_SOURCE_BYTES
    if not isinstance(raw, bytes) or not 0 < len(raw) <= limit:
        raise ValueError("新闻原件缺失或超出存档限制")
    if (media not in ("html", "text", "pdf") or not isinstance(receipt, dict)
            or set(receipt) != {"url", "received_at", "source_sha256", "byte_length"}
            or not is_policy_event_source(receipt["url"]) or type(receipt["byte_length"]) is not int
            or receipt["byte_length"] != len(raw) or receipt["source_sha256"] != _digest(raw)):
        raise ValueError("新闻原件收件和字节不符")
    _instant(receipt["received_at"])
    packet = canonical_bytes({"schema_version": schema_version, "receipt": receipt,
                              "media": media, "body_b64": b64encode(raw).decode("ascii")})
    digest = _digest(packet)
    if schema_version == 2:
        return source_cas_path(digest), compress_json_gz(packet)
    return material_path(digest), packet


def prepare_material(document):
    if not isinstance(document, dict) or not {"body_b64", "receipt", "media"}.issubset(document):
        raise ValueError("新闻原件须含原始字节、收件和格式")
    extra = set(document) - {"body_b64", "receipt", "media", "schema_version"}
    if extra:
        raise ValueError("新闻原件须含原始字节、收件和格式")
    version = document.get("schema_version", 1)
    if type(version) is not int or version not in (1, 2):
        raise ValueError("新闻原件归档版本无效")
    limit = MAX_V2_SOURCE_BYTES if version == 2 else MAX_SOURCE_BYTES
    body = document["body_b64"]
    if not isinstance(body, str) or len(body) > 2 * limit:
        raise ValueError("新闻原件超出存档限制")
    return encode_material(b64decode(body, validate=True), document["receipt"], media=document["media"], schema_version=version)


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
    status = item["status"].strip().lower()
    if status in _STATUS_WORDS and not _operative_status(quote, status, literal):
        return "撤回、延期或更正须在同一原句明确采取行动并说明针对的事项"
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
    } or type(material["schema_version"]) is not int or material["schema_version"] not in (1, 2)):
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
    if not isinstance(effect, dict) or "kind" not in effect or "effective_at" not in effect:
        return "方向事件须说明冲击或政策的生效与终止"
    kind = effect["kind"]
    if kind not in ALLOWED_EFFECT_KINDS:
        return "方向事件效期类型无效"
    if kind == "index_rebalance":
        allowed_keys = {"kind", "effective_at", "expires_at", "effective_session"}
        if not set(effect).issubset(allowed_keys):
            return "方向事件须说明冲击或政策的生效与终止"
    elif set(effect) != {"kind", "effective_at", "expires_at"}:
        return "方向事件须说明冲击或政策的生效与终止"
    try:
        start = _instant(effect["effective_at"])
        raw_end = effect.get("expires_at")
        end = _instant(raw_end) if raw_end is not None else None
    except (TypeError, ValueError, OverflowError):
        return "方向事件效期缺少实际时点"
    if end is not None and end <= start:
        return "方向事件终止必须晚于生效"
    if kind == "shock" and (end is None or end - start > MAX_SHOCK_AGE):
        return "突发冲击须有不超过七日的明确效期"
    if kind == "earnings_guidance" and (end is None or end - start > MAX_EARNINGS_GUIDANCE_AGE):
        return "业绩指引须有不超过十个交易日的明确效期"
    if kind == "macro_surprise" and (end is None or end - start > MAX_MACRO_SURPRISE_AGE):
        return "宏观意外须有不超过五个交易日的明确效期"
    if kind == "index_rebalance":
        raw_session = effect.get("effective_session")
        if raw_session is not None:
            if not isinstance(raw_session, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_session):
                return "指数调样生效交易日格式无效"
            try:
                eff_day = date.fromisoformat(raw_session)
            except ValueError:
                return "指数调样生效交易日格式无效"
            if eff_day < start.astimezone(ZoneInfo("Asia/Shanghai")).date():
                return "指数调样生效交易日不得早于生效时点"
        elif end is None:
            return "指数调样须明确生效交易日或终止时点"
    return None


def effect_state(effect, cutoff):
    if effect_error(effect):
        return "unverified"
    if cutoff < _instant(effect["effective_at"]):
        return "not_yet_effective"
    if effect.get("expires_at") is not None and cutoff >= _instant(effect["expires_at"]):
        return "expired"
    if effect["kind"] == "index_rebalance" and effect.get("expires_at") is None and effect.get("effective_session"):
        eff_day = date.fromisoformat(effect["effective_session"])
        if cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date() > eff_day:
            return "expired"
    return "active"


def read_material(root, path):
    root = root.resolve()
    file = root / path
    if file.is_symlink() or file.resolve() != file or not file.is_file():
        raise ValueError("新闻原件收件须为仓内常规文件")
    if file.stat().st_size > 2 * MAX_V2_SOURCE_BYTES:
        raise ValueError("新闻原件收件超出存档限制")
    return file.read_bytes()


def event_material_paths(calendar):
    """Archive readers use the same paths as live initial publication and direction."""
    paths = set()
    for row in calendar.get("event_records") or ():
        if isinstance(row, dict) and not material_error(row):
            version = row["material"]["schema_version"]
            for proof in row["material"]["documents"]:
                digest = proof["receipt_sha256"]
                paths.add(source_cas_path(digest) if version == 2 else material_path(digest))
    for row in calendar.get("policy_briefs") or ():
        if isinstance(row, dict) and _sha(row.get("receipt_sha256")):
            paths.add(material_path(row["receipt_sha256"]))
    return sorted(paths)


def _decompress_if_gzip(raw_bytes):
    if not isinstance(raw_bytes, bytes):
        raise ValueError("新闻原件档案类型无效")
    if raw_bytes.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=BytesIO(raw_bytes), mode="rb") as gz:
                uncompressed = gz.read(2 * MAX_V2_SOURCE_BYTES + 1)
        except (OSError, EOFError, ValueError) as exc:
            raise ValueError("新闻原件压缩档案损坏") from exc
        if len(uncompressed) > 2 * MAX_V2_SOURCE_BYTES:
            raise ValueError("新闻原件解压后超出存档限制")
        return uncompressed
    return raw_bytes


def _candidate_material_paths(digest, *, schema_version=1):
    if schema_version == 2:
        return (source_cas_path(digest),)
    return (material_path(digest),)


def _read_packet(read, digest, *, schema_version=1):
    disk_bytes = None
    last_error = None
    for candidate in _candidate_material_paths(digest, schema_version=schema_version):
        try:
            disk_bytes = read(candidate)
            break
        except (FileNotFoundError, KeyError, OSError, ValueError) as exc:
            last_error = exc
            continue
    if disk_bytes is None:
        if last_error is not None:
            raise ValueError(f"无法读取新闻原件档案: {last_error}") from last_error
        raise ValueError("无法读取新闻原件档案")
    packet = _decompress_if_gzip(disk_bytes)
    if not isinstance(packet, bytes) or len(packet) > 2 * MAX_V2_SOURCE_BYTES or _digest(packet) != digest:
        raise ValueError("新闻原件档案摘要不符")
    document = json.loads(packet)
    doc_version = document.get("schema_version", 1)
    if type(doc_version) is not int or doc_version not in (1, 2) or doc_version != schema_version:
        raise ValueError("新闻原件档案版本无效")
    receipt = document["receipt"]
    raw = b64decode(document["body_b64"], validate=True)
    media = document["media"]
    expected_uncompressed = _decompress_if_gzip(
        encode_material(raw, receipt, media=media, schema_version=doc_version)[1]
    )
    if expected_uncompressed != packet:
        raise ValueError("新闻原件、收件凭证与规范化档案不符")
    return raw, receipt, media


def verify_brief_receipt(item, read):
    """Validate the source locator and optional archived copy without inferring receipt times."""
    if "source_sha256" in item or "byte_length" in item:
        if (not _sha(item.get("source_sha256")) or type(item.get("byte_length")) is not int
                or item["byte_length"] <= 0):
            raise ValueError("简报须同时提供原文摘要与正整数字节数")
    if "receipt_sha256" not in item:
        return
    _, receipt, _ = _read_packet(read, item["receipt_sha256"])
    if (receipt["url"] != item.get("source_url") or not item.get("received_at")
            or _instant(receipt["received_at"]) != _instant(item["received_at"])
            or any(receipt[k] != item.get(k) for k in ("source_sha256", "byte_length"))):
        raise ValueError("简报链接、实收时间或原文字节与回执不符")


def primary_source_digest(item, read):
    if material_error(item) or read is None:
        return None
    proof = next(row for row in item["material"]["documents"] if row["role"] == "primary")
    try:
        _, receipt, _ = _read_packet(read, proof["receipt_sha256"], schema_version=item["material"]["schema_version"])
        return receipt["source_sha256"]
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
        return None


def checked_primary_statements(item, read):
    """Read the bound original and return the enclosing source clauses of its primary quotation."""
    if read is None or material_error(item):
        return ()
    proof = next(row for row in item["material"]["documents"] if row["role"] == "primary")
    try:
        raw, receipt, media = _read_packet(
            read, proof["receipt_sha256"], schema_version=item["material"]["schema_version"],
        )
        if receipt["url"] != item["source_url"] or _instant(receipt["received_at"]) != _instant(item["received_at"]):
            return ()
        return tuple(_quote_statements(_source_text(raw, media), _normalize(proof["quote"])))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
        return ()


def _indicator_source(indicator, url):
    if not is_policy_event_source(url):
        return False
    parts = urlsplit(url)
    if indicator in {"us_cpi", "us_core_cpi"}:
        return parts.hostname in {"www.bls.gov", "bls.gov"} and re.fullmatch(_CPI_SOURCE, parts.path, re.I) is not None
    if indicator == "us_core_pce":
        return (parts.hostname in {"www.bea.gov", "bea.gov"}
                and re.fullmatch(r"/news/\d{4}/personal-income-and-outlays(?:-[a-z0-9]+)+/?", parts.path) is not None)
    if indicator == "in_rbi_policy_repo_rate":
        if parts.hostname == "rbidocs.rbi.org.in":
            return re.fullmatch(r"/rdocs/PressRelease/PDFs/PR[A-Z0-9]+\.PDF", parts.path, re.I) is not None
        releases = parse_qs(parts.query).get("prid", [])
        return (parts.hostname in {"rbi.org.in", "www.rbi.org.in"}
                and parts.path.casefold() in {"/scripts/bs_pressreleasedisplay.aspx", "/scripts/fs_pressrelease.aspx"}
                and len(releases) == 1 and re.fullmatch(r"[1-9]\d{3,7}", releases[0]) is not None)
    return False


def measurement_identity_valid(item):
    """The model-known indicators require a matching release identity and measurement basis."""
    indicator = item.get("indicator")
    if not isinstance(indicator, str) or indicator not in _INDICATOR_LABELS:
        return True
    observation = item.get("actual")
    expected = item.get("expectation")
    if not isinstance(observation, dict) or observation.get("unit") != "pct":
        return False
    basis = observation.get("basis")
    period = observation.get("period")
    if not isinstance(basis, str) or not isinstance(period, str):
        return False
    if indicator == "in_rbi_policy_repo_rate":
        decision = _instant(item["published_at"]).astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()
        valid_measurement = basis == "policy_level" and period == decision
    else:
        valid_measurement = basis in _INFLATION_BASES and re.fullmatch(r"\d{4}-\d{2}", period) is not None
    return (valid_measurement and _indicator_source(indicator, observation.get("source_url", item["source_url"]))
            and (expected is None or (isinstance(expected, dict) and expected.get("basis") == basis))
            and all(doc.get("indicator", indicator) == indicator for doc in (observation, expected) if isinstance(doc, dict)))


def _typed_claim(item, quote, source, role, source_text):
    indicator = item.get("indicator")
    if not isinstance(indicator, str) or indicator not in _INDICATOR_LABELS:
        return _claims_number(quote, source)
    if not measurement_identity_valid(item):
        return False
    excerpt = quote.strip(" .。！？!?；;")
    return any(excerpt in clause and _measurement_clause(indicator, clause.strip(), source, role, source_text)
               for statement in _quote_statements(source_text, quote)
               for clause in _MEASUREMENT_CLAUSE.split(statement))


def _measurement_clause(indicator, quote, source, role, source_text):
    if (not re.search(_INDICATOR_LABELS[indicator], quote, re.I) or _OTHER_MEASUREMENT.search(quote)
            or _MEASUREMENT_NEGATION.search(quote)):
        return False
    basis = source["basis"]
    if basis == "mom_sa" and _UNADJUSTED.search(quote):
        return False
    if role == "expectation":
        forecast_words = list(_FORECAST_WORDS.finditer(quote))
        if not forecast_words or any(_NON_OPERATIVE_PREFIX.search(quote[:word.start()]) for word in forecast_words):
            return False
    elif _REPORTED_CLAUSE.search(quote) or _FORECAST_WORDS.search(quote):
        return False
    matched_basis = {candidate for candidate in _INFLATION_BASES if re.search(_MEASUREMENT_BASES[candidate], quote, re.I)}
    if indicator in {"us_core_cpi", "us_core_pce"} and re.search(r"\b(?:headline CPI|headline consumer prices?)\b", quote, re.I):
        return False
    if indicator == "us_cpi" and re.search(_INDICATOR_LABELS["us_core_cpi"], quote, re.I):
        return False
    period_in_document = False
    if role != "expectation" and basis == "mom_sa" and indicator in {"us_cpi", "us_core_cpi"}:
        month = datetime.strptime(source["period"], "%Y-%m").strftime("%B %Y")
        if re.search(rf"\bCONSUMER PRICE INDEX\s*[-–—]\s*{month}\b", source_text, re.I):
            month_name, year = month.split()
            period_in_document = bool(re.search(rf"\b{month_name}\b(?!\s+(?!{year}\b)\d{{4}}\b)", quote, re.I))
            if not matched_basis and re.search(r"on a seasonally adjusted basis", source_text, re.I):
                matched_basis = {"mom_sa"}
    if role != "expectation" and indicator == "in_rbi_policy_repo_rate":
        decision = datetime.strptime(source["period"], "%Y-%m-%d")
        period_in_document = (re.search(rf"\bDate\s*:\s*{decision:%b}\s+0?{decision.day}, {decision.year}\b", source_text, re.I)
                              and re.search(r"\bResolution of the Monetary Policy Committee\b", source_text, re.I))
    if basis in _INFLATION_BASES and matched_basis != {basis}:
        return False
    return _claims_number(quote, source, period_in_document=period_in_document, respect_direction=True)


def _claims_number(quote, observation, *, period_in_document=False, respect_direction=False):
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
    if not period_in_document and not any("".join(term.split()) in compact_quote for term in periods):
        return False
    label = observation.get("source_label")
    if label is not None and (not isinstance(label, str) or _normalize(label) not in quote):
        return False
    amounts = set()
    for match in re.finditer(expression, quote, re.IGNORECASE):
        token = match[1].replace(",", "")
        number = float(token)
        if respect_direction:
            prefix = quote[:match.start(1)]
            if _BOUND_ONLY.search(prefix):
                return False
            if _DECLINE.search(prefix) or _DECLINE_AFTER_AMOUNT.search(quote[match.end():]):
                if token.startswith("+"):
                    return False
                number = -abs(number)
        amounts.add(number)
    return amounts == {value}


def checked_material_roles(item, read):
    if material_error(item) or read is None:
        return frozenset()
    material = item["material"]
    schema_version = material["schema_version"]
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
            raw, receipt, media = _read_packet(read, digest, schema_version=schema_version)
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
                # v1 requires verbatim headline + summary in source_text;
                # cross-lingual records (schema_version == 2 or verification_mode == "cross_lingual_v2")
                # match the original-language quote verbatim without requiring Chinese headline/summary
                # inside foreign-language bytes.
                is_cross_lingual = schema_version == 2 or item.get("verification_mode") == "cross_lingual_v2"
                if not is_cross_lingual and (headline not in source_text or summary not in source_text):
                    continue
                if notice := item.get("official_notice_id"):
                    if not isinstance(notice, str) or _normalize(notice) not in source_text:
                        continue
                if "amends" in item:
                    reference = item["amends"]
                    if (not isinstance(reference, dict) or not isinstance(reference.get("quote"), str)
                            or _normalize(reference["quote"]) not in source_text):
                        continue
                status = item["status"].strip().lower()
                if status in _STATUS_WORDS:
                    statement = _normalize(reference["quote"]) if "amends" in item else quote
                    literal = _normalize(reference["reference"]) if "amends" in item else None
                    if (not _operative_status(f"{headline}。{summary}", status)
                            or not any(_operative_status(clause, status, literal)
                                       for clause in _quote_statements(source_text, statement))):
                        continue
                actual = item.get("actual")
                if isinstance(actual, dict) and actual.get("source_url", item["source_url"]) == item["source_url"]:
                    if not _typed_claim(item, quote, actual, "actual", source_text):
                        continue
            elif not _typed_claim(item, quote, source, role, source_text):
                continue
            checked.add(role)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError):
            continue
    return frozenset(checked)
