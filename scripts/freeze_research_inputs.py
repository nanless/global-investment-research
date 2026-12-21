"""Bind research actually available at an edition cutoff to its optional blind-review evidence."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

if __package__:
    from .gir_core.cas import cas_path, checked_object_bytes, read_cas_bytes, write_cas_bytes
    from .gir_core.news_materials import event_material_paths
    from .gir_core.gold_replay import GOLD_KEYS, right_receipt_paths, verified_right_receipts
    from .gir_core.time_cst import EDITION_ID_RE
    from . import quote_sessions
    from . import a_share_industries, company_event_research, forecast_research, market_observations
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    from gir_core.cas import cas_path, checked_object_bytes, read_cas_bytes, write_cas_bytes
    from gir_core.news_materials import event_material_paths
    from gir_core.gold_replay import GOLD_KEYS, right_receipt_paths, verified_right_receipts
    from gir_core.time_cst import EDITION_ID_RE
    import quote_sessions
    import a_share_industries, company_event_research, forecast_research, market_observations
    from state_transaction import install_locked, state_read_lock, state_write_lock


ROOT = Path(__file__).resolve().parents[1]
STATE = Path("equity/state")
FINANCIAL_RELEASES = STATE / "equity_financial_evidence.json"
MARKET_STATE = STATE / "market_state.json"
FOLDER = STATE / "frozen_research"
POINTER = "frozen_research_inputs"
CST = ZoneInfo("Asia/Shanghai")
FIRST_SLOT = "2026-11-30_0730"
GROUPS = ("market_observations", "a_share_industries", "companies", "events",
          "forecast_ledger", "sector_drivers", "forecast_study")
STUDY_FILES = (forecast_research.CORE, forecast_research.OBS, forecast_research.cross_market.INPUT,
               forecast_research.LEDGER)
STATIC_FILES = {"sector_drivers": STATE / "sector_drivers.json", "forecast_study": forecast_research.SUMMARY}
SECTOR_DRIVERS_V2_CUTOVER_EDITION = "2026-12-17_0000"
SECTOR_DRIVERS_V2_CUTOVER = SECTOR_DRIVERS_V2_CUTOVER_EDITION
SECTOR_DRIVERS_V2_CUTOVER_AT = datetime(2026, 12, 17, 0, 0, tzinfo=CST)
SECTOR_DRIVERS_V2 = STATE / "sector_drivers_v2.json"


def _sector_drivers_relative_path(
    root: Path,
    edition_id: str | None = None,
    now_cst: datetime | None = None,
) -> Path:
    if not (root / SECTOR_DRIVERS_V2).is_file():
        return STATIC_FILES["sector_drivers"]
    if edition_id is not None:
        return (
            SECTOR_DRIVERS_V2
            if str(edition_id)[:15] >= SECTOR_DRIVERS_V2_CUTOVER_EDITION
            else STATIC_FILES["sector_drivers"]
        )
    ed = ""
    if (root / MARKET_STATE).is_file():
        try:
            ed = str(read_json(root / MARKET_STATE).get("edition_id") or "")
        except (OSError, ValueError):
            ed = ""
    if ed and ed[:15] >= SECTOR_DRIVERS_V2_CUTOVER_EDITION:
        return SECTOR_DRIVERS_V2
    effective_now = now_cst if now_cst is not None else datetime.now(CST)
    if effective_now.tzinfo is None:
        effective_now = effective_now.replace(tzinfo=CST)
    else:
        effective_now = effective_now.astimezone(CST)
    if effective_now >= SECTOR_DRIVERS_V2_CUTOVER_AT:
        return SECTOR_DRIVERS_V2
    return STATIC_FILES["sector_drivers"]


def encoded(data):
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False,
                       separators=(",", ":")) + "\n").encode()


def digest(raw):
    return sha256(raw).hexdigest()


def instant(text):
    return forecast_research.timestamp(text)


def manifest_path(edition):
    if not isinstance(edition, str) or not EDITION_ID_RE.fullmatch(edition):
        raise ValueError("期号格式无效")
    date.fromisoformat(edition[:10])
    return FOLDER / "editions" / (edition + ".json")


def object_path(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("研究内容摘要无效")
    return FOLDER / "objects" / value[:2] / (value + ".txt")


def read_json(path):
    return json.loads(path.read_bytes())


def remember(raw, blobs):
    value = digest(raw)
    blobs[value] = raw
    return value


def missing(reason):
    return {"status": "missing", "reason": reason}


def stored(raw, count, blobs, **metadata):
    return {"status": "available", "sha256": remember(raw, blobs), "count": count, **metadata}


def blob_writes(root, blobs):
    writes = []
    for value, raw in blobs.items():
        path = root / object_path(value)
        if path.exists():
            if path.read_bytes() != raw:
                raise ValueError("已有研究内容与文件摘要冲突")
        else:
            writes.append((path, raw))
    return writes


def study_available(obj, dependencies):
    """A forecast for a future session may be known now. Its realized result may not."""
    cutoff = instant(obj["as_of"])
    sources = obj["walk_forward_input_sha256"]
    core = json.loads(dependencies[sources[str(forecast_research.CORE)]])
    market = json.loads(dependencies[sources[str(forecast_research.OBS)]])
    cross = json.loads(dependencies[sources[str(forecast_research.cross_market.INPUT)]])
    ledger = [json.loads(line) for line in dependencies[obj["ledger_sha256"]].splitlines()]
    forecast_research.check_chain(ledger)
    times = [core["generated_at_cst"], market["as_of_cst"], market["retrieved_at"], cross["retrieved_at"]]
    for item in ledger:
        times.append(item["registered_at"])
        times.append(item["observed_at"] if item["kind"] == "observation" else item["issued_at"])
        if item["kind"] == "observation":
            times.append(item["available_at"])
    return (all(instant(stamp) <= cutoff for stamp in times)
            and date.fromisoformat(cross["end"]) <= cutoff.astimezone(CST).date()
            and date.fromisoformat(obj["walk_forward_cutoff_date"]) <= cutoff.astimezone(CST).date())


def trimmed_study_available(report, inputs, ledger):
    cutoff = instant(report["as_of"])
    def closed_through(zone, close):
        local = cutoff.astimezone(ZoneInfo(zone))
        day = local.date() if local.time() >= close else local.date() - timedelta(days=1)
        return day.isoformat()

    limits = {"a_share": closed_through("Asia/Shanghai", time(15)),
              "hk_stock": closed_through("Asia/Hong_Kong", time(16, 10)),
              "us_stock": closed_through("America/New_York", time(16)),
              "japan": closed_through("Asia/Tokyo", time(15, 30)),
              "korea": closed_through("Asia/Seoul", time(15, 30))}
    cross = inputs["cross_market"]
    if (instant(cross["retrieved_at"]) > cutoff or cross["end"] > limits["a_share"]
            or report["walk_forward_cutoff_date"] > cutoff.astimezone(ZoneInfo("America/New_York")).date().isoformat()):
        return False
    if any(max(instant(row["registered_at"]), forecast_research.public_time(row)) > cutoff for row in ledger):
        return False
    symbol_markets = {"idx_SOX": "us_stock", "idx_SPX": "us_stock", "idx_hkHSI": "hk_stock",
                      "idx_sh000300": "a_share", "idx_TOPIX": "japan", "idx_KS11": "korea"}
    groups = [(src["rows"], limits["a_share"]) for src in cross["series"].values()]
    for code, series in inputs["core"]["series"].items():
        groups.append((series["bars"], limits[symbol_markets[code]]))
    for market, section in inputs["industry"]["markets"].items():
        groups.extend((series["series"], limits[market]) for series in [section["benchmark"], *section["sectors"]])
    return all(all(date.fromisoformat(r[0]).isoformat() <= through for r in values) for values, through in groups)


def trimmed_study(root, raw, report, blobs):
    rel = forecast_research.study_snapshot_path(report)
    try:
        snapshot = (root / rel).read_bytes()
        ledger_raw, ledger = forecast_research.read_ledger(root / forecast_research.LEDGER)
        forecast_research.verify_summary_inputs(root, report, ledger_raw, ledger, snapshot)
        if not trimmed_study_available(report, json.loads(snapshot), ledger):
            return missing("冻结输入内存在晚于检验截点的行情或登记信息")
    except (OSError, ValueError, KeyError) as exc:
        return missing("前推检验的冻结行情或登记台账未通过复算：" + str(exc))
    dependencies = {str(rel): remember(snapshot, blobs), str(forecast_research.LEDGER): remember(ledger_raw, blobs)}
    return stored(raw, len(report["walk_forward"]), blobs, dependencies=dependencies, economic_cutoff=report["as_of"])


MODEL_FILES = {
    "market_state": MARKET_STATE, "gold_snapshot": Path("gold/data_snapshot.json"),
    "core_klines": STATE / "klines/core.json", "policy_calendar": STATE / "policy_calendar.json",
    "a_share_industries": STATE / "a_share_industries.json", "etf_universe": STATE / "etf_universe.json",
    "funding_study": STATE / "equity_funding_study.json", "stock_challenger": STATE / "stock_challenger.json",
    "deep_dossiers": STATE / "deep_dossiers.json", "etf_onshore_klines": STATE / "klines/etfs_onshore.json",
    "etf_crossborder_klines": STATE / "klines/etfs_crossborder.json", "stocks_a_klines": STATE / "klines/stocks_a.json",
    "equity_financial_releases": FINANCIAL_RELEASES,
    "ashare_index_rebalance": STATE / "a_share_index_rebalance.json",
    "equity_valuation_method": STATE / "equity_valuation_method.json",
}
MODEL_REQUIRED = ("market_state", "gold_snapshot", "core_klines", "policy_calendar", "a_share_industries", "etf_universe")
MODEL_VERSIONS = FOLDER / "model_versions"


def _model_object_path(root, value):
    legacy = root / object_path(value)
    return legacy if legacy.is_file() else cas_path(legacy.parent, value)


def _model_blob_writes(root, blobs):
    """Reuse existing objects and compress new model inputs without changing their raw digest."""
    writes = []
    for value, raw in blobs.items():
        existing = _model_object_path(root, value)
        if existing is not None:
            if checked_object_bytes(existing) != raw:
                raise ValueError("已有模型输入与文件摘要冲突")
            continue
        _, destination, disk_bytes = write_cas_bytes((root / object_path(value)).parent, raw)
        writes.append((destination, disk_bytes))
    return writes


def _model_input_visible(key, doc, at):
    """Reject dated observations from the future, retaining their unmodified original elsewhere."""
    for field in ("as_of_cst", "generated_at_cst", "retrieved_at", "captured_at"):
        if doc.get(field) and instant(doc[field]) > at:
            return False
    if key == "news_material" or key.startswith("news_material:"):
        return instant(doc["receipt"]["received_at"]) <= at
    if key == "equity_financial_releases":
        if __package__:
            from .models_v2.equity_financial_evidence import releases_available
        else:
            from models_v2.equity_financial_evidence import releases_available
        return releases_available(doc, at)
    if key == "a_share_industries":
        return all(instant(batch["retrieved_at"]) <= at and
                   all(day <= at.astimezone(CST).date().isoformat() for day in batch.get("days", {}))
                   for batch in doc.get("vintages", []))
    if not key.endswith("klines"):
        return True
    for symbol, item in doc.get("series", {}).items():
        market = quote_sessions.INDEX_QUOTE_MARKETS.get(symbol) or {
            "a_index": "a-share", "hk_index": "hk-stock", "us_index": "us-stock",
        }.get(item.get("group"))
        local = at.astimezone(ZoneInfo(quote_sessions.CASH_QUOTE_SESSIONS[market][0]) if market else CST)
        for bar in item.get("bars", []):
            day = date.fromisoformat(bar[0])
            if day > local.date() or (day == local.date() and market and local.time() < quote_sessions.CASH_REGULAR_OPENS[market]):
                return False
    return True


def _pin_ashare_model_dependencies(root, state, refs, blobs):
    """Retain the normal model's cutoff-selected quotes and already verified valuation rows."""
    if __package__:
        from .equity_stock_challenger import reviewed_valuation_assessments
        from .gir_core.market_inputs import select_known_shard
    else:
        from equity_stock_challenger import reviewed_valuation_assessments
        from gir_core.market_inputs import select_known_shard

    cutoff = state["as_of_cst"]
    quotes = {}
    for key, path in MODEL_FILES.items():
        if path.parent != STATE / "klines" or key not in refs:
            continue
        active = blobs[refs[key]]
        _, evidence = select_known_shard(root, path.as_posix(), json.loads(active), digest(active), cutoff)
        quotes[key] = evidence
        if evidence["status"] == "unavailable":
            continue
        if evidence["status"] == "current_file":
            selected = active
        else:
            manifest, witness, shard = [root / p for p in evidence["paths"]]
            selected = shard.read_bytes()
            for proof in (manifest, witness):
                refs[f"quote_proof:{proof.relative_to(root).as_posix()}"] = remember(proof.read_bytes(), blobs)
        if digest(selected) != evidence["sha256"]:
            raise ValueError(f"A 股行情的封存字节与选中摘要不符 {key}")
        refs[f"selected_shard:{key}"] = remember(selected, blobs)
    refs["selected_equity_quote_shards"] = remember(encoded({"as_of_cst": cutoff, "shards": quotes}), blobs)
    if (root / STATE / "valuation_checks/latest.json").is_file():
        reviews = reviewed_valuation_assessments(root, instant(cutoff), market="a-share")
        if reviews is not None:
            refs["reviewed_ashare_valuation"] = remember(
                encoded({"as_of_cst": cutoff, "assessments": reviews}), blobs,
            )


