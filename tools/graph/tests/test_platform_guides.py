"""Autonomy's guides come with the software and are read without fetching anything (auto-7w46n)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from tools.graph import cross_org, ops, platform_guides as guides, settings_ops
from tools.graph.db import FollowedOrgReadOnly, GraphDB
from tools.graph.schemas.org_follow import ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID

REPO = Path(__file__).resolve().parents[3]
SLUG, UUID = guides._autonomy()
ID = "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f"


def guide(text="# Lending\n\nzebrafish", version=1, id=ID):
    return guides.Guide(id=id, version=version, created="2026-01-02T03:04:05Z", tags=("howto",), text=text)


@pytest.fixture(autouse=True)
def stores(tmp_path, monkeypatch):
    """A new computer: the person's store and one organization of theirs."""
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cross_org, "_FOLLOWS", None)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal").close()
    GraphDB.create_org_db("library").close()
    yield
    GraphDB.close_all_pooled()


def follow(enabled=True):
    settings_ops.write_by_key(ORG_FOLLOW_SET_ID, ORG_FOLLOW_REVISION, SLUG, {
        "org_uuid": UUID, "rendezvous": "https://relay.test/l/" + "ab" * 16, "link_pub": "cd" * 32,
        "enabled": enabled, "added_at": "2026-01-01T00:00:00Z"}, org=None)


def text_of(org="library"):
    full = ops.read_source_full(ID[:12], org=org, max_chars=0)
    return [e["content"] for e in full["entries"]] if full else None


def test_every_organization_reads_and_finds_them():
    assert guides.install([guide()]) == "1 guides"
    for org in ("library", "personal"):
        assert text_of(org) == ["# Lending\n\nzebrafish"]
        assert [r["source_id"] for r in ops.search("zebrafish", org=org)] == [ID]
    with ops.agent_reading():
        assert 'platform-documentation="yes"' in text_of()[0].split("\n", 1)[0]


def test_nothing_is_followed_and_nobody_writes_there():
    from tools.network.fleet_sync_scheduler import _enabled_follow_rows, materialize_follow_scopes

    guides.install([guide()])
    assert _enabled_follow_rows() == [] and materialize_follow_scopes() == []
    with pytest.raises(FollowedOrgReadOnly):
        ops.create_note("mine", org=guides.STORE)


def test_an_update_brings_the_newer_text_once_and_takes_out_what_is_gone():
    other = guide("# Old\n\nx", id="1" + ID[1:])
    guides.install([guide(), other])
    assert guides.install([guide(), other]) == "unchanged"
    guides.install([guide("# Lending\n\nquokka", 2)])
    assert text_of() == ["# Lending\n\nquokka"]
    assert ops.search("zebrafish", org="library") == []
    assert ops.read_source_full(other.id, org="library") is None


def notes_of_autonomy(type_="followed", id_=UUID, text="# Lending\n\nthe live text"):
    """Autonomy's own store, with the note as it is there now."""
    db = GraphDB.create_org_db(SLUG, type_=type_, org_id=id_)
    db.conn.execute("INSERT INTO sources(id, type, title, publication_state) VALUES (?, 'note', 'Lending', 'published')", (ID,))
    db.conn.execute("INSERT INTO thoughts(id, source_id, content, turn_number) VALUES ('live', ?, ?, 1)", (ID, text))
    db.conn.commit()
    db.close()


def everywhere():
    """In how many stores the guide is found."""
    return len({str(r["org"]) for r in ops.search("Lending", org="library") if r["source_id"] == ID})


def test_a_follow_that_has_fetched_nothing_yet_leaves_the_guides():
    guides.install([guide()])
    follow()
    guides.install([guide()])
    assert text_of() == ["# Lending\n\nzebrafish"]


def test_the_live_notes_take_their_place_and_nothing_is_there_twice(monkeypatch):
    from argparse import Namespace

    from tools.graph.follow_cmd import cmd_follow_remove

    monkeypatch.setattr(cross_org, "_PLATFORM_FOLLOW", (UUID, "cd" * 32))   # the link of follow()
    monkeypatch.setattr(guides, "load", lambda: [guide()])
    guides.install()
    follow()
    notes_of_autonomy()
    assert guides.install() == guides.LIVE
    assert text_of() == ["# Lending\n\nthe live text"] and everywhere() == 1
    cmd_follow_remove(Namespace(target=SLUG, keep_mirror=False))
    assert text_of() == ["# Lending\n\nzebrafish"] and everywhere() == 1


@pytest.mark.parametrize("ours, pulls", [(True, [SLUG, "guides", SLUG]), (False, [SLUG, SLUG])])
def test_the_first_finished_pull_of_autonomy_puts_the_live_notes_in_their_place(monkeypatch, ours, pulls):
    import asyncio

    from tools.network.fleet_sync_scheduler import FleetSyncScheduler

    done, one = [], FleetSyncScheduler.__new__(FleetSyncScheduler)
    one._follow_due, one._followed_scopes = {}, lambda: {SLUG}
    one._follow_due_after_start = one._follow_pause = lambda *a: 0.0
    one._follow_period = lambda row: 60.0
    follow()

    async def pull(scope, row):
        done.append(scope)
        return "ok"
    one._sync_follow_scope = pull
    monkeypatch.setattr(guides, "install_quietly", lambda: done.append("guides"))
    if ours:
        monkeypatch.setattr(cross_org, "_PLATFORM_FOLLOW", (UUID, "cd" * 32))   # the link of follow()
    for _ in range(2):
        asyncio.run(one._sync_follow_scopes(0.0))
    assert done == pulls


