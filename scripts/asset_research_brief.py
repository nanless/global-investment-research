"""Join the complete instrument registry, actual research receipts and per-target decisions."""

from __future__ import annotations

import gzip
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from . import asset_news_matrix, audit_asset_models, edition_research_page, fund_observations, post_edition_evidence
    from .run_realtime_evaluation import run_evaluation
    from .site_builder import dossier_cards
else:
    import asset_news_matrix
    import audit_asset_models
    import edition_research_page
    import fund_observations
    import post_edition_evidence
    from run_realtime_evaluation import run_evaluation
    from site_builder import dossier_cards

CST = ZoneInfo("Asia/Shanghai")
RESEARCH = Path("research/current-analysis")
DISCOVERY = "latest-discovery.json"
DIRECT_MARKETS = {"a-share", "hk-stock", "us-stock"}
REPORT_MARKETS = {"gold", "non-equity", *DIRECT_MARKETS}
GOLD_SERIES = {"cmd_XAU", "cmd_GC", "cmd_AU0", "cmd_Au9999", "cmd_AuTD"}
EXPOSURE_FIELDS = {"asset_id", "valuation", "evaluation", "forecast", "target", "horizon", "role"}
EXPOSURE_ROLES = {"direct", "comparison"}
SOURCE_LABELS = {"principal": "事实原件已收", "quote": "分发行情已收", "exchange_quote": "交易所查询已收"}
MAX_SOURCE_BYTES = 5_000_000


def _method(valuation, evaluation, forecast, target, benchmarks):
    return dict(valuation=valuation, evaluation=evaluation, forecast=forecast,
                target=target, benchmarks=benchmarks)


