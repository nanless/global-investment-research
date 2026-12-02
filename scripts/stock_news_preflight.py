"""Read-only review of a privately received issuer announcement before a new stock trial."""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
from html.parser import HTMLParser
import json
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from . import equity_challenger_trials as trials, equity_stock_challenger as stock_model
    from .gir_core import events
else:
    import equity_challenger_trials as trials
    import equity_stock_challenger as stock_model
    from gir_core import events


NY = ZoneInfo("America/New_York")
MARKET = "us-stock"
ISSUER = {"NVDA": "blogs.nvidia.com"}
POLICY = "equity/state/policy_calendar.json"


class AnnouncementHead(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_head = False
        self.values = {}

    def handle_starttag(self, tag, attrs):
        if tag == "head":
            self.in_head = True
        if not self.in_head:
            return
        fields = dict(attrs)
        if tag == "meta" and fields.get("property"):
            self.values.setdefault(fields["property"], []).append(fields.get("content"))
        if tag == "link" and fields.get("rel") == "canonical":
            self.values.setdefault("canonical", []).append(fields.get("href"))

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False

    def one(self, key):
        values = self.values.get(key, [])
        if len(values) != 1 or not values[0]:
            raise ValueError(f"发行人原文缺少唯一的 {key}")
        return values[0]


def verify_source(receipt, case, raw, at):
    """Bind the prepared candidate to one exact source response and an issuer identity."""
    ticker = receipt["ticker"]
    source = receipt["source_url"]
    url = urlsplit(source)
    body_hash = sha256(raw).hexdigest()
    if (ticker not in ISSUER or url.scheme != "https" or url.netloc != ISSUER[ticker]
            or not url.path.startswith("/blog/") or url.query or url.fragment
            or receipt["final_url"] != source or receipt["status"] != 200 or receipt["source_kind"] != "issuer"
            or receipt["bytes"] != len(raw) or receipt["sha256"] != body_hash
            or case["original_html_sha256"] != body_hash or case["status"] != "materials_only_unregistered"):
        raise ValueError("发行人、原件字节或收件凭证不匹配")

    head = AnnouncementHead()
    head.feed(raw.decode("utf-8"))
    published = trials.old.stamp(head.one("article:published_time"))
    received = trials.old.stamp(receipt["received_at"])
    requested = trials.old.stamp(receipt["requested_at"])
    prepared = trials.old.stamp(case["prepared_at"])
    if (head.one("canonical") != source or head.one("og:url") != source or head.one("og:site_name") != "NVIDIA Blog"
            or trials.old.stamp(receipt["published_at"]) != published
            or not published <= requested <= received <= prepared <= at):
        raise ValueError("发行人地址、发布时间或实际收件时钟不匹配")

    event, = case["event_records"]
    exposure = event.get("exposures") or []
    if (events.event_record_error(event) or event["source_kind"] != "issuer" or event["status"] != "confirmed"
            or event["source_url"] != source or trials.old.stamp(event["published_at"]) != published
            or trials.old.stamp(event["received_at"]) != received or "us_stock" not in event["affected_markets"]
            or not exposure or any(e["instrument_id"] != f"{MARKET}:{ticker}" or e["horizon_sessions"] not in (1, 5)
                                   for e in exposure)):
        raise ValueError("准备的事件与发行人、标的、期限或原文时点不匹配")

    if event.get("actual") is not None or event.get("expectation") is not None:
        raise ValueError("这一原文预检未核数值及事前预期，不能附带数值意外")
    if len({e["horizon_sessions"] for e in exposure}) != len(exposure):
        raise ValueError("准备记录对同一标的和期限提供了多条暴露")

    return event, {
        "instrument_id": f"{MARKET}:{ticker}", "raw_sha256": body_hash, "raw_size": len(raw),
        "issuer_title": head.one("og:title"), "source_url": source,
        "published_at": published.isoformat(), "received_at": received.isoformat(),
        "prepared_at": prepared.isoformat(),
    }


def _origin_state(root, case, now, market_state, instrument, horizons):
    rules = market_state.get("calendar_overrides") or []
    close = trials.old.stamp(case["required_close"])
    origin = close.astimezone(NY).date().isoformat()
    complete = trials.quote_sessions.closing_quote_available
    if (not complete(origin, MARKET, close.isoformat(), rules)
            or complete(origin, MARKET, (close - timedelta(microseconds=1)).isoformat(), rules)):
        raise ValueError("准备记录的起点收盘与挂牌市场时钟不匹配")
    strict = trials.deadline(MARKET, origin, rules, trials.equity_trial_clock.STRICT_US_CLOCK_VERSION)
    regular = trials.deadline(MARKET, origin, rules)
    if trials.old.stamp(case["latest_issue"]) != regular:
        raise ValueError("准备记录的登记时钟与正式规则不匹配")

    result = {
        "origin": origin, "origin_close": close.isoformat(), "strict_deadline": strict.isoformat(),
        "regular_deadline": regular.isoformat(), "matched_model_horizons": [],
    }
    if now < close:
        result["status"] = "awaiting_origin_close"
    elif now >= regular:
        result["status"] = "registration_window_closed"
    elif not horizons:
        result["status"] = "no_directional_exposure"
    else:
        result["status"] = "awaiting_frozen_model"

    # The regular model check verifies both CAS inputs and recomputes the stored report.
    try:
        model = stock_model.check(root)
        pack = stock_model.frozen(root / stock_model.old.ARCHIVE, model["inputs_sha256"])
    except (OSError, ValueError, KeyError):
        return result
    result.update(archived_market_close=model["through_by_market"].get(MARKET),
                  price_input_sha256=model["inputs_sha256"], price_input_captured_at=pack["captured_at"],
                  model_version=model["method_version"])
    captured = trials.old.stamp(pack["captured_at"])
    if (result["status"] != "awaiting_frozen_model" or result["archived_market_close"] != origin
            or not close <= captured <= now or pack["market_closes"].get(MARKET) != origin):
        return result

    raw_model = (root / trials.model_path("stock")).read_bytes()
    if json.loads(raw_model) != model:
        raise ValueError("个股模型在核验读取期间发生变化")
    _, rows, prices = trials.parse_model(root, "stock", raw_model)
    for row in rows.get(("stock", MARKET, origin), []):
        if row["key"] != instrument or row["target"] != "absolute" or row["horizon"] not in horizons:
            continue
        _, series = prices[("stock", MARKET, instrument, row["basis"])]
        security, benchmark = series.get(origin, (None, None))
        if trials.valid_price(security) and trials.valid_price(benchmark) and row.get("price_probability") is not None:
            result["matched_model_horizons"].append(row["horizon"])
    if set(result["matched_model_horizons"]) == set(horizons):
        result["status"] = "matched_frozen_origin"
    return result


def inspect(root, receipt, case, raw, at):
    """Show procurement and model-input readiness without issuing any forecast."""
    event, source = verify_source(receipt, case, raw, at)
    candidate = trials.stock_news_trial.eligible_events({"event_records": [event]}, at.isoformat())
    horizons = sorted({x["horizon_sessions"] for row in candidate for x in row["exposures"]
                       if x["direction"] in {"up", "down"}})
    with trials.state_read_lock(root):
        market_state = json.loads((root / trials.MARKET_STATE).read_bytes())
        policy = json.loads((root / POLICY).read_bytes())
        cutoff = min(trials.old.stamp(policy["as_of_cst"]), at)
        aligned = bool(policy.get("edition_id") and policy["edition_id"] == market_state.get("edition_id"))
        visible = trials.stock_news_trial.eligible_events(policy, cutoff.isoformat()) if aligned else []
        origin = _origin_state(root, case, at, market_state, source["instrument_id"], horizons)
    return {
        "checked_at": at.isoformat(), "status": "read_only_unregistered", "source": source,
        "event_id": event["event_id"], "candidate_visible": bool(candidate), "reviewed_exposure_horizons": horizons,
        "surprise": candidate[0].get("surprise") if candidate else None,
        "formal_edition_cutoff": cutoff.isoformat(), "formal_calendar_edition_aligned": aligned,
        "formal_calendar_has_candidate": bool(candidate and candidate[0] in visible),
        "origin": origin,
    }


def read(root, case_path, receipt_path, raw_path, clock):
    case = json.loads(case_path.read_bytes())
    receipt = json.loads(receipt_path.read_bytes())
    raw = raw_path.read_bytes()
    return inspect(root, receipt, case, raw, clock)
