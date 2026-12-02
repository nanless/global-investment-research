"""Versioned gold entry criteria used by edition validation and reader explanations."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class GoldEntryRules:
    version: str
    vix_recovery_ceiling: int | None
    real_yield_limit: Decimal = Decimal("2.72")
    spread_limit_bp: int = 55
    vix_limit: int = 30
    vix_drawdown_pct: int = 10

    def vix_passes(self, value, ten_close_peak) -> bool:
        value = Decimal(str(value))
        peak = Decimal(str(ten_close_peak)) if ten_close_peak is not None else None
        below_ceiling = self.vix_recovery_ceiling is None or value < self.vix_recovery_ceiling
        return value < self.vix_limit or (
            below_ceiling and peak is not None and peak > 0 and value * 100 <= peak * (100 - self.vix_drawdown_pct)
        )

    def gate_results(self, real_yield, spread_bp, effr_current, vix_passed, breakout):
        return (
            Decimal(str(real_yield)) <= self.real_yield_limit,
            effr_current and spread_bp <= self.spread_limit_bp,
            vix_passed,
            breakout,
        )

    def descriptions(self) -> tuple[str, ...]:
        recovery = f"较最近十个已核实的日收盘峰值回落至少 {self.vix_drawdown_pct}%"
        if self.vix_recovery_ceiling is not None:
            recovery = f"读数低于 {self.vix_recovery_ceiling} 且" + recovery
        return (
            f"美国十年期实际利率官方读数不高于 {self.real_yield_limit}%。",
            f"两年期美债收益率减去已核实的有效联邦基金利率，不超过 {self.spread_limit_bp} 个基点。利率发布延迟时此关暂不通过。",
            f"恐慌指数低于 {self.vix_limit}，或{recovery}。",
            "同一数据源中，目标交易日已完成的纽约日收盘价高于前一个有效交易日的最高价。",
        )


LEGACY_RULES = GoldEntryRules("历史规则", None)
VIX_CAP_EDITION = "2026-12-01_0730"
CURRENT_RULES = GoldEntryRules(VIX_CAP_EDITION, 35)


def rules_for_edition(edition_id: str) -> GoldEntryRules:
    return CURRENT_RULES if edition_id >= VIX_CAP_EDITION else LEGACY_RULES
