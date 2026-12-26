"""Shared HTML page shell (<head>, top nav, footer, PWA update toast & offline banner) and CSS assembly."""

from __future__ import annotations

import html as html_mod
import json
from pathlib import Path
from typing import Any, Callable

if __package__ and "." in __package__:
    from .. import reader_edition_language
    from .config import (
        CSS_LAYER_FILES,
        PROFILE_READER,
        REPORTS_NAV_GROUP,
        SCREENERS_NAV_GROUP,
        THEME_INIT_SCRIPT,
    )
    from .link_rewrite import _strip_lab_links_for_reader
else:
    import reader_edition_language
    from site_builder.config import (
        CSS_LAYER_FILES,
        PROFILE_READER,
        REPORTS_NAV_GROUP,
        SCREENERS_NAV_GROUP,
        THEME_INIT_SCRIPT,
    )
    from site_builder.link_rewrite import _strip_lab_links_for_reader

DEFAULT_WEB_ASSETS_DIR = Path(__file__).resolve().parent.parent / "web_assets"


def _esc(val: Any) -> str:
    return html_mod.escape(str(val or ""), quote=True)


def assemble_app_css(
    css_dir: Path | None = None,
    *,
    fallback_path: Path | None = None,
) -> str:
    """Deterministically concatenate @layer CSS partials under scripts/web_assets/css/."""
    layer_dir = css_dir if css_dir is not None else (DEFAULT_WEB_ASSETS_DIR / "css")
    if not layer_dir.is_dir():
        fb = fallback_path if fallback_path is not None else (DEFAULT_WEB_ASSETS_DIR / "app.css")
        return fb.read_text(encoding="utf-8")

    layer_names = ", ".join(layer for layer, _ in CSS_LAYER_FILES)
    chunks: list[str] = [
        "/* Auto-assembled from scripts/web_assets/css/*.css via scripts/site_builder/shell.py */\n"
        f"@layer {layer_names};\n"
    ]
    for layer_name, filename in CSS_LAYER_FILES:
        part_path = layer_dir / filename
        if not part_path.is_file():
            raise FileNotFoundError(f"Missing CSS layer partial: {part_path}")
        body = part_path.read_text(encoding="utf-8").strip("\n")
        if body.startswith(f"@layer {layer_name}"):
            chunks.append(body + "\n")
        else:
            chunks.append(f"@layer {layer_name} {{\n{body}\n}}\n")
    assembled = "\n".join(chunks)
    if assembled.count("{") != assembled.count("}"):
        raise ValueError("Assembled app.css has unbalanced braces")
    return assembled


def render_pwa_status_shell(edition_label: str = "") -> str:
    """Render hidden Chinese-only offline banner and Service Worker update toast."""
    ed_text = _esc(edition_label) if edition_label else "最近缓存期"
    offline_banner = (
        '<div class="pwa-offline-banner no-print" id="pwa-offline-banner" '
        f'data-cached-edition="{ed_text}" role="status" aria-live="polite" hidden>'
        f'<span id="pwa-offline-text">当前处于离线模式 · 展示缓存期号 {ed_text}，恢复联网后请刷新核对最新数据。</span>'
        "</div>"
    )
    update_toast = (
        '<div class="pwa-update-toast no-print" id="pwa-update-toast" '
        'role="status" aria-live="polite" hidden>'
        '<button type="button" class="pwa-toast-action" id="pwa-toast-reload">'
        "已加载最新期研报，点击刷新查看"
        "</button>"
        '<button type="button" class="pwa-toast-close" id="pwa-toast-dismiss" '
        'aria-label="暂不刷新">✕</button>'
        "</div>"
    )
    return f"{offline_banner}\n  {update_toast}"


def render_head_html(*, title: str, base_prefix: str) -> str:
    """Render the shared HTML <head> block."""
    return (
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">\n'
        f"  <title>{_esc(title)} ｜ 全球投研</title>\n"
        '  <meta name="theme-color" content="#f6f3ec">\n'
        '  <meta name="apple-mobile-web-app-capable" content="yes">\n'
        '  <meta name="apple-mobile-web-app-title" content="全球投研">\n'
        '  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">\n'
        f'  <link rel="icon" type="image/svg+xml" href="{base_prefix}assets/favicon.svg">\n'
        f'  <link rel="apple-touch-icon" sizes="192x192" href="{base_prefix}assets/icon-192.png">\n'
        f'  <link rel="manifest" href="{base_prefix}manifest.json">\n'
        f"  {THEME_INIT_SCRIPT}\n"
        f'  <link rel="stylesheet" href="{base_prefix}assets/app.css">\n'
        "</head>"
    )