def test_a_member_of_autonomy_reads_its_notes(monkeypatch):
    guides.install([guide()])
    notes_of_autonomy(type_="shared")
    assert guides.install([guide()]) == guides.LIVE
    assert text_of() == ["# Lending\n\nthe live text"] and everywhere() == 1


def test_the_name_autonomy_stays_free():
    """For an organization that is founded, joined or followed; and its owner has the guides."""
    from tools.graph import org_ops

    guides.install([guide()])
    assert org_ops.local_slug_for_org("Autonomy", ID) == "autonomy"
    GraphDB.create_org_db(SLUG).close()
    assert guides.install([guide()]) == "unchanged"
    assert text_of(SLUG) == ["# Lending\n\nzebrafish"]


def test_nobody_takes_the_name_of_the_guides_store_and_it_is_no_organization():
    from tools.dashboard import link_serving_supervisor, server
    from tools.graph import org_ops

    guides.install([guide()])
    with pytest.raises(org_ops.OrgExistsError):
        org_ops.create_org(guides.STORE)
    assert org_ops.local_slug_for_org("Autonomy guides", ID) != guides.STORE
    assert guides.STORE not in {o["org"]["slug"] for o in server._collect_orgs_list()}
    assert link_serving_supervisor._discover_startup_orgs() == ["personal", "library"]


def test_an_organization_that_has_the_name_already_is_left_alone():
    GraphDB.create_org_db(guides.STORE).close()
    assert "organization of its own" in guides.install([guide()])
    assert text_of() is None
    assert not cross_org.is_platform_mirror(guides.STORE)


def test_a_fault_never_stops_the_start(monkeypatch):
    monkeypatch.setattr(guides, "load", lambda: 1 / 0)
    assert guides.install_quietly().startswith("not put in place")


# ── The folder ───────────────────────────────────────────────


def test_only_a_published_text_that_was_read_is_written(tmp_path):
    good, folder = guide(), tmp_path
    (folder / "gone.md").write_text("x")
    (folder / guides.READ).write_text(f"# read by two\n{good.digest} {ID[:12]}\n")
    for state, now, says in (("curated", good, "not published"), ("published", guide("# Lending\n\nedited"), "edited after")):
        with pytest.raises(guides.GuidesError, match=f"{ID[:12]}.*{says}"):
            guides.write(folder, fetch=lambda note: (state, now))
        assert (folder / "gone.md").exists()
    guides.write(folder, fetch=lambda note: ("published", good))
    assert [p.name for p in folder.glob("*.md")] == [f"{ID[:12]}.md"]
    assert guides.load(folder) == [good]


def test_the_folder_holds_exactly_what_was_read():
    held = {g.id[:12]: g.digest for g in guides.load()}
    assert held and held == guides.read_digests()
    for g in guides.load():
        assert g.text.startswith("# ") and guides.parse(g.dump()) == g


NOTE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{3}\b")


def named() -> dict[str, str]:
    """Every note an agent on a new computer is sent to, and where it is named."""
    from agents.primer_renderer import PRIMER_CUSTOMIZATION_NOTE

    said = {PRIMER_CUSTOMIZATION_NOTE: "the primer"}
    texts = [*(REPO / "agents/primers").glob("*.j2"), *(REPO / "agents/shared").rglob("*.md"),
             *(REPO / "agents/capabilities").glob("*/*.md"), *(REPO / "tools/dashboard/plugins").glob("*/SKILL.md"),
             *(REPO / "tools/dashboard/plugins").glob("*/settings/*.json"), *(REPO / "tools/graph/guides").glob("*.md")]
    for path in texts:
        text = path.read_text("utf-8")
        if path.parent.name == "guides":
            text = guides.parse(text).text
        said.update({note: path.name for note in NOTE.findall(text)})
    return said


def demanded() -> set[str]:
    """What a command wants read before it goes on."""
    cli = (REPO / "tools/graph/cli.py").read_text("utf-8")
    asked = set(re.findall(r'_require_read\(\s*"([0-9a-f]{8})"', cli))
    asked |= set(re.findall(r'^BEAD_WRITING_GUIDE_NOTE = "([0-9a-f]{8})"', cli, re.M))
    return asked | set(re.findall(r'^BEAD_GUIDE_NOTE="([0-9a-f]{8})"', (REPO / "tools/beads/bd").read_text("utf-8"), re.M))


def test_no_agent_is_sent_to_a_note_that_is_not_there():
    held = {g.id[:12] for g in guides.load()}
    assert {note: where for note, where in named().items() if note not in held} == {}
    assert len(demanded()) == 3 and demanded() <= {note[:8] for note in held}


def test_nobody_is_held_up_by_a_guide_the_computer_does_not_have(tmp_path, monkeypatch, capsys):
    from tools.graph import cli

    here = [{"id": ID}]
    monkeypatch.setattr(cli, "_in_container", lambda: True)
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(cli, "get_client", lambda: type("C", (), {"get_source": lambda self, note: here[0]})())
    with pytest.raises(SystemExit):
        cli._require_read("0f0f0f0f", "Read it.")
    here[0] = None
    cli._require_read("0f0f0f0f", "Read it.")
    assert "not on this computer" in capsys.readouterr().err
