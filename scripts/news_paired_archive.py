"""Register paired forecasts and settle them in an explicitly selected external research archive."""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
import json

if __package__:
    from . import news_increment_trial as study
    from .gir_core.cas import read_cas_bytes, validate_sha256
    from .gir_core.json_io import canonical_bytes, sha256_bytes
    from .gir_core.news_materials import event_material_paths, read_material
    from .source_links import is_https_source
    from .state_transaction import install_locked, state_read_lock, state_write_lock
else:
    import news_increment_trial as study
    from gir_core.cas import read_cas_bytes, validate_sha256
    from gir_core.json_io import canonical_bytes, sha256_bytes
    from gir_core.news_materials import event_material_paths, read_material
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


_SUPPORTED_FOUR_ARM_ALGORITHMS = {
    "v4": canonical_bytes({"algorithm": "issuer-guidance-four-arm-v4", "prior": 10}),
    "v5": canonical_bytes({"algorithm": study.PROTOCOL_V5, "prior": 10}),
}


def _four_arm_baselines(inputs, code, captured, opening, *, v5=False):
    expected_code = _SUPPORTED_FOUR_ARM_ALGORITHMS["v5" if v5 else "v4"]
    if code != expected_code:
        raise ValueError("Four-arm replay requires the supported model definition")
    features = inputs["features"]
    _fields(features, "price financial")
    probabilities = []
    for name in ("price", "financial"):
        feature = features[name]
        _fields(feature, "instrument observed_at received_at wins samples source_url source_rows")
        observed, received = _clock(feature["observed_at"]), _clock(feature["received_at"])
        wins, n = feature["wins"], feature["samples"]
        rows = feature["source_rows"]
        if (feature["instrument"] != inputs["instrument"]
                or not is_https_source(feature["source_url"], published_source=True, direct=True)
                or not observed <= received <= captured or observed > opening
                or type(wins) is not int or type(n) is not int or n < 1
                or not isinstance(rows, list) or len(rows) != n):
            raise ValueError("Four-arm input counts, instrument or evidence clocks do not match")
        last = None
        for row in rows:
            _fields(row, "target_completed_at received_at up")
            matured, known = _clock(row["target_completed_at"]), _clock(row["received_at"])
            if (type(row["up"]) is not int or row["up"] not in (0, 1)
                    or not matured <= observed or not matured <= known <= received
                    or last is not None and matured <= last):
                raise ValueError("Training outcomes must have completed and arrived before the forecast")
            last = matured
        if sum(row["up"] for row in rows) != wins:
            raise ValueError("Four-arm input counts differ from retained observations")
        probabilities.append((wins + 10 * (probabilities[-1] if probabilities else .5)) / (n + 10))
    return probabilities


def _pair(code, inputs_raw, forecasts_raw, registered):
    inputs, arms = json.loads(inputs_raw), json.loads(forecasts_raw)
    _fields(inputs, "target instrument origin_close target_close origin_value captured_at events features endpoint")
    proto_name = inputs["target"].get("protocol")
    v5 = study.is_v5_protocol(proto_name)
    four_arm = proto_name == study.FOUR_ARM_PROTOCOL or v5
    _fields(arms, "model_sha256 input_sha256 computed_at without_news with_news uses_surprise"
            + (" price news surprise_event_ids" if four_arm else ""))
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
    if v5:
        calendar_rules = study.default_cash_calendar_rules(spec.market)
        closes, deadline = study.official_cash_window(pair, calendar_rules=calendar_rules)
        window_mode = {
            "us-stock": "official_us_cash",
            "hk-stock": "official_hk_cash",
            "a-share": "official_cn_cash",
        }[spec.market]
    else:
        calendar_rules = ()
        closes, deadline = study.official_us_cash_window(pair)
        window_mode = "official_us_cash"
    if four_arm:
        if spec.target != "direction_up":
            raise ValueError("The reviewed four-arm producer forecasts cash price direction only")
        captured = _clock(inputs["captured_at"])
        price, financial = _four_arm_baselines(inputs, code, captured, origin, v5=v5)
        if (arms["price"], arms["without_news"]) != (price, financial):
            raise ValueError("Four-arm baselines cannot be reproduced from frozen inputs")
        pair = replace(pair, arms=study.ArmForecasts(price, financial, arms["news"], arms["with_news"],
                                                    tuple(arms["surprise_event_ids"])),
                       window=study.ForecastWindow(window_mode, captured, deadline, closes, calendar_rules))
    study._validate(pair)
    return pair, _clock(inputs["captured_at"]), endpoint


