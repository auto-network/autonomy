"""How far an organization is trusted on the person's computers, and what its
workspaces are without that."""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from agents import organization_trust as trust
from agents.workspace_settings import VaultLink, WorkspaceV1
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.network_identity import NETWORK_PERSONA_SET_ID

pytestmark = pytest.mark.real_organization_trust


@pytest.fixture
def world(tmp_path, monkeypatch):
    """``computer(name)`` is one of the person's; the personal rows travel with ``sync``."""
    ledgers: dict[str, str] = {}
    monkeypatch.setattr(trust, "_ids_of", lambda org: (ledgers.get(org), f"made-{org}"))
    monkeypatch.setattr(trust, "_looked", None)
    here = {}

    def computer(name):
        root = tmp_path / name / "orgs"
        root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
        monkeypatch.delenv("GRAPH_DB", raising=False)
        GraphDB.close_all_pooled()
        trust._looked = None
        here["root"] = root

    def arrives(org, genesis=None):
        org_ops.create_org(org)
        if genesis:
            ledgers[org] = genesis

    def founded(genesis, source="found"):
        payload = {"persona_pub": "a" * 64, "derived_at": "2026-12-24T00:00:00Z", "source": source}
        settings_ops.upsert_by_key(NETWORK_PERSONA_SET_ID, 1, genesis, {**payload, **({"invite_ref": "b" * 64} if source == "join" else {})}, org="personal")

    def rows():
        from tools.graph.schemas.organization_trust import BEFORE_SET_ID, SET_ID
        return [(s, m.key, m.payload) for s in (SET_ID, BEFORE_SET_ID) for m in settings_ops.read_owned_set(s, org="personal").members]

    def sync(got):
        for set_id, key, payload in got:
            settings_ops.upsert_by_key(set_id, 1, key, payload, org="personal")
    computer("one")
    yield SimpleNamespace(computer=computer, arrives=arrives, founded=founded, rows=rows, sync=sync)
    GraphDB.close_all_pooled()


OLD, NEW, MINE = "1" * 64, "2" * 64, "3" * 64


def test_what_was_here_before_keeps_what_it_had_and_what_comes_later_does_not(world):
    world.arrives("old", OLD)
    world.arrives("no-ledger")
    trust.look_once()
    assert trust.is_full("old") and trust.is_full("no-ledger") and trust.is_full("personal")
    world.arrives("new", NEW)
    assert not trust.is_full("new") and not trust.is_full(None) and not trust.is_full("nobody")
    trust._looked = None                                                    # the next start
    trust.look_once()
    assert trust.is_full("old") and not trust.is_full("new")


def test_one_the_person_founded_is_full_and_one_they_joined_is_not(world):
    trust.look_once()
    world.arrives("mine", MINE)
    world.founded(MINE)
    world.arrives("theirs", NEW)
    world.founded(NEW, source="join")
    assert trust.is_full("mine") and not trust.is_full("theirs")


@pytest.mark.parametrize("word_first", [True, False])
def test_a_joining_counts_on_a_computer_that_updates_later_whichever_row_is_first(world, word_first):
    trust.look_once()
    trust.joined(NEW)
    word = world.rows()
    world.computer("two")
    world.arrives("theirs", NEW)
    if word_first:
        world.sync(word)
    trust.look_once()                                                       # it finds the organization here
    if not word_first:
        world.sync(word)
    assert not trust.is_full("theirs")


def test_a_fresh_second_computer_that_gets_it_before_the_word(world):
    world.computer("two")
    trust.look_once()                                                       # nothing here yet
    world.arrives("theirs", NEW)
    assert not trust.is_full("theirs")


def test_a_joining_that_breaks_off_leaves_it_untrusted_and_is_raised_only_for_its_founder(world):
    trust.look_once()
    trust.joined(NEW)
    world.arrives("theirs", NEW)                                            # and here it broke off
    assert not trust.is_full("theirs")
    trust.joined(NEW)                                                       # again, to its end
    trust.joined_their_own(NEW)
    assert trust.is_full("theirs")