def _model_version(root, at, *, closing=False):
    """Called under the state transaction lock. Capture the original bytes, including legacy JSON."""
    if not all((root / MODEL_FILES[k]).is_file() for k in MODEL_REQUIRED):
        return []
    at = at.astimezone(timezone.utc)
    blobs, refs = {}, {}
    state = read_json(root / MARKET_STATE)
    edition = state["edition_id"]
    manifest_path(edition)
    if instant(state["as_of_cst"]) > at:
        return []
    for key, path in MODEL_FILES.items():
        if not (root / path).is_file():
            continue
        raw = (root / path).read_bytes()
        doc = json.loads(raw)
        if doc.get("edition_id") not in (None, edition) or not _model_input_visible(key, doc, at):
            if key in MODEL_REQUIRED:
                return []
            continue
        refs[key] = remember(raw, blobs)
    gold = json.loads(blobs[refs["gold_snapshot"]])
    for key, relative in verified_right_receipts(root, gold, state).items():
        refs[key] = remember((root / relative).read_bytes(), blobs)
        if refs[key] != relative.stem:
            raise ValueError(f"黄金双轨封存原件摘要不符 {key}")
    if "equity_financial_releases" in refs:
        _pin_ashare_model_dependencies(root, state, refs, blobs)
    policy_calendar = json.loads(blobs[refs["policy_calendar"]])
    for path in event_material_paths(policy_calendar):
        source = root / path
        if source.is_file() and source.resolve() == source:
            raw = source.read_bytes()
            if _model_input_visible("news_material", json.loads(raw), at):
                refs[f"news_material:{path.as_posix()}"] = remember(raw, blobs)
    for key in ("edition_disclosures", "edition_inventory"):
        folder = root / STATE / key / edition
        if (folder / "latest.json").is_file():
            raw = read_cas_bytes(folder, read_json(folder / "latest.json")["sha256"])
            doc = json.loads(raw)
            if doc.get("edition") == edition and instant(doc["captured_at"]) <= at:
                refs[key] = remember(raw, blobs)
    folder = root / MODEL_VERSIONS
    previous = max(folder.glob("*.json"), default=None)
    if previous:
        prior = _read_model_version(previous)
        if prior["sources"] == refs and not closing:
            return _model_blob_writes(root, blobs)
        if instant(prior["captured_at"]) >= at:
            raise ValueError("模型输入的采集时间必须递增")
    receipt = encoded({"schema_version": 1, "edition_id": edition, "captured_at": at.isoformat(),
                       "as_of_cst": state["as_of_cst"], "sources": refs})
    name = at.strftime("%Y%m%dT%H%M%S%fZ") + "-" + digest(receipt) + ".json"
    return [*_model_blob_writes(root, blobs), (folder / name, receipt)]


