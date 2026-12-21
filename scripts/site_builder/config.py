"""Shared static site configuration, persona constants, nav definitions, and static asset lists."""

from __future__ import annotations

if __package__ and "." in __package__:
    from ..pages_release import (
        LAB_ONLY_PAGES as PAGES_LAB_ONLY_PAGES,
        V9_READER_RELEASE_FILES,
    )
else:
    from pages_release import (
        LAB_ONLY_PAGES as PAGES_LAB_ONLY_PAGES,
        V9_READER_RELEASE_FILES,
    )

PROFILE_READER = "reader"
PROFILE_LAB = "lab"
VALID_SITE_PROFILES: tuple[str, ...] = (PROFILE_READER, PROFILE_LAB)

LAB_ONLY_HTML_PAGES: frozenset[str] = frozenset(PAGES_LAB_ONLY_PAGES)
LAB_ONLY_PAGES: frozenset[str] = LAB_ONLY_HTML_PAGES
READER_ALLOWED_PATHS: frozenset[str] = frozenset(V9_READER_RELEASE_FILES)

MARKET_ORDER: dict[str, int] = {
    "gold": 0,
    "a-share": 1,
    "hk-stock": 2,
    "us-stock": 3,
}

SKIP_DAILY_STEMS: set[str] = {
    "INDEX",
    "CHANGELOG",
    "SCORECARD",
    "AUDIT_LOG",
    "AGENTS",
    "DAILY_FORMAT_SPEC",
    "RSI_PLAYBOOK",
}

MARKET_META: dict[str, dict[str, str]] = {
    "gold": {
        "slug": "gold",
        "short": "黄金",
        "name": "黄金",
        "emoji": "🥇",
        "report_href": "reports/gold.html",
        "latest_href": "daily/gold-latest.html",
        "manual_label": "跨世纪主报告",
        "accent": "#b45309",
    },
    "a-share": {
        "slug": "a-share",
        "short": "A股",
        "name": "中国 A 股",
        "emoji": "🇨🇳",
        "report_href": "reports/a-share.html",
        "latest_href": "daily/a-share-latest.html",
        "manual_label": "全景手册",
        "accent": "#b91c1c",
    },
    "hk-stock": {
        "slug": "hk-stock",
        "short": "港股",
        "name": "香港股市",
        "emoji": "🇭🇰",
        "report_href": "reports/hk-stock.html",
        "latest_href": "daily/hk-stock-latest.html",
        "manual_label": "全景手册",
        "accent": "#0f766e",
    },
    "us-stock": {
        "slug": "us-stock",
        "short": "美股",
        "name": "美国股市",
        "emoji": "🇺🇸",
        "report_href": "reports/us-stock.html",
        "latest_href": "daily/us-stock-latest.html",
        "manual_label": "全景手册",
        "accent": "#1d4ed8",
    },
}

FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <defs>
    <linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#141a24"/>
      <stop offset="100%" stop-color="#222b3a"/>
    </linearGradient>
  </defs>
  <rect width="64" height="64" rx="14" fill="url(#g)"/>
  <circle cx="32" cy="32" r="21" fill="none" stroke="#d4a238" stroke-width="2.2" opacity="0.92"/>
  <circle cx="32" cy="32" r="16" fill="none" stroke="#d4a238" stroke-width="0.9" opacity="0.45"/>
  <polygon points="32,12 37.5,32 32,52 26.5,32" fill="#d4a238"/>
  <polygon points="12,32 32,27.5 52,32 32,36.5" fill="#d4a238" opacity="0.35"/>
  <circle cx="32" cy="32" r="3.8" fill="#141a24"/>
</svg>
"""

PWA_HASHED_ASSETS: tuple[str, ...] = (
    "assets/app.css",
    "assets/app.js",
    "assets/kline.js",
    "assets/watch-catalog.js",
    "assets/favicon.svg",
    "assets/icon-192.png",
    "assets/icon-512.png",
)
_PWA_HASHED_ASSETS: tuple[str, ...] = PWA_HASHED_ASSETS

NAV_TIER1_PAIRED_STATUSES: frozenset[str] = frozenset(
    {"discount", "premium", "par", "fair", "normal", "aligned", "paired"}
)
NAV_UNPAIRED_STATUSES: frozenset[str] = frozenset(
    {"pending", "missing", "stale", "unverified"}
)

REPORTS_NAV_GROUP: tuple[str, ...] = (
    "gold",
    "a-share",
    "hk-stock",
    "us-stock",
    "scorecard",
    "archive",
    "equity-research",
    "equity-accuracy",
    "non-equity-research",
    "asset-news",
)
SCREENERS_NAV_GROUP: tuple[str, ...] = ("etfs", "screener")

CSS_LAYER_FILES: tuple[tuple[str, str], ...] = (
    ("tokens", "01-tokens.css"),
    ("base", "02-base.css"),
    ("layout", "03-layout.css"),
    ("components", "04-components.css"),
    ("charts", "05-charts.css"),
    ("calculators", "06-calculators.css"),
    ("responsive", "07-responsive.css"),
)

THEME_INIT_SCRIPT = (
    "<script>(function(){try{"
    "var t=localStorage.getItem('gir_theme');"
    "if(!t){t=window.matchMedia&&window.matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light';}"
    "document.documentElement.setAttribute('data-theme',t);"
    "var m=document.querySelector('meta[name=\"theme-color\"]');"
    "if(m){m.setAttribute('content',t==='dark'?'#0f131a':'#f6f3ec');}"
    "var rs=parseFloat(localStorage.getItem('gir_read_scale')||'');"
    "if(isFinite(rs)&&rs>=0.88&&rs<=1.24){document.documentElement.style.setProperty('--read-scale',rs.toFixed(2));}"
    "var vm=localStorage.getItem('gir_view_mode');"
    "if(vm==='beginner'){document.documentElement.setAttribute('data-view-mode','beginner');}"
    "}catch(e){}})();</script>"
)

__all__ = [
    "CSS_LAYER_FILES",
    "FAVICON_SVG",
    "LAB_ONLY_HTML_PAGES",
    "LAB_ONLY_PAGES",
    "MARKET_META",
    "MARKET_ORDER",
    "NAV_TIER1_PAIRED_STATUSES",
    "NAV_UNPAIRED_STATUSES",
    "PROFILE_LAB",
    "PROFILE_READER",
    "PWA_HASHED_ASSETS",
    "READER_ALLOWED_PATHS",
    "REPORTS_NAV_GROUP",
    "SCREENERS_NAV_GROUP",
    "SKIP_DAILY_STEMS",
    "THEME_INIT_SCRIPT",
    "VALID_SITE_PROFILES",
    "_PWA_HASHED_ASSETS",
]
