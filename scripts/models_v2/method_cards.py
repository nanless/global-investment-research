"""Publication notes for the model families actually used by the static evaluation panel."""

from __future__ import annotations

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
     "比较同期限纯价格预测及零漂移波动基准。", "持仓、库存或现货与期货截点不一致会影响溢价与方向解释。"),
    ("commodities", "能源、工业金属与农产品", "commodity_valuation",
     "期货价格、期限结构和可取得的库存及仓位", "结合波动与供需状态形成 5、20 日区间。",
     "与同期纯价格模型和零漂移基准比较。", "换月、交割品和不同交易所单位会影响可比性。"),
    ("rates", "中美国债、信用、现金与外汇", "fixed_income_valuation",
     "期限利率、信用利差、汇率和回购数据", "估算曲线、基点变化、久期和锁汇情景。",
     "利率和利差与维持原值的基准比较，收益率单位为百分点，变化按基点计。", "现金流结构、凸性、远期实际买卖价和交易日影响可执行收益。"),
    ("funds", "境内基金、QDII、港美 ETF、UCITS 与互认基金", "global_all_assets",
     "份额、市场收盘、单位净值、参考净值及申赎状态", "计算有共同估值时点的折溢价；代理估值单列。",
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
     "逐对对齐的行情、黄金约束和七个宏观压力因子", "计算同期相关性、收缩协方差下的风险贡献及压力水平。",
     "与零相关、等风险贡献及既定压力阈值比较。", "不足 20 个配对收益时相关性待核，七因子至少需要四项才计分。"),
)


def build_method_cards(edition: str, available: dict[str, bool]) -> list[dict[str, Any]]:
    return [
        {
            "family": family, "name": name, "implementation": module, "edition": edition,
            "inputs": inputs, "target": target, "baseline": baseline, "limits": limits,
            "result_available": bool(available.get(module)),
            "independent_validation": "see_target_specific_scores",
        }
        for family, name, module, inputs, target, baseline, limits in _METHODS
    ]
