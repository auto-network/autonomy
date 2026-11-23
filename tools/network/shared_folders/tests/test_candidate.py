"""The commit pipeline's hand-off over real desync (graph://0fba493b-78d v19,
component 3): the session builds a candidate against the placed base; the
host refuses or rebuilds the new version from it and chops its own delta."""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from tools.network import folderkit

try:
    folderkit.desync_path()
except folderkit.DesyncError as exc:
    pytest.skip(f"desync unavailable: {exc}", allow_module_level=True)

from tools.network.shared_folders import candidate as cand


@pytest.fixture
def machine(tmp_path):
    """A machine copy at generation 1, its indexes, and a writer's copy."""
    current = tmp_path / "folder" / "current"
    current.mkdir(parents=True)
    (current / "graph.db").write_bytes(bytes(range(256)) * 4096)        # 1 MiB
    (current / "notes.txt").write_text("generation 1\n")
    indexes = folderkit.IndexStore(tmp_path / "folder" / "index")
    base = folderkit.index_folder(current, indexes)
    writer = tmp_path / "writer"
    shutil.copytree(current, writer)
    commit_dir = tmp_path / "commit"
    commit_dir.mkdir()
    cand.place_base(commit_dir, indexes, base, 1)
    return dict(current=current, indexes=indexes, base=base, writer=writer,
                commit_dir=commit_dir, root=tmp_path)


def _edit(writer: Path):
    data = bytearray((writer / "graph.db").read_bytes())
    data[300_000:300_100] = b"x" * 100
    (writer / "graph.db").write_bytes(bytes(data))
    (writer / "notes.txt").write_text("generation 2\n")
    (writer / "new.txt").write_text("added\n")


def _hand_over(m, scratch_name="session"):
    built = cand.build(m["commit_dir"], m["writer"], m["root"] / scratch_name)
    taken = cand.take(m["commit_dir"], m["root"] / "host" / "candidate.delta")
    staging = cand.stage(m["current"], m["root"] / "staging")
    return built, taken, staging


def test_the_host_rebuilds_the_writers_version_and_ships_its_own_delta(machine):
    m = machine
    _edit(m["writer"])
    built, taken, staging = _hand_over(m)
    assert built["base"] == m["base"] and sorted(built["changed"]) == ["graph.db", "new.txt", "notes.txt"]
    assert not (m["commit_dir"] / cand.CANDIDATE_NAME).exists()          # taken out
    info = cand.inspect(taken, m["indexes"])
    assert info.base == m["base"] and info.size == taken.stat().st_size
    assert info.changed == ["graph.db", "new.txt", "notes.txt"] and info.deleted == []
    out = m["root"] / "host" / "host.delta"
    result = cand.process(taken, staging, current=m["base"], indexes=m["indexes"],
                          out=out, expect=info)
    assert not staging.exists()
    # The host's delta IS the candidate: same manifest, same bytes.
    assert result.manifest_sha256 == info.head
    assert out.read_bytes() == taken.read_bytes()
    # The recomputed manifest is the writer's version, byte for byte.
    expected = folderkit.index_folder(m["writer"], folderkit.IndexStore(m["root"] / "check"))
    assert result.manifest_sha256 == expected
    assert result.delta_bytes == out.stat().st_size > 0
    assert result.folder_bytes == sum(p.stat().st_size for p in m["writer"].iterdir())
    # The machine copy was never touched; the host delta brings it there.
    assert (m["current"] / "notes.txt").read_text() == "generation 1\n"
    folderkit.apply(out, m["current"], m["base"], m["indexes"], work_dir=m["root"])
    assert (m["current"] / "graph.db").read_bytes() == (m["writer"] / "graph.db").read_bytes()
    assert (m["current"] / "new.txt").read_text() == "added\n"