def _read_model_version(path):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    stamp = instant(receipt["captured_at"]).astimezone(timezone.utc)
    expected = stamp.strftime("%Y%m%dT%H%M%S%fZ") + "-" + digest(raw) + ".json"
    if path.name != expected or receipt.get("schema_version") != 1:
        raise ValueError("模型回放清单的摘要、时间或版本无效")
    return receipt


def _bound_model_manifest(root, edition_id, known_at):
    """Consult only a seal already available at the requested instant."""
    manifest_path(edition_id)
    seal = root / STATE / "edition_research" / edition_id / "evidence.json"
    if not seal.is_file():
        return None
    receipt = read_json(seal)
    if not receipt.get("sealed_at") or instant(receipt["sealed_at"]) > known_at:
        return None
    if receipt.get("edition_id") != edition_id:
        raise ValueError("封存期号不匹配")
    versions = [(Path(key), value) for key, value in receipt["files"].items() if Path(key).parent == MODEL_VERSIONS]
    if not versions:
        return None
    if len(versions) != 1:
        raise ValueError("同一次封口不能引用多个模型版本")
    relative, signature = versions[0]
    version = root / relative
    if not version.is_file():
        raise ValueError("封口所绑定的当刊模型版本缺失")
    if (digest(version.read_bytes()) != signature or not relative.name.endswith("-" + signature + ".json")
            or _read_model_version(version).get("edition_id") != edition_id):
        raise ValueError("封口模型清单的摘要或期号不匹配")
    return signature