@pytest.mark.parametrize("full", [True, False])
def test_what_they_chose_when_they_asked_counts_once_the_joining_is_through(world, full):
    trust.look_once()
    invite, other = "a" * 64, "b" * 64
    trust.choose(invite, full)
    world.arrives("theirs", NEW)
    assert not trust.is_full("theirs") and trust.chosen(other) is None
    trust.joined(NEW, other)
    assert not trust.is_full("theirs")
    trust.joined(NEW, invite)
    trust.joined_their_own(NEW)
    assert trust.is_full("theirs") is full
    trust.joined(NEW)                                                       # joined once more, without a choice
    assert trust.is_full("theirs") is full


@pytest.mark.parametrize("first", [True, False])
def test_the_later_word_counts_when_a_joining_ends_once_more(world, first):
    trust.look_once()
    invite = "a" * 64
    trust.choose(invite, first)
    trust.joined(NEW, invite)
    world.arrives("theirs", NEW)
    assert trust.is_full("theirs") is first
    trust.say("theirs", not first)                                          # on the organization's page
    trust.joined(NEW, invite)                                               # the invitation is opened again
    trust.joined_their_own(NEW)
    assert trust.is_full("theirs") is not first
    trust.choose(invite, first)                                             # and asked anew
    trust.joined(NEW, invite)
    assert trust.is_full("theirs") is first


def test_what_the_person_said_stands_above_everything(world):
    world.arrives("mine", MINE)
    world.founded(MINE)
    trust.say("mine", False)
    trust.joined(MINE)
    trust.joined_their_own(MINE)
    assert not trust.is_full("mine")
    trust.say("mine", True)
    trust.joined(MINE)                                                      # joined again after a Forget
    assert trust.is_full("mine")


def test_what_cant_be_told_is_no_answer_and_is_tried_again(world, monkeypatch, caplog):
    world.arrives("old", OLD)
    world.arrives("other", MINE)
    whole = trust._ids_of

    def away(org):
        if org == "other":
            raise sqlite3.OperationalError("database is locked")
        return whole(org)
    monkeypatch.setattr(trust, "_ids_of", away)
    assert trust.look_once() is False and trust.look_once() is False
    assert caplog.text.count("tried again") == 1                            # said once
    assert trust.is_full("old")
    with pytest.raises(trust.CantTell):
        trust.is_full("other")
    monkeypatch.setattr(trust, "_ids_of", whole)
    with pytest.raises(trust.CantTell):                                     # nobody has looked since: no answer, never a no
        trust.is_full("other")
    assert trust.look_once() is True and trust.is_full("other")


def test_a_question_only_reads(world, monkeypatch):
    world.arrives("old", OLD)
    world.arrives("mine", MINE)
    world.founded(MINE)
    monkeypatch.setattr(settings_ops, "upsert_by_key", lambda *_a, **_k: pytest.fail("a question wrote"))
    assert trust.is_full("mine")
    with pytest.raises(trust.CantTell):
        trust.is_full("old")


def test_the_dashboard_looks_until_it_is_through(world):
    from tools.dashboard import server
    answers = [False, False, True]
    asyncio.run(asyncio.wait_for(server._look_until_all_are_told(lambda: answers.pop(0), pause=0), 5))
    assert answers == []