def render_topbar_html(
    *,
    active_nav: str,
    base_prefix: str,
    doc_kind: str,
    channel_id: str,
    total_pool: int,
    channel_count: int,
    etf_count: int,
    is_reader: bool,
) -> tuple[str, str]:
    """Render the global sticky header and contextual subnav bar."""
    pool_label = f"{total_pool}股池" if total_pool > 0 else "龙头股池"
    rep_active = " active" if active_nav in REPORTS_NAV_GROUP else ""
    scr_active = " active" if active_nav in SCREENERS_NAV_GROUP else ""
    is_flagship = doc_kind == "flagship"

    def _cur(cond: bool) -> str:
        return ' active" aria-current="page' if cond else ""

    lab_nav_items = (
        ""
        if is_reader
        else (
            f'<a class="nav-drop-item{_cur(active_nav == "equity-research")}" href="{base_prefix}equity-research.html">行业、个股与预测检验</a>'
            f'<a class="nav-drop-item{_cur(active_nav == "non-equity-research")}" href="{base_prefix}non-equity-research.html">非股票资产评价与预测</a>'
            f'<a class="nav-drop-item{_cur(active_nav == "asset-news")}" href="{base_prefix}asset-news.html">标的与新闻覆盖</a>'
            f'<a class="nav-drop-item{_cur(active_nav == "equity-accuracy")}" href="{base_prefix}equity-accuracy.html">评价与预测准确度</a>'
        )
    )
    nav_html = (
        f'<a class="nav-pill{_cur(active_nav == "overview")}" data-nav="overview" href="{base_prefix}index.html">总览</a>'
        '<div class="nav-group">'
        f'<button type="button" class="nav-pill nav-drop-btn{rep_active}" data-nav="reports" aria-expanded="false" aria-haspopup="true">深度研报 ▾</button>'
        '<div class="nav-dropdown" hidden>'
        f'<a class="nav-drop-item{_cur(active_nav == "gold" and not is_flagship)}" href="{base_prefix}daily/gold-latest.html"><span class="nav-dot nav-dot-gold" aria-hidden="true"></span>黄金日报</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "a-share" and not is_flagship)}" href="{base_prefix}daily/a-share-latest.html"><span class="nav-dot nav-dot-a-share" aria-hidden="true"></span>A股日报</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "hk-stock" and not is_flagship)}" href="{base_prefix}daily/hk-stock-latest.html"><span class="nav-dot nav-dot-hk-stock" aria-hidden="true"></span>港股日报</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "us-stock" and not is_flagship)}" href="{base_prefix}daily/us-stock-latest.html"><span class="nav-dot nav-dot-us-stock" aria-hidden="true"></span>美股日报</a>'
        '<div class="nav-drop-sep"></div>'
        f'<a class="nav-drop-item{_cur(active_nav == "gold" and is_flagship)}" href="{base_prefix}reports/gold.html">黄金跨世纪主报告</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "a-share" and is_flagship)}" href="{base_prefix}reports/a-share.html">A股全景手册</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "hk-stock" and is_flagship)}" href="{base_prefix}reports/hk-stock.html">港股全景手册</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "us-stock" and is_flagship)}" href="{base_prefix}reports/us-stock.html">美股全景手册</a>'
        '<div class="nav-drop-sep"></div>'
        f'<a class="nav-drop-item{_cur(active_nav == "archive")}" href="{base_prefix}archive.html">历史档案与书架</a>'
        f"{lab_nav_items}"
        f'<a class="nav-drop-item{_cur(active_nav == "scorecard")}" href="{base_prefix}scorecard.html">公开预测记分卡</a>'
        "</div></div>"
        f'<a class="nav-pill{_cur(active_nav == "charts")}" data-nav="charts" href="{base_prefix}charts.html">K线图表</a>'
        '<div class="nav-group">'
        f'<button type="button" class="nav-pill nav-drop-btn{scr_active}" data-nav="screeners" aria-expanded="false" aria-haspopup="true">选基选股 ▾</button>'
        '<div class="nav-dropdown" hidden>'
        f'<a class="nav-drop-item{_cur(active_nav == "etfs")}" href="{base_prefix}etfs.html">全球 ETF 雷达</a>'
        f'<a class="nav-drop-item{_cur(active_nav == "screener")}" href="{base_prefix}screener.html">{pool_label} 7维筛选</a>'
        f'<a class="nav-drop-item" href="{base_prefix}screener.html#view=ah-matrix">27 对 A/H 税后比价</a>'
        "</div></div>"
        f'<a class="nav-pill{_cur(active_nav == "channels")}" data-nav="channels" href="{base_prefix}channels.html">多元渠道</a>'
        f'<a class="nav-pill nav-pill-guide{_cur(active_nav == "guide")}" data-nav="guide" href="{base_prefix}guide.html">新手指南</a>'
    )

    subnav_html = ""
    if active_nav in REPORTS_NAV_GROUP:
        if is_flagship:
            flagship_links = [
                ("gold", f"{base_prefix}reports/gold.html", "黄金主报告"),
                ("a-share", f"{base_prefix}reports/a-share.html", "A股全景手册"),
                ("hk-stock", f"{base_prefix}reports/hk-stock.html", "港股全景手册"),
                ("us-stock", f"{base_prefix}reports/us-stock.html", "美股全景手册"),
                ("latest-daily", f"{base_prefix}daily/{active_nav}-latest.html", "最新日报"),
                ("scorecard", f"{base_prefix}scorecard.html", "记分卡"),
                ("archive", f"{base_prefix}archive.html", "历史档案"),
            ]
            subnav_html = (
                '<nav class="subnav-bar no-print" aria-label="旗舰手册与研报快捷导航"><div class="subnav-inner">'
                + "".join(
                    f'<a class="subnav-link{_cur(k == active_nav)}" href="{h}">{l}</a>'
                    for k, h, l in flagship_links
                )
                + "</div></nav>"
            )
        else:
            sub_links = [
                ("gold", f"{base_prefix}daily/gold-latest.html", "黄金日报"),
                ("a-share", f"{base_prefix}daily/a-share-latest.html", "A股日报"),
                ("hk-stock", f"{base_prefix}daily/hk-stock-latest.html", "港股日报"),
                ("us-stock", f"{base_prefix}daily/us-stock-latest.html", "美股日报"),
                ("scorecard", f"{base_prefix}scorecard.html", "记分卡"),
            ]
            if not is_reader:
                sub_links.extend([
                    ("equity-research", f"{base_prefix}equity-research.html", "行业与预测"),
                    ("non-equity-research", f"{base_prefix}non-equity-research.html", "非股票资产"),
                    ("equity-accuracy", f"{base_prefix}equity-accuracy.html", "准确度"),
                ])
            sub_links.append(("archive", f"{base_prefix}archive.html", "历史档案"))
            subnav_html = (
                '<nav class="subnav-bar no-print" aria-label="研报与档案快捷导航"><div class="subnav-inner">'
                + "".join(
                    f'<a class="subnav-link{_cur(k == active_nav)}" href="{h}">{l}</a>'
                    for k, h, l in sub_links
                )
                + "</div></nav>"
            )
    elif active_nav in SCREENERS_NAV_GROUP:
        etf_sub_lbl = f"全球 ETF 雷达 ({etf_count})" if etf_count > 0 else "全球 ETF 雷达"
        pool_sub_lbl = f"核心龙头股池 ({total_pool})" if total_pool > 0 else "核心龙头股池"
        subnav_html = (
            '<nav class="subnav-bar no-print" aria-label="选基选股快捷导航"><div class="subnav-inner">'
            f'<a class="subnav-link{_cur(active_nav == "etfs")}" href="{base_prefix}etfs.html">{_esc(etf_sub_lbl)}</a>'
            f'<a class="subnav-link{_cur(active_nav == "screener")}" href="{base_prefix}screener.html">{_esc(pool_sub_lbl)}</a>'
            f'<a class="subnav-link" href="{base_prefix}screener.html#view=ah-matrix">27 对 A/H 税后比价</a>'
            "</div></nav>"
        )
    elif active_nav == "channels":
        ch_ov_lbl = f"{channel_count}大渠道总览" if channel_count > 0 else "12大渠道总览"
        is_qdii_detail = channel_id == "qdii_mrf"
        is_channels_overview = not bool(channel_id)
        subnav_html = (
            '<nav class="subnav-bar no-print" aria-label="多元渠道快捷导航"><div class="subnav-inner">'
            f'<a class="subnav-link{_cur(is_channels_overview)}" href="{base_prefix}channels.html">{_esc(ch_ov_lbl)}</a>'
            f'<a class="subnav-link{_cur(is_qdii_detail)}" href="{base_prefix}channels/qdii_mrf.html#sec-qdii-compare">QDII溢价与限购专窗</a>'
            f'<a class="subnav-link" href="{base_prefix}channels.html#sec-ipo-toolbox">打新工具箱</a>'
            f'<a class="subnav-link" href="{base_prefix}channels.html#sec-warning-wall">风险警示墙</a>'
            "</div></nav>"
        )

    font_ctrl_html = (
        '<div class="ctrl-seg">'
        '<button type="button" class="ctrl-btn" id="font-dec" title="缩小字号" aria-label="缩小字号">A-</button>'
        '<button type="button" class="ctrl-btn" id="font-inc" title="放大字号" aria-label="放大字号">A+</button>'
        "</div>"
    )

    brand_svg = (
        '<svg viewBox="0 0 28 28" width="20" height="20">'
        '<circle cx="14" cy="14" r="10.5" fill="none" stroke="currentColor" stroke-width="1.6" opacity="0.88"/>'
        '<polygon points="14,4.5 17,14 14,23.5 11,14" fill="currentColor"/>'
        '<circle cx="14" cy="14" r="2.1" fill="#141a24"/></svg>'
    )
    sun_svg = (
        '<svg class="icon-sun" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<circle cx="12" cy="12" r="4"/>'
        '<path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/></svg>'
    )
    moon_svg = (
        '<svg class="icon-moon" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>'
    )

    header_html = (
        '<header class="site-header">\n'
        '    <div class="header-inner">\n'
        f'      <a class="brand-link" href="{base_prefix}index.html">\n'
        f'        <span class="brand-mark" aria-hidden="true">{brand_svg}</span>\n'
        '        <span class="brand-text"><span class="brand-title">全球投研</span><span class="brand-sub">A · 港 · 美 · 债 · 金 · 非美</span></span>\n'
        "      </a>\n"
        f'      <div class="main-nav-wrap"><nav class="main-nav" aria-label="主导航">{nav_html}</nav></div>\n'
        '      <div class="header-controls">\n'
        f'        <a class="mobile-guide-btn{_cur(active_nav == "guide")}" href="{base_prefix}guide.html">新手</a>\n'
        '        <button type="button" class="ctrl-btn ctrl-watch" id="watch-drawer-open" title="打开我的自选清单" aria-label="我的自选" aria-expanded="false" aria-controls="watch-drawer">★ <span class="watch-lbl">自选</span> <span class="watch-badge" id="hdr-watch-cnt">0</span></button>\n'
        '        <button type="button" class="ctrl-btn ctrl-cmd" id="cmd-open" title="快速搜索与跳转 (⌘K)" aria-label="快速搜索与跳转">搜索 <kbd class="kbd-chip">⌘K</kbd></button>\n'
        f"        {font_ctrl_html}\n"
        f'        <button type="button" class="ctrl-btn ctrl-theme" id="theme-toggle" title="切换深浅色模式" aria-label="切换深浅色模式">{sun_svg}{moon_svg}</button>\n'
        "      </div>\n"
        "    </div>\n"
        "  </header>"
    )
    return header_html, subnav_html