def replay_inputs(root, cutoff, *, edition_id=None, manifest_sha256=None):
    """Read a capture known by cutoff. An exact edition/revision never falls back to another."""
    if edition_id is not None:
        manifest_path(edition_id)
    if manifest_sha256 is not None:
        object_path(manifest_sha256)
    end = instant(cutoff if isinstance(cutoff, str) else cutoff.isoformat())
    root = Path(root)
    with state_read_lock(root):
        if edition_id and manifest_sha256 is None:
            manifest_sha256 = _bound_model_manifest(root, edition_id, end)
        limit = end.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        for path in sorted((root / MODEL_VERSIONS).glob("*.json"), reverse=True):
            if path.name.split("-", 1)[0] > limit:
                continue
            if manifest_sha256 is not None and not path.name.endswith("-" + manifest_sha256 + ".json"):
                continue
            doc = _read_model_version(path)
            if edition_id is not None and doc["edition_id"] != edition_id:
                continue
            if instant(doc["as_of_cst"]) > instant(doc["captured_at"]):
                raise ValueError("模型清单早于经济截点")
            if instant(doc["as_of_cst"]) > end or instant(doc["captured_at"]) > end:
                continue
            if not all(key in doc["sources"] for key in MODEL_REQUIRED):
                raise ValueError("模型回放缺少清单规定的核心依赖")
            inputs = dict.fromkeys((*MODEL_FILES, "edition_disclosures", "edition_inventory"))
            for key, sha in doc["sources"].items():
                obj = _model_object_path(root, sha)
                if obj is None:
                    raise FileNotFoundError(f"模型历史输入文件缺失 {key}")
                raw = checked_object_bytes(obj)
                if key in GOLD_KEYS:
                    continue  # Raw D1 originals include a CSV. Do not decode them as model documents.
                inputs[key] = json.loads(raw)
                if not _model_input_visible(key, inputs[key], instant(doc["captured_at"])):
                    raise ValueError(f"模型历史输入超出已记录的采集时刻 {key}")
            if (inputs["market_state"].get("edition_id") != doc["edition_id"]
                    or inputs["market_state"].get("as_of_cst") != doc["as_of_cst"]
                    or any(inputs[key].get("edition_id") not in (None, doc["edition_id"])
                           for key in MODEL_FILES if inputs[key] is not None)):
                raise ValueError("封存模型输入与回放期号或经济截点不一致")
            paths = right_receipt_paths(inputs["gold_snapshot"], inputs["market_state"])
            if (GOLD_KEYS.intersection(doc["sources"]) != paths.keys()
                    or any(doc["sources"][key] != path.stem for key, path in paths.items())):
                raise ValueError("封存清单与黄金双轨凭证不匹配")
            late = sorted(key for key in doc["sources"] if key not in GOLD_KEYS
                          and not _model_input_visible(key, inputs[key], instant(doc["as_of_cst"])))
            return {"edition_id": doc["edition_id"], "captured_at": doc["captured_at"],
                    "as_of_cst": doc["as_of_cst"], "manifest_sha256": digest(path.read_bytes()),
                    "post_cutoff_inputs": late,
                    "inputs": inputs, "source_sha256": dict(doc["sources"])}
    return None