METHODS = {
    "stock": _method("按行业选择现金流、盈利、账面价值或分部估值。新披露先拆并表、一次性事项和每股分母。",
                     "分别核经营、资本结构、报价、成交和可交易性。公司事件按发行人与挂牌匹配。",
                     "按本地交易会话分别检验 5 日和 20 日回报。业绩意外与波动分列。",
                     "含分派的证券收益及相对所属行业收益", ["同一证券仅用价格", "同交易所行业"]),
    "index": _method("采用该指数在当时有效的成分和权重，分解盈利、利率和风险溢价。",
                     "分别检查成分贡献、上涨广度、拥挤、汇率和收盘资格。",
                     "区分 1 日方向及 5 日风险区间。依实际指数交易日结算。",
                     "指定指数、指定币种的回报和区间覆盖", ["无方向基准", "同一指数仅用价格"]),
    "sector": _method("用可比行业盈利和分位口径，分别核利润周期、资本开支和现金回款。",
                      "政策、产品价格和公司公告先匹配产业链，再检查有证据的成分权重。",
                      "并行登记行业绝对收益和相对本市场宽基收益。",
                      "未来 5 日及 20 日行业相对收益", ["行业仅用价格", "同一市场宽基"]),
    "listed_fund": _method("分别核底层估值、管理人同估值日净值、参考净值及挂牌成交。",
                           "先查底层挂牌日历、实际权重、费用、申赎和二级交易，保留溢价与流动性。",
                           "分别预测底层以本币计的结果、基金净值和可交易份额价差。",
                           "实际跟踪基准、报价币种下的净值与可交易结果", ["官方跟踪基准", "份额仅用价格"]),
    "lof": _method("估底层与份额两层。只在交易价和正式净值同估值日时计算收盘偏离。",
                    "跟踪组合、申赎、停牌与二级交易分别按实际交易场所和公告审查。",
                    "用已知产品状态评估下一挂牌会话以及下一正式净值；长窗分开结算。",
                    "同期份额价差和扣除费用后的净值", ["份额仅用价格", "正式产品基准"]),
    "otc_fund": _method("按具体份额的有效合同、净值、费用与币种衡量成本收益。",
                         "核申购口径、赎回确认、平台限制、合同变更和实际到账条件。",
                         "按确认日或实际到账日验证净值情景，分列销售和赎回费用。",
                         "净值总收益与有效到账日", ["合同业绩基准", "相同币种低成本对照"]),
    "commodity": _method("现货供需、库存与现实成本独立估计；逐合约另算基差、仓储与展期。",
                          "检查实际供应、品种品级、交割月份、美元、期限曲线和合约流动性。",
                          "目标是固定合约或同口径现货的 5 日和 20 日价格分布。",
                          "同品种、同单位、同合约或同现货基准的变化", ["现货或固定合约仅用价格", "期限曲线延续"]),
    "rate": _method("对齐官方曲线日期、期限、计息和实际利率口径，以收益率及基点表示。",
                     "分解政策、发行供给、通胀预期、期限补偿及发布先后。",
                     "分别登记同期限 5 日与 20 日的基点变化，不把收益率变动当成债券回报。",
                     "同市场同期限收益率变动", ["收益率不变", "同一曲线仅用历史变化"]),
    "credit": _method("区分无风险久期、信用利差、偿债与回收率，标记币种和券种覆盖。",
                       "发行人盈利与债务期限、担保层级、实际成交和评级动作分别登记。",
                       "以同币种利差变化、预期损失或持有总回报的独立目标验证。",
                       "同口径利差基点或信用资产实际总回报", ["利差不变", "同等级同久期信用指数"]),
    "fx": _method("并列实际利差、远期点和套保成本。购买力情景与可成交汇价分别列示。",
                   "区分在岸、离岸、政策中间价、交叉盘与银行买卖价。",
                   "按货币对报价方向和同会话起点，分别核 5 日及 20 日。",
                   "相同货币对和成交口径的变动", ["汇率不变", "同一货币对仅用价格"]),
    "fx_reference": _method("以原发布机构的定盘、现汇报价或远期观察为准，明确其报价用途。",
                             "核本外币方向、买卖边、观察时间和公布时间。",
                             "公布下一观察窗口的比较目标，交易收益需要单独的可执行证据。",
                             "下一次同口径发布值", ["最新同口径值", "同币种市场观察"]),
    "liquidity_reference": _method("记录已公布的融资余额或流动性水平及单位。",
                                    "分开余额、预告和实际资金操作，核对同一发布机关。",
                                    "对照下一次真实公布，不沿用交易标的的价格预测。",
                                    "下一期同口径流动性指标", ["最近已核值"]),
    "repo": _method("用实际占款天数、利率和佣金计算税前净利息。",
                    "区分报价利率与实际到账日；按交易所日历核回购期限。",
                    "到期核实到账利息和实际占款时长。",
                    "持有到期净利息", ["同日同期限回购", "同资金期限现金产品"]),
    "reit": _method("产权类用净经营收入及资本化率，特许经营类以有限现金流折现。",
                     "核分派、出租率、续租、债务、特许期限和实际成交。",
                     "分别预测净经营现金流、分派和 5/20 日份额收益。",
                     "下一披露期实际分派与同口径总收益", ["合同现金流基准", "同类 REIT 指数"]),
    "convertible_bond": _method("分别核债底、转股期权、赎回、回售和信用回收。",
                                 "核正股、条款期限和投资者权利，强赎与到期分开。",
                                 "优先检验公告期间的实际成交和实际到账，独立记录价差。",
                                 "依法可实现的净现金或可成交总收益", ["按条款持有现金流", "同风险等级可比券"]),
    "channel": _method("按具体产品的合同现金流、费用、税务及币种比较。",
                        "先核资格、保本与否、退出限制、办理成本与适用地区。",
                        "以实际持有期现金、占款、套保和退出价格结算。",
                        "实际可到手金额及退出条件", ["同期限同币种合规渠道", "合同保证部分"]),
    "channel_product": _method("具体产品按真实合同和份额核价，合同缺口保留待核。",
                                "分列适用人、卖方、费用、到账、税费、限额和退出条件。",
                                "有合格证据时计算持有期到手金额并在实际到账日验证。",
                                "合格申购的净到账金额或退出价", ["同币种同期限产品", "按合同计算"]),
    "reference": _method("保留参考值及其观察口径。无产品现金流时不做可交易估值。",
                          "核与被解释资产的关系、持仓边界及原始引述。",
                          "以同口径参考值复核有关条件，交易预测另登记。",
                          "条件是否在真实观察窗实现", ["最近观察值"]),
    "synthetic_reference": _method("分别注明指数、代理、成分权重和实际挂牌结果的差别。",
                                    "先核指数定义及可执行映射。合成序列单列覆盖缺口。",
                                    "只比较同一合成口径，和产品实际回报分别检验。",
                                    "同定义观察值及指定目标的误差", ["同定义历史价格", "成分权重对照"]),
}
GOLD_METHOD = _method("现货长期锚由实际利率、美元、央行购金和结构需求约束。人民币及期货另核汇兑、交割和基差。",
                      "短线风险溢价用金银、美元、利率和实际资金流对照，按证据区分价格反应和原因。",
                      "先检验下一完整会话延续和反转条件，再判断 5 日及 20 日范围。",
                      "同源现货收益或指定合约总回报", ["同一标的仅用价格", "实际利率与汇率对照"])


def _instant(value):
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError(f"研究证据时间缺少时区 {value}")
    return parsed.astimezone(CST)


