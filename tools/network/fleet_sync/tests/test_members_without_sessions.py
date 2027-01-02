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
from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_sync.blob_transport import BlobReceiver, encode_blob_request
from tools.network.fleet_sync.materialize import ContentAddressedBlobStore
from tools.network.fleet_sync.tests.test_org_channel_routing import Member, _has, _insert
from tools.network.fleet_sync.catalog import MutationCatalog
from tools.network.fleet_sync.codec import encode_value
from tools.network.fleet_sync.projection import Projection, member_predicate_sql
from tools.network.fleet_sync.tests.test_own_entries_from_members import persons_two, position, pull as _from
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


def _setting(member, identity: str, set_id: str, key: str) -> None:
    db = GraphDB(member.alpha)
    try:
        _insert_setting(db.conn, identity=identity, set_id=set_id, key=key, state="raw")
        db.conn.commit()
    finally:
        db.close()


SETTINGS = "SELECT id, set_id, payload FROM settings ORDER BY id"


@pytest.mark.parametrize("by_id", [None, "supersedes", "excludes"])
def test_nothing_from_another_member_deletes_the_sealed_org_root_key(tmp_path, by_id):
    """Neither by its address nor by the id of its row, and what else came
    with it is taken in. It is not asked for again."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), _sends_everything(Member(tmp_path, "friend", bob, members))
    _setting(home, "org-key", NETWORK_ORG_KEY_SET_ID, "ours")
    if by_id is None:
        _setting(friend, "org-key", NETWORK_ORG_KEY_SET_ID, "ours")
    else:
        _setting(friend, "org-key", "autonomy.workspace", "ours")
        _sql(friend, f"UPDATE settings SET {by_id}='another'")
    _sql(friend, "DELETE FROM settings")
    _setting(friend, "ws", "autonomy.workspace", "workshop")
    _from(home, friend)
    held = [("org-key", NETWORK_ORG_KEY_SET_ID, "{}"), ("ws", "autonomy.workspace", "{}")]
    assert _sql(home, SETTINGS) == held
    assert position(home, friend) >= _sql(friend, "SELECT MAX(timestamp_ns) FROM fleet_sync_transactions")[0][0]
    _from(home, friend)
    assert _sql(home, SETTINGS) == held


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
@pytest.mark.parametrize("set_id", [NETWORK_ORG_KEY_SET_ID, "session.ask"])
def test_no_row_of_ones_own_is_taken_from_another_member(tmp_path, seeded, set_id):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members, seeded=seeded), _sends_everything(Member(tmp_path, "friend", bob, members))
    _setting(friend, "theirs", set_id, "pelican")
    _setting(friend, "ws", "autonomy.workspace", "workshop")
    _from(home, friend)
    assert _sql(home, SETTINGS) == [("ws", "autonomy.workspace", "{}")]
    assert "pelican" not in _everything(home)


def test_another_members_row_takes_no_id_of_the_sealed_org_root_key(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _setting(home, "org-key", NETWORK_ORG_KEY_SET_ID, "ours")
    _setting(friend, "org-key", "autonomy.workspace", "workshop")
    _from(home, friend)
    assert _sql(home, SETTINGS) == [("org-key", NETWORK_ORG_KEY_SET_ID, "{}")]


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
def test_ones_own_computers_go_on_sharing_the_sealed_org_root_key(tmp_path, seeded):
    """A second computer gets it, also one that asked a member first; it gets
    the one that replaces it; and a deletion of one's own arrives."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members, second_seeded=seeded)
    friend = Member(tmp_path, "friend", bob, members)
    _setting(home, "org-key", NETWORK_ORG_KEY_SET_ID, "ours")
    _insert(home.alpha, "note-after", "after")
    _from(friend, home)
    _from(second, friend)
    assert _has(second.alpha, "note-after") and _sql(second, SETTINGS) == []
    _from(second, home, as_member=False)
    assert _sql(second, SETTINGS) == [("org-key", NETWORK_ORG_KEY_SET_ID, "{}")]
    _sql(home, """UPDATE settings SET payload='{"new": 1}'""")
    _from(second, home, as_member=False)
    assert [json.loads(r[2]) for r in _sql(second, SETTINGS)] == [{"new": 1}]
    _sql(home, "DELETE FROM settings")
    _from(second, home, as_member=False)
    assert _sql(second, SETTINGS) == []