def test_inspecting_applies_nothing_and_reports_the_candidates_base(machine):
    m = machine
    _edit(m["writer"])
    _built, taken, staging = _hand_over(m)
    before = sorted(p.name for p in staging.rglob("*"))
    info = cand.inspect(taken, m["indexes"])
    assert info.base == m["base"]
    assert sorted(p.name for p in staging.rglob("*")) == before        # nothing applied
    assert (m["current"] / "notes.txt").read_text() == "generation 1\n"


def test_a_candidate_not_built_on_the_current_version_is_refused(machine):
    m = machine
    _edit(m["writer"])
    _built, taken, staging = _hand_over(m)
    other = m["root"] / "other"
    other.mkdir()
    (other / "x").write_text("another version")
    newer = folderkit.index_folder(other, m["indexes"])
    with pytest.raises(cand.CandidateRefused) as refused:
        cand.process(taken, staging, current=newer, indexes=m["indexes"],
                     out=m["root"] / "o", expect=cand.inspect(taken, m["indexes"]))
    assert refused.value.code == "not_on_current_version" and not staging.exists()


def test_a_host_delta_that_differs_from_the_candidate_is_refused(machine):
    import dataclasses
    m = machine
    _edit(m["writer"])
    _built, taken, staging = _hand_over(m)
    info = dataclasses.replace(cand.inspect(taken, m["indexes"]), sha256="0" * 64)
    out = m["root"] / "o"
    with pytest.raises(cand.CandidateRefused) as refused:
        cand.process(taken, staging, current=m["base"], indexes=m["indexes"], out=out, expect=info)
    assert refused.value.code == "candidate_mismatch"
    assert not out.exists() and not staging.exists()


def test_a_candidate_whose_manifest_does_not_match_its_name_is_refused(machine, tmp_path):
    import io
    import tarfile
    bogus = tmp_path / "bogus.delta"
    with tarfile.open(bogus, "w") as tar:
        for name, data in (("delta.json", b'{"base":null,"head":"' + b"a" * 64 + b'"}'),
                           ("manifest.json", b'{"entries":[]}')):
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    with pytest.raises(cand.CandidateRefused) as refused:
        cand.inspect(bogus, machine["indexes"])
    assert refused.value.code == "bad_candidate"


