"""Reader correction to the December 2 evening US rates/earnings brief; the sealed source remains intact."""
from __future__ import annotations

from hashlib import sha256
from html import escape
import json

if __package__:
    from .gir_core.correction_registry import load_correction_manifest
else:
    from gir_core.correction_registry import load_correction_manifest


_PAYLOAD = load_correction_manifest("policy_claim_review")["payload"]

BRIEF_ID: str = _PAYLOAD["brief_id"]
ORIGINAL_SHA256: str = _PAYLOAD["original_sha256"]
ORIGINAL: str = _PAYLOAD["original_url"]
DISPLAY: dict[str, str] = dict(_PAYLOAD["display"])
IMPACT: str = _PAYLOAD["impact"]

# Each link establishes only the fact described beside it, never a different market price.
CLAIMS: tuple[tuple[str, str, str, str, str], ...] = tuple(
    (str(row[0]), str(row[1]), str(row[2]), str(row[3]), str(row[4]))
    for row in _PAYLOAD["claims"]
)


def applies(brief):
    if brief.get("id") != BRIEF_ID:
        return False
    raw = json.dumps(brief, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return sha256(raw).hexdigest() == ORIGINAL_SHA256


def details(brief):
    if not applies(brief):
        return ""
    rows = []
    for title, status, evidence, source_name, source_url in CLAIMS:
        link = f' <a href="{escape(source_url, quote=True)}">{escape(source_name)}</a>' if source_url else ""
        rows.append(f"<li><strong>{escape(title)}（{escape(status)}）</strong>。{escape(evidence)}{link}</li>")
    return (
        '<details class="pcal-brief-row"><summary>逐项查看事实、日程和待核报价</summary>'
        '<p>原刊报价观察时刻为北京时间 12 月 2 日 17:00，即美东 04:00。'
        '以下为事后核对记录，日程按当时已公布的安排列示。首发所列的 VIX 历史日线仅覆盖波动率。</p>'
        f'<ul>{"".join(rows)}</ul><p><a href="{ORIGINAL}">查阅未改动的首发简报</a></p></details>'
    )
