#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pure-web HTML & vector SVG rendering engine for the Gold Cross-Century Research Report (1971–2030).
Reads:
  - master_snapshot.json (dedicated Master Report snapshot locked via <!-- MASTER_BASELINE {...} -->)
  - 黄金跨世纪周期与2026-2030终审研究报告.md
Provides cover HTML, body HTML, and 7 sequential 640px vector SVGs for scripts/build_site.py.

Usage:
  python3 build_report.py --check                        # verify MASTER_BASELINE & master_snapshot.json
  python3 build_report.py --check --snapshot <file.json> # check an alternate snapshot
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import re
import statistics
from datetime import date
from pathlib import Path
from typing import Any, Mapping

from build_daily import (
    HALO,
    darken_text_hex,
    esc,
    parse_markdown_to_html,
    sanitize_hex_color,
    svg_esc,
)

from chart_input import load_gold_json

OUT_DIR = Path(__file__).resolve().parent
BASE_NAME = "黄金跨世纪周期与2026-2030终审研究报告"
MD_PATH = OUT_DIR / f"{BASE_NAME}.md"
DEFAULT_MASTER_SNAPSHOT = OUT_DIR / "master_snapshot.json"

MASTER_BASELINE_RE = re.compile(r"<!--\s*MASTER_BASELINE\s*(\{.*?\})\s*-->", re.DOTALL)

# Legacy compatibility state — prefer passing MasterReportContext explicitly.
SNAP: dict = {}
REPORT_VERSION = "黄金跨世纪周期全景配置指南"
REPORT_TIMESTAMP = "2026年11月24日（周二）16:30"
REPORT_SHORT_DATE = "2026-11-24 16:30"


@dataclass(frozen=True)
class MasterReportContext:
    """Immutable rendering context for the Gold Cross-Century Master Report."""

    snap: Mapping[str, Any]
    report_version: str = "黄金跨世纪周期全景配置指南"
    report_timestamp: str = "2026年11月24日（周二）16:30"
    report_short_date: str = "2026-11-24 16:30"

    @classmethod
    def from_snapshot(
        cls,
        snap: Mapping[str, Any],
        *,
        report_version: str | None = None,
        report_timestamp: str | None = None,
        report_short_date: str | None = None,
    ) -> "MasterReportContext":
        return cls(
            snap=snap,
            report_version=(
                report_version
                if report_version is not None
                else str(snap.get("master_version", "黄金跨世纪周期全景配置指南"))
            ),
            report_timestamp=(
                report_timestamp
                if report_timestamp is not None
                else str(snap.get("as_of_bjt", "2026年11月24日（周二）16:30"))
            ),
            report_short_date=(
                report_short_date
                if report_short_date is not None
                else str(snap.get("as_of_short", "2026-11-24 16:30"))
            ),
        )


def _resolve_context(ctx: MasterReportContext | None = None) -> MasterReportContext:
    """Return an explicit context or fall back to legacy module-level bindings."""
    if ctx is not None:
        return ctx
    return MasterReportContext(
        snap=SNAP,
        report_version=REPORT_VERSION,
        report_timestamp=REPORT_TIMESTAMP,
        report_short_date=REPORT_SHORT_DATE,
    )


def parse_master_baseline(md_text: str) -> dict:
    matches = MASTER_BASELINE_RE.findall(md_text)
    if len(matches) != 1:
        raise ValueError("Master Markdown requires exactly one MASTER_BASELINE lock")
    try:
        baseline = load_gold_json(matches[0])
    except ValueError as exc:
        raise ValueError(f"Invalid JSON in <!-- MASTER_BASELINE ... -->: {exc}") from exc
    if baseline.get("snapshot") != DEFAULT_MASTER_SNAPSHOT.name or not baseline.get("as_of_short"):
        raise ValueError("MASTER_BASELINE requires snapshot='master_snapshot.json' and as_of_short")
    return baseline


def load_master_snapshot(
    md_text: str,
    snapshot_override: Path | None = None,
    allow_drift: bool = False,
) -> tuple[dict, Path]:
    """Load dedicated master_snapshot.json and enforce MASTER_BASELINE timestamp lock."""
    baseline = parse_master_baseline(md_text)
    snap_path = snapshot_override or DEFAULT_MASTER_SNAPSHOT

    if not snap_path.exists():
        raise FileNotFoundError(f"Master Report snapshot missing: {snap_path}")
    snap = load_gold_json(snap_path.read_text(encoding="utf-8"))

    if not isinstance(snap, dict):
        raise ValueError(f"{snap_path.name} must contain a JSON object")
    lock_ts = baseline.get("as_of_short")
    snap_ts = snap.get("as_of_short")
    if not snap_ts:
        raise ValueError(f"{snap_path.name} is missing as_of_short")
    if lock_ts != snap_ts and not allow_drift:
        raise RuntimeError(
            f"MASTER_BASELINE drift detected! Master MD locks as_of_short='{lock_ts}', "
            f"but {snap_path.name} has as_of_short='{snap_ts}'. "
            f"Sync Master Report prose, MASTER_BASELINE, and {snap_path.name} before publishing."
        )
    return snap, snap_path


def _as_of_meta(ctx: MasterReportContext | None = None) -> tuple[str, int, int, int, str, str, bool, str]:
    """Return (as_short, yr, mo, dy, mmdd, cn_date, is_am, time_word) dynamically from context."""
    snap = _resolve_context(ctx).snap
    as_short = str(snap.get("as_of_short", "2026-11-24 16:30"))
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:\s+(\d{2}):(\d{2}))?", as_short.strip())
    if m:
        yr, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hr = int(m.group(4)) if m.group(4) is not None else 7
        mmdd = f"{mo:02d}/{dy:02d}"
        cn_date = f"{yr} 年 {mo} 月 {dy} 日"
        is_am = hr < 12
    else:
        yr, mo, dy, mmdd, cn_date, is_am = 2026, 11, 24, "11/24", "2026 年 11 月 24 日", False
    time_word = f"{mmdd}基线"
    return as_short, yr, mo, dy, mmdd, cn_date, is_am, time_word


def _ny_close_date(ctx: MasterReportContext | None = None) -> date | None:
    """A report can be reviewed days after the last completed New York session."""
    snap = _resolve_context(ctx).snap
    try:
        return date.fromisoformat(str(snap.get("spot_gold_ny_close_date")))
    except ValueError:
        return None


def _ny_close_label(ctx: MasterReportContext | None = None) -> str:
    day = _ny_close_date(ctx)
    return f"{day:%m/%d} 纽约日收" if day else "纽约日收"


def _tier_dot_color(snap: Mapping[str, Any]) -> tuple[str, str]:
    """Return (hex_color, css_class) from explicit tier_code first, falling back to tier_label."""
    code = str(snap.get("tier_code", "")).strip().upper()
    if code == "TIER 0":
        return "#dc2626", "dot-red"
    if code == "TIER 1":
        return "#d97706", "dot-amber"
    if code in ("TIER 2", "TIER 3"):
        return "#16a34a", "dot-green"
    lbl = str(snap.get("tier_label", "")) + " " + str(snap.get("tier_status_sub", ""))
    if "红灯" in lbl:
        return "#dc2626", "dot-red"
    if "满格" in lbl or "绿灯" in lbl:
        return "#16a34a", "dot-green"
    if "黄灯" in lbl:
        return "#d97706", "dot-amber"
    return "#dc2626", "dot-red"


# ==============================================================================
# 1. SEVEN BIG-FONT, ZERO-COLLISION (640px, >=10.0px PRINT-SAFE) VECTOR SVGs
# ==============================================================================

