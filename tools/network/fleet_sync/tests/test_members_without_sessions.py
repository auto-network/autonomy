"""What's said in a person's sessions stays on that person's computers
(auto-y6v2v). Another member's computer gets the organization's notes and
nothing of the sessions, whichever way it asks; nothing is ever deleted for
it; and one's own second computer misses nothing, whoever it asks first."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import subprocess
import sys

import pytest

from tools.graph.db import GraphDB
from tools.graph.models import Attachment, Derivation, Source, Thought
from tools.graph.schemas.network_identity import NETWORK_ORG_KEY_SET_ID
from tools.network.fleet_sync.blob_transport import BlobReceiver, encode_blob_request
from tools.network.fleet_sync.materialize import ContentAddressedBlobStore
from tools.network.fleet_sync.tests.test_org_channel_routing import Member, _has, _insert
from tools.network.fleet_sync.tests.test_own_entries_from_members import persons_two, pull as _from
from tools.network.fleet_sync.tests.test_projection import _insert_setting
from tools.network.fleet_sync_channel import fleet_direct_connect
from tools.network.idkit import KeyPair
from tools.network.relaykit.direct import new_session_id

SECRET = "The spare key hangs behind the pelican."


def _say(member, session: str, *, file: bytes | None = None, kind: str = "session") -> str:
    """A session of *member*'s with words, a summary and a file sent into it."""
    db = GraphDB(member.alpha)
    try:
        db.insert_source(Source(id=session, type=kind, title=f"TITLE {session}", file_path=f"/runs/{session}.jsonl"))
        db.insert_thought(Thought(id=f"{session}-t1", source_id=session, content=SECRET, role="user", turn_number=1))
        db.insert_derivation(Derivation(id=f"{session}-d1", source_id=session, thought_id=f"{session}-t1",
                                        content=f"Noted: {SECRET}", turn_number=1))
        digest = ""
        if file is not None:
            path = member.alpha.parent / f"{session}.png"
            path.write_bytes(file)
            digest = hashlib.sha256(file).hexdigest()
            db.insert_attachment(Attachment(id=f"{session}-file", hash=digest, filename="key.png", mime_type="image/png",
                                            size_bytes=len(file), file_path=str(path), source_id=f"{session}@1"))
        db.commit()
        return digest
    finally:
        db.close()


def _everything(member, *, but: str = "no table") -> str:
    """Every word this computer holds of the organization."""
    with sqlite3.connect(member.alpha) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'") 
                  if not r[0].startswith("sqlite_") and but not in r[0]]
        out = []
        for table in tables:
            try:
                out += [str(row) for row in conn.execute(f'SELECT * FROM "{table}"')]
            except sqlite3.OperationalError:
                pass
        return "\n".join(out)


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
def test_a_member_gets_the_notes_and_nothing_of_a_session(tmp_path, seeded):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members, seeded=seeded)
    _insert(home.alpha, "note-before", "before")
    _say(home, "auto-1", file=b"a key" * 100)
    _insert(home.alpha, "note-after", "after")
    _from(friend, home)
    assert _has(friend.alpha, "note-before") and _has(friend.alpha, "note-after")
    held = _everything(friend)
    assert "pelican" not in held and "TITLE auto-1" not in held and "key.png" not in held
    # And it stays at home: nothing was sent as deleted, and pulling back brings no deletion.
    _insert(friend.alpha, "from-friend", "hello")
    _from(home, friend)
    assert _has(home.alpha, "from-friend") and _has(home.alpha, "auto-1") and "pelican" in _everything(home)


@pytest.mark.parametrize("kind, goes", [("agentic", False), ("agent-run", False), ("conversation", False),
                                        ("a kind from next year", False), ("note", True), ("docs", True)])
def test_only_what_is_written_down_for_everybody_goes(tmp_path, kind, goes):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _say(home, "it", kind=kind)
    _from(friend, home)
    assert ("pelican" in _everything(friend)) is goes


