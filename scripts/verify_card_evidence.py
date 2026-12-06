"""Automated per-card evidence, dossier ID parity, cross-page entry, and zero-cross-day verification."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from html import unescape
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import unquote

if __package__:
    from .asset_research_brief import build_research_brief
    from .pages_release import resolve_site_profile
else:
    from asset_research_brief import build_research_brief
    from pages_release import resolve_site_profile

REQUIRED_SECTIONS = ("evaluation", "valuation", "conditional_view", "evidence_and_gaps")


def verify_brief_and_site(root: Path, site_dir: Path | None = None) -> dict[str, Any]:
    brief = build_research_brief(root)
    assets = brief["assets"]
    reg_count = sum(1 for a in assets if not a.get("watch_only"))
    watch_count = sum(1 for a in assets if a.get("watch_only"))
    expected_reg = int((brief.get("summary") or {}).get("registry_count", reg_count))

    errors: list[dict[str, str]] = []
    if reg_count != expected_reg:
        errors.append({"rule": "denominator", "msg": f"registered={reg_count} != {expected_reg}"})

    complete_cards = 0
    explicit_gap_cards = 0
    pending_cards = 0
    cross_day_violations = 0
    by_kind: dict[str, int] = {}

    for asset in assets:
        aid = str(asset.get("id") or "")
        kind = str(asset.get("kind") or "unknown")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        card = asset.get("dossier_card")
        if not isinstance(card, dict):
            errors.append({"rule": "dossier_card", "asset_id": aid, "msg": "missing dossier_card"})
            continue
        sec = card.get("sections") or {}
        missing_sec = [k for k in REQUIRED_SECTIONS if not str(sec.get(k) or "").strip()]
        if missing_sec:
            errors.append({"rule": "four_sections", "asset_id": aid, "msg": f"empty sections: {missing_sec}"})
        else:
            complete_cards += 1

        if card.get("gap_codes") or card.get("verified_source_count", 0) == 0:
            pending_cards += 1
            ev_txt = str(sec.get("evidence_and_gaps") or "")
            if card.get("has_explicit_gap") and any(tok in ev_txt for tok in ("缺证", "无回执", "零可用", "无可用")):
                explicit_gap_cards += 1
            else:
                errors.append({"rule": "explicit_gap", "asset_id": aid, "msg": "pending/unverified item lacks explicit gap text"})

        val_text = str(sec.get("valuation") or "")
        if not card.get("same_day_paired") and re.search(r"同日折溢价\s*[+-]?\d", val_text):
            cross_day_violations += 1
            errors.append({"rule": "cross_day", "asset_id": aid, "msg": "cross-day premium computed"})
        if card.get("has_dual_source_close") and "基金收盘价未完成双独立数据源交叉印证" in str(sec.get("evidence_and_gaps") or ""):
            errors.append({"rule": "dual_close_contradiction", "asset_id": aid, "msg": "dual-source close card still claims missing dual-source close"})

    html_matched_asset_ids = 0
    html_matched_dossier_ids = 0
    deep_links_checked = 0
    invalid_deep_links: list[str] = []
    cross_page_checks: dict[str, bool] = {}
    expected_ids = {str(a["id"]) for a in assets}
    site_profile = "lab"
    lab_card_check = "not_requested"

    if site_dir is not None:
        if not site_dir.is_dir():
            errors.append({"rule": "site_dir", "msg": f"missing site dir: {site_dir}"})
        else:
            try:
                site_profile = resolve_site_profile(site_dir, "auto")
            except ValueError as exc:
                errors.append({"rule": "site_profile", "msg": str(exc)})
                site_profile = "lab"
            asset_news = site_dir / "asset-news.html"
            if site_profile == "reader":
                lab_card_check = "skipped_reader_profile"
            else:
                lab_card_check = "checked"
                if not asset_news.is_file():
                    errors.append({"rule": "asset_news", "msg": "missing asset-news.html"})
                else:
                    html = asset_news.read_text(encoding="utf-8")
                    asset_id_list = [unescape(v) for v in re.findall(r'data-asset-id="([^"]+)"', html)]
                    dossier_id_list = [unescape(v) for v in re.findall(r'data-dossier-id="([^"]+)"', html)]
                    if len(dossier_id_list) != len(set(dossier_id_list)):
                        errors.append({"rule": "duplicate_dossier_id", "msg": "duplicate data-dossier-id in asset-news.html"})
                    if set(asset_id_list) != expected_ids:
                        errors.append({"rule": "asset_id_parity", "msg": f"asset_id mismatch: {len(set(asset_id_list))} != {len(expected_ids)}"})
                    if set(dossier_id_list) != expected_ids:
                        errors.append({"rule": "dossier_id_parity", "msg": f"dossier_id mismatch: {len(set(dossier_id_list))} != {len(expected_ids)}"})
                    html_matched_asset_ids = len(expected_ids & set(asset_id_list))
                    html_matched_dossier_ids = len(expected_ids & set(dossier_id_list))

                    dossier_blocks = {
                        unescape(m.group(1)): m.group(2)
                        for m in re.finditer(r'data-dossier-id="([^"]+)"[^>]*>(.*?)</dl>', html, re.S)
                    }
                    row_blocks = {
                        unescape(m.group(1)): m.group(2)
                        for m in re.finditer(r'data-asset-id="([^"]+)"[^>]*>(.*?)</tr>', html, re.S)
                    }

                    # Invariant checks across all rendered dossier cards (edition-agnostic, zero hardcoded live numbers)
                    for asset in assets:
                        aid = str(asset.get("id") or "")
                        kind = str(asset.get("kind") or "")
                        card = asset.get("dossier_card")
                        if not isinstance(card, dict):
                            continue
                        dl_html = dossier_blocks.get(aid, "")
                        row_html = row_blocks.get(aid, "")
                        if not dl_html:
                            errors.append({"rule": "dossier_html_missing", "asset_id": aid, "msg": "missing rendered dossier <dl>"})
                            continue

                        expected_vcount = f"已核直接凭证 {int(card.get('verified_source_count', 0))} 项"
                        if expected_vcount not in dl_html:
                            errors.append({
                                "rule": "source_classification",
                                "asset_id": aid,
                                "msg": f"rendered dossier missing expected count {expected_vcount!r}",
                            })

                        if card.get("same_day_paired"):
                            needs_link = bool(card.get("valuation_links"))
                            if (
                                "同日折溢价" not in dl_html
                                or "缺同估值日官净配对" in dl_html
                                or "基金收盘价未完成双独立数据源交叉印证" in dl_html
                                or (needs_link and '<a href="https://' not in dl_html)
                            ):
                                errors.append({
                                    "rule": "same_day_nav_card",
                                    "asset_id": aid,
                                    "msg": "same_day_paired dossier missing 同日折溢价/inline URL or shows contradicting gap",
                                })
                            if not row_html or "本轮暂无逐标的新证据" in row_html:
                                errors.append({
                                    "rule": "same_day_card_header",
                                    "asset_id": aid,
                                    "msg": "same_day_paired card header still claims 本轮暂无逐标的新证据",
                                })
                        elif card.get("has_dual_source_close"):
                            if "基金收盘价未完成双独立数据源交叉印证" in dl_html:
                                errors.append({
                                    "rule": "dual_close_html_contradiction",
                                    "asset_id": aid,
                                    "msg": "dual-source close dossier still shows missing dual-source close gap in HTML",
                                })
                            if not row_html or "本轮暂无逐标的新证据" in row_html:
                                errors.append({
                                    "rule": "dual_close_card_header",
                                    "asset_id": aid,
                                    "msg": "dual-source close card header still claims 本轮暂无逐标的新证据",
                                })

                        if kind in {"listed_fund", "lof"} and not card.get("same_day_paired"):
                            if re.search(r"同日折溢价\s*[+-]?\d", dl_html):
                                errors.append({
                                    "rule": "cross_day_html",
                                    "asset_id": aid,
                                    "msg": "unpaired fund dossier computed cross-day 同日折溢价 in HTML",
                                })

                        if kind == "otc_fund" and "场内折溢价：不适用" not in dl_html:
                            errors.append({
                                "rule": "otc_fund_na",
                                "asset_id": aid,
                                "msg": "otc_fund missing 场内折溢价：不适用",
                            })

                # Validate every asset-news.html?asset_id=... deep link across all built HTML files
                for html_file in sorted(site_dir.rglob("*.html")):
                    rel = str(html_file.relative_to(site_dir))
                    text = html_file.read_text(encoding="utf-8")
                    for raw_id in re.findall(r'asset-news\.html\?asset_id=([^"#&]+)', text):
                        deep_links_checked += 1
                        target_id = unquote(raw_id)
                        if target_id not in expected_ids:
                            invalid_deep_links.append(f"{rel}->{target_id}")
                            errors.append({"rule": "invalid_deep_link", "asset_id": target_id, "msg": f"{rel} links to non-existent dossier ID {target_id}"})

                # Cross-page entry & consistency checks
                for pg, marker in (
                    ("screener.html", "仅作 A/H 比较"),
                    ("etfs.html", "asset-news.html?asset_id="),
                    ("channels/bonds.html", "channel_product%3Abonds"),
                    ("channels/qdii_mrf.html", "asset-news.html?asset_id="),
                    ("non-equity-research.html", "asset-news.html"),
                ):
                    p = site_dir / pg
                    ok = p.is_file() and marker in p.read_text(encoding="utf-8")
                    cross_page_checks[pg] = ok
                    if not ok:
                        errors.append({"rule": "cross_page_entry", "msg": f"{pg} missing expected marker {marker}"})

    total = len(assets)
    passed = len(errors) == 0
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "profile": site_profile,
        "lab_card_check": lab_card_check,
        "passed": passed,
        "summary": {
            "profile": site_profile,
            "lab_card_check": lab_card_check,
            "total_assets": total,
            "registered_assets": reg_count,
            "watch_only_assets": watch_count,
            "four_section_complete_cards": complete_cards,
            "four_section_complete_rate": round(complete_cards / total, 6) if total else 0.0,
            "pending_cards": pending_cards,
            "explicit_gap_cards": explicit_gap_cards,
            "explicit_gap_rate": round(explicit_gap_cards / pending_cards, 6) if pending_cards else 1.0,
            "cross_day_violations": cross_day_violations,
            "html_matched_asset_ids": html_matched_asset_ids,
            "html_matched_dossier_ids": html_matched_dossier_ids,
            "deep_links_checked": deep_links_checked,
            "invalid_deep_links": invalid_deep_links,
            "cross_page_checks": cross_page_checks,
            "by_kind": dict(sorted(by_kind.items())),
            "error_count": len(errors),
            "passed": passed,
        },
        "errors": errors,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify all asset dossier cards and cross-page parity.")
    parser.add_argument("--site", type=Path, default=None, help="Optional built _site directory")
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--log-out", type=Path, default=None)
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parents[1]
    report = verify_brief_and_site(repo_root, site_dir=args.site)
    s = report["summary"]
    log_text = (
        f"[verify_card_evidence] generated_at={report['generated_at']} "
        f"profile={report['profile']} lab_card_check={report['lab_card_check']}\n"
        f"total={s['total_assets']} (registered={s['registered_assets']}, watch_only={s['watch_only_assets']})\n"
        f"four_section_complete={s['four_section_complete_cards']}/{s['total_assets']} ({s['four_section_complete_rate']:.2%})\n"
        f"explicit_gap={s['explicit_gap_cards']}/{s['pending_cards']} ({s['explicit_gap_rate']:.2%})\n"
        f"cross_day_violations={s['cross_day_violations']} asset_ids={s['html_matched_asset_ids']} dossier_ids={s['html_matched_dossier_ids']} deep_links_checked={s['deep_links_checked']} invalid_deep_links={len(s['invalid_deep_links'])}\n"
        f"cross_page_checks={s['cross_page_checks']}\n"
        f"errors={s['error_count']} passed={s['passed']}\n"
    )
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.log_out:
        args.log_out.parent.mkdir(parents=True, exist_ok=True)
        args.log_out.write_text(log_text, encoding="utf-8")
    print(log_text, end="")
    return 0 if s["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