@contextmanager
def replay_gold_root(root, capture):
    """Historical A-share evaluations must never fall through to live gold evidence."""
    inputs = capture["inputs"]
    gold, market = inputs["gold_snapshot"], inputs["market_state"]
    paths = right_receipt_paths(gold, market)
    if not paths:
        yield root
        return
    with TemporaryDirectory(prefix="gir-gold-") as tmp:
        view = Path(tmp).resolve()
        for key, relative in paths.items():
            if capture["source_sha256"].get(key) != relative.stem:
                raise ValueError(f"封存清单与黄金双轨凭证不匹配 {key}")
            source = _model_object_path(root, relative.stem)
            if source is None:
                raise FileNotFoundError(f"模型历史输入文件缺失 {key}")
            dest = view / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(checked_object_bytes(source))
        verified_right_receipts(view, gold, market)
        yield view


def replay_material_reader(root, capture):
    """Load a news receipt from the chosen manifest, without falling through to today's files."""
    def read(path):
        value = capture["source_sha256"].get(f"news_material:{path.as_posix()}")
        source = _model_object_path(root, value) if value else None
        if source is None:
            raise FileNotFoundError(f"模型历史新闻材料未封存 {path}")
        return checked_object_bytes(source)
    return read


def replay_edition_observations(root, cutoff, *, edition_id=None):
    """Return verified price observations sealed by cutoff, optionally for one exact edition."""
    if edition_id is not None:
        manifest_path(edition_id)
    end = instant(cutoff if isinstance(cutoff, str) else cutoff.isoformat())
    root = Path(root)
    with state_read_lock(root):
        candidates = []
        day = end.astimezone(CST).date().isoformat()
        for path in (root / FOLDER / "editions").glob("*.json"):
            # Later calendar dates cannot name a version sealed by the requested day.
            if path.stem[:10] > day or (edition_id is not None and path.stem != edition_id):
                continue
            raw = path.read_bytes()
            receipt = json.loads(raw)
            economic = instant(receipt["as_of_cst"])
            sealed_at = instant(receipt["frozen_at"])
            if max(economic, sealed_at) <= end:
                candidates.append((economic, sealed_at, path.stem, raw, receipt))
        if not candidates:
            raise ValueError("指定截点之前没有已封存的市场观察清单")
        _, _, edition, raw, receipt = max(candidates)
        signature = digest(raw)
        pointer = {"path": manifest_path(edition).as_posix(), "sha256": signature}
        verify_evidence(edition, receipt["as_of_cst"], pointer, lambda rel: (root / rel).read_bytes())
        group = receipt["groups"]["market_observations"]
        if group["status"] != "available":
            raise ValueError("该期市场观察原件未封存")
        snapshot = read_json(root / object_path(group["sha256"]))
        market_observations.verify_snapshot(snapshot)
        if (snapshot["as_of_cst"] != group.get("economic_cutoff")
                or snapshot["retrieved_at"] != group.get("captured_at")
                or instant(snapshot["retrieved_at"]) > instant(receipt["as_of_cst"])):
            raise ValueError("市场观察原件的截点或收件时间与清单不符")
        return {
            "edition_id": edition,
            "as_of_cst": receipt["as_of_cst"],
            "frozen_at": receipt["frozen_at"],
            "manifest_sha256": signature,
            "market_observations_sha256": group["sha256"],
            "snapshot": snapshot,
        }