def _https(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None


def _read_material(folder, fingerprint, size):
    if not re.fullmatch(r"[0-9a-f]{64}", fingerprint) or type(size) is not int or not 0 < size <= MAX_SOURCE_BYTES:
        raise ValueError("研究材料缺少有效摘要")
    material = folder / "materials" / f"{fingerprint}.gz"
    if material.resolve() != folder.resolve() / "materials" / material.name:
        raise ValueError("研究材料必须是同目录内常规文件")
    with gzip.open(material, "rb") as handle:
        data = handle.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != fingerprint:
        raise ValueError("研究材料摘要不符")
    return data


def _read_packet(folder, path, as_of):
    packet = json.loads(path.read_text(encoding="utf-8"))
    cutoff = _instant(packet["research_cutoff"])
    if cutoff > as_of:
        return None
    for resource in packet["sources"].values():
        if (resource["role"] not in SOURCE_LABELS or not _https(resource["url"])
                or _instant(resource["received_at"]) > cutoff):
            raise ValueError(f"研究来源不符合实收约束 {path.name}")
        _read_material(folder, resource["sha256"], resource["size"])
    return packet


def _read_discovery(folder, as_of, registry):
    path = folder / DISCOVERY
    if not path.exists():
        return {}, {}
    pointer = json.loads(path.read_bytes())
    receipt = json.loads(_read_material(folder, pointer["sha256"], pointer["size"]))
    finished = _instant(receipt["finished_at"])
    if finished > as_of:
        return {}, {}
    if _instant(receipt["started_at"]) > finished or _instant(receipt["since"]) > finished:
        raise ValueError("新闻查找时间顺序无效")
    counts = edition_research_page._checked_news_sources(receipt)
    routes = {}
    for row in receipt["sources"]:
        if not _https(row["query_url"]):
            raise ValueError("新闻查询来源字段无效")
        prefix, _, code = row["name"].partition(":")
        family, _, label = prefix.partition("_")
        market = asset_news_matrix.FOCUS_VENUES.get(family)
        instrument = None
        if market and code:
            code = code.split("@", 1)[0]
            instrument = (asset_news_matrix.stock_identifier(registry, market, code) if label == "stock"
                          else asset_news_matrix.row_id("fund", market, code))
        routes[row["name"]] = {**row, "received_at": receipt["finished_at"], "asset_id": instrument}
    return routes, {
        "received_at": receipt["finished_at"], "sources": len(routes), "failed": counts["取数失败"],
        "complete": sum(row["window_complete"] for row in routes.values()),
        "candidates": len(receipt["candidates"]),
    }


def _packet_events(packet, registry):
    events = []
    seen = set()
    for event in packet["events"]:
        identifier = event["id"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]+", identifier) or identifier in seen:
            raise ValueError(f"研究事件标识无效或重复 {identifier}")
        seen.add(identifier)
        if not set(event["markets"]) <= REPORT_MARKETS or not event["markets"]:
            raise ValueError(f"研究事件市场无效 {identifier}")
        source_ids = event["source_ids"]
        references = [packet["sources"][key] for key in source_ids]
        if not references or len(set(source_ids)) != len(source_ids):
            raise ValueError(f"研究事件无来源 {identifier}")
        received = max(_instant(reference["received_at"]) for reference in references)
        principal_id = event.get("primary_source_id", source_ids[0])
        if principal_id not in source_ids:
            raise ValueError(f"研究事件主证不在收件清单 {identifier}")
        principal = packet["sources"][principal_id]
        published = event.get("published_at")
        if published and (_instant(published) > _instant(principal["received_at"]) or principal["role"] != "principal"):
            raise ValueError(f"研究公布时间晚于实收 {identifier}")
        summary = {
            "id": identifier, "title": event["title"], "summary": event["summary"],
            "status": event.get("status", "事实已核 · 影响按标的审查"), "markets": event["markets"],
            "url": principal["url"], "available_at": received.isoformat(), "published_at": published,
            "primary_available_at": principal["received_at"],
            "sources": [{"url": source["url"], "label": source["label"], "status": SOURCE_LABELS[source["role"]],
                         "source_type": "verified_receipt", "available_at": source["received_at"]} for source in references],
        }
        exposures = event["exposures"]
        if not exposures or len({exposure["asset_id"] for exposure in exposures}) != len(exposures):
            raise ValueError(f"研究事件必须列出唯一适用标的 {identifier}")
        for exposure in exposures:
            asset_id = exposure["asset_id"]
            if not (EXPOSURE_FIELDS - {"role"} <= exposure.keys() <= EXPOSURE_FIELDS):
                raise ValueError(f"研究证据关系字段无效 {identifier} {asset_id}")
            if asset_id not in registry:
                raise ValueError(f"研究事件指向未登记标的 {identifier} {asset_id}")
            role = exposure.get("role", "direct")
            applicable = _market(registry[asset_id]) in event["markets"]
            fund_link = "non-equity" in event["markets"] and registry[asset_id]["kind"] in {"listed_fund", "lof", "otc_fund"}
            if role not in EXPOSURE_ROLES or (role == "direct" and not (applicable or fund_link)):
                raise ValueError(f"研究事件作用市场无效 {identifier} {asset_id}")
        events.append({**summary, "exposures": exposures})
    return events


def _native_event(event, method, cutoff):
    if _instant(event["received_at"]) > cutoff:
        return None
    accepted = event["direction_eligible"]
    return {
        "id": event["event_id"], "title": event["headline"], "url": event["source_url"],
        "published_at": event["published_at"], "available_at": event["received_at"],
        "status": "通过方向输入核查" if accepted else "观察项 · 方向未采用",
        "summary": event.get("mechanism") or "适用关系待进一步核查。",
        "valuation": "按模型实际采用的估值参数记录。",
        "evaluation": event.get("invalidation") or "核对公告适用条件及风险。",
        "forecast": f"效果在登记期限内复核。方向状态为{'已核候选' if accepted else '待核'}。",
        "target": method["target"], "horizon": f'{event["horizon_sessions"]} 个交易会话',
    }


def _source_rows(asset, audited, routes, receipt_log, discovery):
    checks = audited["source_checks"]
    news = checks["news"]
    attempted = set(news["topic_routes_with_attempts"])
    observed = []
    for name in asset["news_discovery_routes"]:
        route = routes[name]
        records = receipt_log.get(name, [])
        latest = max(records, key=lambda record: _instant(record["batch_received_at"]), default={})
        state = latest.get("state")
        status = f"当班 {state}" if name in attempted and state else "本期无可核查询记录"
        if latest.get("window_complete") is False and state != "取数失败":
            status += " · 查询窗口未完整覆盖"
        fresh = discovery.get(name)
        if fresh and latest and _instant(fresh["received_at"]) <= _instant(latest["batch_received_at"]):
            fresh = None
        if fresh:
            status = fresh["state"]
            if not fresh.get("window_complete") and fresh["state"] != "取数失败":
                status += " · 部分窗口"
        if any(tok in status for tok in ("无可核", "失败", "待核")):
            src_type = "unverified"
        else:
            src_type = "query_route"
        observed.append({"label": route.get("label") or urlsplit(route["url"]).hostname or name,
                         "status": status, "source_type": src_type,
                         "url": fresh["query_url"] if fresh else route["url"],
                         "available_at": fresh["received_at"] if fresh else latest.get("batch_received_at")})
    for row in discovery.values():
        if row.get("asset_id") == asset["id"]:
            st = str(row["state"])
            src_type = "unverified" if any(tok in st for tok in ("无可核", "失败", "待核")) else "query_route"
            observed.append({"label": "逐证券公告查询", "status": st, "source_type": src_type,
                             "url": row["query_url"], "available_at": row["received_at"]})
    for url in (asset.get("issuer_index") or {}).get("index_urls", []):
        checked_idx = bool(checks["issuer_index"] and checks["issuer_index"]["status"] == "checked")
        observed.append({"label": "发行人公告索引", "status": "查询" if checked_idx else "覆盖待核",
                         "source_type": "query_route" if checked_idx else "unverified", "url": url})
    chart = checks.get("price_history")
    offered = asset.get("kline")
    if chart or offered:
        stamp = chart.get("latest_closed_cash_day") if chart else None
        status = f"{stamp} 已核会话" if stamp else "行情时钟或同口径尚待核"
        observed.insert(0, {"label": "收盘与价格序列", "status": status,
                            "source_type": "verified_receipt" if stamp else "unverified"})
    for label, key in (("利率与汇率原始观测", "official_observations"), ("信用原始观测", "credit"),
                       ("合同原件", "contract_document")):
        item = checks.get(key) or {}
        url = item.get("source_url") if isinstance(item, dict) else None
        if url and _https(url):
            observed.append({"label": label, "status": "有来源记录 · 使用条件另核",
                             "source_type": "secondary_ref", "url": url})
    return observed


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _value(result):
    for key, unit in (("adjusted_mispricing_pct", "%"), ("mispricing_bp", " 个基点"),
                      ("fair_yield_pct", "%")):
        value = result.get(key)
        if _number(value):
            return value, unit
    return None, ""


def _outputs(asset, audited, events, cutoff):
    native = [row for row in audited["model_rows"] if row.get("status") == "native_row_emitted"]
    valid = [row for row in native if ((row.get("evidence_assessment") or {}).get("price_evidence") or {}).get(
        "valuation_status") not in {"stale", "unavailable", "missing"}]
    values = [_value(row["valuation_values"]) for row in valid]
    ranked_values = [value for value, unit in values if _number(value) and unit == "%"]
    fund = asset.get("fund_receipts") or {}
    session = fund.get("latest_session_comparison")
    is_fund = asset["kind"] in {"listed_fund", "lof"}
    valuation = {"status": "待核", "summary": "缺本目标可复核的当班数值。", "value": None}
    if is_fund:
        if session and _number(session.get("premium_pct")):
            valuation.update(status="同估值日份额偏离", value=f'{session["premium_pct"]:+.2f}%',
                             summary=f'{session["day"]} 合格挂牌收盘比较同估值日正式净值。底层情景另列。')
        else:
            valuation.update(status="份额价差待核", summary="等候同估值日的正式净值及合格挂牌价。底层情景另列。")
    elif (len(ranked_values) > 1 and min(ranked_values) < 0 < max(ranked_values)):
        valuation.update(status="模型分歧", summary="本期模型对同一标的给出不同方向。按目标和输入核对后再合并。")
    elif native and not valid:
        valuation.update(status="有效估值待核", summary="现有估值所用行情过期或缺失。等待同口径可核报价。")
    else:
        usable = [(value, unit) for value, unit in values if value is not None]
        if usable:
            value, unit = usable[0]
            valuation.update(status="模型情景", summary=f"截至 {cutoff.strftime('%m-%d %H:%M')} 的模型估计。",
                             value=f"{value:g}{unit}")
    assessment = [row.get("evidence_assessment") or {} for row in native]
    has_measurement = any((item.get("fundamentals") or {}).get("status") not in (None, "unavailable") for item in assessment)
    evaluation = {"status": "证据待齐", "summary": "行情、经营或供需、风险及执行证据分别核对。", "value": None}
    if any((row.get("conditions") or {}).get("gold_locked") for row in native):
        evaluation.update(status="黄金红灯", summary="新增黄金敞口仍受当前风控规则约束。")
    elif events:
        evaluation.update(status="分事项已核查", summary="见相关事件的事实、适用范围及失效条件。")
    elif has_measurement:
        evaluation.update(status="经营证据可查", summary="已有财报比较项。报价及执行各按自己的凭证。")
    if asset["kind"] == "channel":
        for model in native:
            values = model["valuation_values"]
            if values.get("score_available") is True and _number(values.get("score")):
                evaluation.update(status="渠道条件已计分", value=f'{values["score"]:g} 分')
                break
    trials = audited.get("registered_trials", ())
    scores = [row for row in trials if row["status"] == "scored" and row.get("window") != "nowcast"]
    nowcasts = sum(row["status"] == "scored" and row.get("window") == "nowcast" for row in trials)
    pending = sum(row["status"] == "pending" for row in trials)
    has_native_forecast = any(row.get("forecast_differences") or row.get("standalone_forecast_outputs") for row in native)
    horizons = sorted({key for model in native for key in model.get("forecast_differences", {})}, key=lambda text: (len(text), text))
    if scores:
        forecast = {"status": "有到期成绩", "summary": f"到期计分记录 {len(scores)} 条，待结 {pending} 条。", "value": None}
    elif pending:
        forecast = {"status": "已登记待结", "summary": f"待结 {pending} 条，按目标和实际截止分别核。", "value": None}
    elif nowcasts:
        forecast = {"status": "盘中估计已计分", "summary": f"盘中估计 {nowcasts} 条，独立前瞻结果另待登记。", "value": None}
    elif has_native_forecast:
        forecast = {"status": "模型情景待独立检验", "summary": "模型已有观察窗口，尚未关联独立成绩。", "value": None}
    else:
        forecast = {"status": "目标待登记", "summary": "当前没有可复核的独立预测，见本类目标和对照。", "value": None}
    forecast["horizons"] = horizons
    return {"valuation": valuation, "evaluation": evaluation, "forecast": forecast}


def _market(asset):
    if asset["id"] in GOLD_SERIES:
        return "gold"
    if asset["kind"] in {"channel", "channel_product", "credit", "fx", "fx_reference", "liquidity_reference", "rate", "repo"}:
        return "non-equity"
    return asset["venue"] if asset["venue"] in DIRECT_MARKETS else "non-equity"


def _add_research_watches(packet, registry, audited):
    for watch in (packet or {}).get("watch_instruments", ()):
        identifier = watch["id"]
        if identifier in registry:
            continue
        if (watch["venue"] not in DIRECT_MARKETS or watch["kind"] != "stock"
                or identifier != f'{watch["venue"]}:{watch["code"]}'
                or not re.fullmatch(r"[A-Z0-9.]+", watch["code"])):
            raise ValueError(f"新增观察标的身份无效 {identifier}")
        registry[identifier] = {**watch, "news_discovery_routes": [], "watch_only": True}
        audited[identifier] = {"source_checks": {"news": {"topic_routes_with_attempts": []}}, "model_rows": [],
                              "registered_trials": [], "remaining_checks": ["仅列新闻观察，正式估值与独立预测待登记。"]}


def _current_events(packets, registry):
    active = {}
    for packet in packets:
        events = _packet_events(packet, registry)
        replaced = active.keys() & {event["id"] for event in events}
        withdrawn = packet.get("withdrawn_events", ())
        if set(withdrawn) - active.keys() or set(withdrawn) & {event["id"] for event in events}:
            raise ValueError("撤回事件不存在或同时又发布")
        if replaced != set(packet.get("revised_events", ())):
            raise ValueError("研究事件变更须明确登记修订标识")
        for identifier in withdrawn:
            del active[identifier]
        active.update({event["id"]: event for event in events})
    by_asset = defaultdict(list)
    for event in active.values():
        for exposure in event["exposures"]:
            record = {**event, **exposure}
            if exposure.get("role") == "comparison":
                record["status"] = "仅作对照 · 不登记方向"
            by_asset[exposure["asset_id"]].append(record)
    return list(active.values()), by_asset


def build_research_brief(root: Path, *, as_of=None, inventory=None, audit=None, realtime_eval=None):
    """Build the reader output from the latest production model and separately dated research."""
    root = Path(root)
    now = datetime.now(CST)
    ceiling = now if as_of is None else _instant(as_of) if isinstance(as_of, str) else _instant(as_of.isoformat())
    if ceiling > now:
        raise ValueError("研究展示时间晚于实际时钟")
    if inventory is None or audit is None:
        if realtime_eval is None:
            realtime_eval = run_evaluation(root, include_backtest=False)
        native = {}
        inventory = asset_news_matrix.build_matrix(root, realtime_eval=realtime_eval, include_models=False,
                                                    audit_models=native)
        audit = audit_asset_models.build_audit(root, realtime_eval=realtime_eval, inventory=inventory,
                                             audit_models=native)
    cutoff = _instant(inventory["as_of_cst"])
    if cutoff > ceiling or audit["edition_id"] != inventory["edition_id"] or _instant(audit["model_cutoff"]) != cutoff:
        raise ValueError("研究目录和模型须使用同一期、同截点证据")
    audited = {row["id"]: row for row in audit["assets"]}
    registry = {row["id"]: row for row in inventory["assets"]}
    if len(registry) != len(inventory["assets"]) or set(registry) != set(audited):
        raise ValueError("研究目录必须和模型审核的标的身份一致")
    folder = root / RESEARCH
    packets = sorted((packet for path in sorted(folder.glob("*.json")) if path.name != DISCOVERY
                      and (packet := _read_packet(folder, path, ceiling))),
                     key=lambda item: _instant(item["research_cutoff"]))
    for packet in packets:
        _add_research_watches(packet, registry, audited)
    discovery, discovery_summary = _read_discovery(folder, ceiling, registry)
    events, by_asset = _current_events(packets, registry)
    post_bundle = post_edition_evidence.load_verified_bundle(root, inventory["edition_id"])
    post_fund_map: dict[str, dict[str, Any]] = {}
    if post_bundle:
        pb_horizon = _instant(post_bundle["captured_at"])
        if pb_horizon <= ceiling:
            pb_day = str(post_bundle.get("target_session_date") or "")
            for f_row in (post_bundle.get("fund_inventory") or {}).get("rows") or ():
                venue = asset_news_matrix.VENUES.get(f_row.get("channel"))
                code_str = str(f_row.get("code") or "").strip()
                if not venue or not code_str:
                    continue
                fund_id = f"fund:{venue}:{code_str}"
                c_recs = fund_observations.fund_close_receipts(f_row, pb_horizon)
                n_recs = fund_observations.fund_nav_receipts(f_row, pb_horizon)
                h_ref = fund_observations.latest_official_reference(f_row, pb_horizon)
                has_dual_close = bool(f_row.get("day") == pb_day and c_recs)
                same_day = bool(has_dual_close and f_row.get("last_nav_date") == pb_day and n_recs)
                post_fund_map[fund_id] = {
                    "day": pb_day,
                    "has_dual_source_close": has_dual_close,
                    "close": f_row.get("close") if has_dual_close else None,
                    "nav": f_row.get("nav") if same_day else None,
                    "same_day_nav": same_day,
                    "currency": f_row.get("currency") or "",
                    "hist_nav_day": h_ref["day"] if (h_ref and h_ref["day"] < pb_day) else None,
                    "hist_nav_val": h_ref["value"] if (h_ref and h_ref["day"] < pb_day) else None,
                    "close_url": c_recs[0]["url"] if c_recs else None,
                    "nav_url": n_recs[0]["url"] if (same_day and n_recs) else None,
                    "hist_nav_url": (h_ref["sources"][0]["url"] if (h_ref and h_ref.get("sources")) else None),
                }

    rows = []
    for identifier, asset in registry.items():
        proof = audited[identifier]
        method = GOLD_METHOD if identifier in GOLD_SERIES else METHODS[asset["kind"]]
        news = by_asset[identifier] + [record for event in asset.get("structured_news_exposures", ())
                                      if (record := _native_event(event, method, cutoff))]
        source_rows = _source_rows(asset, proof, inventory["news_source_routes"], audit["topic_source_receipts"], discovery)
        source_rows += [source for event in news for source in event.get("sources", ())]
        sources = list({(source["label"], source.get("url")): source for source in source_rows}.values())
        outputs = _outputs(asset, proof, news, cutoff)
        card = dossier_cards.build_dossier_card(
            asset, proof, method, outputs, news, sources, cutoff.isoformat(),
            edition_id=str(inventory.get("edition_id") or ""),
            post_fund_info=post_fund_map.get(identifier) if asset.get("kind") in {"listed_fund", "lof"} else None,
        )
        rows.append({
            "id": identifier, "name": asset["name"], "market": _market(asset), "kind": asset["kind"],
            "method": method, "events": news, "sources": sources, "code": asset["code"], "watch_only": bool(asset.get("watch_only")),
            "coverage": {"source_routes": len(source_rows), "confirmed_events": sum(event.get("role") != "comparison" for event in by_asset[identifier]),
                         "comparison_events": sum(event.get("role") == "comparison" for event in news),
                         "direction_checks": sum(event["status"] == "通过方向输入核查" for event in news),
                         "pending_checks": proof["remaining_checks"], "native_models": len(proof["model_rows"])},
            "outputs": outputs,
            "dossier_card": card,
        })
    return {"edition_id": inventory["edition_id"], "as_of": cutoff.isoformat(),
            "research_cutoff": packets[-1]["research_cutoff"] if packets else None, "events": events, "assets": rows,
            "source_query_updates": {
                name: {"query_url": row["query_url"], "state": row["state"], "batch_received_at": row["received_at"],
                       "window_complete": row["window_complete"]}
                for name, row in discovery.items() if name in inventory["news_source_routes"]
            },
            "summary": {"asset_count": len(rows), "registry_count": len(inventory["assets"]),
                        "class_count": len(Counter(row["kind"] for row in rows)),
                        "assets_with_events": sum(bool(row["events"]) for row in rows),
                        "verified_news_pairs": audit["statistics"]["verified_news_ablation_rows"],
                        "registered_trials": audit["statistics"]["matched_registered_trials"],
                        "verified_trials": audit["statistics"]["trial_statuses"].get("scored", 0),
                        "latest_news_search": discovery_summary}}


def capture_research_sources(root: Path, specs: list[str]) -> dict[str, dict]:
    """Archive live HTTPS sources into research/current-analysis/materials/ and return descriptors."""
    import gzip as _gzip
    import io as _io
    if __package__:
        from .providers.http import fetch_bytes
    else:
        from providers.http import fetch_bytes

    mat_dir = Path(root) / RESEARCH / "materials"
    mat_dir.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}
    for spec in specs:
        parts = spec.split("|", 3)
        if len(parts) != 4:
            raise ValueError(f"Invalid capture spec (expected id|role|label|url): {spec}")
        sid, role, label, url = parts
        if role not in SOURCE_LABELS or not _https(url):
            raise ValueError(f"Invalid role or URL for {sid}: {role} {url}")
        host = (urlsplit(url).hostname or "").lower()
        extra: dict[str, str] = {}
        if not host.endswith("sec.gov"):
            extra["User-Agent"] = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            extra["Accept"] = "*/*"
        if "sina.com.cn" in host:
            extra["Referer"] = "https://finance.sina.com.cn/"
        elif "gtimg.cn" in host:
            extra["Referer"] = "https://gu.qq.com/"
        elif "eastmoney.com" in host:
            extra["Referer"] = "https://fundf10.eastmoney.com/"
        elif "szse.cn" in host:
            extra["Referer"] = "https://www.szse.cn/"
        elif "sse.com.cn" in host:
            extra["Referer"] = "https://www.sse.com.cn/"
        try:
            fetch_url = url
            if host == "www.sse.com.cn" and "/disclosure/listedinfo/" in url and url.lower().endswith(".pdf"):
                fetch_url = url.replace("://www.sse.com.cn/", "://static.sse.com.cn/", 1)
            raw, receipt = fetch_bytes(fetch_url, headers=extra or None, timeout=20, retries=2)
            if raw[:2] == b"\x1f\x8b" and not fetch_url.endswith(".gz"):
                raw = _gzip.decompress(raw)
            if fetch_url.lower().endswith(".pdf") and not raw.startswith(b"%PDF-"):
                raise ValueError("Expected PDF bytes, got HTML/WAF challenge")
            if not (0 < len(raw) <= MAX_SOURCE_BYTES):
                raise ValueError(f"Source {sid} size {len(raw)} out of range")
            url = fetch_url
        except Exception as exc:
            import sys as _sys
            print(f"[capture-skip] {sid}: {exc}", file=_sys.stderr)
            continue
        digest = sha256(raw).hexdigest()
        archive = mat_dir / f"{digest}.gz"
        if not archive.exists():
            buf = _io.BytesIO()
            with _gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
                gz.write(raw)
            archive.write_bytes(buf.getvalue())
        received_cst = _instant(receipt.received_at).isoformat()
        results[sid] = {
            "url": url,
            "received_at": received_cst,
            "sha256": digest,
            "size": len(raw),
            "label": label,
            "role": role,
        }
    return results