def _pending_chart(fig_num: int, topic: str) -> str:
    title = esc(f"图 {fig_num}：{topic}待核")
    return (f'<div class="chart-box"><div class="chart-title">{title}</div>'
            f'<svg viewBox="0 0 640 72" role="img" aria-label="{title}" xmlns="http://www.w3.org/2000/svg">'
            '<rect x="0" y="0" width="640" height="72" rx="6" fill="#ffffff"/>'
            '<text x="22" y="42" font-size="13" fill="#475569">本期资料不足，暂不绘制。</text></svg></div>')


def svg_chart_real_vs_nominal(fig_num: int = 1, *, ctx: MasterReportContext | None = None) -> str:
    """Nominal vs Constant CPI-Adjusted Real Gold Price (1971–Present)."""
    resolved = _resolve_context(ctx)
    snap = resolved.snap
    spot = int(snap["spot_gold_ny_close_rounded"])
    if not snap.get("cpi_u_index") or not snap.get("cpi_1980_anchor_usd"):
        return _pending_chart(fig_num, "购买力基准")
    cpi_u = float(snap["cpi_u_index"])
    # Rebase the archived, rounded real-price series as a single series.
    # 337.511 is the historical CPI base of that table, never a live fallback.
    def rebase(original: float) -> int:
        return round(original * cpi_u / 337.511)
    anchor_1980 = float(snap["cpi_1980_anchor_usd"])
    anchor_1980_r = round(anchor_1980)
    dev_1980 = ((spot - anchor_1980) / anchor_1980) * 100.0
    close_day = _ny_close_date(resolved)
    ny_label = _ny_close_label(resolved)
    cur_lbl = f"{close_day:%m/%d}" if close_day else "纽约日收"
    end_date = f"{close_day:%Y.%m.%d}" if close_day else "最近纽约日收"
    pts = [
        ("1971", 66, 35, rebase(290)),
        ("1980", 142, 850, anchor_1980_r),
        ("1999", 216, 253, rebase(512)),
        ("2011", 290, 1920, rebase(2856)),
        ("2015", 362, 1046, rebase(1493)),
        ("2020", 434, 2075, rebase(2694)),
        ("2026.01", 514, 5596, rebase(5807)),
        (cur_lbl, 596, spot, spot),
    ]

    y_cap = max(6200.0, float(spot) * 1.08)

    def y_coord(val: float) -> float:
        return round(248.0 - (val / y_cap) * 204.0, 1)

    nom_poly = " ".join(f"{x},{y_coord(n)}" for _, x, n, _ in pts)
    real_poly = " ".join(f"{x},{y_coord(r)}" for _, x, _, r in pts)
    y_1980 = y_coord(anchor_1980)
    y_spot = y_coord(spot)

    step = 1500 if y_cap <= 6500 else 2000
    grid_lines = ""
    for val in range(0, int(y_cap) + 1, step):
        y = y_coord(val)
        grid_lines += f'<line x1="56" y1="{y}" x2="622" y2="{y}" stroke="#e2e8f0" stroke-width="0.9"/>'
        grid_lines += f'<text x="50" y="{y+4}" text-anchor="end" font-size="10.8" fill="#475569">${val:,}</text>'

    dots = ""
    for lbl, x, n, r in pts:
        yn, yrv = y_coord(n), y_coord(r)
        dots += f'<text x="{x}" y="268" text-anchor="middle" font-size="10.6" fill="#334155" font-weight="700">{svg_esc(lbl)}</text>'
        dots += f'<circle cx="{x}" cy="{yrv}" r="4.2" fill="#1e3a8a" stroke="#ffffff" stroke-width="1.2"/>'
        dots += f'<circle cx="{x}" cy="{yn}" r="3.4" fill="#d97706"/>'

    if y_spot > 195.0:
        box_y = round(y_spot - 50.0, 1)
        stem_y1, stem_y2 = round(y_spot - 14.0, 1), round(y_spot - 5.0, 1)
    else:
        box_y = round(y_spot + 14.0, 1)
        stem_y1, stem_y2 = round(y_spot + 5.0, 1), round(y_spot + 14.0, 1)

    y_lbl_1999 = round(min(256.0, max(y_coord(rebase(512)) + 16.0, y_coord(253) + 15.0)), 1)
    y_lbl_2015 = round(min(256.0, max(y_coord(rebase(1493)) + 16.0, y_coord(1046) + 15.5)), 1)

    direction = "高" if dev_1980 >= 0 else "低"
    chart_title = esc(f"图 {fig_num}：按相同购买力折算，{ny_label}比 1980 年高点{direction} {abs(dev_1980):.1f}%")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">1971–{end_date} 历史标价（橙虚线）vs 折合今日购买力的真实金价（深蓝线 · 美元/盎司 · 非等距关键年份）</div>
      <svg viewBox="0 0 640 288" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="288" fill="#ffffff" rx="6"/>
        {grid_lines}
        <line x1="56" y1="{y_1980}" x2="622" y2="{y_1980}" stroke="#b91c1c" stroke-width="1.6" stroke-dasharray="6,4"/>
        <rect x="198" y="{round(y_1980-21,1)}" width="246" height="17" fill="#fef2f2" rx="3"/>
        <text x="321" y="{round(y_1980-9,1)}" text-anchor="middle" font-size="10.6" fill="#b91c1c" font-weight="700">1980 年历史大顶等值购买力：${anchor_1980_r:,}</text>
        <polyline fill="none" stroke="#1e3a8a" stroke-width="2.6" points="{real_poly}"/>
        <polyline fill="none" stroke="#d97706" stroke-width="2.0" stroke-dasharray="4,3" points="{nom_poly}"/>
        {dots}
        <text x="142" y="{round(y_coord(anchor_1980_r)-9,1)}" text-anchor="middle" font-size="10.8" fill="#1e3a8a" font-weight="700" {HALO}>${anchor_1980_r:,}</text>
        <text x="216" y="{y_lbl_1999}" text-anchor="middle" font-size="10.2" fill="#1e3a8a" font-weight="700" {HALO}>${rebase(512):,}</text>
        <text x="290" y="{round(y_coord(rebase(2856))-9,1)}" text-anchor="middle" font-size="10.6" fill="#1e3a8a" font-weight="600" {HALO}>${rebase(2856):,}</text>
        <text x="362" y="{y_lbl_2015}" text-anchor="middle" font-size="10.2" fill="#1e3a8a" font-weight="700" {HALO}>${rebase(1493):,}</text>
        <text x="506" y="{round(y_coord(rebase(5807))-9,1)}" text-anchor="end" font-size="11" fill="#1e3a8a" font-weight="800" {HALO}>2026年1月真实顶 ${rebase(5807):,}</text>
        <line x1="596" y1="{stem_y1}" x2="596" y2="{stem_y2}" stroke="#d97706" stroke-width="1.3"/>
        <rect x="482" y="{box_y}" width="138" height="36" fill="#fffbeb" stroke="#f59e0b" stroke-width="1.1" rx="4"/>
        <text x="551" y="{round(box_y+14,1)}" text-anchor="middle" font-size="10.8" fill="#92400e" font-weight="800">{ny_label} ${spot:,}</text>
        <text x="551" y="{round(box_y+30,1)}" text-anchor="middle" font-size="10.2" fill="#92400e">{f'较 1980 年 {dev_1980:+.1f}%'}</text>
        <line x1="58" y1="12" x2="76" y2="12" stroke="#1e3a8a" stroke-width="2.6"/>
        <text x="82" y="16" font-size="10.8" fill="#1e293b" font-weight="700">真实购买力金价（按今日物价折算）</text>
        <line x1="292" y1="12" x2="312" y2="12" stroke="#d97706" stroke-width="2.2" stroke-dasharray="4,2.5"/>
        <text x="318" y="16" font-size="10.8" fill="#1e293b" font-weight="700">当年名义标价（虚线）</text>
      </svg>
      <div class="chart-note">数据来源：美国劳工部物价指数（CPI-U={cpi_u:.3f}）及国际现货金。原刊历史实值取整后以物价指数 337.511 为基期等比换算，1980 年锚点另据本期物价核算。横轴间隔不同。1980 年高点只用于比较购买力，不能据此判断短期底价。</div>
    </div>
    '''


def svg_chart_2026_bear_and_vacuum(fig_num: int = 2, *, ctx: MasterReportContext | None = None) -> str:
    """Monthly Candles (dynamic rollover-safe candles + clean zero-occlusion labels)."""
    resolved = _resolve_context(ctx)
    snap = resolved.snap
    spot = int(snap["spot_gold_ny_close_rounded"])
    peak_26 = float(snap["spot_gold_2026_peak_usd"])
    dd_pct = ((spot - peak_26) / peak_26) * 100.0
    close_day = _ny_close_date(resolved)
    ny_label = _ny_close_label(resolved)
    _, yr, mo, *_ = _as_of_meta(resolved)
    if close_day:
        yr, mo = close_day.year, close_day.month

    snap_candles = snap.get("monthly_candles")
    if isinstance(snap_candles, list) and snap_candles:
        months = [
            (str(c["label"]), float(c["o"]), float(c["h"]), float(c["l"]), float(c["c"]))
            for c in snap_candles[-12:]
        ]
        mo_span_lbl = f"{months[0][0].rstrip('*')}–{months[-1][0].rstrip('*')}"
        live_mo_lbl = months[-1][0].rstrip("*")
    else:
        return _pending_chart(fig_num, "月线")
    if close_day and months[-1][0].rstrip("*") not in {f"{mo}月", f"{yr%100:02d}.{mo:02d}", f"{yr}.{mo:02d}"}:
        return _pending_chart(fig_num, "月线日期")
    if any(not (0 < low <= min(o, c) <= max(o, c) <= high) for _, o, high, low, c in months):
        return _pending_chart(fig_num, "月线价格")
    if abs(months[-1][4] - spot) > 0.5:
        return _pending_chart(fig_num, "月线收盘")
    if n_before_year := max(0, len(months) - mo):
        mo_span_lbl = f"{yr-1} 年 {13-n_before_year} 月至 {yr} 年 {mo} 月"
    else:
        mo_span_lbl = f"{yr} 年 {mo_span_lbl}"

    all_hi = max(h for _, _, h, _, _ in months)
    all_lo = min(l for _, _, _, l, _ in months)
    y_min_val = min(3000.0, float(int(all_lo // 500) * 500))
    y_max_val = max(5800.0, float(((int(all_hi) // 500) + 1) * 500))
    y_span = max(y_max_val - y_min_val, 500.0)

    def y_p(val: float) -> float:
        return round(266.0 - ((val - y_min_val) / y_span) * 234.0, 1)

    grid = ""
    for val in range(int(y_min_val), int(y_max_val) + 1, 500):
        y = y_p(val)
        if 24.0 <= y <= 270.0:
            grid += f'<line x1="54" y1="{y}" x2="624" y2="{y}" stroke="#e2e8f0" stroke-width="0.8"/>'
            grid += f'<text x="48" y="{y+4}" text-anchor="end" font-size="10.8" fill="#475569">${val:,}</text>'

    if not snap.get("etf_2y_avg_cost_usd"):
        return _pending_chart(fig_num, "基金成本")
    etf_cost = int(round(float(snap["etf_2y_avg_cost_usd"])))
    y_trap_top = y_p(4873)
    y_trap_bot = y_p(4135)
    y_vac_top = y_p(3880)
    y_vac_bot = y_p(3467)
    y_base_bot = y_p(3121)
    y_etf_be = y_p(etf_cost)
    y_spot = y_p(spot)
    last_l = int(round(months[-1][3]))
    last_col = "#c2410c" if months[-1][4] >= months[-1][1] else "#0f766e"
    box_y = round(max(36.0, min(240.0, y_p(last_l) - 22.0)), 1)

    candles = ""
    n_mo = len(months)
    step_x = 51 if n_mo <= 11 else 46
    start_x = 80 if n_mo <= 11 else 74
    last_x = start_x + (n_mo - 1) * step_x
    for idx, (m, o, h, l, c) in enumerate(months):
        x = start_x + idx * step_x
        yh, yl = y_p(h), y_p(l)
        yo, yc = y_p(o), y_p(c)
        color = "#c2410c" if c >= o else "#0f766e"
        top = min(yo, yc)
        bot = max(yo, yc)
        box_h = max(bot - top, 3.0)
        candles += f'<line x1="{x}" y1="{yh}" x2="{x}" y2="{yl}" stroke="{color}" stroke-width="1.8"/>'
        candles += f'<rect x="{x-9}" y="{top}" width="18" height="{box_h}" fill="{color}" opacity="0.92" rx="1.5"/>'
        candles += f'<text x="{x}" y="286" text-anchor="middle" font-size="10.4" fill="#334155" font-weight="600">{svg_esc(m)}</text>'

    chart_title = esc(f"图 {fig_num}：相对 2026 年高点 ${peak_26:,.0f} 变动 {dd_pct:+.1f}%，色带标记历史观察区间")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">{svg_esc(mo_span_lbl)}国际现货金月度走势（{ny_label} ${spot:,}）｜ 红涨 / 绿跌</div>
      <svg viewBox="0 0 640 302" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="302" fill="#ffffff" rx="6"/>
        <rect x="54" y="{y_trap_top}" width="570" height="{round(y_trap_bot - y_trap_top,1)}" fill="#fee2e2" opacity="0.45"/>
        <rect x="54" y="{y_vac_top}" width="570" height="{round(y_vac_bot - y_vac_top,1)}" fill="#fef3c7" opacity="0.48"/>
        <rect x="54" y="{y_vac_bot}" width="570" height="{round(y_base_bot - y_vac_bot,1)}" fill="#dcfce7" opacity="0.52"/>
        {grid}
        <text x="618" y="{round(y_trap_top-5,1)}" text-anchor="end" font-size="10.4" fill="#991b1b" font-weight="700">原刊高位区间（$4,135–$4,873）</text>
        <text x="60" y="{round(y_vac_top-4,1)}" font-size="10.4" fill="#92400e" font-weight="700" {HALO}>原刊中间区间（$3,467–$3,880）</text>
        <line x1="54" y1="{y_etf_be}" x2="624" y2="{y_etf_be}" stroke="#b91c1c" stroke-width="1.6" stroke-dasharray="6,3"/>
        <text x="60" y="{round(y_etf_be-5,1)}" font-size="10.4" fill="#991b1b" font-weight="700" {HALO}>原刊基金成本估计 ${etf_cost:,}</text>
        <text x="60" y="{round(y_base_bot-5,1)}" font-size="10.6" fill="#065f46" font-weight="800" {HALO}>2025 年历史成交区间 $3,121–$3,467，仍有跌破风险</text>
        {candles}
        <rect x="{last_x-200}" y="{box_y}" width="176" height="20" fill="#ffffff" stroke="{last_col}" stroke-width="1.1" rx="3"/>
        <text x="{last_x-112}" y="{round(box_y+14,1)}" text-anchor="middle" font-size="10.4" fill="{last_col}" font-weight="800">{ny_label} ${spot:,}</text>
        <line x1="{last_x-24}" y1="{round(box_y+10,1)}" x2="{last_x-12}" y2="{y_spot}" stroke="{last_col}" stroke-width="1.3"/>
      </svg>
      <div class="chart-note">数据来源：国际现货金月度行情与世界黄金协会（WGC）基金流向数据。{esc(live_mo_lbl)} 的最低价为 ${last_l:,}，带星号的月线暂以 {ny_label} 为终点。</div>
    </div>
    '''