def render_footer_html(
    *,
    base_prefix: str,
    doc_kind: str,
    total_pool: int,
    channel_count: int,
    footer_ts: str,
    is_reader: bool,
) -> str:
    """Render the shared multi-column footer."""
    pool_label = f"{total_pool}股池" if total_pool > 0 else "龙头股池"
    ch_footer_lbl = f"{channel_count}大多元渠道" if channel_count > 0 else "多元渠道"
    footer_time_label = "原稿班次" if doc_kind == "daily" else "资料基准"
    footer_time = f" · {footer_time_label} {_esc(footer_ts)}" if footer_ts else ""
    lab_footer_links = (
        ""
        if is_reader
        else (
            f'\n            <a href="{base_prefix}equity-research.html">行业与预测检验</a>'
            f'\n            <a href="{base_prefix}non-equity-research.html">非股票资产评价与预测</a>'
            f'\n            <a href="{base_prefix}equity-accuracy.html">评价与预测准确度</a>'
        )
    )
    return (
        '<footer class="site-footer">\n'
        '    <div class="footer-inner">\n'
        '      <div class="footer-grid">\n'
        '        <div class="footer-col">\n'
        '          <div class="footer-brand">全球投研 · CN · HK · US · BONDS · GOLD · GLOBAL</div>\n'
        f'          <p class="footer-desc">北京时间常规班次：周一至周五 07:30 早报 · 周日及周一至周五 18:00 晚报（盘中监测衔接 · 兼容历史/手动午报） · 多源资料核验{footer_time}</p>\n'
        "        </div>\n"
        '        <div class="footer-col">\n'
        '          <div class="footer-col-title">核心导航</div>\n'
        '          <div class="footer-links">\n'
        f'            <a href="{base_prefix}index.html">总览</a>\n'
        f'            <a href="{base_prefix}guide.html">新手3分钟指南</a>\n'
        f'            <a href="{base_prefix}charts.html">K线图表终端</a>\n'
        f'            <a href="{base_prefix}daily/gold-latest.html">黄金日报</a>\n'
        f'            <a href="{base_prefix}daily/a-share-latest.html">A股日报</a>\n'
        f'            <a href="{base_prefix}daily/hk-stock-latest.html">港股日报</a>\n'
        f'            <a href="{base_prefix}daily/us-stock-latest.html">美股日报</a>\n'
        f'            <a href="{base_prefix}channels.html">{_esc(ch_footer_lbl)}</a>\n'
        f'            <a href="{base_prefix}etfs.html">全球ETF雷达</a>\n'
        f'            <a href="{base_prefix}screener.html">{pool_label}</a>\n'
        f'            <a href="{base_prefix}scorecard.html">记分卡</a>{lab_footer_links}\n'
        f'            <a href="{base_prefix}archive.html">历史档案</a>\n'
        "          </div>\n"
        "        </div>\n"
        '        <div class="footer-col">\n'
        '          <div class="footer-col-title">透明与风控声明</div>\n'
        '          <p class="footer-disclaimer">准时发刊不阻塞，未披露官源如实挂账留痕；严守仓位红线、远离杠杆，所有研究仅供信息参考，不构成个性化投资建议。</p>\n'
        "        </div>\n"
        "      </div>\n"
        "    </div>\n"
        "  </footer>"
    )


