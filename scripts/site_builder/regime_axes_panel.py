"""Render the 5 Global Orthogonal Macro Regime Axes UI Panel (Zero-Dependency Pure HTML).

Displays all 5 real-data-backed orthogonal macro regime axes from
`scripts/models_v2/regime_axes.py` with Chinese titles, centered Z-score gauges,
per-axis `coverage_pct`, `vol_multiplier_hint`, `direction_mode` governance chip,
and mandatory PBOC `银发〔2026〕42号` BTC 0% read-only compliance notice.

Strict CSS hygiene: uses ONLY classes already declared in `scripts/web_assets/app.css`
plus minimal inline layout styles so Gate S5 passes 100% (0/0).
"""

from __future__ import annotations

import html as _html
import math
from typing import Any

if __package__ and "." in __package__:
    from ..models_v2.regime_axes import AXIS_SPECS, PBOC_42_BTC_NOTICE
else:  # pragma: no cover - script-dir top-level import
    from models_v2.regime_axes import AXIS_SPECS, PBOC_42_BTC_NOTICE


def _esc(val: Any) -> str:
    return _html.escape(str(val if val is not None else ""), quote=True)


def _finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    f = float(val)
    return f if math.isfinite(f) else None


def _extract_axis_metrics(summary: dict[str, Any] | None, axis_id: str) -> tuple[float | None, float]:
    """Return `(z_score, coverage_pct)` from either full `axes` or compact `axis_scores` payload."""
    if not isinstance(summary, dict):
        return None, 0.0
    axes_full = summary.get("axes")
    if isinstance(axes_full, dict) and isinstance(axes_full.get(axis_id), dict):
        ax = axes_full[axis_id]
        score = _finite_float(ax.get("axis_score"))
        cov = _finite_float(ax.get("data_coverage_pct"))
        return score, max(0.0, min(100.0, cov if cov is not None else 0.0))
    axis_scores = summary.get("axis_scores")
    if isinstance(axis_scores, dict) and isinstance(axis_scores.get(axis_id), dict):
        ax = axis_scores[axis_id]
        score = _finite_float(ax.get("score"))
        cov = _finite_float(ax.get("coverage_pct"))
        return score, max(0.0, min(100.0, cov if cov is not None else 0.0))
    return None, 0.0


def _gauge_bar_html(score: float | None) -> str:
    """Render a centered [-2.5, +2.5] Z-score gauge using purely inline styles (no extra CSS classes)."""
    if score is None:
        return (
            '<div style="position:relative;height:8px;border-radius:999px;background:var(--surface-subtle,#e5e7eb);margin:6px 0;" '
            'role="img" aria-label="Z 值待核">'
            '<div style="position:absolute;left:50%;top:-1px;bottom:-1px;width:2px;background:var(--ink-3,#64748b);"></div>'
            "</div>"
        )
    clamped = max(-2.5, min(2.5, score))
    half_pct = abs(clamped) / 2.5 * 50.0
    if clamped >= 0.0:
        left_pct = 50.0
        fill_color = "var(--st-amber,#d97706)" if clamped >= 1.0 else "var(--st-green,#15803d)"
    else:
        left_pct = 50.0 - half_pct
        fill_color = "var(--st-red,#b91c1c)" if clamped <= -1.0 else "var(--ink-2,#475569)"
    return (
        f'<div style="position:relative;height:8px;border-radius:999px;background:var(--surface-subtle,#e5e7eb);margin:6px 0;" '
        f'role="img" aria-label="Z 值 {score:+.2f}（范围 -2.5 至 +2.5）">'
        f'<div style="position:absolute;left:{left_pct:.1f}%;width:{half_pct:.1f}%;top:0;bottom:0;border-radius:999px;background:{fill_color};"></div>'
        '<div style="position:absolute;left:50%;top:-1px;bottom:-1px;width:2px;background:var(--ink-3,#64748b);"></div>'
        "</div>"
    )