def test_the_process_that_serves_others_knows_the_plugins_sets():
    """It runs no plugin. Not knowing what a set declares, it would send it."""
    goes = set(subprocess.run(
        [sys.executable, "-c", "from tools.network.fleet_sync.projection import member_set_ids; print(*sorted(member_set_ids()))"],
        capture_output=True, text=True, check=True).stdout.split())
    assert "autonomy.workspace" in goes
    assert "autonomy.disclosure.mark" not in goes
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


def _sql(member, *statements) -> list:
    db = GraphDB(member.alpha)
    try:
        rows = [db.conn.execute(s).fetchall() for s in statements][-1]
        db.conn.commit()
        return [tuple(row) for row in rows]
    finally:
        db.close()


def _sends_everything(member):
    """*member*'s computer runs another program."""
    as_it_is = member.scheduler

    def scheduler(**asked):
        running = as_it_is(**asked)
        running._projection_for = lambda *_a: Projection.FULL
        return running
    member.scheduler = scheduler
    return member


def _whole_session(member) -> None:
    """A session with words, a summary, a file, a version, a claim, a captured
    thought and links, each of which says the word."""
    _say(member, "auto-1-0123456789", file=b"a key" * 100)
    _sql(member,
         "INSERT INTO attachments(id,hash,filename,size_bytes,file_path,source_id) VALUES('f2','h2','pelican.png',1,'/f2','auto-1-01234')",
         "INSERT INTO claims(id,subject_id,predicate,source_id,evidence) VALUES('cl','x','is','auto-1-0123456789','pelican')",
         "INSERT INTO captures(id,content,source_id,created_at) VALUES('cp','pelican','auto-1-0123456789','2026')",
         "INSERT INTO note_comments(id,source_id,content,created_at) VALUES('co','auto-1-0123456789','pelican','2026')",
         "INSERT INTO note_versions(source_id,version,content,created_at) VALUES('auto-1-0123456789',1,'pelican','2026')",
         "INSERT INTO nodes(id,type,title,status,created_at,updated_at) VALUES('n1','task','a node','idea','2026','2026')",
         *(f"INSERT INTO node_refs(node_id,ref_id,ref_type,metadata) VALUES('n1','{ref}','source','{{\"n\": \"pelican\"}}')"
           for ref in ("auto-1-0123456789", "auto-1-01234")),
         *(f"INSERT INTO edges(id,source_id,source_type,target_id,target_type,relation,metadata,created_at) "
           f"VALUES('{ref}','auto-x','bead','{ref}','{kind}','r','{{\"n\": \"pelican\"}}','2026')"
           for ref, kind in (("auto-1-0123456789", "source"), ("auto-1-01234", "source"), ("auto-1-0123456789-t1", "thought"))))


@pytest.mark.parametrize("seeded", [True, False], ids=["changes", "the first, whole one"])
@pytest.mark.parametrize("before", [True, False], ids=["the note first", "the session first"])
@pytest.mark.parametrize("name", ["auto-1-0123456789", "auto-1-0123456789-x", "auto-1-01234", "auto-1-01234-x"])
def test_a_sessions_words_go_by_the_session_whatever_a_note_is_called(tmp_path, seeded, before, name):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members, seeded=seeded)
    other = Member(tmp_path, "other", bob, members)
    _insert(other.alpha, name, "a note")
    if before and name != "auto-1-0123456789":
        _from(home, other)
    _whole_session(home)
    _from(home, other)
    _insert(home.alpha, "note-after", "after")
    _from(friend, home)
    assert _has(friend.alpha, "note-after") and "pelican" not in _everything(friend)
    assert _sql(home, "SELECT type FROM sources WHERE id='auto-1-0123456789'") == [("session",)]


