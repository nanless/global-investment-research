"""Modular static portal renderers extracted from scripts/build_site.py."""

from __future__ import annotations

from .ashare_causal_panel import render_ashare_causal_panel
from .cross_border_tools import render_three_route_comparator
from .global_all_asset_panel import render_global_all_asset_panel
from .realtime_eval_panel import render_realtime_eval_panel

__all__ = [
    "render_ashare_causal_panel",
    "render_global_all_asset_panel",
    "render_realtime_eval_panel",
    "render_three_route_comparator",
]
