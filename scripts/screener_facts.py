"""Compute current stock and fund assessments from dated, verifiable inputs."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
import math
import re
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

if __package__:
    from . import edition_disclosures, equity_valuation_check, fund_execution_status, fund_observations, non_equity_funds
    from .gir_core.gold_authorization import GOLD_LOCKED_STOCK_CODES
    from .gir_core.time_cst import CST, parse_iso_aware
    from .models_v2.etf_inventory_helper import validated_premium_observation
else:
    import edition_disclosures
    import equity_valuation_check
    import fund_execution_status
    import fund_observations
    import non_equity_funds
    from gir_core.gold_authorization import GOLD_LOCKED_STOCK_CODES
    from gir_core.time_cst import CST, parse_iso_aware
    from models_v2.etf_inventory_helper import validated_premium_observation


STOCK_RATINGS = {
    "lower": ("g", "估值低于同行"),
    "near": ("y", "估值接近同行"),
    "higher": ("r", "估值高于同行"),
    "pending": ("b", "评级暂待核验"),
}
FUND_RATINGS = {"discount": "收盘折价", "par": "收盘与净值相当", "premium": "收盘溢价", "pending": "评级暂待核验"}
STOCK_CURRENCIES = {"a-share": "CNY", "hk-stock": "HKD", "us-stock": "USD"}
STOCK_PEER_BAND = 0.10
GOLD_LOCK_ACTION_LABEL = "红灯锁 · 新仓0%"
HIGH_RISK_FUND_CODES = frozenset({"159509", "161226", "164824"})
HIGH_RISK_FLAGS = frozenset({
    "high_premium",
    "high_premium_warning",
    "suspended_subscription",
    "lof_delisting_risk",
    "lof_delisting_proposal",
    "szse_lof_delisting_proposal_2027",
    "silver_lof_high_risk",
    "high_risk_avoid",
})
_PREMIUM_OR_STRUCTURAL_RISK_FLAGS = frozenset({
    "high_premium",
    "high_premium_warning",
    "suspended_subscription",
    "lof_delisting_risk",
    "lof_delisting_proposal",
    "szse_lof_delisting_proposal_2027",
    "silver_lof_high_risk",
})
CONFIRMED_QUOTE_NAMES = {"hkex_daily_quotations": "港交所", "nasdaq_public_history": "纳斯达克",
                         "yahoo_finance": "雅虎财经", "tencent_timed_quote": "腾讯行情"}
FUND_PREMIUM_RISK_PCT = 2
FUND_PROFILE_SOURCES = {
    "164824": {"www.icbcubs.com.cn", "disc.static.szse.cn"},
    "513310": {"www.sse.com.cn", "oss-ch.csindex.com.cn"},
    "520580": {"static.cmfchina.com", "links.sgx.com"},
    "159687": {"www.nffund.com"},
}


def _valuation_at(root, limit):
    try:
        snapshot = equity_valuation_check.read_snapshot(root)
        if parse_iso_aware(snapshot["captured_at"]) <= limit:
            return snapshot
    except (OSError, AttributeError, KeyError, TypeError, ValueError):
        pass

    visible = []
    for path in (root / equity_valuation_check.DIR).glob("*.json"):
        if not re.fullmatch(r"[0-9a-f]{64}", path.stem):
            continue
        try:
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != path.stem:
                continue
            snapshot = json.loads(raw)
            receipt = parse_iso_aware(snapshot["captured_at"])
            if receipt <= limit:
                visible.append((receipt, path.stem, snapshot))
        except (OSError, AttributeError, KeyError, TypeError, ValueError):
            continue
    return max(visible, key=lambda item: item[:2])[2] if visible else None


def read_inputs(root: Path, edition: str, cutoff: str, *, calendar_overrides=None):
    limit = parse_iso_aware(cutoff)
    prices = {}
    if (snapshot := _valuation_at(root, limit)) is not None:
        try:
            expected = {market: non_equity_funds.target(market, limit, calendar_overrides or [])
                        for market in STOCK_CURRENCIES}
            prices = {row["key"]: row for row in equity_valuation_check.reviewed_rows(root, snapshot, as_of=limit)
                      if row["goal"] == expected[row["market"]]}
        except (OSError, AttributeError, KeyError, TypeError, ValueError):
            pass
    disclosure_folder = root / edition_disclosures.DIR / edition
    visible = []
    for pointer in ("latest.json", "revision.json"):
        try:
            notices = edition_disclosures.read(disclosure_folder, pointer=pointer)
            received = parse_iso_aware(notices["captured_at"])
            if received <= limit:
                begin, end = (parse_iso_aware(notices[key]) for key in ("window_start", "window_end"))
                visible.append((received, begin, end, notices["rows"]))
        except (OSError, AttributeError, KeyError, TypeError, ValueError):
            continue
    if not visible:
        return prices, {}, ""
    _, begin, end, disclosed = max(visible, key=lambda item: item[0])
    window = f'{begin.astimezone(CST):%m-%d %H:%M} 至 {end.astimezone(CST):%m-%d %H:%M}（北京）'
    return prices, {row["key"]: row for row in disclosed}, window


def _positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def _stock_rating(stock, status, detail, day="", *, gold_locked=False):
    color, label = STOCK_RATINGS[status]
    if gold_locked:
        # Gold red-light mutex: lock color to amber ("y", NEVER green "g") and expose lock label.
        action_label = GOLD_LOCK_ACTION_LABEL
        rating_label = GOLD_LOCK_ACTION_LABEL if status == "lower" else f"{label} · 红灯锁"
        stock.update(rating_status=status, rating_label=rating_label, rating_day=day, rating_detail=detail,
                     color="y", color_label=action_label, action_label=action_label,
                     gold_locked=True, is_gold_locked=True)
        return
    stock.update(rating_status=status, rating_label=label, rating_day=day, rating_detail=detail,
                 color=color, color_label=label, action_label=label)


def apply(stocks, prices, assessments, window, *, gold_locked_codes=None, gold_new_buy_blocked: bool | None = None):
    locked_codes = (
        {str(c).strip().upper() for c in gold_locked_codes if str(c).strip()}
        if gold_locked_codes is not None
        else GOLD_LOCKED_STOCK_CODES
    )
    peers = defaultdict(dict)
    for stock in stocks:
        key = f'{stock["market"]}:{stock["code"]}'
        checked = prices.get(key, {})
        sector = str(stock.get("sector") or "").strip()
        if (sector and sector not in {"待核", "未分类", "—"}
                and checked.get("goal") and checked["goal"] == stock.get("price_updated_at")
                and _positive(stock.get("price_num")) and _positive(checked.get("current"))
                and checked.get("price_status") == "双源相符"
                and checked.get("currency") == STOCK_CURRENCIES.get(stock["market"])
                and checked.get("pe_status") == "已按全年稀释收益复算"
                and _positive(checked.get("fiscal_pe"))):
            peers[stock["market"], sector, checked["goal"]][key] = 100 / checked["fiscal_pe"]

    for st in stocks:
        key = f'{st["market"]}:{st["code"]}'
        code_up = str(st.get("code") or "").strip().upper()
        key_up = f'{st["market"]}:{code_up}'.upper()
        if gold_new_buy_blocked is True:
            stock_gold_locked = bool(
                st.get("gold_locked")
                or st.get("is_gold_locked")
                or code_up in locked_codes
                or key_up in locked_codes
            )
        elif gold_new_buy_blocked is False:
            stock_gold_locked = False
        else:
            stock_gold_locked = bool(st.get("gold_locked") or st.get("is_gold_locked"))
        checked = prices.get(key)
        st.update(valuation="本交易日年度估值待核", pe_num=None, annual_source="", div_pct=None,
                  research_benchmark="", disclosure_window="", scenario_note="", issuer_quote_source="", price_note="",
                  anchor_low=None, anchor_high=None, anchor_gap_pct=None, confirmed_price_sources=[])
        disclosure = assessments.get(key, {})
        if window and disclosure.get("status") == "checked":
            documents = disclosure.get("documents", [])
            summary = f"本期官方索引检出 {len(documents)} 份公告。" if documents else "本期核查的官方索引未见新公告。"
            st.update(disclosure_status="checked", disclosure_summary=summary, disclosure_window=window)
        else:
            st.update(disclosure_status="pending", disclosure_summary="本期公司公告覆盖待核。")
        aligned = (checked and checked["goal"] == st.get("price_updated_at")
                   and _positive(checked.get("current")) and _positive(st.get("price_num")))
        if not aligned:
            st["summary"] = "本交易日的价格和年度盈利尚未完成交叉核对。"
            _stock_rating(st, "pending", st["summary"], gold_locked=stock_gold_locked)
            continue
        raw_price = checked["current"]
        names = [CONFIRMED_QUOTE_NAMES.get(provider, provider) for provider in checked.get("confirmed_price_providers", ())]
        st["confirmed_price_sources"] = checked.get("confirmed_price_source_urls", [])
        source_label = "与".join(names) or "腾讯与雅虎"
        if names and abs(raw_price - st["price_num"]) <= 0.00001:
            st["price_source"] = f'{source_label}未复权收盘'
        if abs(raw_price - st["price_num"]) > 0.00001:
            # A dividend can change the provider's back-adjusted historical candle.
            # A daily change needs a comparable unadjusted prior close as well.
            unit = {"CNY": "元", "HKD": "港元", "USD": "美元"}[checked["currency"]]
            chart_price = st["price_num"]
            st.update(price=f'{raw_price:,.2f} {unit}', price_num=raw_price,
                      price_source=f'{source_label}未复权收盘（同期K线 {chart_price:,.2f}）')
        if key == "us-stock:CCJ" and checked["goal"] == "2026-11-27":
            st["issuer_quote_source"] = "https://www.cameco.com/invest/stock-information/stock-quote-chart"
        if key == "a-share:000333" and checked["goal"] == "2026-11-30":
            prior = checked["yahoo_closes"].get("2026-11-27")
            if prior:
                st["price"] += "（行情除息参考口径）"
                st["price_note"] = (
                    f"11 月 30 日是美的集团 A 股除息日。11 月 27 日未复权收盘为 {prior:.2f} 元，"
                    f"直接比较两个收盘价，变动为 {(raw_price / prior - 1) * 100:+.2f}%。"
                    "行情涨跌幅使用按本次分红调整的参考价。"
                )
                st["issuer_quote_source"] = "https://www1.hkexnews.hk/listedco/listconews/sehk/2026/1123/2026112301326_c.pdf"
        basis = checked["annual_eps"]
        pe = checked["fiscal_pe"]
        reason = checked["pe_status"]
        if pe is not None:
            approx = "约" if reason == "按股本调整估算" else ""
            st["valuation"] = f'年度静态市盈率 {approx}{pe:.2f} 倍'
            st["pe_num"] = round(pe, 6)
        else:
            st["valuation"] = "年度市盈率 · " + reason
        if basis:
            st["annual_source"] = basis["source_url"]
            st["valuation"] += " · 财年截至 " + basis["period_end"]
        peer_key = st["market"], str(st.get("sector") or "").strip(), checked["goal"]
        group = peers[peer_key]
        comparable = [value for other, value in group.items() if other != key]
        if key not in group:
            _stock_rating(st, "pending", f"暂无可直接比较的年度盈利收益率。{reason}。", checked["goal"],
                          gold_locked=stock_gold_locked)
        elif len(comparable) < 3:
            _stock_rating(st, "pending", f"同市同行仅 {len(comparable)} 家有同交易日可比估值，至少需 3 家。", checked["goal"],
                          gold_locked=stock_gold_locked)
        else:
            own = group[key]
            middle = median(comparable)
            relative_gap = own / middle - 1
            band = STOCK_PEER_BAND + 1e-12
            status = "near"
            if relative_gap > band:
                status = "lower"
            elif relative_gap < -band:
                status = "higher"
            detail = (f"按 {checked['goal']} 未复权收盘与已核财年每股收益计算，每百元股价对应盈利 {own:.2f} 元，"
                      f"同市同行 {len(comparable)} 家的中位数为 {middle:.2f} 元。")
            _stock_rating(st, status, detail, checked["goal"], gold_locked=stock_gold_locked)
        st["summary"] = st["rating_detail"] + (st["disclosure_summary"] if st.get("disclosure_status") == "checked" else "")


_CHANNEL_MISSING_NAV_REASON = {
    "境内场内": "当日上交所 PCF 按字段规则仅载前一交易日净值、深交所净值表未切至同估值日，尚未取得最新估值日同日原件，披露按管理人文件，暂不做折溢价评级。",
    "境内非QDII港股通": "当日上交所 PCF 按字段规则仅载前一交易日净值、深交所净值表未切至同估值日，尚未取得最新估值日同日原件，披露按管理人文件，暂不做折溢价评级。",
    "境内QDII": "尚未取得最新估值日同日原件，披露按管理人文件（跨境基金净值多为 T+1 或 T+2 个工作日公告，具体以招募说明书为准），暂不做折溢价评级。",
    "离岸港交所": "尚未取得最新挂牌日同日官方净值原件，披露按管理人文件，暂不做折溢价评级。",
    "离岸美股": "SEC 规定依赖 Rule 6c-11 的 ETF 披露以上一营业日收盘为准的数据，本轮尚未取得最新挂牌日同日官方净值原件，暂不做折溢价评级。",
    "爱尔兰UCITS": "伦敦 LSE 最新交易日收盘或海外管理人最新挂牌日同日官方单位净值尚未取得，披露按管理人文件，暂不做折溢价评级。",
}


def _execution_indications(item, horizon, indication):
    """Keep dated publication notes separate from exchange-confirmed permission."""
    if not indication or item.get("updated_at") != horizon.astimezone(CST).date().isoformat():
        return []
    evidence = _catalogue_evidence(item, horizon, "premium_note")
    events = []
    for clause in re.split("[。；]", str(item.get("premium_note") or "")):
        if re.search("临停|停牌|复牌", clause):
            kind = "secondary"
        elif re.search("暂停申购|暂停赎回", clause):
            kind = "primary"
        else:
            continue
        if not re.search(r"当日|[0-9]{1,2}月[0-9]{1,2}日", clause):
            continue
        source = (evidence or {}).get("source_url", "")
        if not source.lower().endswith(".pdf"):
            source = ""
        events.append({"kind": kind, "label": clause, "as_of": item["updated_at"],
                       "status": "catalogue_reference", "source_url": source})
    return events


def apply_fund_ratings(
    rows,
    inventory,
    cutoff,
    *,
    gold_locked,
    calendar_overrides=None,
    root=None,
    sse_primary_overrides=None,
):
    """Rate the latest matched fund close and administrator NAV, leaving execution separate."""
    horizon = parse_iso_aware(cutoff)
    pcf_map = sse_primary_overrides or {}
    rating_labels_set = set(FUND_RATINGS.values()) | {GOLD_LOCK_ACTION_LABEL}
    for item in rows:
        code = str(item.get("code") or "").strip()
        item.update(non_equity_funds.listing_metadata(item))
        # Preserve original structural_role & risk_flags BEFORE overwriting display action_role / premium_status.
        orig_structural_role = str(item.get("structural_role") or "").strip()
        orig_action_role = str(item.get("action_role") or "").strip()
        if orig_structural_role:
            structural_role = orig_structural_role
        elif (orig_action_role and orig_action_role not in rating_labels_set
              and not orig_action_role.startswith("高危警戒 · ")):
            structural_role = orig_action_role
        else:
            structural_role = ""
        item["structural_role"] = structural_role

        orig_premium_status = str(item.get("premium_status") or "").strip()
        existing_flags = [
            str(f).strip()
            for f in (item.get("risk_flags") if isinstance(item.get("risk_flags"), (list, tuple)) else [])
            if str(f).strip()
        ]
        risk_flags = list(existing_flags)
        name_txt = str(item.get("name") or "")
        risk_boundary_txt = str(item.get("risk_boundary") or "")
        quote = inventory.get(code)
        if not quote or quote.get("code") != code or any(quote.get(field) != item.get(field) for field in ("channel", "asset_class")):
            quote = {}
        observation = validated_premium_observation(quote, horizon, require_latest_session=True,
                                                     calendar_overrides=calendar_overrides)

        if "高危" in structural_role or "高危" in orig_action_role:
            risk_flags.append("high_risk_avoid")
        indication = fund_observations.premium_observation(item, horizon.astimezone(CST).date().isoformat(), horizon)
        execution_notes = _execution_indications(item, horizon, indication)
        if observation is None and (
                indication and indication["premium_pct"] >= FUND_PREMIUM_RISK_PCT
                or not indication and ("高危溢价" in name_txt or "高溢价" in name_txt)):
            risk_flags.append("high_premium_warning")
        if code == "161226" or "白银期货LOF" in name_txt:
            risk_flags.append("silver_lof_high_risk")
        is_lof_fund = (
            code.startswith(("16", "501"))
            or "LOF" in name_txt.upper()
            or str(item.get("fund_structure") or "").strip().lower() == "cross_border_lof_fof"
        )
        if code == "164824" or (
            is_lof_fund
            and (
                "拟议退市" in risk_boundary_txt
                or "退市" in risk_boundary_txt
                or "szse_lof_delisting_proposal_2027" in existing_flags
            )
        ):
            risk_flags.append("lof_delisting_proposal")
        is_gold_locked_fund = item.get("asset_class") == "gold" and gold_locked is not False
        if is_gold_locked_fund:
            risk_flags.append("gold_red_light_lock")

        preserve_high_risk = (
            code in HIGH_RISK_FUND_CODES
            or orig_premium_status == "high_risk"
            or bool(_PREMIUM_OR_STRUCTURAL_RISK_FLAGS.intersection(risk_flags))
        )
        pending_premium_status = "high_risk" if preserve_high_risk else "watch"
        item.update(rating_status="pending", rating_day="", premium_status=pending_premium_status,
                    rating_premium_pct=None, rating_sources=[],
                    rating_detail="最新挂牌日收盘和同日官方单位净值的配对凭证待核。")
        if observation is not None:
            close, nav = (Decimal(str(observation[field])) for field in ("close", "nav"))
            premium = (close / nav - 1) * 100
            rounded = float(round(premium, 2))
            status = "discount" if rounded < 0 else "premium" if rounded > 0 else "par"
            evidence = observation["evidence"]
            sources = list(dict.fromkeys(receipt["url"] for receipt in
                                         evidence["close_receipts"] + evidence["comparison_receipts"]))
            obs_prem_status = "high_risk" if premium >= FUND_PREMIUM_RISK_PCT else "normal"
            if obs_prem_status == "high_risk":
                risk_flags.extend(("high_premium", "verified_high_premium"))
            item.update(rating_status=status, rating_day=observation["day"], rating_premium_pct=rounded,
                        rating_sources=sources, premium_status=obs_prem_status,
                        rating_detail=(f"{observation['day']} 收盘 {observation['close']:g}，"
                                       f"同日官方单位净值 {observation['nav']:g}（{observation['currency']}）。"
                                       f"收盘相比净值 {rounded:+.2f}%。"
                                       + ("基金挂牌与底层资产的收盘、净值计价时钟可能不同。" if item.get("channel") == "境内QDII" else "")))
        item["risk_flags"] = list(dict.fromkeys(risk_flags))
        label = FUND_RATINGS[item["rating_status"]]
        has_high_risk_flag = (
            code in HIGH_RISK_FUND_CODES
            or bool(HIGH_RISK_FLAGS.intersection(item["risk_flags"]))
            or item["premium_status"] == "high_risk"
        )
        display_action_role = (
            f"高危警戒 · {label}"
            if (not is_gold_locked_fund and has_high_risk_flag)
            else label
        )
        item.update(rating_label=label, action_role=display_action_role, premium_note=item["rating_detail"],
                    execution_status="pending", execution_note="本期场内交易状态待核。", execution_source_url="")
        execution = {}
        if root is not None and str(item.get("channel") or "").startswith("境内") and re.fullmatch(r"[15]\d{5}", code):
            try:
                venue = "sse" if code.startswith("5") else "szse"
                execution = fund_execution_status.resolve(root, code, horizon, venue=venue)
            except (OSError, AttributeError, KeyError, TypeError, ValueError):
                execution = {}
        if code in pcf_map and (execution.get(fund_execution_status.PRIMARY) or {}).get("status") in (None, "pending", "unknown"):
            execution = {**execution, fund_execution_status.PRIMARY: pcf_map[code]}
        if is_gold_locked_fund:
            item.update(action_role=GOLD_LOCK_ACTION_LABEL, execution_status="gold_locked",
                        execution_note=("黄金右侧锁0%，左侧实物底仓须另核本期授权。"
                                        if code in {"518660", "518850"} else "黄金红灯有效，新开黄金仓位为零。"))
        elif execution:
            secondary = execution.get(fund_execution_status.SECONDARY, {})
            sec_state = fund_execution_status.classify_secondary_trading(secondary) if secondary else ""
            if sec_state == fund_execution_status.SECONDARY_SUSPENDED or secondary.get("status") == "suspension_recorded":
                item.update(execution_status="suspension_recorded",
                            execution_source_url=(secondary.get("source") or {}).get("url", ""),
                            execution_note=f"交易所公布 {secondary['session_date']} 有停牌安排，见公告时段。")
            elif sec_state == fund_execution_status.SECONDARY_OPEN_CONFIRMED:
                item.update(execution_status="open_confirmed",
                            execution_note=f"{secondary.get('session_date') or ''} 场内有成交记录，不能据此排除盘中临停。停复牌时段以交易所公告为准。".strip())
        secondary_notes = [x["label"] for x in execution_notes if x["kind"] == "secondary"]
        if secondary_notes and item["execution_status"] in ("pending", "open_confirmed"):
            item.update(execution_status="catalogue_notice",
                        execution_note="目录提示，公告待核。" + "。".join(secondary_notes) + "。")
        assessment = _fund_assessment(item, quote, horizon, calendar_overrides, root, execution)
        if execution_notes:
            assessment["events"]["catalogue_references"] = execution_notes
            primary = assessment["execution"]["primary"]
            if primary.get("status") != "documented":
                reference = next((e for e in execution_notes if e["kind"] == "primary"), None)
                if reference:
                    assessment["execution"]["primary"] = {**primary, "catalogue_reference": reference}
        if observation is None:
            v_close = assessment.get("verified_close")
            historic_nav = (assessment.get("nav_comparison") or {}).get("latest_official_reference")
            h_val = historic_nav.get("value") if isinstance(historic_nav, dict) else None
            if h_val is None and isinstance(historic_nav, dict):
                h_val = historic_nav.get("nav")
            ch_key = str(item.get("channel") or "").strip()
            gap_tail = _CHANNEL_MISSING_NAV_REASON.get(ch_key, "最新挂牌日同日官方单位净值待核，暂不做折溢价评级。")
            note_parts = []
            src_urls = []
            if isinstance(v_close, dict) and v_close.get("day") and v_close.get("close") is not None:
                note_parts.append(f"{v_close['day']} 双源收盘 {v_close['close']:g} {v_close.get('currency') or ''}".strip())
                src_urls.extend(v_close.get("sources") or [])
            if isinstance(historic_nav, dict) and historic_nav.get("day") and h_val is not None:
                ccy_s = historic_nav.get("currency") or item.get("currency") or ""
                note_parts.append(f"最近官方净值历史参照 {historic_nav['day']} 为 {h_val:g} {ccy_s}".strip())
                src_urls.extend(r["url"] for r in (historic_nav.get("sources") or []) if isinstance(r, dict) and r.get("url"))
            if note_parts:
                nav_note = "；".join(note_parts) + "；" + gap_tail
                dedup_srcs = list(dict.fromkeys(src_urls))
                item.update(rating_detail=nav_note, premium_note=nav_note)
                assessment["nav_comparison"]["detail"] = nav_note
                assessment["nav_comparison"]["sources"] = dedup_srcs
            elif quote:
                item.update(rating_detail=gap_tail, premium_note=gap_tail)
                assessment["nav_comparison"]["detail"] = gap_tail
        item["fund_assessment"] = assessment


def _known_fund_profile(root, item, horizon):
    code = item.get("code", "")
    if root is None or code not in FUND_PROFILE_SOURCES:
        return {}
    try:
        data = json.loads((root / "research/fund-product-evidence" / (code + ".json")).read_bytes())
        if data["version"] != 1 or any(data[field] != item[field] for field in ("code", "channel", "asset_class")):
            return {}
    except (OSError, ValueError, TypeError, KeyError):
        return {}

    def known(section):
        source = section["source"]
        origin = urlsplit(source["url"])
        received = parse_iso_aware(source["received_at"])
        stated_day = date.fromisoformat(source.get("published_date") or source["document_date"])
        return (origin.scheme == "https" and origin.netloc in FUND_PROFILE_SOURCES[code]
                and re.fullmatch(r"[a-f0-9]{64}", source["response_sha256"])
                and stated_day <= received.astimezone(CST).date() and received <= horizon)

    profile = {}
    for field in ("benchmark", "holdings", "subscription_reference"):
        try:
            section = data[field]
            if known(section) and ("scope_source" not in section or known({"source": section["scope_source"]})):
                profile[field] = section
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    profile["events"] = []
    for event in data.get("events") or []:
        try:
            start, end = (date.fromisoformat(event[field]) for field in ("start_date", "end_date"))
            if start <= end and known(event):
                session = horizon.astimezone(CST).date()
                status = "scheduled" if session < start else "expired" if session > end else "effective"
                profile["events"].append({**event, "status": status})
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return profile


def _catalogue_evidence(item, horizon, field):
    eligible = []
    for evidence in item.get("evidence") or []:
        if evidence.get("field") == field:
            try:
                source = urlsplit(evidence["source_url"])
                observed = date.fromisoformat(evidence["as_of"])
                if (source.scheme == "https" and source.hostname and not source.username and not source.password
                        and observed <= horizon.astimezone(CST).date()):
                    eligible.append(evidence)
            except (TypeError, ValueError, KeyError):
                continue
    return max(eligible, key=lambda row: row["as_of"], default=None)


def _fund_assessment(item, quote, horizon, calendar_overrides, root, execution):
    profile = _known_fund_profile(root, item, horizon)
    benchmark = profile.get("benchmark")
    if benchmark:
        exposure = {"status": "disclosed", **benchmark}
    else:
        published = _catalogue_evidence(item, horizon, "tracking_index")
        exposure = {"status": "catalogue_reference", "label": item.get("tracking_index") or "", "source": published}
        if not exposure["label"] or not published:
            exposure = {"status": "pending", "label": "产品基准凭证待核"}
    holdings = profile.get("holdings") or _catalogue_evidence(item, horizon, "top_holdings")
    exposure["holdings"] = holdings
    exposures_sources = _catalogue_evidence(item, horizon, "fee_total_pct")
    historic_nav = fund_observations.latest_official_reference(quote, horizon, calendar_overrides=calendar_overrides)
    liquidity = fund_observations.official_fund_turnover(quote, horizon, calendar_overrides=calendar_overrides)
    close_recs = fund_observations.fund_close_receipts(quote, horizon, calendar_overrides=calendar_overrides) if quote else []
    verified_close = (
        {
            "day": quote["day"],
            "close": quote["close"],
            "currency": quote.get("currency") or item.get("currency") or "",
            "sources": list(dict.fromkeys(r["url"] for r in close_recs if isinstance(r, dict) and r.get("url"))),
        }
        if (quote and quote.get("day") and quote.get("close") is not None and close_recs)
        else None
    )
    return {
        "verified_close": verified_close,
        "nav_comparison": {"status": item["rating_status"], "day": item["rating_day"],
                           "premium_pct": item["rating_premium_pct"], "detail": item["rating_detail"],
                           "sources": item["rating_sources"], "latest_official_reference": historic_nav,
                           "clock_basis": "listing_close_vs_nav_valuation_date", "synchronous_quote_confirmed": False},
        "benchmark_exposure": exposure,
        "liquidity": liquidity or {"status": "pending", "detail": "最新交易日成交金额待核"},
        "fees": {"status": "catalogue_reference", "label": item.get("fee_total_pct"), "source": exposures_sources}
                if exposures_sources else {"status": "pending", "detail": "费率凭证待核"},
        "events": {"status": "dated" if profile.get("events") else "pending", "items": profile.get("events", [])},
        "execution": {
            "secondary": {"status": item["execution_status"], "detail": item["execution_note"], "source_url": item["execution_source_url"]},
            "primary": execution.get(fund_execution_status.PRIMARY) or {"status": "pending"},
            "subscription_reference": profile.get("subscription_reference"),
        },
        "forecast": {"direction_status": "pending", "risk_status": "pending",
                     "detail": "需以同口径底层收益、汇率、费用和样本外表现核对方向。"},
    }


def apply_distributions(stocks, matrix):
    pairs = {(market, row[field]): row for row in matrix
             for market, field in (("a-share", "a_code"), ("hk-stock", "h_code"))}
    for stock in stocks:
        pair = pairs.get((stock["market"], stock["code"]))
        stock.update(ah_paired=bool(pair), ah_pct=None, ah_quote_date="", div_label="", div_pct=None)
        if not pair:
            continue
        side = "a" if stock["market"] == "a-share" else "h"
        price_day = stock.get("price_updated_at")
        if pair.get("quote_date") and pair["quote_date"] == price_day:
            stock.update(ah_pct=pair["ah_premium_pct"], ah_quote_date=price_day)
        if not price_day or pair.get(side + "_quote_date", pair.get("quote_date")) != price_day:
            continue
        value = pair.get(f"{side}_div_pct")
        period = pair.get("dividend_period") or ""
        if (value is None or not period or not (pair.get("dividend_sources") or {}).get(side)
                or (side == "h" and pair.get("h_not_eligible"))):
            continue
        stock["div_label"] = f"税前分派率 {value:.2f}%（{period}）"
        # Only complete, comparable calendar years enter the annual yield filter.
        if re.fullmatch(r"(\d{4})-01-01 至 \1-12-31", period):
            stock["div_pct"] = value
