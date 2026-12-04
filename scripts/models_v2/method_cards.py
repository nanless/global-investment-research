"""Publication notes for the model families actually used by the static evaluation panel."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Any


# Each row specifies the evidence required to interpret the published output.
# Forecast validation is reported separately from current valuation and product arithmetic.
_METHODS = (
    ("a_share", "A 股指数、行业与个股", "ashare_valuation",
     "行情、行业估值、公司盈利与已公开的政策公告", "行业估值锚传播到指数与个股，另估计未来 5、20 个交易日的区间。",
     "历史因子调整与同起点的纯价格区间比较。", "因子权重、行业归属和盈利口径会改变结果，交易成本未计入区间评分。"),
    ("hk_stock", "港股与 A/H", "hk_valuation",
     "港股行情、港元利率、南向资金与公司披露", "估算相对行业估值与 5 日、20 日风险；A/H 股息另按汇率与持有条件折算。",
     "指数的历史对照使用纯价格区间。", "配售、除权、税务身份及不同收市时间会改变比较结果。"),
    ("us_stock", "美股指数、行业与公司", "us_valuation",
     "本地收盘、公司盈利、行业与利率数据", "按行业与估值方法解释偏离，并估计 5 日、20 日波动区间。",
     "区间与价格模型对照。实时 VIX 叠加单列。", "公司业绩修订、估值口径变化与指数集中度会改变结果。"),
    ("jp_europe", "日本、欧洲与英国", "global_satellite_valuation",
     "本币指数、汇率、国债及指数估值数据", "按汇率、盈利收益率和国债利率计算地区情景。",
     "风险分布与近 20 日波动基准比较；估值的情景偏离另列。", "离线估值假设、汇率时差和不同的股息再投资口径限制横向比较。"),
    ("asia_other", "台湾、韩国、印度及其他卫星市场", "global_satellite_valuation",
     "地区股指、本币利率、行业结构和可取得的公司估值", "按半导体集中度、股东回报或当地利率计算地区情景。",
     "价格区间保留高斯基准，指数代理另标来源。", "缺少当地利率、汇率或指数成分时，估值只能作为情景。"),
    ("precious", "黄金、白银与铂钯", "commodity_valuation",
     "现货、期货、实际利率、交易所库存与当班黄金规则", "估计价格区间与风险情景，新增黄金配置仍取决于当班规则。",
     "历史对照使用一套独立的五特征岭回归，与价格预测及零漂移基准比较。", "当前因子图区间仍需同模型回验，持仓、库存或现期货截点会影响溢价与方向解释。"),
    ("commodities", "能源、工业金属与农产品", "commodity_valuation",
     "期货价格、期限结构和可取得的库存及仓位", "结合波动与供需状态形成 5、20 日区间。",
     "历史对照使用一套独立的五特征岭回归，与价格预测及零漂移基准比较。", "当前因子图区间仍需同模型回验。换月、交割品和交易所单位会影响可比性。"),
    ("rates", "中美国债、信用、现金与外汇", "fixed_income_valuation",
     "期限利率、信用利差、汇率和回购数据", "估算曲线、基点变化、久期和锁汇情景。",
     "利率和利差与维持原值的基准比较，收益率单位为百分点，变化按基点计。", "现金流结构、凸性、远期实际买卖价和交易日影响可执行收益。"),
    ("funds", "境内基金、QDII、港美 ETF、UCITS 与互认基金", "global_all_assets",
     "份额、市场收盘、正式单位净值及申赎状态", "计算有同日正式净值和收盘凭证的折溢价；目录参考净值单列。",
     "比较市场价格与相同币种和时点的净值。", "跨市休市、净值待披露或停申时，历史折溢价不能证明可交易。"),
    ("cb_reits", "可转债与公募 REITs", "fixed_income_valuation",
     "转股条件、赎回安排和可分配现金流", "拆分债底与期权价值，并对剩余经营期限计算现金流情景。",
     "分别与纯债价值、按实际期限折现的现金流比较。", "强赎、违约和特许经营到期会改变估算。"),
    ("retail", "存款、理财、公募投顾、保险与养老金", "channel_scorer_v2",
     "渠道产品条款、登记的利率、税务身份、投入与回收日期", "按相同本金对照税后现金流，利率参考和模型假设分别记录。",
     "与相同资金占用期的存款或无税优账户比较。", "合同、费率、税档和提前退出条件变化时需重算。"),
    ("private", "私募与标品信托", "channel_scorer_v2",
     "合格投资者条件、申赎与费用条款及可核净值", "先判断资格，再展示期限、成本和风险情景。",
     "资格与合同核查不产生概率成绩。", "缺连续净值与独立估值时，不能从渠道评分推算经理超额收益。"),
    ("portfolio", "跨市场组合与观察指标", "macro_alloc_v2",
     "逐日对齐的行情和汇率、当班黄金授权与七个宏观压力因子", "按人民币计价估计组合的风险贡献。金融压力跟踪沿用各项原有的价格和利率口径。",
     "与零相关、等风险贡献及既定压力阈值比较。", "不足 20 个配对收益时相关性待核，七因子至少需要四项才计分。"),
)


# Named source files that implement a card's primary algorithm or supply its factor transforms.
# This is a file-level signature of the selected scopes, not a transitive Python lockfile.
_TRACK_METHOD_FILES = {
    "ashare_valuation": ("factor_graph", "news_liquidity_engine", "risk_cones", "scoring"),
    "hk_valuation": ("hk_factor_graph", "hk_state_engine", "risk_cones", "scoring"),
    "us_valuation": ("us_factor_graph", "us_news_liquidity_engine", "risk_cones", "scoring"),
    "global_satellite_valuation": ("global_satellite_factors", "short_term_signals", "risk_cones", "scoring"),
    "commodity_valuation": ("commodity_state_engine", "commodity_factor_graph", "risk_cones", "scoring",
                            "non_equity_calendar", "non_equity_macro_evidence"),
    "fixed_income_valuation": ("fixed_income_factor_graph", "non_equity_v2", "risk_cones", "scoring",
                               "cb_reit_input_evidence", "non_equity_calendar", "commodity_state_engine",
                               "non_equity_macro_evidence"),
    "global_all_assets": ("ashare_valuation", "hk_valuation", "us_valuation", "global_satellite_valuation",
                          "commodity_valuation", "fixed_income_valuation", "etf_inventory_helper"),
    "channel_scorer_v2": ("fixed_income_factor_graph", "non_equity_v2", "etf_inventory_helper", "deposit_insurance",
                          "non_equity_calendar", "commodity_state_engine", "non_equity_macro_evidence"),
    "macro_alloc_v2": (),
}


def _file_signatures(module, captured):
    scripts = Path(__file__).resolve().parents[1]
    relative = {f"models_v2/{name}.py" for name in (module, *_TRACK_METHOD_FILES[module])}
    if module == "macro_alloc_v2":
        relative.update({"run_realtime_evaluation.py", "gir_core/observations.py"})
    if module in {"ashare_valuation", "hk_valuation", "us_valuation", "global_satellite_valuation",
                  "commodity_valuation", "fixed_income_valuation", "global_all_assets", "channel_scorer_v2"}:
        relative.update({"edition_inventory.py", "fund_observations.py", "models_v2/etf_inventory_helper.py"})
    relative.update({"gir_core/gold_authorization.py", "gir_core/market_inputs.py"})
    if module == "us_valuation":
        relative.update({"equity_annual_evidence.py", "providers/us_fundamentals.py"})
    if module == "commodity_valuation":
        relative.update({"providers/eia_fallback.py", "providers/eia_weekly_inventory.py", "gir_core/events.py",
                         "gir_core/news_materials.py", "non_equity_commodities.py", "non_equity_funds.py",
                         "quote_sessions.py"})
    if module == "fixed_income_valuation":
        relative.update({
            "non_equity_credit.py", "non_equity_rates.py", "non_equity_products.py",
            "non_equity_benchmarks.py", "fetch_kline_data.py", "gir_core/events.py", "gir_core/news_materials.py",
        })
    if module == "channel_scorer_v2":
        relative.update({
            "fund_execution_status.py", "gir_core/private_channels.py",
            "non_equity_products.py", "providers/eia_fallback.py",
        })
    files = {}
    for name in sorted(relative):
        if name not in captured:
            captured[name] = sha256((scripts / name).read_bytes()).hexdigest()
        files[name] = captured[name]
    combined = "".join(f"{name}\0{hexdigest}\n" for name, hexdigest in files.items())
    return files, sha256(combined.encode()).hexdigest()


def _company_evidence(rows, attr, name, document_count):
    return {
        "label": name,
        "observed": sum(bool(row.get(attr)) for row in rows),
        "denominator": len(rows),
        "notes": [f"本次解析的公告文档共 {document_count} 份。公司覆盖与文档份数分别计。"]
        if type(document_count) is int else [],
    }


def _input_basis(records, label):
    if not records:
        return None
    observed = sum(
        row.get("kind") in ("observation", "issuer_disclosure")
        and row.get("value") is not None and bool(row.get("as_of")) and bool(row.get("source"))
        for row in records
    )
    assumptions = sum(row.get("kind") == "assumption" for row in records)
    references = sum(row.get("kind") == "catalogue_reference" for row in records)
    notes = [f"模型情景 {assumptions} 项，目录参考 {references} 项。"]
    unknown = len(records) - observed - assumptions - references
    if unknown:
        notes.append(f"其余 {unknown} 项尚缺完整观测依据。")
    return {"label": label, "observed": observed, "denominator": len(records), "notes": notes}


def _coverage_data(panoramic, tracks, market_state, stress):
    coverage = {}
    a_stocks = panoramic.get("a_share_stocks_76") or []
    if a_stocks:
        coverage["a_share"] = _company_evidence(
            a_stocks, "live_disclosures", "本次模型计入已解析公告的 A 股公司",
            (panoramic.get("coverage") or {}).get("disclosures_parsed"),
        )
    hk = tracks.get("hk_panoramic") or {}
    hk_stocks = hk.get("stocks") or []
    if hk_stocks:
        counts = hk.get("coverage") or {}
        coverage["hk_stock"] = _company_evidence(
            hk_stocks, "live_disclosures", "本次模型计入已解析公告的港股公司",
            counts.get("disclosures_docs_parsed"),
        )
        comparison = ((market_state.get("cross_market_linkages") or {}).get("ah_premium_radar") or {}).get("benchmarks")
        if isinstance(comparison, list):
            internal = sum(bool(row.get("ah_twin")) for row in hk_stocks)
            coverage["hk_stock"]["notes"].append(
                f"港股模型中 {internal} 家有两地上市配对标记。读者比价表另核 {len(comparison)} 对的收盘与股息。"
            )
    us = tracks.get("us_panoramic") or {}
    us_stocks = us.get("stocks") or []
    if us_stocks:
        counts = us.get("coverage") or {}
        coverage["us_stock"] = _company_evidence(
            us_stocks, "live_sec_filings", "本次模型计入已解析美国证券交易委员会申报的美股公司",
            counts.get("sec_disclosures_parsed"),
        )
        if "filed_annual_eps_stocks" in counts:
            coverage["us_stock"]["notes"].append(
                f"已核年度稀释每股收益 {counts['filed_annual_eps_stocks']}/{len(us_stocks)}，"
                f"可复算的滚动十二个月稀释每股收益 {counts['verified_ttm_eps_stocks']}/{len(us_stocks)}。"
                "两项来自独立于当班公告扫描的财务数据。"
            )
    qdii = [row for row in us.get("etfs") or [] if row.get("channel") == "境内QDII"]
    if qdii:
        rows = [{"code": fund["code"], **(fund.get("premium_input_evidence") or {"basis": "missing"})} for fund in qdii]
        used = sum(row.get("selected_premium_pct") is not None for row in rows)
        complete = sum(row.get("selected_premium_pct") is not None and bool(row.get("comparison_receipts")) for row in rows)
        catalogue = sum(row.get("basis") == "catalogue_iopv" for row in rows)
        nav = sum(row.get("basis") == "same_day_nav" and bool(row.get("comparison_receipts")) for row in rows)
        coverage["funds"] = {
            "label": "美股跨境模型中有截点前成对凭证的境内 QDII 折溢价",
            "observed": complete, "denominator": len(rows), "rows": rows,
            "notes": [f"实际计算采用折溢价 {used} 只，其中 {catalogue} 只采用目录记载的同刻参考净值。"
                      f"有凭证的同日正式单位净值入模 {nav} 只。"
                      "本项只核这一组实际进入计算的基金与折溢价字段。"],
        }
    layer = (tracks.get("fixed_income_panoramic") or {}).get("layer1_sovereign_curves") or {}
    curve = layer.get("curve_input_evidence") or {}
    if curve.get("rows"):
        rows = curve["rows"]
        direct = sum(row["basis"] == "archive" and bool((row.get("archive_base") or {}).get("known_by_cutoff")) for row in rows)
        overdue = sum(row["basis"] == "archive" and not bool((row.get("archive_base") or {}).get("known_by_cutoff")) for row in rows)
        shifted = sum(row["basis"] == "model_shifted" for row in rows)
        coverage["rates"] = {
            "label": "曲线拟合中直接采用的截点前同品种、同期限官表值",
            "observed": direct, "denominator": len(rows), "rows": rows, "derived": curve["derived"],
            "notes": [f"只核中美国债与美国通胀保值国债（TIPS）的曲线拟合输入。"
                      f"模型平移 {shifted} 项，另有直接采用的档案值 {overdue} 项缺截点前凭证。"
                      "信用、现金与外汇仍待单独检查。"],
        }
    layer4 = (tracks.get("fixed_income_panoramic") or {}).get("layer4_cb_reit_repo") or {}
    cb_reit_inputs = layer4.get("selected_cb_reit_inputs") or []
    if cb_reit_inputs:
        calculations = [row for row in cb_reit_inputs if row["role"] == "calculation"]
        comparators = [row for row in cb_reit_inputs if row["role"] == "comparison"]
        verified_quotes = sum(row["basis"] == "source_quote" for row in calculations)
        checked_comparators = sum(row["basis"] == "source_quote" for row in comparators)
        coverage["cb_reits"] = {
            "label": "可转债与公募 REITs 样本计算字段中有截点前原始行情凭证",
            "observed": verified_quotes, "denominator": len(calculations), "rows": cb_reit_inputs,
            "notes": [f"计算字段限于转债指数、个券定价和公募 REITs 的指数及产权试算。"
                      f"另有 {len(comparators)} 项展示参考，其中 {checked_comparators} 项有截点前原始行情凭证。"
                      "公告日期、行情观察时刻、收件时刻和分片生成时刻分别记录。"],
        }
    benchmarks = (tracks.get("commodities_panoramic") or {}).get("benchmarks") or []
    for family, precious in (("precious", True), ("commodities", False)):
        rows = [
            {"benchmark_id": row["id"], "name": row["name_zh"], "unit": row["unit"], **row["selected_price_input"]}
            for row in benchmarks
            if bool(row.get("complex") in {"gold", "silver_pgm"}) == precious and row.get("selected_price_input")
        ]
        if not rows:
            continue
        official = sum(
            bool((row.get("selected_receipt") or {}).get("official_exchange_receipt"))
            for row in rows
        )
        archive = sum(bool((row.get("selected_receipt") or {}).get("known_by_cutoff")) for row in rows)
        same_value = sum(
            bool((point := row.get("comparison_point") or {}).get("known_by_cutoff") and point.get("same_value"))
            for row in rows
        )
        coverage[family] = {
            "label": "基准末档计算取值中直接采用且有截点前收件的交易所报价",
            "observed": official, "denominator": len(rows), "rows": rows,
            "notes": [f"本项核对模型选用的基准日线末档。"
                      f"各来源合计有截点前到件的实际入模末档 {archive} 项，"
                      f"另有 {same_value} 项在分开保存的存档中可见同日同值。"
                      "行情分片通常只留生成时刻。交易所原品种、分发商现货和连续期货各列口径。"],
        }
    regional = (tracks.get("global_satellites_panoramic") or {}).get("indices") or []
    for family, regions in (("jp_europe", {"jp", "eu"}), ("asia_other", {"tw", "kr", "in", "sa"})):
        coverage[family] = _input_basis([
            row for index in regional if index.get("region") in regions
            for row in (index.get("valuation_input_basis") or {}).values()
        ], "有来源与日期的地区指数估值输入")
    channels = (tracks.get("channel_scores_12") or {}).get("channels") or {}
    coverage["retail"] = _input_basis([
        rates[key]
        for channel, keys in (
            ("large_cds", ("cd_3y_top_pct", "cd_5y_big5_pct")),
            ("fx_deposits_wm", ("usd_retail_dep_pct",)),
        )
        if (rates := ((channels.get(channel) or {}).get("actuarial_metrics") or {}).get("rate_inputs"))
        for key in keys if key in rates
    ], "人民币与外币存款情景实际采用的利率中有来源与日期的观测")
    private = channels.get("private_funds_trust") or {}
    if private.get("sub_tracks"):
        coverage["private"] = {
            "label": "已取得可用产品级资料的渠道类别",
            "observed": sum(row.get("verified_products", 0) > 0 for row in private["sub_tracks"].values()),
            "denominator": len(private["sub_tracks"]),
            "notes": ["两类分别为私募证券基金与标品信托。项目未取得可核产品清单，产品覆盖分母待核。"],
        }
    coverage["portfolio"] = {
        "label": "已计入的金融压力因子",
        "observed": stress["observed_components"],
        "denominator": stress["total_components"],
        "notes": [f'至少 {stress["minimum_components"]} 因子有值才汇总压力分数。'
                  "已计入表示取得模型输入，观察日期可能仍待核。"],
    }
    return coverage


def _availability(panoramic, tracks, stress, allocation):
    satellites = tracks.get("global_satellites_panoramic") or {}
    regional = satellites.get("indices") or []
    benchmark_families = {"gold", "silver_pgm"}
    benchmarks = (tracks.get("commodities_panoramic") or {}).get("benchmarks") or []
    fixed_income = tracks.get("fixed_income_panoramic") or {}
    terms = fixed_income.get("layer4_cb_reit_repo") or {}
    channels = (tracks.get("channel_scores_12") or {}).get("channels") or {}
    return {
        "a_share": bool(panoramic.get("indices_12") or panoramic.get("sectors_31") or panoramic.get("a_share_stocks_76")),
        **{
            family: any((tracks.get(track) or {}).get(section) for section in ("indices", "sectors", "stocks"))
            for family, track in (("hk_stock", "hk_panoramic"), ("us_stock", "us_panoramic"))
        },
        "jp_europe": any(row.get("region") in {"jp", "eu"} for row in regional),
        "asia_other": any(row.get("region") in {"tw", "kr", "in", "sa"} for row in regional)
        or bool(satellites.get("saudi_benchmark")),
        "precious": any(row.get("complex") in benchmark_families for row in benchmarks),
        "commodities": any(row.get("complex") not in benchmark_families for row in benchmarks),
        "rates": bool((fixed_income.get("layer1_sovereign_curves") or {}).get("nodes")),
        "funds": bool((tracks.get("universe_counts") or {}).get("unique_etfs_evaluated")),
        "cb_reits": bool(terms.get("cb_benchmark") or terms.get("c_reits")),
        "retail": any(channels.get(key) for key in ("large_cds", "fx_deposits_wm", "funds_wm", "savings_insurance", "tax_advantaged_accounts")),
        "private": (channels.get("private_funds_trust") or {}).get("score_available") is True,
        "portfolio": stress["fsci_score_0_100"] is not None or bool(allocation),
    }


def build_method_cards(
    edition: str | None, *, panoramic: dict[str, Any], tracks: dict[str, Any], market_state: dict[str, Any],
    stress: dict[str, Any], allocation: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    coverage = _coverage_data(panoramic, tracks, market_state, stress)
    available = _availability(panoramic, tracks, stress, allocation)
    captured = {}
    cards = []
    for family, name, module, inputs, target, baseline, limits in _METHODS:
        files, signature = _file_signatures(module, captured)
        cards.append({
            "family": family, "name": name, "implementation": module, "edition": edition,
            "inputs": inputs, "target": target, "baseline": baseline, "limits": limits,
            "result_available": available[family], "factor_coverage": coverage.get(family),
            "method_source_sha256": signature, "method_files_sha256": files,
            "independent_validation": "see_target_specific_scores",
        })
    return cards
