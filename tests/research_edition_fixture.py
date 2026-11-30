"""Build a self-contained edition freeze for fixtures that exercise other publication gates."""

from scripts import freeze_research_inputs as freeze


def bind_empty_research(root, state):
    edition = state["edition_id"]
    slot = edition.split("_")[1]
    cutoff = state.setdefault("as_of_cst", f"{edition[:10]}T{slot[:2]}:{slot[2:]}:00+08:00")
    manifest = {"schema_version": 1, "edition_id": edition, "as_of_cst": cutoff, "frozen_at": cutoff,
                "groups": {key: {"status": "missing", "reason": "该测试使用独立临时数据，没有研究输入"}
                           for key in freeze.GROUPS}}
    raw = freeze.encoded(manifest)
    digest = freeze.digest(raw)
    relative = freeze.manifest_path(edition)
    for path in (root / relative, root / freeze.object_path(digest)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    state[freeze.POINTER] = {"path": relative.as_posix(), "sha256": digest}