def capture(root, *, edition_id: str | None = None):
    """Timestamp methods and published studies lacking independent row-level acquisition times."""
    if edition_id is not None:
        manifest_path(edition_id)
    with state_write_lock(root):
        at = datetime.now(timezone.utc)
        now_cst = at.astimezone(CST)
        blobs = {}
        groups = {}
        for key, relative in STATIC_FILES.items():
            target_rel = (
                _sector_drivers_relative_path(root, edition_id=edition_id, now_cst=now_cst)
                if key == "sector_drivers"
                else relative
            )
            if not (root / target_rel).is_file():
                groups[key] = missing("尚未生成对应研究文件")
                continue
            raw = (root / target_rel).read_bytes()
            obj = json.loads(raw)
            if key == "sector_drivers":
                total_count = len(obj["industries"]) + len(obj.get("csi_industries", []))
                groups[key] = stored(raw, total_count, blobs,
                                     factor_families=len(obj.get("factor_families", [])))
                continue
            if obj.get("walk_forward_snapshot_sha256"):
                groups[key] = trimmed_study(root, raw, obj, blobs)
                continue
            refs = obj["walk_forward_input_sha256"]
            expected = {str(p) for p in STUDY_FILES[:-1]}
            if set(refs) != expected:
                raise ValueError("预测检验声明的行情依赖与受支持口径不符")
            refs = {**refs, str(forecast_research.LEDGER): obj["ledger_sha256"]}
            deps = {}
            for rel in STUDY_FILES:
                path = root / rel
                if path.is_file():
                    payload = path.read_bytes()
                    if digest(payload) == refs[str(rel)]:
                        deps[refs[str(rel)]] = payload
                        continue
                break
            else:
                if not study_available(obj, deps):
                    groups[key] = missing("预测检验依赖的行情或结果晚于其声明的截点")
                    continue
                blobs.update(deps)
                groups[key] = stored(raw, len(obj["walk_forward"]), blobs, dependencies=refs,
                                     economic_cutoff=obj["as_of"])
                continue
            groups[key] = missing("前推结果与行情或预测台账的原始字节不一致，需重算")
        model_writes = _model_version(root, at)
        existing = sorted((root / FOLDER / "captures").glob("*.json"))
        if existing and read_json(existing[-1])["groups"] == groups:
            if blob_writes(root, blobs):
                raise ValueError("已有采集凭证的内容缺失")
            if model_writes:
                install_locked(root, model_writes)
            return existing[-1]
        if existing and at <= instant(read_json(existing[-1])["captured_at"]):
            raise ValueError("新采集时刻未晚于已有凭证，保留原始记录")
        receipt = {"schema_version": 1, "captured_at": at.isoformat(), "groups": groups}
        path = root / FOLDER / "captures" / (at.strftime("%Y%m%dT%H%M%S%fZ") + ".json")
        updates = dict(model_writes + blob_writes(root, blobs) + [(path, encoded(receipt))])
        install_locked(root, list(updates.items()))
        return path


def known_capture(root, cutoff, groups):
    unavailable = {}
    for path in sorted((root / FOLDER / "captures").glob("*.json"), reverse=True):
        snap = read_json(path)
        if instant(snap["captured_at"]) > cutoff:
            continue
        for key, row in snap["groups"].items():
            if key in groups:
                continue
            if row.get("status") == "missing":
                unavailable.setdefault(key, {**row, "captured_at": snap["captured_at"]})
                continue
            if row.get("economic_cutoff") and instant(row["economic_cutoff"]) > cutoff:
                continue
            groups[key] = {**row, "captured_at": snap["captured_at"]}
        if all(key in groups for key in STATIC_FILES):
            break
    for key, row in unavailable.items():
        groups.setdefault(key, row)


def visible_rows(records, cutoff, events):
    result = {}
    through = cutoff.astimezone(CST).date().isoformat()
    for key, history in records.items():
        for row in sorted(history, key=lambda item: instant(item["available_at"]), reverse=True):
            if instant(row["available_at"]) > cutoff:
                continue
            if events:
                if row.get("public_at") and instant(row["public_at"]) > cutoff:
                    continue
                # An already announced future calendar date may be retained as a schedule.
                days = [row.get("published_on")]
                if not row.get("scheduled_for"):
                    days.append(row.get("reference_date"))
            else:
                days = [row.get("sector_observed_on"), (row.get("business_profile") or {}).get("as_of")]
                days.extend(x["period_end"] for x in row["exposures"])
            if any(date.fromisoformat(d[:10]).isoformat() > through for d in days if d):
                continue
            if events or row["active"]:
                result[key] = row
            break
    return result