def _validate_news(pair, captured, reader):
    if not all(study._event_evidence(replace(pair, issued=clock), reader)[1] for clock in {captured, pair.issued}):
        return False
    if pair.arms is None:
        return True
    if not study._verified_arms(pair, reader):
        return False
    v5 = study.is_v5_protocol(pair.target.protocol)
    visible = study.stock_news_trial.eligible_events(
        {"event_records": pair.events}, captured.isoformat(), require_material=True,
        material_reader=reader, four_arm=True, v5=v5,
    )
    row = {"key": pair.instrument, "horizon": pair.target.horizon_sessions, "target": "absolute",
           "probability": pair.baseline, "price_probability": pair.arms.price}
    if pair.target.horizon_sessions not in (1, 5):
        return False
    rebuilt = study.stock_news_trial.forecasts([row], visible, four_arm=True)[pair.instrument, pair.target.horizon_sessions]
    return (all(rebuilt[key] == getattr(pair.arms, key) for key in study.stock_news_trial.ARMS)
            and tuple(rebuilt["surprise_event_ids"]) == pair.arms.surprise_event_ids
            and rebuilt["event_ids"] == sorted(e["event_id"] for e in pair.events))


def _cash_execution(pair, evidence, endpoint, received):
    """Read the paired, normalized quote and cost evidence from the terminal source."""
    if pair.target.horizon_sessions == 1:
        if evidence is not None:
            raise ValueError("No complete holding session remains after the first close")
        return None, "no_complete_holding_session_after_entry"
    if evidence is None:
        return None, None
    _fields(evidence, "instrument unit basis state entry exit")
    if (evidence["instrument"] != pair.instrument or evidence["unit"] != endpoint["source_unit"]
            or evidence["basis"] != pair.target.basis):
        raise ValueError("Execution does not match the registered instrument, unit and price basis")
    if evidence["state"] in {"halted", "not_accessible", "no_executable_size"}:
        if evidence["entry"] is not None or evidence["exit"] is not None:
            raise ValueError("An excluded execution cannot declare matched quotes")
        return None, evidence["state"]
    if evidence["state"] != "executable_quotes":
        raise ValueError("Unknown execution state")
    values = []
    fees = ("commission_bps", "tax_bps", "extra_slippage_bps")
    for quote, side, instant in ((evidence["entry"], "ask", pair.window.closes[1]),
                                 (evidence["exit"], "bid", pair.target_close)):
        _fields(quote, "observed_at side price size commission_bps tax_bps extra_slippage_bps")
        if (_clock(quote["observed_at"]) != instant or quote["side"] != side
                or not all(study._finite(quote[k]) and quote[k] > 0 for k in ("price", "size"))
                or quote["size"] < 1
                or any(not study._finite(quote[k]) or quote[k] < 0 for k in fees)):
            raise ValueError("Execution quote time, available size or explicit trading costs are invalid")
        values.append((quote["price"], sum(quote[k] for k in fees)))
    return study.Execution(pair.window.closes[1], pair.target_close, received,
                           values[0][0], values[1][0], values[0][1], values[1][1]), None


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
        if not _validate_news(pair, captured, read):
            raise ValueError("Directional event or surprise lacks visible bound source material at input freeze")
        writes = {}
        for path in event_material_paths({"event_records": pair.events}):
            packet = read(path)
            if _new_object(root, writes, packet) != path.stem:
                raise ValueError("News material digest mismatch")
        refs = [_new_object(root, writes, raw) for raw in (model, inputs, forecasts)]
        receipt = canonical_bytes(dict(schema=2 if pair.arms is not None else 1, registered_at=stamp,
                                       model=refs[0], inputs=refs[1], forecasts=refs[2]))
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
    document = json.loads(source_raw)
    rows = document[endpoint["rows"]]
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
    if pair.arms is not None:
        execution, reason = _cash_execution(pair, document.get("execution"), endpoint, received)
        settled = replace(settled, execution=execution, execution_exclusion=reason)
    study._validate(settled)
    return settled


def _load_registration(root, path):
    raw = path.read_bytes()
    receipt = json.loads(raw)
    _fields(receipt, "schema registered_at model inputs forecasts")
    if receipt["schema"] not in (1, 2) or raw != canonical_bytes(receipt):
        raise ValueError("Invalid registration receipt")
    parts = [read_cas_bytes(root / "objects", receipt[k]) for k in ("model", "inputs", "forecasts")]
    pair, captured, endpoint = _pair(*parts, receipt["registered_at"])
    if _registration_key(pair) != path.stem or receipt["schema"] != (2 if pair.arms is not None else 1):
        raise ValueError("Registration identity mismatch")
    reader = lambda p: read_cas_bytes(root / "objects", p.stem)
    if not _validate_news(pair, captured, reader):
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