def test_a_member_who_knows_a_files_fingerprint_does_not_get_it(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    digest = _say(home, "auto-1", file=b"a key" * 100)

    async def run():
        serving = home.scheduler()
        await serving.start()
        try:
            channel = await fleet_direct_connect(f"ws://127.0.0.1:{serving.port}", authenticator=friend.channel,
                                                 expected_machine_pub=home.machine.public_hex, session=new_session_id(), timeout=3)
            receiver = BlobReceiver(ContentAddressedBlobStore(tmp_path / "got", lambda _digest: None))
            await channel.send_message(encode_blob_request([digest]))
            async for frame, _final in channel.recv_message_stream():
                receiver.feed(frame)
            await channel.close()
            return receiver
        finally:
            await serving.stop()
    receiver = asyncio.run(run())
    assert receiver.adopted == {} and receiver.missing == [digest]


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole copy"])
def test_ones_second_computer_has_every_session_though_it_asked_a_member_first(tmp_path, seeded):
    """The member's never had the session. One's second computer takes the
    note from it, and still gets the session from home, though it is older."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members, second_seeded=seeded)
    friend = Member(tmp_path, "friend", bob, members)
    _say(home, "auto-1")
    _insert(home.alpha, "note-after", "after")
    _insert(friend.alpha, "from-friend", "hello")
    _from(friend, home)
    _from(second, friend)
    assert _has(second.alpha, "from-friend") and _has(second.alpha, "note-after") and not _has(second.alpha, "auto-1")
    _from(second, home, as_member=False)
    assert _has(second.alpha, "auto-1") and "pelican" in _everything(second)


def test_ones_own_computers_share_every_session(tmp_path):
    ann = KeyPair.generate()
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=[ann.public_hex])
    _say(home, "auto-1")
    _from(second, home, as_member=False)
    assert "pelican" in _everything(second)


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
def test_what_one_writes_on_the_front_page_stays_too(tmp_path, seeded):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members, seeded=seeded)
    db = GraphDB(home.alpha)
    try:
        for set_id in ("session.message", "session.ask", "session.ask.answer", "session.overview", "autonomy.workspace"):
            _insert_setting(db.conn, identity=f"id-{set_id}", set_id=set_id, key=f"key of {set_id}", state="raw")
        db.conn.commit()
    finally:
        db.close()
    _from(friend, home)
    with sqlite3.connect(friend.alpha) as conn:
        assert {r[0] for r in conn.execute("SELECT set_id FROM settings")} == {"autonomy.workspace"}


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
def test_the_sealed_org_root_key_goes_to_no_other_member(tmp_path, seeded):
    """The org-key row is @home("organization") because the org root it carries
    is an org fact, but it is sealed to the owner's own key and is the owner's
    secret. Like a person's session words it is @own_computers_only, so it
    reaches no other member's computer, whether that computer asks for changes
    or for the whole copy, and it is not kept refused in that member's
    quarantine either."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members, seeded=seeded)
    db = GraphDB(home.alpha)
    try:
        _insert_setting(db.conn, identity="org-key", set_id=NETWORK_ORG_KEY_SET_ID, key="pelican-org-key", state="raw")
        _insert_setting(db.conn, identity="ws", set_id="autonomy.workspace", key="workshop", state="raw")
        db.conn.commit()
    finally:
        db.close()
    _from(friend, home)
    # _everything scans every table, settings and fleet_sync_quarantine alike:
    # the row is neither accepted as a setting nor kept whole, refused, there.
    assert "pelican-org-key" not in _everything(friend)
    with sqlite3.connect(friend.alpha) as conn:
        assert {r[0] for r in conn.execute("SELECT set_id FROM settings")} == {"autonomy.workspace"}


def test_the_process_that_serves_others_knows_the_plugins_sets():
    """It runs no plugin. Not knowing what a set declares, it would send it."""
    goes = set(subprocess.run(
        [sys.executable, "-c", "from tools.network.fleet_sync.projection import member_set_ids; print(*sorted(member_set_ids()))"],
        capture_output=True, text=True, check=True).stdout.split())
    assert "autonomy.workspace" in goes
    assert not goes & {"session.message", "session.message.reply", "session.ask", "session.ask.answer", "session.overview",
                       "session.say", "session.say.read", "mission.chat", "dashboard.voice-notes.note", "a.set.nobody.declared"}


#: Every set an organization's store may hold that goes to the other members.
#: The rest carries ``@own_computers_only``. Decide it for a new one: can a
#: person's words to or from a session stand in it? Then it stays. The one list
#: of sessions that goes says no more of each than the fields named below.
GOES = set("""
autonomy.capability.contract autonomy.capability.impl autonomy.capability.operation_policy
autonomy.commit.policy autonomy.disclosure.verdict autonomy.github.ci-source autonomy.github.credential
autonomy.github.gh-rule autonomy.host.usage autonomy.job.definition autonomy.job.run autonomy.landing.request
autonomy.network.binding autonomy.network.ledger-projection autonomy.network.ledger-state
autonomy.network.link-channel-key autonomy.network.link-grant autonomy.network.membership-checkpoint
autonomy.network.namespace-reservation autonomy.network.serve-cert
autonomy.network.serve-zone autonomy.network.service-auth autonomy.network.service-auth-secret
autonomy.network.service-target autonomy.org autonomy.org.bootstrap-allowlist autonomy.org.capability.install
autonomy.org.capability.primer autonomy.org.ended-computer autonomy.org.fleet-reachability autonomy.org.harness.account
autonomy.org.ledger-event autonomy.org.member-profile autonomy.org.peer-subscription autonomy.org.primer
autonomy.org.private-deletion autonomy.org.private-envelope autonomy.org.session-presence autonomy.org.session-runner
autonomy.org.shared-folder autonomy.org.shared-folder-head autonomy.org.shared-folder-lease
autonomy.org.vault.audited autonomy.org.vault.class-generation autonomy.org.vault.harness-credential
autonomy.org.vault.secured autonomy.source_control.review_state autonomy.vault.definition autonomy.workspace
autonomy.workspace.capability.enable autonomy.workspace.mount autonomy.workspace.primer
autonomy.workspace.provision autonomy.workspace.turn_correction autonomy.worktree.review_binding
dashboard.agent-actions dashboard.capability.host_install_state dashboard.feature_flags dashboard.mission.item
dashboard.nexus.scene dashboard.plugin dashboard.plugin-example.record dashboard.plugin-owned-setting
dashboard.presentation.deck dashboard.testing.run dashboard.testing.test-observation
dashboard.worktree.terminal_fire dashboard.worktree.watch mission.item mission.pillar mission.registry
""".split())


#: Asked in a process of its own: other tests register sets they invent.
_SETS = """
import json
from tools.dashboard.plugin_api.loader import register_all_schemas
from tools.graph.schemas import own_computers_only_set_ids
from tools.graph.schemas.registry import SCHEMAS
register_all_schemas()
homes = {}
for key, schema in SCHEMAS.items():
    homes.setdefault(key.split("#", 1)[0], set()).add(getattr(schema, "_home", None))
print(json.dumps([[s for s, home in homes.items() if not home <= {"personal", "machine"}], sorted(own_computers_only_set_ids())]))
"""


def test_every_set_of_an_organization_is_decided_on():
    said = subprocess.run([sys.executable, "-c", _SETS], capture_output=True, text=True, check=True).stdout
    may_be_here, stays = map(set, json.loads(said))
    assert may_be_here - GOES - stays == set(), "decide whether these go to other members"
    assert GOES & stays == set() and GOES - may_be_here == set()


def test_the_list_of_who_is_at_work_goes_and_says_a_sessions_title_and_state(tmp_path):
    from tools.graph.schemas.org_session_presence import OrgSessionPresenceV1

    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _say(home, "auto-1")
    db = GraphDB(home.alpha)
    try:
        _insert_setting(db.conn, identity="at-work", set_id="autonomy.org.session-presence", key="home:auto-1", state="raw")
        db.conn.commit()
    finally:
        db.close()
    _from(friend, home)
    with sqlite3.connect(friend.alpha) as conn:
        assert conn.execute("SELECT key FROM settings").fetchall() == [("home:auto-1",)]
    assert "pelican" not in _everything(friend)
    assert set(OrgSessionPresenceV1.__annotations__) == {
        "persona_pub", "machine_id", "home_machine", "launched_by", "project", "type", "harness", "model", "role", "label", "state",
        "since"}, "a new field: can what is said in a session stand in it?"


def test_what_joins_or_quotes_a_session_stays(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _say(home, "auto-1")
    _insert(home.alpha, "note-1", "a note")
    db = GraphDB(home.alpha)
    try:
        edge = "INSERT INTO edges(id,source_id,source_type,target_id,target_type,relation,metadata,created_at) VALUES(?,?,?,?,?,'r',?,'2026')"
        for name, source, kind, target, other in (
                ("bead-note", "auto-x", "bead", "note-1", "source"), ("bead-session", "auto-x", "bead", "auto-1", "source"),
                ("note-turn", "note-1", "source", "auto-1-t1", "thought"), ("turn-answer", "auto-1-d1", "derivation", "auto-1-t1", "thought"),
                ("bead-anything", "auto-x", "bead", "whatever", "a kind from next year")):
            db.conn.execute(edge, (name, source, kind, target, other, f'{{"note": "{name}"}}'))
        db.conn.execute("INSERT INTO nodes(id,type,title,status,created_at,updated_at) VALUES('n1','task','a node','idea','2026','2026')")
        for ref, kind in (("note-1", "source"), ("auto-1", "source"), ("auto-1-t1", "thought"), ("x", "claim"), ("https://x.test", "url")):
            db.conn.execute("INSERT INTO node_refs(node_id,ref_id,ref_type,metadata) VALUES('n1',?,?,'{}')", (ref, kind))
        db.conn.execute("INSERT INTO threads(id,title,status,created_at,updated_at) VALUES('th','about the pelican','active','2026','2026')")
        for name, source in (("of-none", None), ("of-session", "auto-1"), ("of-note", "note-1")):
            db.conn.execute("INSERT INTO captures(id,content,source_id,created_at) VALUES(?,?,?,'2026')", (name, f"captured {name}", source))
        db.commit()
    finally:
        db.close()
    _from(friend, home)
    with sqlite3.connect(friend.alpha) as conn:
        assert [r[0] for r in conn.execute("SELECT metadata FROM edges")] == ['{"note":"bead-note"}']
        assert {r[0] for r in conn.execute("SELECT id FROM captures")} == {"of-note"}
        assert {r[0] for r in conn.execute("SELECT ref_id FROM node_refs")} == {"note-1", "https://x.test"}
        assert conn.execute("SELECT COUNT(*) FROM threads").fetchone()[0] == 0


def test_a_first_copys_share_counts_what_a_member_is_given(tmp_path):
    from tools.network.fleet_sync.authored_sweep import count_live_rows
    from tools.network.fleet_sync.projection import Projection

    ann = KeyPair.generate()
    home = Member(tmp_path, "home", ann, [ann.public_hex])
    _insert(home.alpha, "note", "a note")
    with sqlite3.connect(home.alpha) as conn:
        before = count_live_rows(conn, Projection.MEMBER)
    _say(home, "auto-1")
    with sqlite3.connect(home.alpha) as conn:
        assert count_live_rows(conn, Projection.MEMBER) == before == count_live_rows(conn) - 3


@pytest.mark.parametrize("table", ["thoughts", "attachments", "edges", "node_refs"])
def test_a_row_is_judged_by_its_sources_name_not_by_looking_through_all(tmp_path, table):
    from tools.network.fleet_sync.projection import member_predicate_sql

    ann = KeyPair.generate()
    home = Member(tmp_path, "home", ann, [ann.public_hex])
    with sqlite3.connect(home.alpha) as conn:
        plan = " / ".join(r[3] for r in conn.execute(f'EXPLAIN QUERY PLAN SELECT * FROM "{table}" WHERE {member_predicate_sql(table)}'))
    assert "id>? AND id<?" in plan and "SCAN s" not in plan and "(type=?)" not in plan, plan


@pytest.mark.parametrize("ended", ["DELETE FROM settings WHERE set_id != 'autonomy.workspace'",
                                   "UPDATE settings SET deprecated=1 WHERE set_id != 'autonomy.workspace'"],
                         ids=["deleted", "put aside"])
@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
def test_that_something_ended_doesnt_say_what_it_was(tmp_path, seeded, ended):
    """The key of a row names the session or the question, and a deletion
    carries the key."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members, seeded=seeded)
    db = GraphDB(home.alpha)
    try:
        for set_id, key in (("session.overview", "home:sell-the-pelican"), ("session.ask", "auto-1:sell-the-pelican"),
                            ("autonomy.workspace", "workshop")):
            _insert_setting(db.conn, identity=f"id-{set_id}", set_id=set_id, key=key, state="raw")
        db.conn.commit()
        db.conn.execute(ended)
        db.conn.commit()
    finally:
        db.close()
    _insert(home.alpha, "note-after", "after")
    _from(friend, home)
    held = _everything(friend)
    assert "workshop" in held and _has(friend.alpha, "note-after") and "pelican" not in held


def test_every_tables_address_is_decided_on():
    """A deletion carries the row's address. For a new table: is it one made-up
    id, or does it name something?"""
    from tools.network.fleet_sync import projection
    from tools.network.fleet_sync.policies import TABLE_POLICIES, PolicyKind

    goes_out = {name: policy.key for name, policy in TABLE_POLICIES.items()
                if policy.kind not in (PolicyKind.LOCAL, PolicyKind.DERIVED)}
    asked = set(projection._ADDRESS_NAMES_SOURCES) | {"settings"}
    assert set(goes_out) == projection.ADDRESS_SAYS_NOTHING | asked and not projection.ADDRESS_SAYS_NOTHING & asked
    assert all(len(goes_out[name]) == 1 for name in projection.ADDRESS_SAYS_NOTHING - {"vault_content_objects", "note_versions"})


def test_a_link_that_is_gone_doesnt_name_its_ends(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _say(home, "auto-1")
    _insert(home.alpha, "note-1", "a note")
    _insert(home.alpha, "note-2", "another")
    db = GraphDB(home.alpha)
    try:
        for name, target, relation in (("a", "auto-1", "sells-the-pelican"), ("b", "note-2", "explains")):
            db.conn.execute("INSERT INTO edges(id,source_id,source_type,target_id,target_type,relation,metadata,created_at) "
                            "VALUES(?,'note-1','source',?,'source',?,'{}','2026')", (name, target, relation))
        db.commit()
        db.conn.execute("DELETE FROM edges")
        db.commit()
    finally:
        db.close()
    _from(friend, home)
    held = _everything(friend)
    assert "pelican" not in held and "explains" in held


@pytest.mark.parametrize("before", [True, False], ids=["they had it", "it came and went before"])
@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
def test_a_deleted_note_leaves_none_of_its_words(tmp_path, seeded, before):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members, seeded=seeded)
    _insert(home.alpha, "note-1", "the pelican")
    db = GraphDB(home.alpha)
    try:
        db.insert_thought(Thought(id="t1", source_id="note-1", content="all about the pelican", turn_number=1))
        for version in (1, 2):
            db.insert_note_version("note-1", version, f"pelican, version {version}")
        db.conn.execute("INSERT INTO note_comments(id,source_id,content,created_at) VALUES('c1','note-1','I like the pelican','2026')")
        db.commit()
        if before:
            _from(friend, home)
            assert _everything(friend).count("pelican") >= 5
        db.conn.execute("PRAGMA foreign_keys=ON")
        db.conn.execute("DELETE FROM sources WHERE id='note-1'")
        db.commit()
    finally:
        db.close()
    _insert(home.alpha, "note-after", "after")
    _from(friend, home)
    assert _has(friend.alpha, "note-after") and not _has(friend.alpha, "note-1")
    # The search index keeps a deleted word in its own pages until it tidies
    # up, here as at home, and finds nothing by it.
    assert "pelican" not in _everything(friend, but="_fts")
    with sqlite3.connect(friend.alpha) as conn:
        for index in ("sources_fts", "thoughts_fts"):
            assert conn.execute(f"SELECT COUNT(*) FROM {index} WHERE {index} MATCH 'pelican'").fetchone()[0] == 0


def test_who_wrote_a_row_is_stored_as_it_was_sent(tmp_path, monkeypatch):
    """Only what is written here asks who one is here (GraphDB.persona_here)."""
    ann = KeyPair.generate()
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=[ann.public_hex])
    db = GraphDB(home.alpha)
    db.insert_source(Source(id="n", type="note", title="Ladders", persona_id="cd" * 32))
    db.insert_comment("n", "Ten", persona_id="ef" * 32)
    db.close()

    def asks(*_a, **_k):
        raise AssertionError("what another computer sent was written anew")
    monkeypatch.setattr(GraphDB, "persona_here", asks)
    _from(second, home, as_member=False)
    with sqlite3.connect(second.alpha) as conn:
        assert conn.execute("SELECT persona_id FROM sources WHERE id = 'n'").fetchone() == ("cd" * 32,)
        assert conn.execute("SELECT persona_id FROM note_comments").fetchall() == [("ef" * 32,)]