def test_another_member_ends_no_session_and_ones_own_computer_does(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    friend = Member(tmp_path, "friend", bob, members)
    _say(home, "auto-1")
    _insert(friend.alpha, "auto-1", "the same name")
    _sql(friend, "DELETE FROM sources")
    _insert(friend.alpha, "from-friend", "hello")
    _from(home, friend)
    _from(home, friend)
    assert _has(home.alpha, "from-friend") and _has(home.alpha, "auto-1") and "pelican" in _everything(home)
    _from(second, home, as_member=False)
    assert _has(second.alpha, "auto-1")
    _sql(home, "PRAGMA foreign_keys=ON", "DELETE FROM sources WHERE id='auto-1'")
    _from(second, home, as_member=False)
    assert not _has(second.alpha, "auto-1") and _has(second.alpha, "from-friend")


@pytest.mark.parametrize("change", [
    "UPDATE sources SET publication_state='published', title='theirs'",
    "UPDATE thoughts SET source_id='theirs'", "UPDATE thoughts SET content='theirs'", "DELETE FROM thoughts",
    "UPDATE derivations SET source_id='theirs'", "DELETE FROM derivations",
    "UPDATE attachments SET source_id='theirs'", "DELETE FROM attachments", "DELETE FROM edges",
    "UPDATE attachments SET source_id='theirs' WHERE source_id='auto-1-0123'"])
def test_no_row_of_a_session_is_changed_from_another_members_computer(tmp_path, change):
    """Also where they hold the same rows."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    link = ("INSERT INTO edges(id,source_id,source_type,target_id,target_type,relation,metadata,created_at) "
            "VALUES('e','auto-x','bead','auto-1','source','r','{}','2026')")
    shortened = ("INSERT INTO attachments(id,hash,filename,size_bytes,file_path,source_id) "
                 "VALUES('f2','h2','a.png',1,'/f2','auto-1-0123')")
    for member in (friend, home):
        _say(member, "auto-1", file=b"a key" * 100)
        _say(member, "auto-1-0123456789")
        _sql(member, link, shortened)
    _insert(friend.alpha, "theirs", "a note")
    _sql(friend, change)
    _sends_everything(friend)
    tables = ("sources", "thoughts", "derivations", "attachments", "edges")
    held = [_sql(home, f"SELECT * FROM {table}") for table in tables]
    _from(home, friend)
    now = [_sql(home, f"SELECT * FROM {table}") for table in tables]
    now[0] = [row for row in now[0] if row[0] != "theirs"]
    assert now == held and _has(home.alpha, "theirs")


@pytest.mark.parametrize("newer", [True, False], ids=["the note is newer", "the session is newer"])
@pytest.mark.parametrize("back_first", [True, False], ids=["home asks first", "home is asked first"])
def test_a_note_under_a_sessions_id_that_came_first_gives_way(tmp_path, newer, back_first):
    """One's second computer has it before the session arrives there."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    friend, third = Member(tmp_path, "friend", bob, members), Member(tmp_path, "third", bob, members)
    if newer:
        _say(home, "auto-1")
    _insert(friend.alpha, "auto-1", "a note")
    if not newer:
        _say(home, "auto-1")
    _from(second, friend)
    assert _sql(second, "SELECT type FROM sources WHERE id='auto-1'") == [("note",)]
    for puller, server in ((home, second), (second, home)) if back_first else ((second, home), (home, second)):
        _from(puller, server, as_member=False)
    for mine in (home, second):
        assert _sql(mine, "SELECT type FROM sources WHERE id='auto-1'") == [("session",)] and "pelican" in _everything(mine)
        _insert(mine.alpha, f"after-{mine.name}", "after")
        _from(third, mine)
        assert _has(third.alpha, f"after-{mine.name}")
    assert "pelican" not in _everything(third)


@pytest.fixture
def by_way_of_the_second(tmp_path):
    """Two computers of one person, of which only the first has the session,
    and two of another person's."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    friend, third = Member(tmp_path, "friend", bob, members), Member(tmp_path, "third", bob, members)
    _say(home, "auto-1")
    return home, second, friend, third


def _writer(member, source_id: str) -> str:
    """The computer that wrote the row, as its entry says it."""
    return _sql(member, "SELECT o.incarnation FROM fleet_sync_catalog c JOIN fleet_sync_transactions t ON t.id=c.transaction_ref "
                "JOIN fleet_sync_origins o ON o.id=t.origin_id WHERE c.address=x'"
                + encode_value(["sources", [source_id]]).hex() + "'")[0][0]


def _nothing_is_lost_or_given(home, second, third) -> None:
    _nothing_is_lost_or_given_of(1, home, second, third)


def _nothing_is_lost_or_given_of(turns, home, second, third) -> None:
    for puller, server in ((home, second), (second, home), (home, second)):
        _from(puller, server, as_member=False)
    for mine in (home, second):
        assert _sql(mine, "SELECT type FROM sources WHERE id='auto-1'") == [("session",)], mine.name
        assert _sql(mine, "SELECT COUNT(*) FROM thoughts WHERE source_id='auto-1'") == [(turns,)], mine.name
        _insert(mine.alpha, f"after-{mine.name}", "after")
        _from(third, mine)
        assert _has(third.alpha, f"after-{mine.name}")
    assert "pelican" not in _everything(third)


@pytest.mark.parametrize("claims", [False, True], ids=["as their own", "as one of mine"])
@pytest.mark.parametrize("again", [False, True], ids=["gone", "there again"])
@pytest.mark.parametrize("between", [False, True], ids=["at the end", "in between"])
def test_a_note_that_came_and_went_under_a_sessions_id_takes_nothing_along(
        by_way_of_the_second, monkeypatch, claims, again, between):
    home, second, friend, third = by_way_of_the_second
    says = home if claims else friend
    as_it_is = fss.encode_transaction_header

    def sent(statement=None):
        """Friend's change at my second computer, under the name of *says*."""
        _sql(friend, statement) if statement else _insert(friend.alpha, "auto-1", "a note")
        with monkeypatch.context() as patched:
            patched.setattr(fss, "encode_transaction_header", lambda origin, *rest, **named: as_it_is(
                says.machine.public_hex if origin == friend.machine.public_hex else origin, *rest, **named))
            _from(second, friend)

    sent()
    assert _has(second.alpha, "auto-1") and _writer(second, "auto-1") == says.machine.public_hex
    sent("DELETE FROM sources WHERE id='auto-1'")
    assert _has(second.alpha, "auto-1") is claims     # a deletion under my name isn't taken from them
    if between:
        _from(home, second, as_member=False)
        _from(second, home, as_member=False)
    if again:
        sent()
        _from(home, friend)
    _nothing_is_lost_or_given(home, second, third)


@pytest.mark.parametrize("held", [True, False], ids=["both had it", "only the first had it"])
def test_what_is_left_of_a_session_i_deleted_goes_with_no_note(tmp_path, held):
    """Its files and links outlive it."""
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    friend, third = Member(tmp_path, "friend", bob, members), Member(tmp_path, "third", bob, members)
    _whole_session(home)
    if held:
        _from(second, home, as_member=False)
    _sql(home, "PRAGMA foreign_keys=ON", "DELETE FROM sources WHERE type='session'")
    _from(second, home, as_member=False)
    assert "pelican" in _everything(home) and "pelican" in _everything(second)
    for name in ("auto-1-0123456789", "auto-1-01234"):
        _insert(friend.alpha, name, "a note")
    for mine in (home, second):
        _from(mine, friend)
    _from(home, second, as_member=False)
    for mine in (home, second):
        assert not _has(mine.alpha, "auto-1-0123456789")
        _insert(mine.alpha, f"after-{mine.name}", "after")
        _from(third, mine)
        assert _has(third.alpha, f"after-{mine.name}")
    assert "pelican" not in _everything(third)


def test_a_new_computer_gets_a_lost_ones_note_with_words_and_file_from_a_member(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members, second_seeded=False)
    friend = Member(tmp_path, "friend", bob, members)
    _say(home, "a-note", file=b"a key" * 100, kind="note")
    _from(friend, home)
    _from(second, friend)
    held = _everything(second)
    assert _has(second.alpha, "a-note") and SECRET in held and "key.png" in held
    assert _writer(second, "a-note") == home.machine.public_hex


@pytest.mark.parametrize("first", [True, False], ids=["before the note", "after the note"])
@pytest.mark.parametrize("way", ["straight", "by way of the second"])
def test_a_note_stays_a_note_whatever_kind_another_member_sends_under_its_id(tmp_path, first, way):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    friend = _sends_everything(Member(tmp_path, "friend", bob, members))
    third = Member(tmp_path, "third", bob, members)
    if first:
        _insert(home.alpha, "a-note", "mine")
    _say(friend, "a-note")
    _insert(friend.alpha, "theirs", "a note")
    if not first:
        _insert(home.alpha, "a-note", "mine")
    _from(home if way == "straight" else second, friend)
    for puller, server in ((home, second), (second, home)):
        _from(puller, server, as_member=False)
    for mine in (home, second):
        assert _has(mine.alpha, "theirs")
        assert _sql(mine, "SELECT type, title FROM sources WHERE id='a-note'") == [("note", "mine")]
    _from(third, home)
    assert _has(third.alpha, "a-note")


def test_what_never_goes_to_members_isnt_changed_by_them(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), _sends_everything(Member(tmp_path, "friend", bob, members))
    thread = "INSERT INTO threads(id,title,status,created_at,updated_at) VALUES('th','{}','active','2026','2026')"
    _sql(home, thread.format("mine"))
    _sql(friend, thread.format("theirs"))
    _from(home, friend)
    _sql(friend, "DELETE FROM threads")
    _from(home, friend)
    assert _sql(home, "SELECT title FROM threads") == [("mine",)]


def test_a_store_from_before_learns_what_stays_here(tmp_path):
    """Also after its table was built anew, which drops the triggers."""
    from tools.network.fleet_sync import projection

    ann = KeyPair.generate()
    home = Member(tmp_path, "home", ann, [ann.public_hex])
    _say(home, "auto-1")
    _insert(home.alpha, "a-note", "a note")
    for left in (f"DROP TABLE {projection.STAYS_HERE_TABLE}", "SELECT 1"):
        with sqlite3.connect(home.alpha) as conn:
            for name in projection._STAYS_HERE_TRIGGERS:
                conn.execute(f"DROP TRIGGER {name}")
            conn.execute(left)
        _insert(home.alpha, f"opened-{len(left)}", "opens the store")
        assert _sql(home, f"SELECT id FROM {projection.STAYS_HERE_TABLE}") == [("auto-1",)]
        assert projection.stays_here_kept(sqlite3.connect(home.alpha))
    # And what hangs on a source that was deleted before; not what hangs on one that is still to come.
    _sql(home, "PRAGMA foreign_keys=OFF", "DELETE FROM sources WHERE id='auto-1'",
         "INSERT INTO thoughts(id,source_id,content) VALUES('early','to-come','x')")
    with sqlite3.connect(home.alpha) as conn:
        conn.execute(f"DROP TRIGGER {projection._STAYS_HERE_TRIGGERS[0]}")
        conn.execute(f"DELETE FROM {projection.STAYS_HERE_TABLE}")
    _insert(home.alpha, "opened-again", "opens the store")
    assert _sql(home, f"SELECT id FROM {projection.STAYS_HERE_TABLE}") == [("auto-1",)]
    _sql(home, "UPDATE sources SET type='conversation' WHERE id='a-note'", "UPDATE sources SET type='note' WHERE id='a-note'")
    assert ("a-note",) in _sql(home, f"SELECT id FROM {projection.STAYS_HERE_TABLE}")


@pytest.mark.parametrize("by_member_of", ["friend", "home"], ids=["as their own note", "under my first computer's name"])
@pytest.mark.parametrize("breaks_off", [False, True], ids=["whole", "breaks off"])
@pytest.mark.parametrize("at_once", [False, True], ids=["turn by turn", "in one transaction"])
def test_no_turn_counts_as_a_notes_while_its_session_is_still_to_come(
        by_way_of_the_second, monkeypatch, by_member_of, breaks_off, at_once):
    """The session's own row carries its newest time, so it comes after all its
    turns. My second computer has a note under its id by then."""
    home, second, friend, third = by_way_of_the_second
    turns = [(f"INSERT INTO thoughts(id,source_id,content,turn_number) VALUES('auto-1-t{turn}','auto-1','{SECRET}',{turn})",
              f"UPDATE sources SET last_activity_at='2026-12-29T10:00:{turn:02}Z' WHERE id='auto-1'") for turn in range(2, 40)]
    if at_once:                                       # one transaction, sent in several groups
        monkeypatch.setattr(fss, "SERVE_GROUP_OPERATIONS", 3)
        _sql(home, *(insert for insert, _touched in turns), turns[-1][1])
    else:
        for insert, touched in turns:
            _sql(home, insert)
            _sql(home, touched)
    _insert(friend.alpha, "auto-1", "a note")
    as_it_is = fss.encode_transaction_header
    says = {"friend": friend, "home": home}[by_member_of].machine.public_hex
    with monkeypatch.context() as patched:
        patched.setattr(fss, "encode_transaction_header", lambda origin, *rest, **named: as_it_is(says, *rest, **named))
        _from(second, friend)
    assert _sql(second, "SELECT type FROM sources WHERE id='auto-1'") == [("note",)] and _writer(second, "auto-1") == says

    applied, seen = fss.SQLiteFleetSyncStore.apply_many, []

    def step_by_step(self, groups, **how):
        done = applied(self, groups, **how)
        there, goes = (_sql(second, f"SELECT COUNT(*) FROM thoughts WHERE {rule}")[0][0]
                       for rule in ("source_id='auto-1'", member_predicate_sql("thoughts")))
        seen.append((there, goes))
        if breaks_off and there >= 10:
            raise ConnectionError("the line breaks")
        return done
    with monkeypatch.context() as patched:
        patched.setattr(fss, "APPLY_BATCH_TRANSACTIONS", 1)
        patched.setattr(fss.SQLiteFleetSyncStore, "apply_many", step_by_step)
        if breaks_off:
            with pytest.raises(ConnectionError):
                _from(second, home, as_member=False)
        else:
            _from(second, home, as_member=False)
    assert len(seen) >= (3 if at_once else 10) and {goes for _there, goes in seen} == {0}
    _from(third, second)
    assert "pelican" not in _everything(third)
    _from(second, home, as_member=False)
    assert _sql(second, "SELECT COUNT(*) FROM thoughts WHERE source_id='auto-1'") == [(39,)]
    assert position(second, home) >= _sql(home, "SELECT MAX(timestamp_ns) FROM fleet_sync_transactions")[0][0]
    # Nothing of it is asked for again.
    assert _from(second, home, as_member=False)["mutation_frames"] == 0
    _nothing_is_lost_or_given_of(39, home, second, third)


@pytest.mark.parametrize("meanwhile", ["goes on", "is deleted"])
def test_a_session_that_changes_while_it_is_sent_leaves_nothing_unfinished(by_way_of_the_second, monkeypatch, meanwhile):
    home, second, friend, third = by_way_of_the_second
    for turn in range(2, 12):
        _sql(home, f"INSERT INTO thoughts(id,source_id,content,turn_number) VALUES('auto-1-t{turn}','auto-1','{SECRET}',{turn})")
        _sql(home, f"UPDATE sources SET last_activity_at='2026-12-29T10:00:{turn:02}Z' WHERE id='auto-1'")
    _insert(friend.alpha, "auto-1", "a note")
    _from(second, friend)
    if meanwhile == "goes on":
        at, change = "sources_to_send_first", [
            f"INSERT INTO thoughts(id,source_id,content,turn_number) VALUES('auto-1-t12','auto-1','{SECRET}',12)",
            "UPDATE sources SET last_activity_at='2026-12-29T11:00:00Z' WHERE id='auto-1'"]
    else:
        at, change = "_live_row", ["PRAGMA foreign_keys=ON", "DELETE FROM sources WHERE id='auto-1'"]
    as_it_is, done = getattr(MutationCatalog, at), []

    def first_changes(*args):
        if not done and (at != "_live_row" or args[1:] == ("sources", ("auto-1",))):
            done.append(True)
            for statement in change:
                _sql(home, statement)
        return as_it_is(*args)
    with monkeypatch.context() as patched:
        patched.setattr(MutationCatalog, at, first_changes if at != "_live_row" else staticmethod(first_changes))
        _from(second, home, as_member=False)
    assert done
    _from(third, second)
    assert "pelican" not in _everything(third)
    _from(second, home, as_member=False)
    assert _sql(second, "SELECT COUNT(*) FROM fleet_sync_transactions WHERE complete=0") == [(0,)]
    assert position(second, home) >= _sql(home, "SELECT MAX(timestamp_ns) FROM fleet_sync_transactions")[0][0]
    assert _from(second, home, as_member=False)["mutation_frames"] == 0
    if meanwhile == "goes on":
        _nothing_is_lost_or_given_of(12, home, second, third)
    else:
        _from(third, second)
        assert not _has(home.alpha, "auto-1") and "pelican" not in _everything(third)


_LONG = "kept-1229-000099"


@pytest.mark.parametrize("name", [_LONG, _LONG[:12], _LONG[:4]], ids=["whole", "its beginning", "a few characters"])
@pytest.mark.parametrize("what", ["a link", "a reference", "a remark", "a file"])
def test_nothing_that_names_a_session_comes_before_its_row(by_way_of_the_second, monkeypatch, what, name):
    """My second computer has a member's note under the name by then, and
    before the session stand others of that beginning that are deleted."""
    home, second, friend, third = by_way_of_the_second
    if what == "a remark" and name != _LONG:
        pytest.skip("a remark names its source in full")
    gone = [f"{_LONG[:-2]}{number:02}" for number in range(25)]
    _sql(home, *(f"INSERT INTO sources(id,type,title) VALUES('{one}','session','x')" for one in gone))
    _sql(home, "PRAGMA foreign_keys=ON", *(f"DELETE FROM sources WHERE id='{one}'" for one in gone))
    _sql(home, f"INSERT INTO sources(id,type,title) VALUES('{_LONG}','session','x')",
         "INSERT INTO nodes(id,type,title,status,created_at,updated_at) VALUES('n1','task','a','idea','2026','2026')")
    _sql(home, {
        "a link": "INSERT INTO edges(id,source_id,source_type,target_id,target_type,relation,metadata,created_at) "
                  f"VALUES('e1','b','bead','{name}','source','r','{{\"n\":\"{SECRET}\"}}','2026')",
        "a reference": f"INSERT INTO node_refs(node_id,ref_id,ref_type,metadata) VALUES('n1','{name}','source','{{\"n\":\"{SECRET}\"}}')",
        "a remark": f"INSERT INTO note_comments(id,source_id,content,created_at) VALUES('c1','{name}','{SECRET}','2026')",
        "a file": "INSERT INTO attachments(id,hash,filename,size_bytes,file_path,source_id) "
                  f"VALUES('f1','{'ab' * 32}','{SECRET}.png',9,'/f1','{name}')"}[what])
    _sql(home, f"UPDATE sources SET last_activity_at='2026-12-29T10:00:00Z' WHERE id='{_LONG}'")
    _insert(friend.alpha, name if len(name) < 8 else _LONG, "a note")
    _from(second, friend)
    applied, table, seen = fss.SQLiteFleetSyncStore.apply_many, {
        "a link": "edges", "a reference": "node_refs", "a remark": "note_comments", "a file": "attachments"}[what], []

    def step_by_step(self, groups, **how):
        done = applied(self, groups, **how)
        # A file's row waits among the parked ones until its bytes are there.
        there = _sql(second, f"SELECT (SELECT COUNT(*) FROM {table}) + (SELECT COUNT(*) FROM fleet_sync_quarantine "
                     f"WHERE table_name='{table}')")[0][0]
        seen.append((there, _sql(second, f"SELECT COUNT(*) FROM {table} WHERE {member_predicate_sql(table)}")[0][0]))
        if there:
            raise ConnectionError("the line breaks")
        return done
    with monkeypatch.context() as patched:
        patched.setattr(fss, "APPLY_BATCH_TRANSACTIONS", 1)
        patched.setattr(fss.SQLiteFleetSyncStore, "apply_many", step_by_step)
        with pytest.raises(ConnectionError):
            _from(second, home, as_member=False)
    assert seen[-1] == (1, 0)
    _from(third, second)
    assert "pelican" not in _everything(third)


def test_a_turn_that_another_member_ends_by_way_of_the_second_stays(by_way_of_the_second):
    home, second, friend, third = by_way_of_the_second
    _insert(friend.alpha, "theirs", "a note")
    _sql(friend, "INSERT INTO thoughts(id,source_id,content) VALUES('auto-1-t1','theirs','x')", "DELETE FROM thoughts")
    _from(second, friend)
    _from(home, second, as_member=False)
    assert _sql(home, "SELECT content FROM thoughts") == [(SECRET,)]


@pytest.mark.parametrize("way", ["straight", "by way of the second"])
def test_words_left_without_their_source_go_with_no_note(by_way_of_the_second, way):
    home, second, friend, third = by_way_of_the_second
    _sql(home, "PRAGMA foreign_keys=OFF", "DELETE FROM sources WHERE id='auto-1'")
    assert _sql(home, "SELECT COUNT(*) FROM thoughts") == [(1,)]
    _insert(friend.alpha, "auto-1", "a note")
    if way == "straight":
        _from(home, friend)
    else:
        _from(second, friend)
        _from(home, second, as_member=False)
    _insert(home.alpha, "after", "after")
    _from(third, home)
    assert _has(third.alpha, "after") and "pelican" not in _everything(third)


def test_members_go_on_changing_and_deleting_each_others_notes(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _insert(home.alpha, "one", "one")
    _insert(home.alpha, "two", "two")
    _from(friend, home)
    _sql(friend, "UPDATE sources SET title='changed' WHERE id='one'", "DELETE FROM sources WHERE id='two'")
    _from(home, friend)
    assert _sql(home, "SELECT id, title FROM sources WHERE id IN ('one', 'two')") == [("one", "changed")]


def test_a_file_that_names_its_note_by_the_beginning_still_goes(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, friend = Member(tmp_path, "home", ann, members), Member(tmp_path, "friend", bob, members)
    _insert(home.alpha, "0123456789ab-cdef", "a note")
    _sql(home, *(f"INSERT INTO attachments(id,hash,filename,size_bytes,file_path,source_id) VALUES('{name}','{name}','{name}.png',1,'/{name}','{named}')"
                 for name, named in (("whole", "0123456789ab-cdef@2"), ("short", "0123456789ab"), ("none", "0123"))))
    _from(friend, home)
    held = _everything(friend)                # its bytes come by a way of their own
    assert "whole.png" in held and "short.png" in held and "none.png" not in held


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
    assert "id=?" in plan and "SCAN s" not in plan and "(type=?)" not in plan, plan
    assert ("id>? AND id<?" in plan) is (table != "thoughts"), plan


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


def test_a_host_is_given_no_set_that_stays_with_one_person():
    """So a host has nothing to ask about when a member's computer delivers."""
    from tools.network.fleet_sync.projection import host_set_ids, kept_from_members

    assert host_set_ids() and not host_set_ids() & kept_from_members()