def svg_chart_china_tax_channels(fig_num: int = 5, *, ctx: MasterReportContext | None = None) -> str:
    """Compare the worked example separately from undated historical samples."""
    snap = _resolve_context(ctx).snap
    ch = snap["rmb_channels"]
    base = float(ch["etf_base_rmb"])
    brand = int(ch["brand_store_rmb"])
    bank_bar = int(ch["bank_bar_rmb"])
    bank_craft = int(ch["bank_bar_plus_craft_rmb"])
    gap = brand - bank_craft
    try:
        day = date.fromisoformat(str(ch.get("as_of")))
        base_label = f"{day:%m/%d} 上金所日收"
        source = "金条和品牌金饰采用第三方汇编的样例价，未逐家向银行核实。"
    except ValueError:
        base_label = "国内原料参考价"
        source = "金条和品牌金饰沿用原刊样例，报价日期可能与原料参考价不同。"
    items = [
        (base_label, base, "原料基准", "#1e3a8a"),
        ("银行投资金条", bank_bar, "金条样例，按整元计", "#0f766e"),
        ("金条加工成首饰", bank_craft, f"假设工费 {bank_craft - bank_bar} 元/克", "#047857"),
        ("品牌金店首饰", brand, "门店挂牌样例", "#991b1b"),
    ]
    max_scale = max(1200, int((max(p for _, p, _, _ in items) + 299) // 300) * 300)
    x0 = 144

    def width(price: float) -> float:
        return round(price / max_scale * 270, 1)

    ticks = ""
    for price in range(0, max_scale + 1, 300 if max_scale <= 1500 else 500):
        x = x0 + width(price)
        ticks += f'<line x1="{x}" y1="29" x2="{x}" y2="158" stroke="#e2e8f0" stroke-width="0.8"/>'
        ticks += f'<text x="{x}" y="175" text-anchor="middle" font-size="10.2" fill="#475569">{price:,}元</text>'

    bars = ""
    for i, (name, price, note, color) in enumerate(items):
        y = 34 + i * 33
        w = width(price)
        price_label = f"{price:,.2f}" if i == 0 else f"{price:,}"
        bars += f'<text x="{x0-8}" y="{y+15}" text-anchor="end" font-size="10.6" fill="#1e293b" font-weight="700">{svg_esc(name)}</text>'
        bars += f'<rect x="{x0}" y="{y+2}" width="{w}" height="17" fill="{color}" rx="3" opacity="0.92"/>'
        bars += f'<text x="{x0+w+6:.1f}" y="{y+15}" font-size="10.6" fill="{color}" font-weight="700">{price_label} 元（{svg_esc(note)}）</text>'

    chart_title = esc(f"图 {fig_num}：品牌金饰与银行金条加工的样例价差为每克 {abs(gap):,} 元")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">上图列示原料基准与婚庆金饰测算，下方灰框单列早期样例。单位为元/克。</div>
      <svg viewBox="0 0 640 252" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="252" fill="#ffffff" rx="6"/>
        <text x="14" y="19" font-size="11.4" fill="#1e3a8a" font-weight="800">原料参考价与婚庆金饰样例</text>
        {ticks}
        {bars}
        <rect x="10" y="188" width="620" height="56" fill="#f1f5f9" rx="6"/>
        <text x="22" y="208" font-size="11.2" fill="#334155" font-weight="700">早期样例，不能与上图计算当日价差</text>
        <text x="22" y="231" font-size="11.0" fill="#475569">银行积存金 {int(ch['bank_accum_rmb']):,} 元　｜　水贝非会员零售金条 {int(ch['shuibei_nonmember_bar_rmb']):,} 元　｜　水贝含税零售首饰 {int(ch['shuibei_taxed_jewelry_rmb']):,} 元</text>
      </svg>
      <div class="chart-note">{source}按 50 克估算，品牌金饰与金条加工的价差约为 {abs(gap) * 50:,} 元，未计损耗、检测等费用。</div>
    </div>
    '''


def svg_chart_48h_crash_and_weekend(fig_num: int = 3, *, ctx: MasterReportContext | None = None) -> str:
    """Render the original Nov 18–24, 2026 historical price samples."""
    _ = ctx
    case_peak = 3690
    case_spot = 3635
    case_fair_usd = 3690
    case_fair_rmb = 791
    case_night_rmb = 786
    steps = [
        ("11/18", 68, 3850, "暴跌前\n高点", "above", 9, 3.5, "start"),
        ("11/19", 142, 3672, "金价\n走低", "below", -10, -1.0, "end"),
        ("11/20午", 216, 3517, "亚盘\n低点", "below", 0, 0, "middle"),
        ("11/20晚", 290, 3590, "欧盘\n弱反弹", "above", 0, 0, "middle"),
        ("11/21晨", 364, 3503, "当周\n低点", "below", 0, 0, "middle"),
        ("11/21收", 438, 3535, "周五\n终盘", "below", 0, 0, "middle"),
        ("11/24 00:30", 516, case_peak, "反弹\n高点", "above", 0, 0, "middle"),
        ("11/24 06:00", 594, case_spot, "纽约\n参考收盘", "below", 0, 0, "middle"),
    ]

    def y_w(val: float) -> float:
        return round(218.0 - ((val - 3460.0) / 440.0) * 172.0, 1)

    grid = ""
    for val in [3500, 3600, 3700, 3800, 3900]:
        y = y_w(val)
        grid += f'<line x1="54" y1="{y}" x2="624" y2="{y}" stroke="#e2e8f0" stroke-width="0.9"/>'
        grid += f'<text x="48" y="{y+4}" text-anchor="end" font-size="10.6" fill="#475569">${val:,}</text>'

    poly = " ".join(f"{x},{y_w(p)}" for _, x, p, *_ in steps)
    nodes = ""
    for idx, (tm, x, p, desc, pos, dx, dy, anc) in enumerate(steps):
        y = y_w(p)
        col = "#c2410c" if idx == 6 else ("#0f766e" if idx in (2, 4, 7) else "#1e3a5f")
        r = "5.0" if idx in (4, 6, 7) else "4.0"
        y_lbl = round((y - 10.0 if pos == "above" else y + 17.0) + dy, 1)
        x_lbl = round(x + dx, 1)
        nodes += f'<circle cx="{x}" cy="{y}" r="{r}" fill="{col}" stroke="#ffffff" stroke-width="1.3"/>'
        nodes += f'<text x="{x_lbl}" y="{y_lbl}" text-anchor="{anc}" font-size="10.8" fill="{col}" font-weight="800" {HALO}>${p:,}</text>'
        nodes += f'<text x="{x}" y="242" text-anchor="middle" font-size="10.2" fill="#0f172a" font-weight="700">{svg_esc(tm)}</text>'
        for li, dl in enumerate(desc.split("\n")):
            nodes += f'<text x="{x}" y="{257 + li*14}" text-anchor="middle" font-size="10.2" fill="#475569">{svg_esc(dl)}</text>'

    y_ceil = y_w(float(case_fair_usd))
    chart_title = esc(f"图 {fig_num}：11/21 下探 $3,503，11/24 凌晨反弹至 ${case_peak:,} 后回落")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">2026 年 11 月 18–24 日原刊样本（国际现货金 · 美元/盎司 · 北京时间）</div>
      <svg viewBox="0 0 640 286" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="286" fill="#ffffff" rx="6"/>
        <rect x="336" y="34" width="130" height="188" fill="#fef2f2" opacity="0.65" rx="4"/>
        <text x="401" y="48" text-anchor="middle" font-size="10.4" fill="#991b1b" font-weight="700">周五交易时段低位</text>
        <rect x="492" y="34" width="128" height="188" fill="#fffbeb" opacity="0.72" rx="4"/>
        <text x="556" y="48" text-anchor="middle" font-size="10.4" fill="#92400e" font-weight="700">11/24 冲顶后回落</text>
        {grid}
        <line x1="54" y1="{y_ceil}" x2="624" y2="{y_ceil}" stroke="#b91c1c" stroke-width="1.5" stroke-dasharray="5,3"/>
        <text x="328" y="{round(y_ceil-6,1)}" text-anchor="end" font-size="10.4" fill="#b91c1c" font-weight="700" {HALO}>原刊模型参考 ${case_fair_usd:,}</text>
        <polyline fill="none" stroke="#1e3a5f" stroke-width="2.5" points="{poly}"/>
        {nodes}
      </svg>
      <div class="chart-note">原刊 11/24 07:30 样本记录，00:30 参考价 ${case_peak:,}（折约 {case_fair_rmb} 元/克），06:00 参考收盘 ${case_spot:,}。国内 02:30 夜盘为 {case_night_rmb} 元/克，时点与纽约收盘不同。图中价格用于复盘，机构平仓和消息影响尚无可复算明细。</div>
    </div>
    '''


def _top_round_path(x: float, y: float, w: float, h: float, r: float = 6.0) -> str:
    return (
        f"M {x+r},{y} H {x+w-r} A {r},{r} 0 0 1 {x+w},{y+r} "
        f"V {y+h} H {x} V {y+r} A {r},{r} 0 0 1 {x+r},{y} Z"
    )


def svg_chart_mechanical_clock_and_switch(fig_num: int = 4, *, ctx: MasterReportContext | None = None) -> str:
    """Dynamic 2x2 Mechanical Calendar + Data-Driven 4-Step Traffic Light."""
    resolved = _resolve_context(ctx)
    snap = resolved.snap
    passed = int(snap.get("tier1_passed", 1))
    total = int(snap.get("tier1_total", 4))
    _, _, _, _, _, _, _, time_word = _as_of_meta(resolved)
    tier_sub = svg_esc(snap.get("tier_status_sub", f"{time_word}仅过 {passed}/{total} 关 · 红灯停，暂不新买"))
    dot_col, _ = _tier_dot_color(snap)

    cal_cards = snap.get("mechanical_calendar")
    gates = snap.get("tier1_gates")
    if not cal_cards or len(cal_cards) != 4 or not gates or len(gates) != 4:
        return _pending_chart(fig_num, "日历及四关")

    cal_svg = ""
    coords = [(14, 29), (328, 29), (14, 104), (328, 104)]
    for idx, c in enumerate(cal_cards[:4]):
        cx, cy = coords[idx]
        sw = "1.6" if idx == 3 else "1.3"
        c_bg = sanitize_hex_color(c.get("bg"), "#f8fafc")
        c_brd = sanitize_hex_color(c.get("brd"), "#cbd5e1")
        c_hdr = sanitize_hex_color(c.get("hdr"), "#334155")
        c_txt = sanitize_hex_color(c.get("txt"), "#1f2937")
        cal_svg += (
            f'<rect x="{cx}" y="{cy}" width="298" height="66" fill="{c_bg}" stroke="{c_brd}" stroke-width="{sw}" rx="6"/>'
            f'<path d="{_top_round_path(cx, cy, 298, 22, 6)}" fill="{c_hdr}"/>'
            f'<text x="{cx+10}" y="{cy+15}" font-size="10.8" fill="#ffffff" font-weight="700">{svg_esc(c.get("title",""))}</text>'
            f'<text x="{cx+10}" y="{cy+38}" font-size="10.5" fill="{c_txt}" font-weight="{"700" if idx==3 else "400"}">{svg_esc(c.get("line1",""))}</text>'
            f'<text x="{cx+10}" y="{cy+55}" font-size="10.5" fill="{c_txt}">{svg_esc(c.get("line2",""))}</text>'
        )

    gate_cards = ""
    for idx, g in enumerate(gates[:4]):
        ci = idx % 2
        ri = idx // 2
        x = 14 + ci * 312
        y = 216 + ri * 60
        ok = bool(g.get("passed", False))
        bg = "#f0fdf4" if ok else "#fef2f2"
        brd = "#15803d" if ok else "#dc2626"
        pill_bg = "#15803d" if ok else "#b91c1c"
        tcol = "#166534" if ok else "#991b1b"
        badge = "✓ 已过关" if ok else "✕ 未过关"
        detail = g.get("detail") or f'{g.get("reading", "")}（{g.get("threshold", "")}）'
        gate_cards += (
            f'<rect x="{x}" y="{y}" width="300" height="52" fill="{bg}" stroke="{brd}" stroke-width="1.2" rx="6"/>'
            f'<text x="{x+10}" y="{y+18}" font-size="11.0" fill="{tcol}" font-weight="800">{svg_esc(g.get("name",""))}</text>'
            f'<rect x="{x+234}" y="{y+6}" width="58" height="16" fill="{pill_bg}" rx="8"/>'
            f'<text x="{x+263}" y="{y+17.5}" text-anchor="middle" font-size="10.0" fill="#ffffff" font-weight="700">{badge}</text>'
            f'<text x="{x+10}" y="{y+38}" font-size="10.4" fill="#374151">{svg_esc(detail)}</text>'
        )

    chart_title = esc(f"图 {fig_num}：跨年事件日历与黄金四关读数")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">上图列出跨年事件，下图核对右侧动量仓的四项条件（当前满足 {passed}/{total} 项）</div>
      <svg viewBox="0 0 640 342" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="342" fill="#ffffff" rx="6"/>
        <text x="14" y="19" font-size="11.4" fill="#1e3a8a" font-weight="800">一、跨年事件与观察事项</text>
        {cal_svg}
        <polygon points="316,57 324,62 316,67" fill="#94a3b8"/>
        <polygon points="316,132 324,137 316,142" fill="#15803d"/>
        <line x1="14" y1="184" x2="626" y2="184" stroke="#cbd5e1" stroke-width="1"/>
        <circle cx="20" cy="201" r="5" fill="{dot_col}"/>
        <text x="31" y="205" font-size="11.4" fill="#1e3a8a" font-weight="800">二、右侧动量仓四关（{tier_sub}）</text>
        {gate_cards}
      </svg>
      <div class="chart-note">数据来源：标普道琼斯指数调权公告与主报告所列利率数据。只有四关齐过且动量预算大于零，首批才可使用右侧动量预算的 30%。左侧实物底仓另算。</div>
    </div>
    '''


def svg_chart_institutional_targets(fig_num: int = 7, *, ctx: MasterReportContext | None = None) -> str:
    """Global Audited Institutions — data-driven rows, separated * vs † legend symbols, dynamic collision avoidance."""
    resolved = _resolve_context(ctx)
    snap = resolved.snap
    spot = int(snap["spot_gold_ny_close_rounded"])
    _, _, _, _, _, cn_date, _, _ = _as_of_meta(resolved)
    ny_label = _ny_close_label(resolved)

    COL_MAP = {"pt": "#0f766e", "avg": "#b45309", "horizon": "#475569", "stale": "#475569"}
    banks = snap.get("institutional_targets")
    if not banks:
        return _pending_chart(fig_num, "机构预测样本")
    pt_vals = [int(b["base"]) for b in banks if b.get("kind") == "pt"]
    avg_vals = [int(b["base"]) for b in banks if b.get("kind") == "avg"]
    avg_vals.extend(int(b["annual_average_usd"]) for b in banks if "annual_average_usd" in b)
    if not pt_vals or not avg_vals:
        return _pending_chart(fig_num, "预测期限分类")
    ye_med = statistics.median(pt_vals)
    avg_med = statistics.median(avg_vals)

    all_vals = [spot, ye_med, avg_med] + [int(b["hi"]) for b in banks] + [int(b["lo"]) for b in banks]
    x_min_val = min(3000.0, float((min(all_vals) // 500) * 500))
    x_max_val = max(6200.0, float(((max(all_vals) // 500) + 1) * 500))
    x_span = max(x_max_val - x_min_val, 1000.0)

    def x_p(val: float) -> float:
        return round(176.0 + ((val - x_min_val) / x_span) * 438.0, 1)

    row_h = 26
    top_y = 42
    bot_y = top_y + len(banks) * row_h + 4
    vb_h = bot_y + 50

    grid = ""
    for val in range(int(x_min_val), int(x_max_val), 500):
        x = x_p(val)
        if 170.0 <= x <= 622.0:
            grid += f'<line x1="{x}" y1="36" x2="{x}" y2="{bot_y}" stroke="#e2e8f0" stroke-width="0.8"/>'
            grid += f'<text x="{x}" y="{bot_y+15}" text-anchor="middle" font-size="10.4" fill="#475569">${val:,}</text>'

    x_spot = x_p(spot)
    x_avg27 = x_p(avg_med)
    x_pt27 = x_p(ye_med)

    rows = ""
    for i, b in enumerate(banks):
        name = str(b["name"])
        lo, hi, base = int(b["lo"]), int(b["hi"]), int(b["base"])
        kind = str(b.get("kind", "pt"))
        col = COL_MAP.get(kind, "#0f766e")
        y = top_y + i * row_h
        x1, x2, xb = x_p(lo), x_p(hi), x_p(base)
        txt_fill = "#475569" if kind == "stale" else "#1e293b"
        dash = ' stroke-dasharray="4,2"' if kind == "stale" else ""
        if i % 2 == 0:
            rows += f'<rect x="10" y="{y-2}" width="620" height="{row_h}" fill="#f8fafc"/>'
        rows += f'<text x="168" y="{y+14}" text-anchor="end" font-size="10.3" fill="{txt_fill}" font-weight="600">{svg_esc(name)}</text>'
        rows += f'<line x1="{x1}" y1="{y+10}" x2="{x2}" y2="{y+10}" stroke="{col}" stroke-width="4.2" opacity="0.25" stroke-linecap="round"{dash}/>'
        if kind == "pt":
            rows += f'<circle cx="{xb}" cy="{y+10}" r="4.6" fill="{col}"/>'
        else:
            pts = f"{xb},{y+4.8} {xb+5.0},{y+10} {xb},{y+15.2} {xb-5.0},{y+10}"
            rows += f'<polygon points="{pts}" fill="{col}"/>'
        lbl_str = f"${base:,}†" if kind == "stale" else f"${base:,}"
        near_med_left = (0 < (x_avg27 - xb) < 42) or (0 < (x_pt27 - xb) < 42)
        if near_med_left or xb > 560:
            lx, anc = round(xb - 9.0, 1), "end"
        else:
            lx, anc = round(xb + 9.0, 1), "start"
        rows += (
            f'<text x="{lx}" y="{y+14}" text-anchor="{anc}" font-size="10.2" fill="{col}" font-weight="700" '
            f'paint-order="stroke" stroke="#ffffff" stroke-width="4" stroke-linejoin="round">{lbl_str}</text>'
        )

    extra_avgs = [
        f"{str(b['name']).split('（')[0]}全年均价 ${int(b['annual_average_usd']):,}"
        for b in banks
        if "annual_average_usd" in b
    ]
    extra_avg_note = (
        f"{'、'.join(extra_avgs)} 计入均价统计，主标记为年末点位。"
        if extra_avgs
        else ""
    )
    leg_y = bot_y + 23
    stagger_spot = (x_avg27 - x_spot < 145.0) or (abs(x_pt27 - x_spot) < 135.0)
    x_spot_lbl = round(max(60.0, min(580.0, x_spot)), 1)
    y_spot_lbl = 12 if stagger_spot else 24
    y_med_lbl = 28 if stagger_spot else 24
    ref_y1 = 36 if stagger_spot else 34
    chart_title = esc(f"图 {fig_num}：{len(pt_vals)} 家机构对 2027 年末金价预测的中位数为 ${ye_med:,.0f}")
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">2027 年末点位（青绿）、全年均价（琥珀）、其他期限及旧稿（灰色）· 美元/盎司</div>
      <svg viewBox="0 0 640 {vb_h}" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="{vb_h}" fill="#ffffff" rx="6"/>
        {grid}
        <line x1="{x_spot}" y1="{ref_y1}" x2="{x_spot}" y2="{bot_y}" stroke="#b91c1c" stroke-width="1.6" stroke-dasharray="5,3"/>
        <text x="{x_spot_lbl}" y="{y_spot_lbl}" text-anchor="middle" font-size="10.4" fill="#b91c1c" font-weight="800">{ny_label} ${spot:,}</text>
        <line x1="{x_avg27}" y1="{ref_y1}" x2="{x_avg27}" y2="{bot_y}" stroke="#b45309" stroke-width="1.4" stroke-dasharray="4,3"/>
        <text x="{round(x_avg27-6,1)}" y="{y_med_lbl}" text-anchor="end" font-size="10.2" fill="#b45309" font-weight="700">均价记录中位 ${avg_med:,.0f}</text>
        <line x1="{x_pt27}" y1="{ref_y1}" x2="{x_pt27}" y2="{bot_y}" stroke="#0f766e" stroke-width="1.5" stroke-dasharray="4,3"/>
        <text x="{round(x_pt27+6,1)}" y="{y_med_lbl}" text-anchor="start" font-size="10.2" fill="#0f766e" font-weight="700">年末中位 ${ye_med:,.0f}</text>
        {rows}
        <rect x="14" y="{leg_y}" width="612" height="20" fill="#f8fafc" stroke="#e2e8f0" stroke-width="0.9" rx="4"/>
        <text x="320" y="{leg_y+14}" text-anchor="middle" font-size="10.0" fill="#334155">● 年末目标：{len(pt_vals)} 条记录 ｜ ◆ 全年均价：{len(avg_vals)} 条记录 ｜ 灰色为其他期限或旧稿</text>
      </svg>
      <div class="chart-note">机构预测沿用 2026 年 11 月 24 日留存的记录。主报告于 {esc(cn_date)}复核，红线取 {ny_label}。{esc(extra_avg_note)}花旗的 6–12 个月目标和德银旧稿均未计入中位数。</div>
    </div>
    '''


def svg_chart_fx_and_cross_ratios(fig_num: int = 6, *, ctx: MasterReportContext | None = None) -> str:
    """FX Ledger (exact spot %, sorted/deduped FX, dynamic scale) + 50Y Cross-Asset Ratios (both +/- capped with // slashes)."""
    resolved = _resolve_context(ctx)
    snap = resolved.snap
    base_rmb = float(snap["rmb_channels"]["etf_base_rmb"])
    fx_now = float(snap["usd_cny_short"])
    fx_med = float(snap["bank_2027_fx_median"])
    spot_exact = float(snap.get("spot_gold_ny_close_usd", snap["spot_gold_ny_close_rounded"]))
    ye_med = float(snap["bank_2027_yearend_median_usd"])
    usd_up = ((ye_med - spot_exact) / spot_exact) * 100.0
    cr = snap.get("cross_ratios", {})
    _, _, _, _, mmdd, _, _, time_word = _as_of_meta(resolved)
    ny_label = _ny_close_label(resolved)
    brent_v = float(snap["brent_settle_usd"])
    wti_v = float(snap["wti_settle_usd"])
    silver_v = float(snap["spot_silver_usd"])
    spx_v = float(snap["spx_close"])

    raw_fx = [
        ("6.25（若人民币强升）", 6.25, "#c2410c", False),
        ("6.30（高盛/德银预期）", 6.30, "#d97706", False),
        (f"{fx_med:.2f}（大行中位预期）", fx_med, "#b45309", True),
        (f"{fx_now:.2f}（维持{time_word}汇率）", fx_now, "#1e3a8a", True),
        ("6.90（若人民币偏弱）", 6.90, "#0f766e", False),
    ]
    fx_cases = []
    for item in sorted(raw_fx, key=lambda t: t[1]):
        if fx_cases and abs(item[1] - fx_cases[-1][1]) < 0.02:
            if item[3]:
                fx_cases[-1] = item
        else:
            fx_cases.append(item)

    troy_oz_g = 31.1034768
    parity_base_rmb = (spot_exact * fx_now) / troy_oz_g

    x_lbl = 154.0
    x0 = 162.0
    max_rmb_val = max(parity_base_rmb, base_rmb, max((ye_med / troy_oz_g) * fx for _, fx, _, _ in fx_cases))
    max_rmb = max(1200.0, float(((int(max_rmb_val) + 199) // 200) * 200))
    bar_max_w = 296.0

    def rmb_w(v: float) -> float:
        return round((v / max_rmb) * bar_max_w, 1)

    x_base_rmb = round(x0 + rmb_w(parity_base_rmb), 1)
    top_bars = ""
    fx_drags = []
    for i, (lbl, fx, col, hi) in enumerate(fx_cases):
        rmb_val = (ye_med / troy_oz_g) * fx
        gain = ((rmb_val - parity_base_rmb) / parity_base_rmb) * 100.0
        if fx < fx_now:
            # Match the one-decimal returns visible in the bars and heading.
            fx_drags.append(round(usd_up, 1) - round(gain, 1))
        y = 38 + i * 29
        w = rmb_w(rmb_val)
        if hi:
            bg = "#fffbeb" if abs(fx - fx_med) < 0.01 else "#eff6ff"
            top_bars += f'<rect x="10" y="{y-3}" width="620" height="26" fill="{bg}" rx="3"/>'
        top_bars += f'<text x="{x_lbl}" y="{y+14}" text-anchor="end" font-size="10.6" fill="#1e293b" font-weight="{"800" if hi else "600"}">{svg_esc(lbl)}</text>'
        top_bars += f'<rect x="{x0}" y="{y+2}" width="{w}" height="16" fill="{col}" opacity="0.90" rx="3"/>'
        top_bars += f'<text x="{round(x0+w+7,1)}" y="{y+14}" font-size="10.6" fill="{darken_text_hex(col)}" font-weight="700">{rmb_val:,.0f} 元/克（{gain:+.1f}%）</text>'

    ratios = [
        (f"金 / WTI油（{cr['gold_wti_ratio']:.1f}倍）", ((cr["gold_wti_ratio"] / 16.2) - 1.0) * 100.0, "#b91c1c"),
        (f"金 / 铂金（{cr['gold_platinum_ratio']:.2f}倍）", ((cr["gold_platinum_ratio"] / 1.00) - 1.0) * 100.0, "#c2410c"),
        (f"金 / 布伦特油（{cr['gold_brent_ratio']:.1f}倍）", ((cr["gold_brent_ratio"] / 17.0) - 1.0) * 100.0, "#d97706"),
        (f"金 / 白银（{cr['gold_silver_ratio']:.1f}倍）", ((cr["gold_silver_ratio"] / 62.3) - 1.0) * 100.0, "#b45309"),
        (f"金 / 美股标普（{cr['gold_spx_ratio']:.3f}）", ((cr["gold_spx_ratio"] / 0.725) - 1.0) * 100.0, "#0f766e"),
    ]

    x_zero = 232.0
    px_per_100 = 117.5
    pos_cap = 200.0
    neg_cap = 58.0
    bot_grid = ""
    for tv in (-50, 0, 50, 100, 150, 200):
        tx = round(x_zero + (tv / 100.0) * px_per_100, 1)
        if tv != 0:
            bot_grid += f'<line x1="{tx}" y1="226" x2="{tx}" y2="376" stroke="#e2e8f0" stroke-width="0.8" stroke-dasharray="2,3"/>'
        lbl_t = "0%（中位）" if tv == 0 else f"{tv:+d}%"
        bot_grid += f'<text x="{tx}" y="393" text-anchor="middle" font-size="9.8" fill="{"#334155" if tv==0 else "#475569"}" font-weight="{"700" if tv==0 else "400"}">{lbl_t}</text>'

    bot_bars = f'{bot_grid}<line x1="{x_zero}" y1="226" x2="{x_zero}" y2="376" stroke="#334155" stroke-width="1.3"/>'
    for i, (lbl, dev, col) in enumerate(ratios):
        y = 232 + i * 29
        txt_col = darken_text_hex(col)
        bot_bars += f'<text x="{x_lbl}" y="{y+14}" text-anchor="end" font-size="10.6" fill="#1e293b" font-weight="600">{svg_esc(lbl)}</text>'
        if dev >= 0:
            capped = dev > pos_cap
            w = round((min(dev, pos_cap) / 100.0) * px_per_100, 1)
            bot_bars += f'<rect x="{x_zero}" y="{y+2}" width="{w}" height="16" fill="{col}" opacity="0.88" rx="3"/>'
            if capped:
                mx = round(x_zero + w - 14.0, 1)
                bot_bars += (
                    f'<line x1="{mx-4}" y1="{y+18}" x2="{mx+1}" y2="{y+2}" stroke="#ffffff" stroke-width="2.2"/>'
                    f'<line x1="{mx+1}" y1="{y+18}" x2="{mx+6}" y2="{y+2}" stroke="#ffffff" stroke-width="2.2"/>'
                )
            bot_bars += f'<text x="{round(x_zero+w+7,1)}" y="{y+14}" font-size="10.6" fill="{txt_col}" font-weight="700">+{dev:.0f}% 高于基准</text>'
        else:
            capped = abs(dev) > neg_cap
            w = round((min(abs(dev), neg_cap) / 100.0) * px_per_100, 1)
            bx = round(x_zero - w, 1)
            bot_bars += f'<rect x="{bx}" y="{y+2}" width="{w}" height="16" fill="{col}" opacity="0.90" rx="3"/>'
            if capped:
                mx = round(bx + 14.0, 1)
                bot_bars += (
                    f'<line x1="{mx-4}" y1="{y+18}" x2="{mx+1}" y2="{y+2}" stroke="#ffffff" stroke-width="2.2"/>'
                    f'<line x1="{mx+1}" y1="{y+18}" x2="{mx+6}" y2="{y+2}" stroke="#ffffff" stroke-width="2.2"/>'
                )
            bot_bars += f'<text x="{round(x_zero+8,1)}" y="{y+14}" font-size="10.6" fill="{txt_col}" font-weight="700">{dev:.0f}% 低于基准</text>'

    title = f"图 {fig_num}：假设国际金价为 ${ye_med:,.0f}"
    if fx_drags:
        drag = f"{min(fx_drags):.1f}"
        if len(fx_drags) > 1:
            drag += f"–{max(fx_drags):.1f}"
        title += f"，图中人民币升值情景下的折算回报比美元回报低约 {drag} 个百分点"
    else:
        title += "，不同汇率下人民币金价如何变化？"
    chart_title = esc(title)
    return f'''
    <div class="chart-box">
      <div class="chart-title">{chart_title}</div>
      <div class="chart-sub">上图用理论平价 {parity_base_rmb:.1f} 元/克计算涨跌幅，下图采用原刊比价基准，历史样本及频率待核。</div>
      <svg viewBox="0 0 640 406" width="100%" role="img" aria-label="{chart_title}" xmlns="http://www.w3.org/2000/svg">
        <rect x="0" y="0" width="640" height="406" fill="#ffffff" rx="6"/>
        <text x="14" y="20" font-size="11.2" fill="#1e3a8a" font-weight="800">一、国际金价为 ${ye_med:,.0f}（美元计价 {usd_up:+.1f}%）时的人民币金价和涨跌幅</text>
        {top_bars}
        <line x1="{x_base_rmb}" y1="32" x2="{x_base_rmb}" y2="182" stroke="#1e3a8a" stroke-width="1.3" stroke-dasharray="4,3"/>
        <text x="{x_base_rmb}" y="195" text-anchor="middle" font-size="10.2" fill="#1e3a8a" font-weight="700">同口径平价 {parity_base_rmb:.1f} 元</text>

        <line x1="14" y1="205" x2="626" y2="205" stroke="#cbd5e1" stroke-width="1"/>
        <text x="14" y="221" font-size="11.2" fill="#1e3a8a" font-weight="800">二、黄金与其他资产的比价相对原刊参考值的偏离幅度</text>
        {bot_bars}
      </svg>
      <div class="chart-note">上图以 {ny_label} ${spot_exact:,.2f} 乘以 {mmdd} 在岸汇率约 {fx_now:.2f}，再除以 31.1035，得到理论平价 {parity_base_rmb:.1f} 元/克。专题六的表格改用上金所日收 {base_rmb:.2f} 元/克，两者的涨跌幅会有差别。下图比较布油 ${brent_v:.2f}、WTI ${wti_v:.2f}、白银 ${silver_v:.2f} 与标普 {spx_v:,.0f} 等，各市场收盘时间不同。原刊参考值按图中顺序为 16.2、1、17、62.3、0.725，未经完整历史序列复核。</div>
    </div>
    '''


def make_sequential_chart_map(ctx: MasterReportContext | None = None) -> dict:
    """Assign strictly sequential 图 1 .. 图 7 based on actual appearance order in the Master Markdown."""
    resolved = _resolve_context(ctx)
    counter = [0]

    def _wrap(fn):
        def _run():
            counter[0] += 1
            return fn(fig_num=counter[0], ctx=resolved)
        return _run

    return {
        "<!-- CHART_1 -->": [_wrap(svg_chart_real_vs_nominal)],
        "<!-- CHART_2 -->": [_wrap(svg_chart_2026_bear_and_vacuum)],
        "<!-- CHART_1_AND_2 -->": [_wrap(svg_chart_real_vs_nominal), _wrap(svg_chart_2026_bear_and_vacuum)],
        "<!-- CHART_3 -->": [_wrap(svg_chart_china_tax_channels)],
        "<!-- CHART_4 -->": [_wrap(svg_chart_48h_crash_and_weekend)],
        "<!-- CHART_5 -->": [_wrap(svg_chart_mechanical_clock_and_switch)],
        "<!-- CHART_6 -->": [_wrap(svg_chart_institutional_targets)],
        "<!-- CHART_7 -->": [_wrap(svg_chart_fx_and_cross_ratios)],
    }


# ==============================================================================
# 2. MARKDOWN TO HTML CONVERTER (Uses Shared Parser from build_daily.py!)
# ==============================================================================

def convert_md_to_html_body(
    md_text: str,
    docx_mode: bool = False,
    *,
    ctx: MasterReportContext | None = None,
) -> tuple[str, list[tuple[str, str]]]:
    _, _, body_html, docx_charts = parse_markdown_to_html(
        md_text,
        docx_mode=docx_mode,
        break_layer3=True,
        chart_map=make_sequential_chart_map(ctx),
        skip_doc_title=True,
    )
    return body_html, docx_charts


def build_cover_html(ctx: MasterReportContext | None = None) -> str:
    resolved = _resolve_context(ctx)
    snap = resolved.snap
    ch = snap["rmb_channels"]
    spot = int(snap["spot_gold_ny_close_rounded"])
    peak_26 = float(snap["spot_gold_2026_peak_usd"])
    dd_pct = abs((spot - peak_26) / peak_26) * 100.0
    dfii_live = snap.get("dfii10_live_pct")
    dfii_fred = snap.get("dfii10_fred_official_pct")
    dfii = float(dfii_live if dfii_live is not None else dfii_fred)
    dfii_lvl = str(snap.get("dfii10_level_short", "20年高位"))
    dfii_tdate = str(snap.get("dfii10_treasury_date") or "").strip()
    m_td = re.match(r"^\d{4}-(\d{2})-(\d{2})$", dfii_tdate) if dfii_live is not None else None
    dfii_badge = f"{m_td.group(1)}/{m_td.group(2)} 财政部" if m_td else dfii_lvl
    dfii_sub = (
        f"{dfii_lvl} · 扣通胀存钱利息过高，压住金价上限"
        if m_td
        else "扣通胀存钱利息过高，压住金价上限"
    )
    passed = int(snap["tier1_passed"])
    total = int(snap["tier1_total"])
    ye_med = int(snap["bank_2027_yearend_median_usd"])
    fx_med = float(snap["bank_2027_fx_median"])
    ye_rmb_med = int(round((ye_med / 31.1035) * fx_med))
    tier_lbl = str(snap.get("tier_label", "红灯停")).split("（")[0]
    tier_cover_sub = str(snap.get("tier_cover_sub") or snap.get("tier_status_sub") or "暂不新买 · 按四步红绿灯执行")
    _, dot_cls = _tier_dot_color(snap)
    ny_label = _ny_close_label(resolved)

    return f"""
<div class="cover-banner" style="border-bottom:4px solid #b45309;">
  <div class="cover-tag">黄金跨世纪周期全景指南（1971–2030） ｜ 数据基线 {esc(resolved.report_short_date)}</div>
  <h1 class="cover-title">黄金跨世纪周期与普通人全景配置指南（1971–2030）</h1>
  <div class="cover-meta">
    <strong>基准时点</strong>：{esc(resolved.report_timestamp)} &nbsp;|&nbsp;
    <strong>阅读建议</strong>：前 5 分钟看清结论、买金通道与钱包账，后面按需深读宏观原理与专业复核数据
  </div>
  <div class="kpi-strip">
    <div class="kpi-card">
      <div class="kpi-label">国内原料价 / 品牌金店</div>
      <div class="kpi-val">{ch['etf_base_rmb']} 元/克</div>
      <div class="kpi-sub">样例 · 银行金条 {ch['bank_bar_rmb']} 元 · 品牌金店 {ch['brand_store_rmb']:,} 元</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">国际现货金（美元/盎司）</div>
      <div class="kpi-val">${spot:,}</div>
      <div class="kpi-sub">{ny_label} · 较年初高点回落 {dd_pct:.0f}%</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">买金四步红绿灯</div>
      <div class="kpi-val"><span class="dot {dot_cls}"></span>{esc(tier_lbl)}（{passed}/{total} 关）</div>
      <div class="kpi-sub">{esc(tier_cover_sub)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">当下最大压制：真实利息</div>
      <div class="kpi-val">{dfii:.2f}%（{esc(dfii_badge)}）</div>
      <div class="kpi-sub">{esc(dfii_sub)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">普通家庭配置锚 / 渠道</div>
      <div class="kpi-val">总资产 10%–15%</div>
      <div class="kpi-sub">低费基金 0.2% · 婚庆样例价差 {ch['wedding_save_per_g_rmb']} 元/克</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">机构 2027 年末点位中位</div>
      <div class="kpi-val">${ye_med:,}（约 {ye_rmb_med:,} 元）</div>
      <div class="kpi-sub">已按汇率升至 {fx_med:.2f} 扣除汇兑影响</div>
    </div>
  </div>
</div>
"""


def main():
    parser = argparse.ArgumentParser(description="Verify Gold Master Report baseline & snapshot (web-only renderer).")
    parser.add_argument("--check", action="store_true", help="Self-check MASTER_BASELINE lock & snapshot.")
    parser.add_argument("--snapshot", type=Path, default=None, help="Explicitly override snapshot JSON path.")
    parser.add_argument("--allow-drift", action="store_true", help="Bypass MASTER_BASELINE timestamp match check.")
    args = parser.parse_args()
    if not MD_PATH.exists():
        raise SystemExit(f"ERROR: Master MD missing: {MD_PATH}")
    md_txt = MD_PATH.read_text(encoding="utf-8")
    snap_chk, snap_path = load_master_snapshot(md_txt, args.snapshot, allow_drift=args.allow_drift)
    print(
        f"OK: build_report.py verified ({snap_path.name}, as_of={snap_chk.get('as_of_short')}, web-only renderer ready)."
    )


if __name__ == "__main__":
    main()
