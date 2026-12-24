"""Only somebody's first session is told that it is one (getting_started/first.py)."""
import pytest

from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.getting_started import first
from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import schemas
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — real stores, a personal one among them

AT = "2026-03-01T00:00:00Z"


@pytest.fixture
def sessions(org, tmp_path):  # noqa: F811
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")

    def add(name, by="", **chosen):
        dashboard_db.insert_session(tmux_name=name, session_type="container", project=first.WORKSPACE, harness="claude")
        dashboard_db.set_launch_provenance(name, launched_by=by, home_machine="", launch_op_id="")
        dashboard_db.set_launch_choices(name, chosen)
        return name
    return add


def is_first(name):
    return first.is_first(first.WORKSPACE, name)


def _answer(**did):
    runtime._SetStore(schemas.ANSWER_SET_ID).write("personal", "s1@there:q1", {"at": AT, **did})


def test_the_session_the_set_up_starts_is_the_first_and_so_is_the_next_while_nobody_said_a_word(sessions):
    assert is_first(sessions("one"))
    assert is_first(sessions("two")) and is_first("one")


def test_a_session_started_with_a_sentence_never_is_not_even_the_very_first(sessions):
    assert not is_first(sessions("one", by=first.FROM_THE_PAGE))
    assert not is_first(sessions("two"))                         # they have said something by now


@pytest.mark.parametrize("words", [{"primer_text": "Look at this note."}, {"primer_url": "graph://abc"}])
def test_nor_one_that_was_given_something_to_do(sessions, words):
    assert not is_first(sessions("one", **words))
    assert is_first(sessions("two"))                             # that was no word of theirs


def test_once_they_wrote_in_a_session_no_other_is_nor_that_one_resumed(sessions):
    sessions("one")
    dashboard_db.update_last_input_at("one")
    assert not is_first("one") and not is_first(sessions("two"))


def test_an_answered_card_counts_on_each_of_their_computers(sessions):
    """The answer is a Setting: nothing of the session itself is known here."""
    sessions("here")
    _answer(option="dismissed", dismissal=True)
    assert is_first("here")
    _answer(option="show", label="Show me")
    assert not is_first("here")


def test_the_page_promises_no_question_from_a_session_that_was_told_to_ask_none(sessions, monkeypatch):
    """Their second computer: the answer has come from the first one, and a session runs here."""
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr("tools.dashboard.session_presence.session_org", lambda row: "personal")   # its workspace isn't installed here
    sessions("here")
    assert runtime.first_session("personal")["state"] == "ready"
    _answer(option="show", label="Show me")
    assert runtime.first_session("personal")["state"] == "late"


def test_a_message_from_the_page_counts_as_well(sessions):
    sessions("here")
    runtime._SetStore(schemas.MESSAGE_SET_ID).write("personal", "s1@there:m1", {"to": "s1@there", "text": "Hello", "at": AT})
    assert not is_first("here")


def test_what_cannot_be_read_never_leaves_somebody_new_without_the_text(sessions, monkeypatch):
    sessions("one")

    def away(*_a, **_k):
        raise RuntimeError("locked")
    monkeypatch.setattr("tools.graph.settings_ops.read_set", away)
    assert is_first("one")
    monkeypatch.setattr(dashboard_db, "get_session", away)
    monkeypatch.setattr(dashboard_db, "get_conn", away)
    assert is_first("one")


def test_no_other_workspace_is_asked_about(monkeypatch):
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: pytest.fail("looked"))
    assert first.is_first("harbor", "one")


def test_every_start_of_a_session_asks_it():
    """A start, a resume, and a start in a machine of its own."""
    import inspect

    from tools.dashboard import microvm_launch, server
    for start in (server._run_project_session_start, server._run_session_resume_start, microvm_launch.build_bundle):
        assert "is_first" in inspect.getsource(start), start.__name__
