"""Reproduce the U.S. factor graph offline using one verified model capture."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from math import isclose
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import freeze_research_inputs as frozen
    from .fund_observations import premium_observation
    from .gir_core.cas import checked_object_bytes
    from .models_v2.us_news_liquidity_engine import build_us_active_causal_state
else:
    import freeze_research_inputs as frozen
    from fund_observations import premium_observation
    from gir_core.cas import checked_object_bytes
    from models_v2.us_news_liquidity_engine import build_us_active_causal_state


ROOT = Path(__file__).resolve().parents[1]
FILES = {
    key: frozen.MODEL_FILES[key] for key in (
        "market_state", "gold_snapshot", "core_klines", "etf_crossborder_klines",
        "policy_calendar", "etf_universe",
    )
}
EDITION_GROUPS = ("edition_disclosures", "edition_inventory")


def replay(root, known_at, *, edition_id=None):
    capture = frozen.replay_inputs(root, known_at, edition_id=edition_id)
    if capture is None:
        raise ValueError("指定截点前没有封存的美股因子输入")
    edition = capture["edition_id"]
    frozen.manifest_path(edition)
    paths = FILES | {key: frozen.STATE / key / edition / "latest.json" for key in EDITION_GROUPS}
    paths.update(frozen.right_receipt_paths(capture["inputs"]["gold_snapshot"], capture["inputs"]["market_state"]))
    hashes = capture["source_sha256"]
    for relative in frozen.event_material_paths(capture["inputs"]["policy_calendar"]):
        key = f"news_material:{relative.as_posix()}"
        if key in hashes:
            paths[key] = relative
    missing = sorted(paths.keys() - hashes.keys())
    if missing:
        raise ValueError("封存缺少美股因子输入 " + ", ".join(missing))

    with TemporaryDirectory(prefix="gir-us-factor-replay-") as tmp:
        replay_root = Path(tmp)
        for key, path in paths.items():
            source = frozen._model_object_path(root, hashes[key])
            if source is None:
                raise FileNotFoundError(f"封存对象缺失 {key}")
            dest = replay_root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            content = checked_object_bytes(source)
            if key in EDITION_GROUPS:
                (dest.parent / (hashes[key] + ".json")).write_bytes(content)
                dest.write_bytes(frozen.encoded({"sha256": hashes[key]}))
            else:
                dest.write_bytes(content)
        frozen.verified_right_receipts(replay_root, capture["inputs"]["gold_snapshot"], capture["inputs"]["market_state"])
        result = build_us_active_causal_state(
            replay_root, _legacy_direction_replay=capture["inputs"].get("equity_financial_releases") is None,
        )

    return {
        "scope": "美股五环冲击子模型，复算封存的新闻、量化、披露和基金目录输入",
        "limits": "经济截点与整组文件实收封存时刻分别记录。校验整组封存对象，按清单复算。完整估值、公告的原始披露覆盖和场内同刻净值凭证需另核。",
        "known_at": frozen.instant(known_at).isoformat(),
        "edition_id": edition,
        "economic_cutoff": result["as_of_cst"],
        "captured_at": capture["captured_at"],
        "source_sha256": {key: hashes[key] for key in paths},
        **source_coverage(
            capture["inputs"]["edition_disclosures"], result["etf_meta"].values(),
            capture["inputs"]["etf_universe"], capture["inputs"]["edition_inventory"], result["as_of_cst"],
        ),
        "result_sha256": frozen.digest(frozen.encoded(result)),
        "model_output": result,
    }


def source_coverage(disclosures, etfs, catalogue, inventory, cutoff):
    filings = [row for row in disclosures["rows"] if row["key"].startswith("us-stock:")]
    catalogue_by_code = {row["code"]: row for row in catalogue["etfs"]}
    inventory_by_code = {row["code"]: row for row in inventory["rows"]}
    legacy_catalogue_codes = []
    for fund in etfs:
        code = fund["code"]
        raw = inventory_by_code.get(code, {})
        day, close = raw.get("day"), raw.get("close")
        observation = premium_observation(raw, day, cutoff) or premium_observation(
            catalogue_by_code.get(code, {}), day, cutoff,
        )
        if (observation and observation.get("source_kind") == "catalogue_observation"
                and (close is None or isclose(close, observation["close"], abs_tol=0.0005))):
            legacy_catalogue_codes.append(code)
    catalogue_codes = sorted(row["code"] for row in etfs
                             if (row["iopv_observation"] or {}).get("source_kind") == "catalogue_observation")
    verified_iopv_codes = sorted(row["code"] for row in etfs
                                 if (row.get("premium_input_evidence") or {}).get("basis") == "dated_iopv")
    other_iopv_codes = sorted(row["code"] for row in etfs if row["iopv_observation"]
                              and row["code"] not in catalogue_codes and row["code"] not in verified_iopv_codes)
    return {
        "disclosure_coverage": {
            "recorded": len(filings),
            "status_counts": dict(Counter(row["status"] for row in filings)),
            "unavailable_reasons": dict(Counter(row.get("issue") or "未注明" for row in filings
                                                if row["status"] == "unavailable")),
            "usable_documents": sum(len(row.get("documents") or []) for row in filings
                                    if row["status"] == "checked"),
        },
        "etf_coverage": {
            "recorded": len(etfs),
            "same_day_nav_records": sum(row["iopv_source"] == "verified_nav" for row in etfs),
            "without_compatible_reference": sum(row["iopv_source"] == "nav_unavailable" for row in etfs),
            "catalogue_iopv_codes": catalogue_codes,
            "legacy_catalogue_iopv_codes": sorted(legacy_catalogue_codes),
            "verified_same_time_iopv_codes": verified_iopv_codes,
            "other_iopv_codes_requiring_source_check": other_iopv_codes,
            "limits": "同刻参考净值或同日单位净值须有收盘和净值的数值凭证且在分析截点前实际收到。目录文字只提供读者线索。",
        },
    }


def block_network(event, _args):
    if event.startswith("socket.") or event in {"subprocess.Popen", "os.system", "os.posix_spawn", "os.exec"}:
        raise RuntimeError("历史回放进程不允许联网")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--known-at", required=True, help="须带时区的历史查询截点")
    parser.add_argument("--edition", help="精确期号（含修订尾号），缺档时停止")
    args = parser.parse_args()
    sys.addaudithook(block_network)
    print(json.dumps(replay(ROOT, args.known_at, edition_id=args.edition), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
