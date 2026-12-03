"""Register paired forecasts and settle them in an explicitly selected external research archive."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, time, timezone
from functools import partial
from pathlib import Path
import json

if __package__:
    from . import news_increment_trial as study
    from .gir_core.cas import read_cas_bytes, validate_sha256
    from .gir_core.json_io import canonical_bytes, sha256_bytes
    from .gir_core.news_materials import event_material_paths, read_material
    from .providers import us_cash_calendar
    from .source_links import is_https_source
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import news_increment_trial as study
    from gir_core.cas import read_cas_bytes, validate_sha256
    from gir_core.json_io import canonical_bytes, sha256_bytes
    from gir_core.news_materials import event_material_paths, read_material
    from providers import us_cash_calendar
    from source_links import is_https_source
    from state_transaction import install_locked, state_read_lock, state_write_lock


def now():
    return datetime.now(timezone.utc)


def _clock(value):
    return study.trials.old.stamp(value)


def _archive(path):
    path = path.resolve()
    if path.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Use a dedicated archive outside the project checkout")
    return path


def _fields(document, keys):
    if not isinstance(document, dict) or set(document) != set(keys.split()):
        raise ValueError("Incomplete or unexpected fields in paired forecast archive")


def _object_path(root, digest):
    return root / "objects" / (validate_sha256(digest) + ".json")


def _new_object(root, writes, raw):
    digest = sha256_bytes(raw)
    path = _object_path(root, digest)
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError("Existing object differs from its digest")
    else:
        writes[path] = raw
    return digest


def _us_cash_window(pair):
    # New adapters must register their own official session calendar before accepting other venues.
    if (pair.target.asset_family not in {"stock", "equity_index", "sector", "fund"}
            or pair.target.market != "us-stock" or pair.target.session_timezone != "America/New_York"
            or pair.target.horizon_sessions > 252):
        raise ValueError("This producer adapter supports U.S. cash-market horizons only")
    local = us_cash_calendar.NEW_YORK
    start, finish = (x.astimezone(local).date() for x in (pair.origin_close, pair.target_close))
    if not 0 < (finish - start).days <= 400:
        raise ValueError("Invalid cash session period")
    sessions, notices = us_cash_calendar.completed_sessions(start.isoformat(), finish.isoformat(),
                                                            pair.target_close.isoformat())
    if (not sessions or sessions[0] != start.isoformat() or sessions[-1] != finish.isoformat()
            or len(sessions) != pair.target.horizon_sessions + 1
            or any(n["published_date"] >= pair.issued.astimezone(local).date().isoformat() for n in notices)):
        raise ValueError("Declared horizon does not match the available exchange calendar")
    if pair.issued >= study.trials.equity_trial_clock.strict_us_deadline(sessions[1]):
        raise ValueError("Registration must precede the first target session's overnight trading window")
    for instant, day in ((pair.origin_close, start), (pair.target_close, finish)):
        half = day.isoformat() in us_cash_calendar.HALF_DAYS[day.year]
        if instant.astimezone(local).time() != time(13 if half else 16):
            raise ValueError("Origin or target is not the registered exchange close")


def _pair(code, inputs_raw, forecasts_raw, registered):
    inputs, arms = json.loads(inputs_raw), json.loads(forecasts_raw)
    _fields(inputs, "target instrument origin_close target_close origin_value captured_at events features endpoint")
    _fields(arms, "model_sha256 input_sha256 computed_at without_news with_news uses_surprise")
    _fields(inputs["target"], "asset_family market horizon_sessions target unit basis method protocol session_timezone")
    if (not code or sha256_bytes(code) != arms["model_sha256"] or sha256_bytes(inputs_raw) != arms["input_sha256"]
            or not isinstance(inputs["features"], dict) or not inputs["features"]
            or not isinstance(inputs["events"], list) or type(arms["uses_surprise"]) is not bool):
        raise ValueError("Both forecast arms must bind the identical model and frozen input bytes")
    issued = _clock(registered)
    origin = _clock(inputs["origin_close"])
    if not origin <= _clock(inputs["captured_at"]) <= _clock(arms["computed_at"]) <= issued:
        raise ValueError("Model input, calculation or first registration time is inconsistent")
    if not study._finite(inputs["origin_value"]):
        raise ValueError("A finite origin observation is required")
    endpoint = inputs["endpoint"]
    _fields(endpoint, "source_url source_unit rows instrument observed_at close_value unit basis")
    if (not is_https_source(endpoint["source_url"], published_source=True, direct=True) or not all(type(v) is str and v.strip() for v in endpoint.values())
            or len({endpoint[k] for k in ("instrument", "observed_at", "close_value", "unit", "basis")}) != 5):
        raise ValueError("Terminal provider fields, URL and unit must be fixed at registration")
    spec = study.Target(**inputs["target"])
    if ((spec.target == "yield_bp" and endpoint["source_unit"] != "basis_points")
            or (spec.target == "close_price" and endpoint["source_unit"] != spec.unit)
            or (spec.target == "return_pct" and inputs["origin_value"] <= 0)):
        raise ValueError("Source unit or origin does not match registered target")
    spec = replace(spec, method=spec.method + "@" + arms["model_sha256"])
    pair = study.Pair(spec, inputs["instrument"], origin, issued, _clock(inputs["target_close"]),
                      arms["without_news"], arms["with_news"], tuple(inputs["events"]),
                      origin_value=inputs["origin_value"], uses_surprise=arms["uses_surprise"])
    study._validate(pair)
    _us_cash_window(pair)
    return pair, _clock(inputs["captured_at"]), endpoint


def _registration_key(pair):
    session = pair.origin_close.astimezone(study.ZoneInfo(pair.target.session_timezone)).date()
    return sha256_bytes(canonical_bytes([asdict(pair.target), pair.instrument, str(session)]))


def register(directory, model, inputs, forecasts, material_root):
    root = _archive(directory)
    root.mkdir(parents=True, exist_ok=True)
    with state_write_lock(root):
        stamp = now().isoformat()
        # An exact retry uses its original first registration, including after market opens.
        calculation = json.loads(forecasts)["computed_at"]
        preview, _, _ = _pair(model, inputs, forecasts, calculation)
        pointer = root / "registrations" / (_registration_key(preview) + ".json")
        if pointer.exists():
            existing = json.loads(pointer.read_bytes())
            refs = [sha256_bytes(raw) for raw in (model, inputs, forecasts)]
            if [existing.get(k) for k in ("model", "inputs", "forecasts")] != refs:
                raise ValueError("Economic forecast was already registered")
            digest, _, _ = _load_registration(root, pointer)
            return digest
        pair, captured, _ = _pair(model, inputs, forecasts, stamp)
        read = partial(read_material, material_root)
        if not all(study._event_evidence(replace(pair, issued=clock), read)[1] for clock in {captured, pair.issued}):
            raise ValueError("Directional event or surprise lacks visible bound source material at input freeze")
        writes = {}
        for path in event_material_paths({"event_records": pair.events}):
            packet = read(path)
            if _new_object(root, writes, packet) != path.stem:
                raise ValueError("News material digest mismatch")
        refs = [_new_object(root, writes, raw) for raw in (model, inputs, forecasts)]
        receipt = canonical_bytes(dict(schema=1, registered_at=stamp, model=refs[0], inputs=refs[1], forecasts=refs[2]))
        writes[pointer] = receipt
        install_locked(root, list(writes.items()))
        return sha256_bytes(receipt)


def _settled(pair, endpoint, outcome_raw, source_raw, stamp):
    doc = json.loads(outcome_raw)
    _fields(doc, "received_at url source_sha256 byte_length")
    if (endpoint["source_url"] != doc["url"] or sha256_bytes(source_raw) != doc["source_sha256"]
            or type(doc["byte_length"]) is not int or len(source_raw) != doc["byte_length"]):
        raise ValueError("Terminal provider bytes differ from the predeclared source and receipt")
    received, installed = _clock(doc["received_at"]), _clock(stamp)
    rows = json.loads(source_raw)[endpoint["rows"]]
    if not isinstance(rows, list):
        raise ValueError("Terminal source lacks the predeclared observation array")
    matched = [row[endpoint["close_value"]] for row in rows if isinstance(row, dict)
               and row.get(endpoint["instrument"]) == pair.instrument
               and row.get(endpoint["basis"]) == pair.target.basis
               and row.get(endpoint["unit"]) == endpoint["source_unit"]
               and _clock(row[endpoint["observed_at"]]) == pair.target_close]
    if (not pair.target_close <= received <= installed or len(matched) != 1 or not study._finite(matched[0])):
        raise ValueError("Missing, ambiguous or mistimed terminal observation at the frozen target close")
    value, origin = matched[0], pair.origin_value
    if pair.target.target == "direction_up":
        value = int(value > origin)
    elif pair.target.target == "return_pct":
        if origin <= 0:
            raise ValueError("Percentage return requires a positive origin level")
        value = (value / origin - 1) * 100
    # For yield_bp the normalized source value is already in basis points; price uses its native unit.
    settled = replace(pair, outcome=value, outcome_received=installed)
    study._validate(settled)
    return settled


def _load_registration(root, path):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    _fields(receipt, "schema registered_at model inputs forecasts")
    if receipt["schema"] != 1 or raw != canonical_bytes(receipt):
        raise ValueError("Invalid registration receipt")
    parts = [read_cas_bytes(root / "objects", receipt[k]) for k in ("model", "inputs", "forecasts")]
    pair, captured, endpoint = _pair(*parts, receipt["registered_at"])
    if _registration_key(pair) != path.stem:
        raise ValueError("Registration identity mismatch")
    reader = lambda p: read_cas_bytes(root / "objects", p.stem)
    if not all(study._event_evidence(replace(pair, issued=clock), reader)[1] for clock in {captured, pair.issued}):
        raise ValueError("Frozen news material cannot reproduce the admitted event")
    return sha256_bytes(raw), pair, endpoint


def settle(directory, registration, observation, source_raw):
    root = _archive(directory)
    validate_sha256(registration)
    with state_write_lock(root):
        for file in (root / "registrations").glob("*.json"):
            if sha256_bytes(file.read_bytes()) == registration:
                _, pair, endpoint = _load_registration(root, file)
                break
        else:
            raise ValueError("No such registered forecast")
        stamp = now().isoformat()
        _settled(pair, endpoint, observation, source_raw, stamp)
        writes = {}
        source = _new_object(root, writes, observation)
        _new_object(root, writes, source_raw)
        pointer = root / "settlements" / (registration + ".json")
        if pointer.exists():
            if json.loads(pointer.read_bytes()).get("observation") == source:
                return
            raise ValueError("Target has already been settled")
        writes[pointer] = canonical_bytes(dict(registration=registration, recorded_at=stamp, observation=source))
        install_locked(root, list(writes.items()))


def archive_pairs(directory):
    root = _archive(directory)
    with state_read_lock(root):
        pairs = {}
        endpoints = {}
        for file in sorted((root / "registrations").glob("*.json")):
            digest, pair, endpoint = _load_registration(root, file)
            pairs[digest] = pair
            endpoints[digest] = endpoint
        for file in sorted((root / "settlements").glob("*.json")):
            packet = json.loads(file.read_bytes())
            _fields(packet, "registration recorded_at observation")
            if file.stem != packet["registration"] or file.stem not in pairs:
                raise ValueError("Settlement has no matching registration")
            raw = read_cas_bytes(root / "objects", packet["observation"])
            source_raw = read_cas_bytes(root / "objects", json.loads(raw)["source_sha256"])
            pairs[file.stem] = _settled(pairs[file.stem], endpoints[file.stem], raw, source_raw, packet["recorded_at"])
        return list(pairs.values())


def archive_report(directory, cutoff):
    root = _archive(directory)
    return study.evaluate(archive_pairs(root), known_at=cutoff,
                          material_reader=lambda path: read_cas_bytes(root / "objects", path.stem))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    modes = parser.add_subparsers(dest="mode", required=True)
    issue = modes.add_parser("register")
    for field in ("model", "inputs", "forecasts", "material-root"):
        issue.add_argument("--" + field, type=Path, required=True)
    close = modes.add_parser("settle")
    close.add_argument("--registration", required=True)
    close.add_argument("--receipt", type=Path, required=True)
    close.add_argument("--source", type=Path, required=True)
    report = modes.add_parser("report")
    report.add_argument("--known-at", required=True)
    args = parser.parse_args()
    if args.mode == "register":
        print(register(args.archive, args.model.read_bytes(), args.inputs.read_bytes(),
                       args.forecasts.read_bytes(), args.material_root))
    elif args.mode == "settle":
        settle(args.archive, args.registration, args.receipt.read_bytes(), args.source.read_bytes())
    else:
        print(json.dumps(archive_report(args.archive, _clock(args.known_at)), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