def collect(root, cutoff):
    groups, blobs = {}, {}
    eligible = []
    paths = [root / market_observations.OBSERVATIONS, *(root / market_observations.ARCHIVE).glob("*.json")]
    for path in paths:
        if path.is_file():
            raw = path.read_bytes()
            obj = json.loads(raw)
            economic, acquired = instant(obj["as_of_cst"]), instant(obj["retrieved_at"])
            if max(economic, acquired) <= cutoff:
                eligible.append((economic, acquired, raw))
    if eligible:
        _, _, raw = max(eligible)
        obj = json.loads(raw)
        market_observations.verify_snapshot(obj)
        groups["market_observations"] = stored(raw, sum(m["dispersion"]["covered"] for m in obj["markets"].values()),
                                               blobs, economic_cutoff=obj["as_of_cst"], captured_at=obj["retrieved_at"])
    path = root / a_share_industries.FILE
    if path.is_file():
        store = read_json(path)
        through = cutoff.astimezone(CST).date().isoformat()
        days = a_share_industries.materialize(store, known_at=cutoff, through=through)
        if days:
            batches = [v for v in store["vintages"] if instant(v["retrieved_at"]) <= cutoff
                       and any(d <= through for d in (*v["days"], *v.get("exchange_sessions", [])))]
            data = {k: store[k] for k in ("schema_version", "industries", "fields", "source_url")}
            data["vintages"] = []
            for batch in batches:
                part = {**batch, "days": {d: r for d, r in batch["days"].items() if d <= through}}
                if "exchange_sessions" in part:
                    part["exchange_sessions"] = [d for d in part["exchange_sessions"] if d <= through]
                data["vintages"].append(part)
            groups["a_share_industries"] = stored(encoded(data), len(days), blobs,
                                                  last_session=max(days), captured_at=batches[-1]["retrieved_at"])
    for key, relative in (("companies", company_event_research.COMPANIES), ("events", company_event_research.EVENTS)):
        path = root / relative
        if path.is_file():
            rows = visible_rows(read_json(path)["records"], cutoff, key == "events")
            if rows:
                groups[key] = stored(encoded(rows), len(rows), blobs)
    _, ledger = forecast_research.read_ledger(root / forecast_research.LEDGER)
    visible = [r for r in ledger if max(instant(r["registered_at"]), forecast_research.public_time(r)) <= cutoff]
    if visible:
        groups["forecast_ledger"] = stored(b"".join(encoded(r) for r in visible), len(visible), blobs)
    known_capture(root, cutoff, groups)
    for key in GROUPS:
        groups.setdefault(key, missing("截至该期截点，没有同时符合观察日期和实际入库时间的版本"))
    return groups, blobs


def verify_evidence(edition, cutoff_text, pointer, read):
    relative = manifest_path(edition).as_posix()
    if edition[:15] < FIRST_SLOT or not isinstance(pointer, dict) or pointer.get("path") != relative:
        raise ValueError("研究冻结凭证路径或期号不匹配")
    raw = read(relative)
    if digest(raw) != pointer.get("sha256"):
        raise ValueError("研究冻结清单摘要不匹配")
    obj = json.loads(raw)
    cutoff = instant(cutoff_text)
    if (obj.get("schema_version") != 1 or obj.get("edition_id") != edition
            or obj.get("as_of_cst") != cutoff_text or instant(obj["frozen_at"]) < cutoff
            or set(obj["groups"]) != set(GROUPS)):
        raise ValueError("研究冻结清单的期号、截点或分组无效")
    sealed = object_path(digest(raw)).as_posix()
    if read(sealed) != raw:
        raise ValueError("研究冻结清单与保存时的原文不一致")
    files = {relative: digest(raw), sealed: digest(raw)}
    for key, row in obj["groups"].items():
        for field in ("captured_at", "economic_cutoff"):
            if row.get(field) and instant(row[field]) > cutoff:
                raise ValueError("研究冻结包含晚于出刊截点的记录")
        if row.get("status") == "missing" and row.get("reason") and "sha256" not in row:
            continue
        if row.get("status") != "available" or type(row.get("count")) is not int or row["count"] < 0:
            raise ValueError("研究冻结分组缺少有效记录或缺数说明")
        deps = row.get("dependencies", {})
        if key == "forecast_study":
            study = json.loads(read(object_path(row["sha256"]).as_posix()))
            if study.get("walk_forward_snapshot_sha256"):
                expected = {str(forecast_research.study_snapshot_path(study)): study["walk_forward_snapshot_sha256"]}
            else:
                expected = study["walk_forward_input_sha256"]
                if set(expected) != {str(p) for p in STUDY_FILES[:-1]}:
                    raise ValueError("旧版检验声明的行情来源不完整")
            if deps != {**expected, str(forecast_research.LEDGER): study["ledger_sha256"]}:
                raise ValueError("前推检验缺少复算所需的行情或登记台账")
        for value in [row["sha256"], *deps.values()]:
            rel = object_path(value).as_posix()
            if rel not in files and digest(read(rel)) != value:
                raise ValueError("冻结输入原文摘要不匹配")
            files[rel] = value
    return files


