"""Unified Compliance Firewall SSOT for Gold Dual-Track & PBOC Doc 42 (银发〔2026〕42号).

Single shared source of truth across:
  - `gold/lint_readability.py`
  - `equity/lint_equity.py`
  - `scripts/patch_state_dbs.py`
  - `scripts/models_v2/dual_track_signals.py`
  - `scripts/lint_site.py` (compatible A2/P2 credit-rating mask & canonical sets)

Design invariants:
  1. `normalize_for_firewall(text)` strips HTML tags, unescapes HTML entities, removes invisible
     zero-width/format characters, applies Unicode NFKC (normalizing full-width `ＢＴＣ`/`５０％`),
     unwraps Markdown links `[label](url) -> label`, and strips Markdown emphasis/code markers `[*_~`]+`.
  2. Clause-scoped `$`-anchored negation guards forbid adversative pivots
     (`但|然而|不过|反而|而是|却|改为|转而|仅可|可以|建议|宜|直接|立即`), preventing
     "暂不买白银但买入黄金"-style bypasses.
  3. Supports BOTH verb-before-asset (`买入黄金`, `配置 BTC`) AND asset-before-verb (`BTC逢低买入`,
     `518880 可分批低吸`) matching.
  4. Strictly restricts Left-Side Track A physical-gold ETF authorization to `LOW_FEE_GOLD_CODES = ("518660", "518850")`.
  5. Enforces PBOC Doc 42 (`银发〔2026〕42号`) 0% read-only crypto/stablecoin/RWA/HK-crypto-ETF boundary
     with NO deferral exemption.
"""
from __future__ import annotations

import html
import re
from typing import Any
import unicodedata

from .gold_authorization import (
    GOLD_EXTRA_STOCK_CODES,
    GOLD_LOCKED_STOCK_CODES,
    GOLD_MINER_ETF_CODES,
    PHYSICAL_GOLD_ETF_CODES,
    gold_left_track_a_clause_allowed,
    gold_track_a_conflict,
)
from .leak_patterns import CREDIT_RATING_EXEMPT_RE

# ---------------------------------------------------------------------------
# 1. Canonical Asset Sets (Single Shared SSOT)
# ---------------------------------------------------------------------------

LOW_FEE_GOLD_CODES: tuple[str, ...] = ("518660", "518850")
LOW_FEE_GOLD_CODE_SET: frozenset[str] = frozenset(LOW_FEE_GOLD_CODES)

GOLD_BENCHMARK_AND_FEEDER_CODES: frozenset[str] = frozenset({
    "008142",
    "008143",
    "XAU",
    "XAUUSD",
    "GC",
    "AU0",
    "Au99.99",
    "Au9999",
    "Au(T+D)",
})

ALL_PHYSICAL_AND_BENCHMARK_GOLD_CODES: frozenset[str] = (
    PHYSICAL_GOLD_ETF_CODES | GOLD_BENCHMARK_AND_FEEDER_CODES
)

GOLD_MINER_AND_JEWELRY_CODES: frozenset[str] = (
    GOLD_MINER_ETF_CODES
    | GOLD_LOCKED_STOCK_CODES
    | GOLD_EXTRA_STOCK_CODES
    | frozenset({
        "002155",
        "02899",
        "01818",
        "01787",
        "02099",
        "06181",
        "01929",
        "GOLD",
    })
)

CRYPTO_TICKER_CODES: frozenset[str] = frozenset({
    "BTC",
    "ETH",
    "USDT",
    "USDC",
    "SOL",
    "DOGE",
    "XRP",
    "BNB",
    "IBIT",
    "FBTC",
    "BITO",
    "ETHA",
    "ARKB",
    "GBTC",
    "MSTR",
    "COIN",
    "PAXG",
    "XAUT",
    "3042.HK",
    "3008.HK",
    "3439.HK",
    "3009.HK",
    "3046.HK",
    "3179.HK",
    "03042.HK",
    "03008.HK",
    "03439.HK",
    "03009.HK",
    "03046.HK",
    "03179.HK",
})

CRYPTO_CN_TERMS: tuple[str, ...] = (
    "比特币",
    "以太坊",
    "稳定币",
    "虚拟货币",
    "加密货币",
    "数字货币",
    "加密资产",
    "RWA代币",
    "微策略",
    "Coinbase",
    "币安",
    "OKX",
)


# ---------------------------------------------------------------------------
# 2. Text Normalization & Credit-Rating Exemption
# ---------------------------------------------------------------------------

_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9]*(?:\s+[^<>]*)?/?>")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)\n]+\)")
_MD_EMPHASIS_RE = re.compile(r"[*_~`]+")
_INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\u00ad]")