def capture_discovery_and_followups(root: Path) -> dict[str, dict]:
    """Capture official candidate URLs from latest-discovery and follow-up sources from prior packets."""
    folder = Path(root) / RESEARCH
    specs: list[str] = []
    seen_urls: set[str] = set()
    pointer_path = folder / DISCOVERY
    csrc_base = ""
    bls_query = ""
    if pointer_path.exists():
        pointer = json.loads(pointer_path.read_bytes())
        receipt = json.loads(_read_material(folder, pointer["sha256"], pointer["size"]))
        for srow in receipt.get("sources", ()):
            if srow.get("name") == "bls_latest":
                bls_query = str(srow.get("query_url") or "")
        idx = 0
        for row in receipt.get("candidates", ()):
            url = str(row.get("source_url") or "")
            feed = str(row.get("feed") or "")
            if feed == "csrc_json" and "/csrc/" in url and not csrc_base:
                csrc_base = url.split("/csrc/", 1)[0] + "/csrc/"
            if not _https(url) or url in seen_urls:
                continue
            if row.get("official_feed") or ":" in feed:
                idx += 1
                seen_urls.add(url)
                clean_feed = re.sub(r"[^a-z0-9]+", "_", feed.lower()).strip("_")
                label = str(row.get("headline") or feed).strip()[:80]
                specs.append(f"disc_{idx:02d}_{clean_feed}|principal|{label}|{url}")
                if idx >= 42:
                    break
    if "/feed/" in bls_query:
        bls_root = bls_query.split("/feed/", 1)[0]
        specs.append(f"bls_empsit_nov2026|principal|美国劳工统计局 2026 年 11 月就业形势公报（USDL-26-1747）|{bls_root}/news.release/archives/empsit_12042026.htm")
    if csrc_base:
        specs.append(f"csrc_insider_rule|principal|中国证监会《证券市场内幕交易案件行政处罚实施规则（征求意见稿）》公开征求意见通知|{csrc_base}c101981/c7675133/content.shtml")
        specs.append(f"csrc_rat_rule|principal|中国证监会《利用未公开信息交易案件行政处罚实施规则（征求意见稿）》公开征求意见通知|{csrc_base}c101981/c7675016/content.shtml")

    followup_keys = {
        "hkma_date",
        "hkma2",
        "silver-szse-nav",
        "silver-szse-price",
        "silver-distributed-nav",
        "us_quotes",
        "hk_quotes",
        "nasdaq-pcf",
        "hang-seng-pcf",
    }
    for path in sorted(folder.glob("2026-12-04-*.json")):
        pkg = json.loads(path.read_text(encoding="utf-8"))
        for key, src in pkg.get("sources", {}).items():
            url = src.get("url", "")
            if key not in followup_keys or not _https(url):
                continue
            if key == "hkma2":
                efac_url = url.replace("20261203-4", "20261204-3")
                if efac_url not in seen_urls:
                    seen_urls.add(efac_url)
                    specs.append(f"hkma_efac_20261204|principal|香港金管局外汇基金咨询委员会货币发行委员会会议记录（12 月 4 日发布）|{efac_url}")
                continue
            if url not in seen_urls:
                seen_urls.add(url)
                clean_key = re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_")
                specs.append(f"fup_{clean_key}|{src['role']}|{src['label']}|{url}")
            if key == "silver-distributed-nav":
                for fcode, fname in (
                    ("513100", "纳指 ETF 513100"),
                    ("513130", "恒生科技 ETF 513130"),
                    ("513800", "日本东证指数 ETF 513800"),
                    ("518880", "黄金 ETF 518880"),
                    ("164824", "印度基金 LOF 164824"),
                    ("159561", "德国 DAX ETF 159561"),
                ):
                    furl = url.replace("fundCode=161226", f"fundCode={fcode}").replace("2026-12-04", "2026-12-05")
                    if furl not in seen_urls:
                        seen_urls.add(furl)
                        specs.append(f"nav_{fcode}|quote|{fname} 最新披露份额净值与申赎状态|{furl}")
            if key == "silver-szse-nav":
                for fcode, fname in (("164824", "印度基金 LOF 164824"), ("159561", "德国 DAX ETF 159561")):
                    furl = url.replace("txtDm=161226", f"txtDm={fcode}")
                    if furl not in seen_urls:
                        seen_urls.add(furl)
                        specs.append(f"szse_nav_{fcode}|principal|深交所 {fname} 官方份额净值表|{furl}")
    return capture_research_sources(root, specs)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Verify or capture current asset research sources.")
    parser.add_argument("--capture", action="append", default=[], help="id|role|label|url")
    parser.add_argument("--capture-discovery", action="store_true", help="Capture official leads and follow-ups")
    args = parser.parse_args()
    repo_root = Path(__file__).resolve().parents[1]
    if args.capture_discovery:
        captured = capture_discovery_and_followups(repo_root)
        print(json.dumps(captured, ensure_ascii=False, indent=2))
    elif args.capture:
        captured = capture_research_sources(repo_root, args.capture)
        print(json.dumps(captured, ensure_ascii=False, indent=2))
    else:
        brief = build_research_brief(repo_root)
        print(json.dumps(brief["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