def render_page_shell(
    *,
    title: str,
    active_nav: str,
    base_prefix: str,
    content_html: str,
    market_attr: str = "overview",
    doc_kind: str = "overview",
    edition_attr: str = "",
    edition_id: str = "",
    channel_id: str = "",
    total_pool: int = 0,
    channel_count: int = 0,
    channels_list: list[dict[str, Any]] | None = None,
    etf_count: int = 0,
    total_kline_count: int = 0,
    toc_items: list[tuple[int, str, str]] | None = None,
    show_chart_modal: bool = False,
    footer_ts: str = "",
    gold_red_light: bool = False,
    gold_policy: dict[str, Any] | None = None,
    site_profile: str = PROFILE_READER,
    build_cmd_nav_items_fn: Callable[..., list[dict[str, str]]] | None = None,
    render_toc_list_fn: Callable[[list[tuple[int, str, str]]], str] | None = None,
) -> str:
    """Render the complete HTML document shell around page content."""
    is_reader = site_profile == PROFILE_READER
    if is_reader:
        content_html = _strip_lab_links_for_reader(content_html, base_prefix=base_prefix)

    def _cur(cond: bool) -> str:
        return ' active" aria-current="page' if cond else ""

    head_html = render_head_html(title=title, base_prefix=base_prefix)
    header_html, subnav_html = render_topbar_html(
        active_nav=active_nav,
        base_prefix=base_prefix,
        doc_kind=doc_kind,
        channel_id=channel_id,
        total_pool=total_pool,
        channel_count=channel_count,
        etf_count=etf_count,
        is_reader=is_reader,
    )
    footer_html = render_footer_html(
        base_prefix=base_prefix,
        doc_kind=doc_kind,
        total_pool=total_pool,
        channel_count=channel_count,
        footer_ts=footer_ts,
        is_reader=is_reader,
    )
    pwa_edition_label = edition_id or footer_ts
    pwa_status_html = render_pwa_status_shell(pwa_edition_label)

    watch_drawer_html = (
        '<div class="drawer-backdrop no-print" id="watch-drawer" hidden role="dialog" aria-modal="true" aria-label="我的自选清单">'
        '<div class="drawer-panel">'
        '<div class="drawer-head">'
        '<div class="drawer-title">★ 我的自选清单</div>'
        '<button type="button" class="ctrl-btn" data-action="close-watch-drawer" aria-label="关闭自选">关闭 ✕</button>'
        "</div>"
        '<div class="drawer-body" id="watch-drawer-body"></div>'
        "</div></div>"
    )

    mtab_overview_svg = (
        '<svg class="mtab-svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<circle cx="12" cy="12" r="9"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>'
    )
    mtab_reports_svg = (
        '<svg class="mtab-svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>'
        '<polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>'
    )
    mtab_charts_svg = (
        '<svg class="mtab-svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<polyline points="3 17 9 11 13 15 21 7"/><polyline points="15 7 21 7 21 13"/></svg>'
    )
    mtab_screeners_svg = (
        '<svg class="mtab-svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>'
    )
    mtab_channels_svg = (
        '<svg class="mtab-svg" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/>'
        '<rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></svg>'
    )

    mobile_tabbar_html = (
        '<nav class="mobile-tabbar no-print" aria-label="移动端主导航">'
        f'<a class="mtab-item{_cur(active_nav == "overview")}" href="{base_prefix}index.html">'
        f'<span class="mtab-icon" aria-hidden="true">{mtab_overview_svg}</span><span class="mtab-lbl">总览</span></a>'
        f'<a class="mtab-item{_cur(active_nav in REPORTS_NAV_GROUP)}" href="{base_prefix}daily/a-share-latest.html">'
        f'<span class="mtab-icon" aria-hidden="true">{mtab_reports_svg}</span><span class="mtab-lbl">研报</span></a>'
        f'<a class="mtab-item{_cur(active_nav == "charts")}" href="{base_prefix}charts.html">'
        f'<span class="mtab-icon" aria-hidden="true">{mtab_charts_svg}</span><span class="mtab-lbl">K线</span></a>'
        f'<a class="mtab-item{_cur(active_nav in SCREENERS_NAV_GROUP)}" href="{base_prefix}etfs.html">'
        f'<span class="mtab-icon" aria-hidden="true">{mtab_screeners_svg}</span><span class="mtab-lbl">筛选</span></a>'
        f'<a class="mtab-item{_cur(active_nav == "channels")}" href="{base_prefix}channels.html">'
        f'<span class="mtab-icon" aria-hidden="true">{mtab_channels_svg}</span><span class="mtab-lbl">渠道</span></a>'
        "</nav>"
    )

    toc_drawer_html = ""
    if toc_items:
        toc_list_html = render_toc_list_fn(toc_items) if render_toc_list_fn is not None else ""
        toc_drawer_html = (
            '<div class="toc-backdrop" id="toc-backdrop" role="dialog" aria-modal="true" aria-label="章节目录">'
            '<div class="toc-sheet">'
            '<div class="toc-sheet-hdr"><span>报告目录</span>'
            '<button type="button" class="ctrl-btn" data-action="close-toc">关闭 ✕</button></div>'
            f'<div class="toc-sheet-body">{toc_list_html}</div>'
            "</div></div>"
        )

    chart_modal_html = ""
    if show_chart_modal:
        chart_modal_html = (
            '<div class="chart-modal" id="chart-modal" role="dialog" aria-modal="true" aria-label="图表放大">'
            '<div class="chart-modal-bar">'
            '<div class="chart-modal-title" id="chart-modal-title">图表放大</div>'
            '<div class="chart-modal-ctrls">'
            '<button type="button" class="modal-btn" data-action="zoom-out">−</button>'
            '<button type="button" class="modal-btn" data-action="zoom-reset" id="chart-zoom-readout">100%</button>'
            '<button type="button" class="modal-btn" data-action="zoom-in">＋</button>'
            '<button type="button" class="modal-btn" data-action="close-chart">关闭 ✕</button>'
            "</div></div>"
            '<div class="chart-modal-stage"><div class="chart-modal-canvas" id="chart-modal-canvas"></div></div>'
            "</div>"
        )

    cmd_items = (
        build_cmd_nav_items_fn(
            base_prefix,
            total_pool,
            channels_list=channels_list,
            etf_count=etf_count,
            total_kline_count=total_kline_count,
        )
        if build_cmd_nav_items_fn is not None
        else []
    )
    cmd_nav_json = json.dumps(cmd_items, ensure_ascii=False).replace("</", "<\\/")
    cmd_palette_html = (
        '<div class="cmd-backdrop no-print" id="cmd-palette" role="dialog" aria-modal="true" aria-label="快速跳转">'
        '<div class="cmd-dialog">'
        '<div class="cmd-head">'
        '<input type="search" id="cmd-input" class="cmd-input" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="cmd-list" placeholder="输入市场、渠道、新手指南、股池或关键词快速跳转…" autocomplete="off" aria-label="快速跳转搜索">'
        '<button type="button" class="ctrl-btn" data-action="close-cmd" aria-label="关闭快速跳转">ESC</button>'
        "</div>"
        '<div class="cmd-list" id="cmd-list" role="listbox"></div>'
        "</div></div>"
        f'<script id="cmd-nav-data" type="application/json">{cmd_nav_json}</script>'
    )
    back_to_top_html = (
        '<button type="button" class="back-to-top no-print" id="back-to-top" '
        'data-action="scroll-top" title="回到顶部" aria-label="回到顶部">↑</button>'
    )

    body_classes: list[str] = []
    if subnav_html:
        body_classes.append("has-subnav")
    if active_nav in ("etfs", "screener"):
        body_classes.append("tool-page")
    body_cls_attr = f' class="{" ".join(body_classes)}"' if body_classes else ""

    needs_kline_js = (
        active_nav in ("overview", "charts", "screener", "etfs")
        or doc_kind in ("daily", "overview")
    )
    kline_script_tag = f'<script src="{base_prefix}assets/kline.js" defer></script>\n  ' if needs_kline_js else ""
    if doc_kind == "overview" and 'data-kline-deck="home"' in content_html:
        kline_script_tag = ""

    return reader_edition_language.clean_reader_html(f"""<!DOCTYPE html>
<html lang="zh-CN">
{head_html}
<body{body_cls_attr} data-market="{_esc(market_attr)}" data-doc-kind="{_esc(doc_kind)}" data-base-prefix="{_esc(base_prefix)}" data-site-profile="{_esc(site_profile)}" data-gold-red-light="{'1' if gold_red_light else '0'}"{f' data-edition="{_esc(edition_attr)}"' if edition_attr else ""}{f' data-edition-id="{_esc(edition_id)}"' if edition_id else ""}>
  <a class="skip-link no-print" href="#main-content">跳至正文内容</a>
  <div class="reading-progress" id="reading-progress"></div>
  {header_html}
  {subnav_html}
  {pwa_status_html}

  <main class="page-main" id="main-content" tabindex="-1">
    <div class="sec-sub" data-gold-expiry role="status" hidden></div>
    {content_html}
  </main>

  {footer_html}

  {mobile_tabbar_html}
  {back_to_top_html}
  {watch_drawer_html}
  {cmd_palette_html}
  {toc_drawer_html}
  {chart_modal_html}
  <script type="application/json" id="gold-policy">{json.dumps(gold_policy or {}, ensure_ascii=True, separators=(",", ":"))}</script>
  <script src="{base_prefix}assets/watch-catalog.js" defer></script>
  {kline_script_tag}<script src="{base_prefix}assets/app.js" defer></script>
</body>
</html>
""")


__all__ = [
    "DEFAULT_WEB_ASSETS_DIR",
    "assemble_app_css",
    "render_footer_html",
    "render_head_html",
    "render_page_shell",
    "render_pwa_status_shell",
    "render_topbar_html",
]