def test_a_tampered_candidate_is_refused(machine):
    m = machine
    _edit(m["writer"])
    _built, taken, staging = _hand_over(m)
    data = bytearray(taken.read_bytes())
    for at in range(len(data) // 2, len(data) // 2 + 64):
        data[at] ^= 0xFF
    taken.write_bytes(bytes(data))
    with pytest.raises(cand.CandidateRefused) as refused:
        info = cand.inspect(taken, m["indexes"])
        cand.process(taken, staging, current=m["base"], indexes=m["indexes"],
                     out=m["root"] / "o", expect=info)
    assert refused.value.code in ("bad_candidate", "candidate_invalid")
    assert (m["current"] / "notes.txt").read_text() == "generation 1\n"


def test_take_does_not_follow_a_link_out_of_the_session(machine, tmp_path):
    secret = tmp_path / "host-secret"
    secret.write_text("not the session's")
    (machine["commit_dir"] / cand.CANDIDATE_NAME).symlink_to(secret)
    with pytest.raises(cand.CandidateRefused) as refused:
        cand.take(machine["commit_dir"], tmp_path / "taken")
    assert refused.value.code == "bad_candidate" and not (tmp_path / "taken").exists()


def test_nothing_changed_builds_no_candidate(machine):
    built = cand.build(machine["commit_dir"], machine["writer"], machine["root"] / "s")
    assert built["changed"] == [] and built["deleted"] == []
    assert not (machine["commit_dir"] / cand.CANDIDATE_NAME).exists()
    with pytest.raises(cand.CandidateRefused) as refused:
        cand.take(machine["commit_dir"], machine["root"] / "t")
    assert refused.value.code == "no_candidate"


def test_the_first_commit_has_no_base(tmp_path):
    current = tmp_path / "current"
    current.mkdir()
    indexes = folderkit.IndexStore(tmp_path / "index")
    commit_dir = tmp_path / "commit"
    commit_dir.mkdir()
    cand.place_base(commit_dir, indexes, None, 0)
    assert not (commit_dir / cand.BUNDLE_NAME).exists()
    writer = tmp_path / "writer"
    writer.mkdir()
    (writer / "a.txt").write_text("first")
    cand.build(commit_dir, writer, tmp_path / "s")
    taken = cand.take(commit_dir, tmp_path / "taken")
    staging = cand.stage(current, tmp_path / "staging")
    result = cand.process(taken, staging, current=None, indexes=indexes,
                          out=tmp_path / "host.delta", expect=cand.inspect(taken, indexes))
    assert result.changed == ["a.txt"]


# ── the commit directory is the session's (review of 418597963, blockers
#    4 and 5) ─────────────────────────────────────────────────────────────


def test_placing_the_base_does_not_write_through_a_link_the_session_left(machine, tmp_path, monkeypatch):
    """The session plants links where the host is about to write. Whatever
    name the host uses, the file it points at is not written."""
    m = machine
    victim = tmp_path / "live-code.py"
    victim.write_text("print('live')\n")
    monkeypatch.setattr(cand.secrets, "token_hex", lambda n=8: "0" * 16)
    real_clear = cand.clear

    def clear_then_plant(commit_dir):
        real_clear(commit_dir)                      # the race: after the clear
        for name in (cand.BASE_NAME, f".{cand.BASE_NAME}.tmp",
                     cand.BUNDLE_NAME, f".{cand.BUNDLE_NAME}.tmp",
                     f".{cand.BUNDLE_NAME}.tmp.partial"):
            os.symlink(victim, Path(commit_dir) / name)

    monkeypatch.setattr(cand, "clear", clear_then_plant)
    cand.place_base(m["commit_dir"], m["indexes"], m["base"], 2)
    assert victim.read_text() == "print('live')\n"
    for name in (cand.BASE_NAME, cand.BUNDLE_NAME):
        placed = m["commit_dir"] / name
        assert placed.is_file() and not placed.is_symlink()
    assert json.loads((m["commit_dir"] / cand.BASE_NAME).read_text()) == {
        "manifest": m["base"], "generation": 2}


def test_a_link_at_the_hosts_own_temporary_name_fails_the_write(machine, tmp_path, monkeypatch):
    m = machine
    victim = tmp_path / "live-code.py"
    victim.write_text("print('live')\n")
    monkeypatch.setattr(cand.secrets, "token_hex", lambda n=8: "0" * 16)
    os.symlink(victim, m["commit_dir"] / f".{cand.BASE_NAME}.{'0' * 16}.tmp")
    import io
    with pytest.raises(OSError):
        cand._place(m["commit_dir"], cand.BASE_NAME, io.BytesIO(b"{}"))
    assert victim.read_text() == "print('live')\n"


def test_a_candidate_whose_manifest_is_malformed_is_refused_not_a_crash(machine, tmp_path):
    from tools.network.folderkit import pack
    from tools.network.folderkit.folder import sha256_bytes
    from tools.network.idkit import canonical_json

    for entries in ([{"type": "file"}],
                    [{"path": "a", "type": "symlink", "target": "/"},
                     {"path": "a/x", "type": "file", "exec": False, "size": 1,
                      "sha256": "a" * 64, "index": "b" * 64}]):
        manifest = canonical_json({"format": "autonomy.folder.index/1", "digest": "sha256",
                                   "chunk_kib": [4, 16, 64], "entries": entries})
        obj = tmp_path / "candidate.delta"
        pack.pack({"delta.json": canonical_json({"format": "autonomy.folder.delta/1",
                                                 "base": machine["base"],
                                                 "head": sha256_bytes(manifest)}),
                   "manifest.json": manifest}, obj)
        with pytest.raises(cand.CandidateRefused) as refused:
            cand.inspect(obj, machine["indexes"])
        assert refused.value.code == "bad_candidate"