def run(root, edition, mode):
    lock = state_write_lock if mode == "freeze" else state_read_lock
    with lock(root):
        state = read_json(root / MARKET_STATE)
        edition = edition or state["edition_id"]
        target = manifest_path(edition)
        path = root / target
        read = lambda rel: (root / rel).read_bytes()
        if mode == "verify":
            raw = path.read_bytes()
            pointer = (state.get(POINTER) if state["edition_id"] == edition else
                       {"path": target.as_posix(), "sha256": digest(raw)})
            if pointer is None:
                raise ValueError("当前班次尚未绑定研究输入")
            obj = json.loads(raw)
            cutoff_text = state["as_of_cst"] if state["edition_id"] == edition else obj["as_of_cst"]
            verify_evidence(edition, cutoff_text, pointer, read)
            return obj
        if edition != state["edition_id"]:
            raise ValueError("冻结或预览须针对当前 market_state 的期号")
        if mode == "freeze" and edition[:15] < FIRST_SLOT:
            raise ValueError("已签历史班次保留原始凭证，仅可预览")
        cutoff_text = state["as_of_cst"]
        cutoff = instant(cutoff_text)
        if cutoff > datetime.now(timezone.utc):
            raise ValueError("该期信息截点尚未到达")
        if state.get(POINTER) is not None:
            prior_ptr = state[POINTER]
            same_edition_ptr = isinstance(prior_ptr, dict) and prior_ptr.get("path") == target.as_posix()
            if mode != "freeze" or same_edition_ptr or path.exists():
                verify_evidence(edition, cutoff_text, prior_ptr, read)
                return read_json(path)
        if mode == "freeze":
            for metrics in (STATE / "rsi_metrics.json", Path("gold/daily/rsi_metrics.json")):
                if (root / metrics).is_file() and any(
                    item.get("run_id") == edition and item.get("review_closure", {}).get("candidate_sha256")
                    for item in read_json(root / metrics)["runs"]
                ):
                    raise ValueError("该班次已有盲审签收，请使用新修订期号")
        groups, blobs = collect(root, cutoff)
        obj = {"schema_version": 1, "edition_id": edition, "as_of_cst": cutoff_text, "groups": groups}
        if mode == "preview":
            return obj
        if path.exists():
            raise ValueError("同名冻结清单已存在，无法覆盖；请核对班次引用")
        obj["frozen_at"] = datetime.now(timezone.utc).isoformat()
        raw = encoded(obj)
        pointer = {"path": target.as_posix(), "sha256": remember(raw, blobs)}
        staged = {object_path(h).as_posix(): b for h, b in blobs.items()}
        staged[target.as_posix()] = raw
        verify_evidence(edition, cutoff_text, pointer, lambda rel: staged[rel] if rel in staged else read(rel))
        state[POINTER] = pointer
        state_raw = (json.dumps(state, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()
        updates = dict(_model_version(root, datetime.now(timezone.utc)) + blob_writes(root, blobs)
                       + [(path, raw), (root / MARKET_STATE, state_raw)])
        install_locked(root, list(updates.items()))
        return obj


def replay_availability(root, edition_id, known_at):
    """Report verified archive coverage without treating a post-close capture as a live feed."""
    end = instant(known_at)
    root = Path(root)
    report = {"edition_id": edition_id, "known_at": known_at}
    manifest = root / manifest_path(edition_id)
    bound = _bound_model_manifest(root, edition_id, end)
    model = replay_inputs(root, known_at, edition_id=edition_id, manifest_sha256=bound)
    if bound and model is None:
        raise ValueError("封口所绑定的当刊模型版本缺失")
    report["model"] = ({"status": "available", "bound_to_seal": bool(bound),
                        **{k: model[k] for k in ("as_of_cst", "captured_at", "manifest_sha256",
                                                "source_sha256", "post_cutoff_inputs")}}
                       if model else missing("指定时刻前没有该期号的完整模型输入"))
    obj = read_json(manifest) if manifest.is_file() else None
    if obj is None or instant(obj["frozen_at"]) > end:
        report["observations"] = missing("指定时刻前未冻结该期市场观察")
    elif obj["groups"]["market_observations"]["status"] == "missing":
        verify_evidence(edition_id, obj["as_of_cst"], {"path": manifest_path(edition_id).as_posix(),
                        "sha256": digest(manifest.read_bytes())}, lambda path: (root / path).read_bytes())
        report["observations"] = missing(obj["groups"]["market_observations"]["reason"])
    else:
        observations = replay_edition_observations(root, known_at, edition_id=edition_id)
        observations.pop("snapshot")
        report["observations"] = {"status": "available", **observations}
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edition", help="默认取当前 market_state 期号")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", action="store_true", help="只读预览本期截点实际可用的输入")
    modes.add_argument("--verify", action="store_true", help="校验冻结清单及逐项输入的摘要")
    modes.add_argument("--capture", action="store_true", help="在出刊截点前保存行业方法和预测检验的原始字节")
    modes.add_argument("--replay", action="store_true", help="只读核对指定期号和实收时点的模型及观察资料")
    parser.add_argument("--known-at", help="带时区的回放查询时间，须与 --replay 和 --edition 合用")
    args = parser.parse_args(argv)
    try:
        if args.replay:
            if not args.edition or not args.known_at:
                raise ValueError("--replay 须指定 --edition 和 --known-at")
            report = replay_availability(ROOT, args.edition, args.known_at)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if all(report[k]["status"] == "available" for k in ("model", "observations")) else 1
        if args.known_at is not None:
            raise ValueError("--known-at 仅用于 --replay")
        if args.capture:
            print(capture(ROOT, edition_id=args.edition).relative_to(ROOT))
        else:
            mode = "preview" if args.preview else "verify" if args.verify else "freeze"
            result = run(ROOT, args.edition, mode)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        print(f"freeze_research_inputs: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