def test_one_failed_read_is_not_kept_and_hides_no_workspace(world, monkeypatch):
    from agents import workspace_settings
    monkeypatch.setattr(workspace_settings, "_rows_in_org", lambda slug: {slug: _workspace(id=slug, graph_project=slug)} if slug in ("old", "other", "new") else {})
    world.arrives("old", OLD)
    world.arrives("other", MINE)
    trust.look_once()
    world.arrives("new", NEW)
    whole, fails = trust._ids_of, {"other"}

    def ids(org):
        if org in fails:
            raise sqlite3.OperationalError("database is locked")
        return whole(org)
    monkeypatch.setattr(trust, "_ids_of", ids)
    workspace_settings.invalidate_caches()
    now, reads, read = [100.0], [], workspace_settings._rows_in_org
    monkeypatch.setattr(workspace_settings.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(workspace_settings, "_rows_in_org", lambda slug: reads.append(slug) or read(slug))

    def runtimes():
        return {wid: w.session_runtime for wid, w in workspace_settings.load_workspaces().items()}
    assert runtimes() == {"old": "privileged", "other": "privileged", "new": "sysbox"}
    with pytest.raises(workspace_settings.WorkspaceSettingsError, match="couldn't check"):
        workspace_settings.get_workspace("other", org="other")
    trust.joined(MINE)
    workspace_settings._workspaces_cache_value = workspace_settings._workspaces_cache_until = None
    reads.clear()
    for _ in range(5):
        runtimes()                                                          # a page asks for each of its rows
    assert reads.count("other") == 1
    fails.clear()
    now[0] += 5
    assert runtimes()["other"] == "sysbox" and reads.count("other") == 2    # read again, not remembered
    now[0] += 3600
    runtimes()
    assert reads.count("other") == 2
    workspace_settings.invalidate_caches()


def test_no_session_writes_a_word(world):
    from tools.graph.schemas.organization_trust import BEFORE_SET_ID, SET_ID
    for set_id, payload in ((SET_ID, {"full": True, "by": "person", "said_at": "x"}), (BEFORE_SET_ID, {"at": "x"})):
        with settings_ops.generic_write(), pytest.raises(settings_ops.ProtectedSettingError):
            settings_ops.add_setting(set_id, 1, NEW, payload, org="personal", state="raw")


# ── a workspace of one that isn't trusted fully ──

def _workspace(**kw):
    return WorkspaceV1(**{**dict(
        id="clay", name="Clay", description="", image="x", graph_project="acme", needs_nested_docker=True, network_host=True,
        env={"A": "credential:acme:token", "B": "credential:github.token", "C": "plain", "D": "credential:other:token"},
        env_from_host=("TOKEN",), host_root_mount_reason="so",
        vault_links=(VaultLink("acme:x", "x", "/x"), VaultLink("y", "y", "/y"))), **kw})


def test_it_runs_in_a_box_and_without_the_persons_own(monkeypatch):
    row = _workspace()
    here = trust.boxed(row)
    assert here.env == {"A": "credential:acme:token", "C": "plain"} and [link.key for link in here.vault_links] == ["acme:x"]
    assert (here.env_from_host, here.network_host, here.host_root_mount_reason, here.session_runtime) == ((), False, None, "sysbox")
    assert here.needs_nested_docker and (here.id, here.image) == (row.id, row.image)
    brought = trust.boxed(row, brought=True)                                # by the member who starts it
    assert (brought.env, brought.env_from_host, brought.vault_links) == (row.env, row.env_from_host, row.vault_links)
    assert (brought.network_host, brought.session_runtime) == (False, "sysbox")


def test_the_line_says_what_a_start_gets(monkeypatch):
    from agents import machine_reach, mount_plan, workspace_manager
    monkeypatch.setattr(mount_plan, "discover_topology", lambda: SimpleNamespace(is_host_process=False, network="autonomy"))
    monkeypatch.setattr(workspace_manager, "folders_of_this_machine", lambda w: ["/srv/Photos"] if w.id == "photos" else [])
    row = _workspace(env={"B": "credential:github.token"}, vault_links=(), env_from_host=(), host_root_mount_reason=None)
    assert machine_reach.in_words(row) == "Can control this computer through Docker. Uses your GitHub key."
    assert machine_reach.in_words(trust.boxed(row)) == ""
    assert machine_reach.in_words(trust.boxed(_workspace(id="photos"))) == "Uses the folder Photos."
    odd = _workspace(env={"A": "credential:x\u202ey" + "z" * 90}, vault_links=(), env_from_host=(), host_root_mount_reason=None)
    assert machine_reach.in_words(odd).endswith(f"Uses your \u201cxy{'z' * 37}\u2026\u201d key.")