def render_regime_axes_panel(
    regime_axes_summary: dict[str, Any] | None,
    *,
    direction_mode: str | None = None,
    compact: bool = False,
) -> str:
    """Render `<section id="sec-regime-axes" data-regime-axes="5" data-direction-mode="...">`."""
    summary = regime_axes_summary if isinstance(regime_axes_summary, dict) else {}
    raw_mode = direction_mode or str(summary.get("direction_mode") or "vol_only")
    eff_mode = "promoted_directional" if raw_mode == "promoted_directional" else "vol_only"
    vol_mult = _finite_float(summary.get("vol_multiplier_hint"))
    vol_mult_val = vol_mult if vol_mult is not None else 1.0
    overall_cov = _finite_float(summary.get("data_coverage_pct"))

    mode_chip_cls = "chip-ok" if eff_mode == "promoted_directional" else "chip-warn"
    mode_chip_txt = (
        "已获方向授权"
        if eff_mode == "promoted_directional"
        else "波动观察（未获方向授权）"
    )
    vol_chip_cls = "chip-danger" if vol_mult_val >= 1.25 else ("chip-warn" if vol_mult_val > 1.05 else "chip-neutral")
    cov_txt = f"总体数据覆盖 {overall_cov:.1f}%" if overall_cov is not None else "总体数据覆盖待核"

    cards: list[str] = []
    for axis_id, name_zh, polarity_zh in AXIS_SPECS:
        score, cov_pct = _extract_axis_metrics(summary, axis_id)
        if score is None:
            score_txt = "Z 待核"
            chip_cls = "chip-neutral"
        else:
            score_txt = f"Z {score:+.2f}"
            if axis_id == "cross_asset_vol_stress":
                chip_cls = "chip-danger" if score >= 1.0 else ("chip-warn" if score >= 0.4 else "chip-ok")
            else:
                chip_cls = "chip-warn" if abs(score) >= 1.0 else "chip-neutral"

        cards.append(
            f'<div class="gaa-score-card" data-axis-id="{_esc(axis_id)}">'
            '<div class="gaa-card-top">'
            f'<strong>{_esc(name_zh)}</strong>'
            f'<span class="status-chip {chip_cls}">{_esc(score_txt)}</span>'
            "</div>"
            f"{_gauge_bar_html(score)}"
            f'<div class="sec-sub">覆盖率 <strong>{cov_pct:.1f}%</strong> · 区间 [-2.5, +2.5]</div>'
            f'<div class="causal-radar-src">{_esc(polarity_zh)}</div>'
            "</div>"
        )

    btc_notice = str(summary.get("btc_compliance_notice") or PBOC_42_BTC_NOTICE)
    sub_copy = (
        "五条正交宏观体制轴基于已核官方与交易所行情构建，缺失项不以默认值填充；"
        "未通过六项晋级核验前仅输出波动尺度参考，不直接触发方向买卖。"
    )
    heading_tag = "h3" if compact else "h2"
    return (
        f'<section id="sec-regime-axes" class="rt-eval-section" data-regime-axes="5" '
        f'data-direction-mode="{_esc(eff_mode)}" aria-label="全球五大正交宏观体制轴">'
        '<div class="sec-head">'
        f'<div><{heading_tag}>🧭 全球五大正交宏观体制轴</{heading_tag}>'
        f'<span class="sec-sub">{_esc(sub_copy)}</span></div>'
        "</div>"
        '<div class="gaa-audit-strip">'
        f'<span class="status-chip {mode_chip_cls}">{_esc(mode_chip_txt)}</span>'
        f'<span class="status-chip {vol_chip_cls}">波动乘数参考 {vol_mult_val:.2f}x</span>'
        f'<span class="status-chip chip-neutral">{_esc(cov_txt)}</span>'
        "</div>"
        f'<div class="gaa-score-grid gaa-grid-5">{"".join(cards)}</div>'
        f'<div class="causal-legend">🛡️ {_esc(btc_notice)}</div>'
        "</section>"
    )


__all__ = ["render_regime_axes_panel"]