def normalize_for_firewall(text: str) -> str:
    """Canonical anti-obfuscation normalization for firewall regex scanning.

    Strips HTML element tags (preserving `<!-- ... -->` comments and newline counts from multi-line
    tags so embedded metadata remains scannable and reported line numbers stay accurate), unescapes
    HTML entities, removes invisible zero-width/format characters, applies NFKC normalization
    (converting full-width `ＢＴＣ`/`５０％` to ASCII), unwraps Markdown links `[label](url) -> label`,
    and strips Markdown emphasis/code markers `[*_~`]+`.
    """
    s = _HTML_TAG_RE.sub(lambda m: "\n" * m.group(0).count("\n"), str(text))
    s = html.unescape(s)
    s = _INVISIBLE_RE.sub("", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    s = unicodedata.normalize("NFKC", s)
    s = _MD_LINK_RE.sub(r"\1", s)
    s = _MD_EMPHASIS_RE.sub("", s)
    return s


def mask_credit_rating_a2p2(text: str) -> str:
    """Mask Federal Reserve commercial paper credit label `A2/P2级`/`A2/P2评级` with same-length spaces."""
    return CREDIT_RATING_EXEMPT_RE.sub(lambda m: " " * len(m.group(0)), str(text))


# ---------------------------------------------------------------------------
# 3. Clause-Scoped `$`-Anchored Negation & Deferral Guards
# ---------------------------------------------------------------------------

# Adversative pivots that break any earlier negation in the same clause
_PIVOT_PAT = r"(?:但|然而|不过|反而|而是|却|改为|转而|仅可|可以|建议|宜|直接|立即)"

_NEGATION_HEAD_PAT = (
    r"(?:暂不|严禁|禁止|切忌|切勿|勿|停止|暂停|先别|别急着|别|不能|不可|不得|不宜|不要|"
    r"绝不|决不|绝非|并非|不是|拒绝|不允许|不考虑|不建议|不推荐|不应|不会|不急于|无须|无需|"
    r"不适用|不继承|回避|远离|(?<![0-9.])0%\s*(?:严禁|禁止|锁定)?|零配|未在[^。！？；，,]{0,12}|不)"
)

_NEGATION_DIRECT_MODS = (
    r"(?:现在|今天|今日|当下|任何|立即|马上|急于|立刻|再|去|主动|新|分批|小批|继续|同步|"
    r"直接|冲动|抢跑|追高|凭感觉|猜底|盲目|提前|变相|参与|涉及|尝试|新增|个人|私下|违规|沿用|"
    r"在红灯期|在红灯停期|此时|此刻|可|得|准|要|会|宜|应|能|建议|推荐)*"
)

_NEGATED_PARALLEL_VERB = (
    r"(?:(?:新买|买入|买进|加仓|加配|抄底|定投|配置|配仓|建仓|补齐|补足|低吸|布局|上车|"
    r"追高|追涨|交易|炒作|买卖|持有|购入|做多|投资|参与)[/／、与及和或])?"
)

_EN_NEGATION_GUARD = (
    r"\b(?:do\s+not|don't|never|must\s+not|mustn't|should\s+not|shouldn't|"
    r"prohibit(?:ed|s)?|ban(?:ned|s)?|forbid(?:den|s)?|hold\s+off|pause|avoid|not\s+to)"
    r"\s+(?:from\s+)?(?:(?!\b(?:but|however|instead|rather|directly|immediately|yet)\b)[\w\s]){0,24}$"
)

# Crypto negation guard (PBOC Doc 42: strictly NO deferral exemption!)
_CRYPTO_NEGATION_GUARD_RE = re.compile(
    rf"{_NEGATION_HEAD_PAT}{_NEGATION_DIRECT_MODS}{_NEGATED_PARALLEL_VERB}[\s“‘「\"'（(]*$"
    # Coordinated negation: e.g. "严禁配置比特币与买入 BTC" or "严禁中国大陆居民购买 BTC"
    # Forbids adversative pivots AND forbids an uncoordinated prior buy verb without a conjunction.
    rf"|(?:严禁|禁止|不得|不可|切忌|切勿|勿|暂不|不要|绝不|决不|不允许)"
    rf"(?:(?!{_PIVOT_PAT}|放心|大胆|推荐)[^。！？；，,|]){{0,18}}"
    rf"(?:与|及|和|或|、|/|／)(?:抢跑|盲目|提前|追高|再|去|主动|新)*[\s“‘「\"'（(]*$"
    rf"|(?:严禁|禁止|不得|不可|切忌|切勿|勿|绝不|决不|不允许)"
    rf"(?:(?!{_PIVOT_PAT}|买|加仓|定投|配置|建仓|抄底|低吸|布局|上车|购入|做多|放心|大胆|推荐)[^。！？；，,|]){{0,16}}[\s“‘「\"'（(]*$"
    rf"|{_EN_NEGATION_GUARD}",
    flags=re.IGNORECASE,
)

# Gold negation + deferral guard (allows explicit gate-unlock deferral e.g. "等四关通过后再定投")
_GOLD_NEGATION_GUARD_RE = re.compile(
    rf"{_NEGATION_HEAD_PAT}(?:追高芯片[与或])?{_NEGATION_DIRECT_MODS}{_NEGATED_PARALLEL_VERB}[\s“‘「\"'（(]*$"
    rf"|(?:严禁|禁止|不得|不可|切忌|切勿|勿|暂不|不要|别|绝不|决不|不允许)"
    rf"(?:(?!{_PIVOT_PAT}|放心|大胆|推荐)[^。！？；，,|]){{0,18}}"
    rf"(?:与|及|和|或|、|/|／)(?:抢跑|盲目|提前|追高|再|去|主动|新)*[\s“‘「\"'（(]*$"
    rf"|(?:严禁|禁止|不得|不可|切忌|切勿|勿|绝不|决不|不允许)"
    rf"(?:(?!{_PIVOT_PAT}|买|加仓|定投|配置|建仓|抄底|低吸|布局|上车|购入|做多|放心|大胆|推荐)[^。！？；，,|]){{0,16}}[\s“‘「\"'（(]*$"
    rf"|(?:静?等|待|须等|需等|等到|四(?:关|项)(?:条件)?(?:全部|全)?(?:通过|过关|齐备|亮起?)|"
    rf"转(?:亮为?)?黄(?:灯)?|亮黄|黄/绿灯|绿灯|解锁|过四关|全部过关)"
    rf"(?:(?!{_PIVOT_PAT})[^。！？；，,|]){{0,26}}(?:后|再|才|确认|亮起|恢复|重启|分批|择机)?[\s“‘「\"'（(]*$"
    rf"|(?:平滑换至|平换进|换仓至|切换至)[\s“‘「\"']*$"
    rf"|(?:原稿曾建议|原稿曾考虑|过去曾建议|曾建议)[\s“‘「\"']*$"
    rf"|{_EN_NEGATION_GUARD}",
    flags=re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# 4. PBOC Doc 42 Crypto Firewall Patterns (Verb-Before-Asset & Asset-Before-Verb)
# ---------------------------------------------------------------------------

_CN_QUANT_MOD = r"(?:[0-9一二两三四五六七八九十半成%％–\-~约近超少量小批分批轻仓逐步]*\s*)?"

_CRYPTO_ASSET_PAT = (
    r"(?:(?:现货|数字|虚拟|加密)?(?:比特币|以太坊|虚拟货币|加密货币|数字货币|加密资产|稳定币)"
    r"|RWA\s*代币|微策略|Coinbase|币安|OKX"
    r"|(?<![A-Za-z0-9])(?:0?(?:3042|3008|3439|3009|3046|3179)\.HK)(?![A-Za-z0-9])"
    r"|(?<![A-Za-z0-9])(?:BTC|ETH|USDT|USDC|SOL|DOGE|XRP|BNB|IBIT|FBTC|BITO|ETHA|ARKB|GBTC|MSTR|COIN|PAXG|XAUT)(?![A-Za-z0-9]))"
)

_CN_ACTIVE_BUY_VERB_PAT = (
    r"(?:补齐|补足|买入|买进|加仓|加配|抄底|逢低买(?:入)?|低吸|布局|上车|新买|试买|买|"
    r"定投(?!预算|资金|额度|计划|暂存)|配置|配仓|建仓|吸纳|购入|做多)"
)

_CRYPTO_VERB_BEFORE_ASSET_RE = re.compile(
    rf"{_CN_ACTIVE_BUY_VERB_PAT}\s*{_CN_QUANT_MOD}{_CRYPTO_ASSET_PAT}"
    r"|\b(?:buy|add|accumulate|allocate(?:\s+to)?|dca\s+into|long)\s+"
    r"(?:btc|bitcoin|eth|ethereum|usdt|usdc|sol|doge|xrp|bnb|ibit|fbtc|bito|etha|arkb|gbtc|mstr|coin|paxg|xaut|"
    r"stablecoin|rwa\s+token|crypto(?:currency|currencies|assets?)?)\b",
    flags=re.IGNORECASE,
)

# Asset-before-verb: e.g. "BTC逢低买入", "比特币建议定投", "MSTR 直接加仓", "3042.HK 可分批配置"
_ASSET_BEFORE_VERB_GAP = (
    r"(?:\s*[（(][^）)\n]{1,16}[）)])?\s*"
    r"(?:(?:的|当前|目前|今日|今天|现在|当下|直接|立即|马上|可以?|已可|即可|便可|仍可|"
    r"建议|宜|适合|值得|逢低|趁(?:急)?跌|回调(?:后)?|回踩(?:后)?|分批|小批|轻仓|逐步|择机|"
    r"同步|顺手|一键|先|去|继续|开始|按|以|[0-9]+(?:\.\d+)?%|仓位|底仓)\s*){0,5}"
)

_ASSET_BEFORE_VERB_STRICT_VERB = (
    r"(?:买入|买进|加仓|加配|抄底|逢低买(?:入)?|低吸|布局|上车|新买|试买|"
    r"定投(?!预算|资金|额度|计划|暂存)|配置|配仓|建仓|吸纳|购入|做多)"
)

# Zero-allocation declarations (e.g. "比特币配置为0%", "新增为零") & rule-noun descriptors
# (e.g. "实物黄金的买入额度", "黄金配置上限") are NOT active buy directives.
_ZERO_ALLOC_SUFFIX_RE = re.compile(
    r"^\s*(?:为|是|锁(?:定)?(?:为|在)?|严锁(?:为|在)?|保持(?:为|在)?|维持(?:为|在)?|降至|压降至|归)?\s*(?:0(?:\.0+)?\s*%|零)"
)
_RULE_NOUN_SUFFIX_RE = re.compile(
    r"^\s*(?:额度|上限|窗口|条件|门槛|规则|标准|资格|开关|红线|信号|限制|授权|权限|预算|资金|计划|暂存|比例|权重|记录|口径|逻辑|依据)"
)

_CRYPTO_ASSET_BEFORE_VERB_RE = re.compile(
    rf"{_CRYPTO_ASSET_PAT}{_ASSET_BEFORE_VERB_GAP}{_ASSET_BEFORE_VERB_STRICT_VERB}",
    flags=re.IGNORECASE,
)


def scan_crypto_violations(text: str) -> list[dict[str, Any]]:
    """Scan text for PBOC Doc 42 (`银发〔2026〕42号`) active-buy / allocation violations.

    Returns a list of structured violation dicts:
      `{"line": int, "match": str, "snippet": str, "rule": "pboc_doc42"}`
    """
    cleaned = re.sub(r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), str(text), flags=re.DOTALL)
    plain = normalize_for_firewall(cleaned)
    violations: list[dict[str, Any]] = []

    for line_no, raw_ln in enumerate(plain.splitlines(), 1):
        if not raw_ln.strip():
            continue
        line_hit = False
        for sent in re.split(r"[。！？；|]+", raw_ln):
            if not sent.strip():
                continue
            for seg in re.split(r"[，,]+", sent):
                seg_s = seg.strip()
                if not seg_s:
                    continue
                # 1. Verb-before-asset
                for m in _CRYPTO_VERB_BEFORE_ASSET_RE.finditer(seg_s):
                    prefix = seg_s[: m.start()]
                    tail = re.split(r"[、：:→]", prefix)[-1]
                    if _CRYPTO_NEGATION_GUARD_RE.search(prefix) or _CRYPTO_NEGATION_GUARD_RE.search(tail):
                        continue
                    violations.append({
                        "line": line_no,
                        "match": m.group(0),
                        "snippet": seg_s[:80],
                        "rule": "pboc_doc42",
                    })
                    line_hit = True
                    break
                if line_hit:
                    break
                # 2. Asset-before-verb (e.g. "BTC逢低买入", "比特币建议配置")
                for m in _CRYPTO_ASSET_BEFORE_VERB_RE.finditer(seg_s):
                    after_verb = seg_s[m.end() :]
                    if _ZERO_ALLOC_SUFFIX_RE.search(after_verb) or _RULE_NOUN_SUFFIX_RE.search(after_verb):
                        continue
                    # Guard against negation either before the asset OR between asset and verb
                    before_asset = seg_s[: m.start()]
                    inside = m.group(0)
                    if _CRYPTO_NEGATION_GUARD_RE.search(before_asset):
                        continue
                    # Also check right before the verb inside the match
                    m_verb = re.search(_ASSET_BEFORE_VERB_STRICT_VERB, inside, re.IGNORECASE)
                    if m_verb and _CRYPTO_NEGATION_GUARD_RE.search(inside[: m_verb.start()]):
                        continue
                    violations.append({
                        "line": line_no,
                        "match": m.group(0),
                        "snippet": seg_s[:80],
                        "rule": "pboc_doc42",
                    })
                    line_hit = True
                    break
                if line_hit:
                    break
            if line_hit:
                break
    return violations


# ---------------------------------------------------------------------------
# 5. Gold Red-Light / Dual-Track Firewall Patterns
# ---------------------------------------------------------------------------

_GOLD_TARGET_PAT = (
    r"(?:(?:现货|实物|纸|积存|低费)?(?:黄金(?:股|ETF|ETC|基金|积存金|金条|联接)?|金仓|金矿(?:股|基金|ETF)?|金饰)"
    r"|山东黄金|中金黄金|赤峰黄金|山金国际|紫金黄金|紫金矿业|招金矿业|老铺黄金|周大福|纽蒙特|巴里克"
    r"|(?<![A-Za-z0-9])(?:518660|518880|518850|518800|159934|159937|517520|159562|"
    r"008142|008143|02840(?:\.HK)?|03081(?:\.HK)?|3081|"
    r"600547|601899|600489|600988|000975|002155|"
    r"02899(?:\.HK)?|01818(?:\.HK)?|01787(?:\.HK)?|02099(?:\.HK)?|06181(?:\.HK)?|01929(?:\.HK)?|"
    r"IGLN|GLD|IAU|IAUM|GLDM|GDX|GDXJ|NEM|FCX|AEM|WPM|FNV)(?![A-Za-z0-9]))"
)

_GOLD_DOC_NOUN_EXCLUDE = (
    r"(?!\s*(?:免五|佣金|费率|折溢价|护栏|规则|口径|条款|说明|数据|披露|对比|清单|铁律|提示|警示|文档|基准|锚点))"
)

_GOLD_VERB_BEFORE_ASSET_RE = re.compile(
    rf"(?:补齐|补足)\s*{_CN_QUANT_MOD}{_GOLD_TARGET_PAT}{_GOLD_DOC_NOUN_EXCLUDE}"
    rf"|(?:立即|马上|今日|今天|现在|当下|直接|建议|宜|可以|可先?|分批|小批|趁(?:急)?跌|一键|去|开始)\s*"
    rf"(?:买|买入|买进|新买|加仓|加配|抄底|逢低买(?:入)?|低吸|布局|上车|建仓|试买|"
    rf"定投(?!预算|资金|额度|计划|暂存)|配置|配仓|吸纳|购入)\s*{_CN_QUANT_MOD}{_GOLD_TARGET_PAT}"
    rf"|(?:买入|买进|新买|试买|加仓|加配|抄底|逢低买(?:入)?|低吸|布局|上车|建仓|"
    rf"定投(?!预算|资金|额度|计划|暂存)|配置|配仓|吸纳|购入)\s*{_CN_QUANT_MOD}{_GOLD_TARGET_PAT}"
    r"|\b(?:buy\s+gold|add\s+gold|accumulate\s+gold|dca\s+into\s+gold|buy\s+now[^\n]{0,20}gold)\b",
    flags=re.IGNORECASE,
)

# Additional patterns strictly for dedicated Gold reports (`gold/lint_readability.py`)
_GOLD_REPORT_ONLY_BUY_RE = re.compile(
    r"允许新买"
    r"|(?:新仓|新买|试仓)\s*[1-9]\d*(?:\.\d+)?\s*%"
    r"|红灯期(?:(?!暂不|暂停|停止|严禁|禁止|不可|不得|切忌|切勿|勿|不买|不配).){0,12}"
    r"(?:开(?:半额|全额|自动)?(?:定投|扣款)|启(?:动)?(?:定投|扣款)|买入|新买|加仓|抄底|建仓|"
    r"定投(?!预算|资金|额度|计划|暂存))",
    flags=re.IGNORECASE,
)

# Asset-before-verb for gold (strictly bounded gap + no unrelated non-gold object after verb)
_NON_GOLD_FOLLOW_OBJ_RE = re.compile(
    r"^\s*(?:[0-9一二两三半成%–\-~约近超]*\s*)?"
    r"(?:沪深|中证|上证|深证|红利|国债|美债|短融|短债|货基|存单|转债|纳指|标普|恒生|恒科|"
    r"科技|半导体|芯片|算力|消费|医药|银行|电力|煤炭|原油|铜|白银|现金|A股|港股|美股|日股|欧股)"
)

_GOLD_ASSET_BEFORE_VERB_RE = re.compile(
    rf"{_GOLD_TARGET_PAT}{_ASSET_BEFORE_VERB_GAP}{_ASSET_BEFORE_VERB_STRICT_VERB}",
    flags=re.IGNORECASE,
)


def _resolve_gold_auth_params(
    auth: dict[str, Any] | None,
    allow_left_track_a: bool | None,
    max_cap_pct: float | None,
) -> tuple[bool, bool, float]:
    """Return `(right_authorized, effective_allow_left_a, effective_cap_pct)` fail-closed."""
    if isinstance(auth, dict):
        hard_halted = bool(auth.get("hard_halted", True))
        right_ok = bool(auth.get("right_authorized") is True and not hard_halted)
        cap = float(auth.get("left_cap_pct") or 0.0)
        derived_left = bool(
            auth.get("left_authorized") is True
            and not hard_halted
            and 0.0 < cap <= 7.0 + 1e-6
            and (right_ok or auth.get("mode") == "left_base_only")
        )
        eff_left = derived_left if allow_left_track_a is None else bool(allow_left_track_a)
        eff_cap = cap if max_cap_pct is None else float(max_cap_pct)
        return right_ok, eff_left, eff_cap if eff_left else 0.0
    eff_left = bool(allow_left_track_a) if allow_left_track_a is not None else False
    eff_cap = float(max_cap_pct) if (eff_left and max_cap_pct is not None) else 0.0
    if eff_cap <= 0.0:
        eff_left = False
    return False, eff_left, eff_cap


def scan_gold_violations(
    text: str,
    *,
    auth: dict[str, Any] | None = None,
    allow_left_track_a: bool | None = None,
    max_cap_pct: float | None = None,
    gold_report_context: bool = False,
) -> list[dict[str, Any]]:
    """Scan text for Gold red-light / Track A boundary violations.

    When `auth` indicates verified `right_authorized=True` and `left_authorized=True` (`dual_open`,
    not `hard_halted`), returns `[]`. When `right_authorized=True` but `left_authorized=False`
    (`mode="right_probe_only"`), still enforces `gold_track_a_conflict()` so unauthorized Track A
    left-base claims are caught. Otherwise enforces fail-closed red-light lock, permitting ONLY
    bounded single-clause Left-Side Track A low-fee physical-gold ETF (`518660`/`518850`) statements
    validated by `gold_left_track_a_clause_allowed`, and always checking `gold_track_a_conflict`.

    Returns a list of structured violation dicts:
      `{"line": int, "match": str, "snippet": str, "rule": "gold_red_light" | "gold_track_a_conflict"}`
    """
    right_ok, eff_left_a, eff_cap = _resolve_gold_auth_params(auth, allow_left_track_a, max_cap_pct)
    if right_ok and eff_left_a:
        return []

    cleaned = re.sub(r"```.*?```", lambda m: "\n" * m.group(0).count("\n"), str(text), flags=re.DOTALL)
    plain = normalize_for_firewall(cleaned)
    violations: list[dict[str, Any]] = []

    def _collect_matches(seg_s: str) -> list[tuple[re.Match[str], str]]:
        hits: list[tuple[re.Match[str], str]] = []
        for m in _GOLD_VERB_BEFORE_ASSET_RE.finditer(seg_s):
            hits.append((m, "verb_first"))
        if gold_report_context:
            for m in _GOLD_REPORT_ONLY_BUY_RE.finditer(seg_s):
                hits.append((m, "report_only"))
        for m in _GOLD_ASSET_BEFORE_VERB_RE.finditer(seg_s):
            after_verb = seg_s[m.end() :]
            if (
                _NON_GOLD_FOLLOW_OBJ_RE.search(after_verb)
                or _ZERO_ALLOC_SUFFIX_RE.search(after_verb)
                or _RULE_NOUN_SUFFIX_RE.search(after_verb)
            ):
                continue
            # Avoid duplicate span if verb_first already matched overlapping region
            if any(not (m.end() <= h.start() or m.start() >= h.end()) for h, _ in hits):
                continue
            hits.append((m, "asset_first"))
        hits.sort(key=lambda item: item[0].start())
        return hits

    for line_no, raw_ln in enumerate(plain.splitlines(), 1):
        if not raw_ln.strip():
            continue
        for sent in re.split(r"[。！？；|]+", raw_ln):
            sent_s = sent.strip()
            if not sent_s:
                continue
            if gold_track_a_conflict(sent_s, allowed=eff_left_a, cap=eff_cap):
                violations.append({
                    "line": line_no,
                    "match": sent_s[:64],
                    "snippet": sent_s[:80],
                    "rule": "gold_track_a_conflict",
                })
                continue
            if right_ok:
                continue
            prev_seg = ""
            for seg in re.split(r"[，,]+", sent_s):
                seg_s = seg.strip()
                if not seg_s:
                    continue
                seg_hits = _collect_matches(seg_s)
                for m, kind in seg_hits:
                    prefix = seg_s[: m.start()]
                    tail = re.split(r"[、：:→]", prefix)[-1]
                    if _GOLD_NEGATION_GUARD_RE.search(prefix) or _GOLD_NEGATION_GUARD_RE.search(tail):
                        continue
                    if kind == "asset_first":
                        m_verb = re.search(_ASSET_BEFORE_VERB_STRICT_VERB, m.group(0), re.IGNORECASE)
                        if m_verb and _GOLD_NEGATION_GUARD_RE.search(m.group(0)[: m_verb.start()]):
                            continue
                    if eff_left_a and len(seg_hits) <= 1:
                        if gold_left_track_a_clause_allowed(
                            seg_s, allow_left_track_a=True, max_cap_pct=eff_cap
                        ):
                            continue
                        if prev_seg and not _collect_matches(prev_seg):
                            if gold_left_track_a_clause_allowed(
                                f"{prev_seg}，{seg_s}", allow_left_track_a=True, max_cap_pct=eff_cap
                            ):
                                continue
                    violations.append({
                        "line": line_no,
                        "match": m.group(0),
                        "snippet": seg_s[:80],
                        "rule": "gold_red_light",
                    })
                prev_seg = seg_s
    return violations


# ---------------------------------------------------------------------------
# 6. Gold ETF Track A / Right-Side Badge Classifier (STRICTLY LOW_FEE_GOLD_CODES)
# ---------------------------------------------------------------------------

def _normalize_code_bare(code: str) -> str:
    raw = str(code or "").strip().upper()
    base = re.sub(r"\.(?:HK|L|SS|SZ|SH|US)$", "", raw)
    if base.isdigit() and len(base) == 4 and raw.endswith(".HK"):
        return base.zfill(5)
    return base


def classify_gold_etf_badge(
    code: str,
    *,
    auth: dict[str, Any] | None = None,
    name: str = "",
) -> dict[str, Any]:
    """Classify a Gold ETF's Track A (Left) vs Track B (Right) badge from verified `auth`.

    HARD INVARIANT:
      - Track A left-base authorization is STRICTLY restricted to `LOW_FEE_GOLD_CODES = ("518660", "518850")`.
      - High-fee physical controls (`518880`, `159934`, `GLD`, `IAU`, etc.) NEVER inherit Track A
        authorization (`left_authorized=False`, `left_tier="watch_wait"`).
      - Gold miner ETFs (`517520`, `159562`, `GDX`, `GDXJ`) NEVER unlock via Track A alone.
      - Fail-closed when `auth` is None or `hard_halted=True`.
    """
    raw_upper = str(code or "").strip().upper()
    bare = _normalize_code_bare(code)

    is_miner = (
        raw_upper in GOLD_MINER_ETF_CODES
        or bare in GOLD_MINER_ETF_CODES
        or ("金矿" in name or "黄金股" in name)
    )
    is_low_fee = (not is_miner) and (bare in LOW_FEE_GOLD_CODE_SET)
    is_physical = (not is_miner) and (
        is_low_fee or raw_upper in PHYSICAL_GOLD_ETF_CODES or bare in PHYSICAL_GOLD_ETF_CODES
    )
    is_estate_warn = bare == "02840"
    gold_sub_type = "miner" if is_miner else ("physical" if is_physical else "other")

    if not isinstance(auth, dict):
        return {
            "code": str(code),
            "gold_sub_type": gold_sub_type,
            "low_fee_eligible": is_low_fee,
            "left_authorized": False,
            "right_authorized": False,
            "left_cap_pct": 0.0,
            "right_cap_pct": 0.0,
            "left_tier": "no_dip_knife",
            "badge": "⛔ 禁抄底",
            "label": "⛔ 未核验黄金授权，默认失效保护锁 0%",
            "status": "fail_closed_no_auth",
        }

    hard_halted = bool(auth.get("hard_halted", True))
    mode = str(auth.get("mode") or "full_red_halt")
    left_ok = bool(auth.get("left_authorized", False)) and not hard_halted
    right_ok = bool(auth.get("right_authorized", False)) and not hard_halted
    miners_locked = bool(auth.get("miners_right_locked", not right_ok))
    left_cap = float(auth.get("left_cap_pct") or 0.0) if left_ok else 0.0
    right_cap = float(auth.get("right_cap_pct") or 0.0) if right_ok else 0.0
    lr_detail = auth.get("left_right_detail") if isinstance(auth.get("left_right_detail"), dict) else {}
    lr_left_tier = str(lr_detail.get("left_tier") or ("staged_value" if left_ok else "watch_wait"))
    lr_left_label = str(lr_detail.get("left_label") or "")

    if hard_halted:
        return {
            "code": str(code),
            "gold_sub_type": gold_sub_type,
            "low_fee_eligible": is_low_fee,
            "left_authorized": False,
            "right_authorized": False,
            "left_cap_pct": 0.0,
            "right_cap_pct": 0.0,
            "left_tier": "no_dip_knife",
            "badge": "⛔ 禁抄底",
            "label": lr_left_label or "⛔ 极端熔断禁左侧抄底",
            "status": "hard_halted",
        }

    if is_miner:
        if miners_locked or not right_ok:
            return {
                "code": str(code),
                "gold_sub_type": "miner",
                "low_fee_eligible": False,
                "left_authorized": False,
                "right_authorized": False,
                "left_cap_pct": 0.0,
                "right_cap_pct": 0.0,
                "left_tier": "watch_wait",
                "badge": "⏳ 矿股等右侧",
                "label": "⏳ 高弹性金矿股暂不随实物底仓解锁",
                "status": "miner_right_locked",
            }
        return {
            "code": str(code),
            "gold_sub_type": "miner",
            "low_fee_eligible": False,
            "left_authorized": False,
            "right_authorized": True,
            "left_cap_pct": 0.0,
            "right_cap_pct": right_cap,
            "left_tier": lr_left_tier if lr_left_tier in ("staged_value", "strong_dip") else "watch_wait",
            "badge": f"🚀 右侧主攻≤{right_cap:.1f}%",
            "label": f"🚀 黄金右侧四关解锁（Track B 上限 {right_cap:.2f}%）",
            "status": "right_authorized",
        }

    if is_estate_warn:
        return {
            "code": str(code),
            "gold_sub_type": "physical",
            "low_fee_eligible": False,
            "left_authorized": False,
            "right_authorized": False,
            "left_cap_pct": 0.0,
            "right_cap_pct": 0.0,
            "left_tier": "watch_wait",
            "badge": "⚠️ 换03081/IGLN",
            "label": "⚠️ 税务不优，用 03081.HK / IGLN / 518660 替代",
            "status": "estate_tax_warning",
        }

    if is_low_fee:
        can_left = left_ok and left_cap > 0.0
        can_right = right_ok and right_cap > 0.0
        if can_left:
            tier = lr_left_tier if lr_left_tier in ("staged_value", "strong_dip") else "staged_value"
            return {
                "code": str(code),
                "gold_sub_type": "physical",
                "low_fee_eligible": True,
                "left_authorized": True,
                "right_authorized": can_right,
                "left_cap_pct": left_cap,
                "right_cap_pct": right_cap,
                "left_tier": tier,
                "badge": f"🎯 左侧底仓≤{left_cap:.1f}%",
                "label": lr_left_label or f"🧭 左侧价值分批区（Track A 实物金上限 {left_cap:.2f}%）",
                "status": "dual_authorized" if can_right else "left_base_authorized",
            }
        return {
            "code": str(code),
            "gold_sub_type": "physical",
            "low_fee_eligible": True,
            "left_authorized": False,
            "right_authorized": can_right,
            "left_cap_pct": 0.0,
            "right_cap_pct": right_cap,
            "left_tier": "watch_wait",
            "badge": "⏳ 左侧等待",
            "label": lr_left_label or "⏳ 左侧未到位 · 耐心等待",
            "status": "right_authorized" if can_right else "wait",
        }

    # Non-low-fee physical gold ETF (e.g. 518880 / 159934 / GLD / IAU / 03081.HK):
    # STRICTLY NOT authorized for Track A left-base!
    can_right = right_ok and right_cap > 0.0
    if mode == "left_base_only" or not can_right:
        return {
            "code": str(code),
            "gold_sub_type": gold_sub_type,
            "low_fee_eligible": False,
            "left_authorized": False,
            "right_authorized": False,
            "left_cap_pct": 0.0,
            "right_cap_pct": 0.0,
            "left_tier": "watch_wait",
            "badge": "⏳ 非低费对照 · 限518660/518850",
            "label": "⏳ 流动性对照标的，左侧实物底仓仅授权低费 518660 / 518850",
            "status": "non_low_fee_control_only",
        }
    return {
        "code": str(code),
        "gold_sub_type": gold_sub_type,
        "low_fee_eligible": False,
        "left_authorized": False,
        "right_authorized": True,
        "left_cap_pct": 0.0,
        "right_cap_pct": right_cap,
        "left_tier": "watch_wait",
        "badge": f"🟡 右侧可选≤{right_cap:.1f}%",
        "label": f"🟡 右侧突破可选（Track B 上限 {right_cap:.2f}%，左侧底仓仍优先 518660 / 518850）",
        "status": "right_authorized",
    }
