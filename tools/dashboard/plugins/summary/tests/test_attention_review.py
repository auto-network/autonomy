"""Attention reviews: every operator message is looked at and none is cut, a
flag must quote the operator, no reminder invents a permission, a failed run
is never "nothing missed", and nobody is messaged."""
import inspect
import json
from datetime import datetime, timezone

import pytest

from tools.dashboard.plugins.summary import activity, attention_review as ar, runtime
from tools.dashboard.plugins.summary.entrypoints.schemas import ATTENTION_SET_ID, AttentionRecordV1
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — the signed-organization fixture
from tools.graph import settings_ops
from tools.graph.schemas.registry import declared_home, declared_writer

NOW = datetime(2027, 1, 14, 21, 0, tzinfo=timezone.utc).timestamp()
REF = "auto-0114-190000@Desk"


def turn(n, role, text, at="20:00"):
    return {"turn_number": n, "role": role, "content": text, "created_at": f"2027-01-14T{at}:00Z"}


ASK = "Please make the lending desk print receipts, and tell me why the door light blinks."
TURNS = [
    turn(1, "user", "The desk opens at nine on Saturdays.", "19:40"),
    turn(2, "claude", "Noted.", "19:41"),
    turn(3, "user", ASK, "20:05"),
    turn(4, "claude", "Receipts print now. Should I also record the door light?", "20:20"),
    turn(5, "user", '<crosstalk from="auto-0114-200000" label="Door">\nIt blinks when open.\n</crosstalk>', "20:21"),
    turn(6, "user", "Ok", "20:30"),
    turn(6, "claude", "Thanks.", "20:31"),
]


#: What the messages of TURNS are called in a first review of all of them.
NAMES = {1: "m1", 3: "m2", 6: "m3"}


def item(n, state="handled", what="receipts", **kw):
    return {"message": NAMES.get(n, n), "what": what, "kind": "action", "state": state, "evidence": "t4", **kw}


def flag(**kw):
    return {"message": "m2", "quote": "tell me why the door light blinks", "why": "never answered",
            "reminder": 'The operator asked to "tell me why the door light blinks". No answer or record exists.',
            "permission": "", **kw}


def result(*items, flags=()):
    return {"items": list(items) or [item(1), item(3), item(3, "unanswered_offer", "door light"), item(6)], "raise": list(flags)}


class World:
    def __init__(self):
        self.rows, self.now, self.on, self.mine, self.broken = {}, NOW, "shadow", True, ""
        self.turns, self.launched, self.reports, self.files, self.state = list(TURNS), [], [], {}, "RUNNING"
        self.limit, self.seen = ar.MATERIAL_BYTES, {}
        self.unread = {}
        self.svc = ar.AttentionService(
            load=self.load, save=self.save, mode=lambda: self.on, owner=lambda: self.mine, gather=self.gather,
            keep=lambda k, p: self.files.__setitem__(k, json.dumps(p)), kept=lambda k: json.loads(self.files.get(k, "{}")),
            launch=self.launch, run_state=lambda run: self.state,
            report=lambda org, ref, run: self.reports.append(run), look=lambda org, refs, since: {**{r: seen() for r in refs}, **self.seen},
            clock=lambda: self.now)

    def load(self, org):
        if self.broken == "read":
            raise OSError("database is locked")
        return {k: json.loads(v) for k, v in self.rows.items()}

    def save(self, org, ref, rec):
        if self.broken == "lost":
            return
        runtime.validate_row(AttentionRecordV1, rec)
        self.rows[ref] = json.dumps(rec)

    def gather(self, org, ref, rec, now, whole):
        if ref in self.unread:
            if self.unread[ref]:
                raise self.unread[ref]
            return []
        parts = ar.build_material(ref, self.turns, scope_from=float(rec.get("whole_to" if whole else "reviewed_to") or 0),
                                  now=now, open_items=rec.get("open") or [], limit=self.limit)
        said = [t["content"] for t in ar.operator_messages(self.turns)]
        return [{**p, "said": said} for p in parts]

    def launch(self, org, text):
        if self.broken == "launch":
            raise RuntimeError("HTTP 429: attention.review is stopped")
        self.launched.append(text)
        return f"job-{len(self.launched)}"

    def rec(self):
        return json.loads(self.rows[REF])

    def end(self, state="DONE"):
        self.state = state
        self.svc.settle("autonomy")
        self.state = "RUNNING"

    def review(self, raw, kind="asked"):
        assert self.svc.start("autonomy", REF, kind)[0]
        got = self.svc.post("autonomy", f"job-{len(self.launched)}", raw)
        self.end()
        return got


@pytest.fixture
def w():
    return World()


# ---- the material

def test_the_material_says_who_spoke_and_what_is_in_scope():
    since = ar.epoch("2027-01-14T20:00:00Z")
    [part] = ar.build_material(REF, TURNS, scope_from=since, now=NOW)
    text = part["text"]
    assert "[t1 19:40] OPERATOR (context only):" in text and "[t3 20:05] OPERATOR (IN SCOPE, m1):" in text
    assert "[t5 20:21] message from other session:" in text and "[t6 20:30] OPERATOR (IN SCOPE, m2):\nOk" in text
    assert [m["turn"] for m in part["messages"]] == [3, 6]
    assert part["to"] == ar.epoch("2027-01-14T20:30:00Z")


def test_nothing_said_and_nothing_open_gives_no_material():
    assert ar.build_material(REF, TURNS, scope_from=NOW, now=NOW) == []


def test_a_long_session_is_split_and_no_message_is_lost_or_cut():
    turns, said = [], []
    for n in range(1, 121):
        text = f"Request {n}: " + f"shelf {n} needs a label. " * 40
        said.append(text.strip())
        turns += [turn(2 * n, "user", text, f"{10 + n // 20}:{n % 20 * 2:02d}"),
                  turn(2 * n + 1, "claude", "Working. " * 200 + f"Done {n}?", f"{10 + n // 20}:{n % 20 * 2 + 1:02d}")]
    parts = ar.build_material(REF, turns, scope_from=0, now=NOW, limit=60_000)
    assert len(parts) > 2
    assert [m["text"] for p in parts for m in p["messages"]] == said
    for p in parts:
        assert all(m["text"] in p["text"] for m in p["messages"])
        assert len(p["text"].encode()) <= 62_000
    assert [p["to"] for p in parts] == sorted(p["to"] for p in parts)
    assert all("goes on after this part" in p["text"] for p in parts[:-1])
    assert "goes on after this part" not in parts[-1]["text"]
    assert "Done 120?" in parts[-1]["text"]                 # a reply keeps its end, where questions sit


def test_earlier_talk_never_crowds_out_what_is_to_be_judged():
    turns = [turn(n, "claude", "An earlier report. " * 100, f"20:{n:02d}") for n in range(1, 25)] + [
        turn(30, "user", ASK, "20:30"), turn(31, "claude", "On it.", "20:31")]
    [part] = ar.build_material(REF, turns, scope_from=ar.epoch("2027-01-14T20:29:00Z"), now=NOW, limit=12_000)
    assert [m["turn"] for m in part["messages"]] == [30] and "On it." in part["text"]
    assert "[t24 20:24]" in part["text"] and "[t1 20:01]" not in part["text"]


def test_one_message_over_the_limit_is_still_whole():
    long = "Put a label on every shelf in the back room. " * 400
    parts = ar.build_material(REF, [turn(1, "user", "Hello there, desk", "20:00"), turn(2, "user", long, "20:01"),
                                    turn(3, "claude", "Done.", "20:02")], scope_from=0, now=NOW, limit=6000)
    assert [m["turn"] for p in parts for m in p["messages"]] == [1, 2]
    assert any(long.strip() in p["text"] for p in parts)


def test_a_message_stored_twice_is_one_and_a_repeated_ok_is_two():
    twice = [turn(1, "user", ASK, "20:00"), turn(2, "claude", "On it.", "20:01"), turn(3, "user", ASK, "20:02"),
             turn(4, "user", "Ok", "20:03"), turn(5, "user", "Ok", "20:04")]
    assert [t["turn_number"] for t in ar.operator_messages(twice)] == [3, 4, 5]


def test_a_message_queued_and_then_delivered_is_judged_once_and_not_due_again(w):
    """The attention list times it by its delivery."""
    w.turns = [turn(1, "user", ASK, "19:30"), turn(2, "claude", "Working.", "19:31"), turn(3, "user", ASK, "19:35")]
    w.seen = {REF: seen(85)}
    w.svc.tick("autonomy")
    assert [m["turn"] for m in json.loads(w.files[w.rec()["runs"][0]["id"]])["messages"]] == [3]
    judge_all(w)
    for _ in range(30):
        w.now += 600
        w.svc.tick("autonomy")
    assert len(w.rec()["runs"]) == 1


def test_a_session_that_never_started_is_said_to_have_no_turns():
    [part] = ar.build_material(REF, TURNS, scope_from=0, now=NOW, records=["20:10 task auto-ab12: Door light"],
                               peers=[{"name": "auto-0114-203000", "alive": False, "turns": 0}])
    assert "auto-0114-203000: not running, 0 turns (it has not started)" in part["text"]
    assert "20:10 task auto-ab12: Door light" in part["text"]


def test_a_successor_is_shown_with_what_it_was_given():
    [part] = ar.build_material(REF, TURNS, scope_from=0, now=NOW, successor=(
        "auto-0114-204500@Desk", [turn(1, "user", "# Handover\nReceipts are done.", "20:45")]))
    assert "The session that took over: auto-0114-204500@Desk" in part["text"] and "Receipts are done." in part["text"]


def test_secrets_are_not_passed_on():
    key = "sk-ant-" + "a1B2" * 12
    [part] = ar.build_material(REF, [turn(1, "user", f"Use {key} for the printer", "20:00")], scope_from=0, now=NOW)
    assert key not in part["text"] and key not in json.dumps(part["messages"])


# ---- the check

MESSAGES = [{"id": "m2", "turn": 3, "text": ASK}, {"id": "m3", "turn": 6, "text": "Ok"}]


@pytest.mark.parametrize("change, wrong", [
    ({"quote": "tell me why the door light flickers"}, "did not say this"),
    ({"quote": "door light"}, "did not say this"),
    ({"quote": "It blinks when open."}, "did not say this"),
    ({"message": "m3"}, "did not say this"),
    ({"message": "m9"}, "not a message in scope"),
    ({"message": None}, "not a message in scope"),
    ({"reminder": ""}, "no reminder"),
    ({"reminder": "word " * 61}, "words; 60 at most"),
    ({"reminder": "The door light is open. Run graph bead to record it."}, "names a command"),
    ({"reminder": "The operator asked you about the door light."}, 'says "you"'),
    ({"reminder": "The door light is open. This session may proceed."}, "permission"),
    ({"reminder": "The door light is open and needs no further go-ahead."}, "permission"),
    ({"reminder": "The operator approved this.", "permission": "Yes, go and do it all"}, "did not give this permission"),
])
def test_a_flag_that_misquotes_or_misleads_is_refused(change, wrong):
    _f, bad = ar.check_flag(flag(**change), MESSAGES, [ASK, "Ok"])
    assert any(wrong in b for b in bad), bad


def test_a_good_flag_passes_and_a_permission_in_the_operators_words_may_be_named():
    assert ar.check_flag(flag(), MESSAGES, [ASK])[1] == []
    said = "Yes, record every fault you find at the desk"
    ok = flag(permission=said, reminder=f'The door light has no record. The operator gave permission: "{said}".')
    assert ar.check_flag(ok, MESSAGES, [ASK, said])[1] == []


def test_the_words_whole_message_may_be_short():
    assert ar.check_flag(flag(message="m3", quote="Ok"), MESSAGES, [ASK])[1] == []


def test_a_message_without_an_item_is_reported_and_bad_items_are_left_out():
    got, problems = ar.check_result(result(item(3), item(9), item(3, "finished")), MESSAGES, [ASK])
    assert [i["turn"] for i in got["items"]] == [3]
    assert got["skipped"] == ["m3"] and any("no item for m3" in p for p in problems)
    assert any("no such message" in p for p in problems) and any("unknown state" in p for p in problems)


def test_a_dropped_flag_is_counted_and_a_fourth_is_too_many():
    got, _ = ar.check_result(result(flags=[flag()] * 4 + [flag(quote="something else entirely here")]), MESSAGES, [ASK])
    assert (len(got["flags"]), len(got["dropped"])) == (3, 2)


@pytest.mark.parametrize("raw", [None, [], "x", {"items": "x", "raise": 3}, {"items": [3], "raise": [3]}])
def test_rubbish_is_not_a_result(raw):
    got, problems = ar.check_result(raw, MESSAGES, [ASK])
    assert not got["items"] and not got["flags"] and problems


# ---- the runs

def test_a_review_keeps_what_is_open_and_its_flags(w):
    assert w.review(result(flags=[flag()])) == (200, {"ok": True, "problems": []})
    rec = w.rec()
    assert rec["reviewed_to"] == ar.epoch("2027-01-14T20:30:00Z")
    [left] = rec["open"]
    assert (left["what"], left["state"], left["quote"]) == ("door light", "unanswered_offer", ASK)
    assert rec["flags"][0]["verdict"] == "" and rec["runs"][-1]["state"] == "done"
    assert "result" not in rec["runs"][-1]
    assert w.reports[-1]["flags"] == 1


def test_only_the_job_started_for_it_may_write_a_result(w):
    w.svc.start("autonomy", REF)
    assert w.svc.post("autonomy", "auto-0114-190000", result())[0] == 403
    assert w.svc.post("autonomy", "", result())[0] == 403
    assert w.svc.post("autonomy", "job-1", result())[0] == 200
    w.end()
    assert w.svc.post("autonomy", "job-1", result())[0] == 409


def test_a_result_can_be_corrected_twice_and_the_last_one_counts(w):
    w.svc.start("autonomy", REF)
    assert w.svc.post("autonomy", "job-1", result(flags=[flag(quote="not what was said at all")]))[1]["problems"]
    w.svc.post("autonomy", "job-1", result(flags=[flag()]))
    w.svc.post("autonomy", "job-1", result(flags=[flag()]))
    assert w.svc.post("autonomy", "job-1", result())[0] == 409
    w.end()
    assert len(w.rec()["flags"]) == 1


def test_a_second_look_updates_what_was_open_and_sees_later_replies(w):
    w.review(result())
    ident = w.rec()["open"][0]["id"]
    w.now += 3 * 3600
    w.turns.append(turn(7, "claude", "The door light blinks while the door is open.", "22:00"))
    assert w.svc.start("autonomy", REF, "second")[0]
    text = w.launched[-1]
    assert f"[{ident}] t3 door light (was unanswered_offer" in text and "The door light blinks while" in text
    w.svc.post("autonomy", "job-2", {"items": [item(ident)], "raise": []})
    w.end()
    assert w.rec()["open"] == []


def test_an_open_item_the_job_skips_stays_open(w):
    w.review(result())
    w.turns.append(turn(8, "user", "Please move the returns box closer to the door.", "20:50"))
    w.review({"items": [item("m1")], "raise": []})
    assert [o["what"] for o in w.rec()["open"]] == ["door light"]


def test_a_message_nobody_judged_is_carried_whole_and_never_counted_as_reviewed(w):
    """Coordinator's review, 2026-12-22: the job said nothing about a message,
    the run closed as clean, and the next one had nothing to look at."""
    long = "Also delete the old backup copies. " + "They are in the back room. " * 60
    w.turns.insert(4, turn(5, "user", long, "20:22"))
    status, said = w.review({"items": [item("m1"), item("m2"), item("m4")], "raise": []})
    assert status == 200 and not said["ok"] and any("no item for m3" in p for p in said["problems"])
    [left] = w.rec()["open"]
    assert (left["state"], left["quote"]) == ("not_judged", long.strip())
    line = ar.activity_line(w.reports[-1])
    assert "1 not judged, so looked at again next time" in line and "nothing missed" not in line

    assert w.svc.start("autonomy", REF, "second")[0]
    assert f"OPERATOR (IN SCOPE, {left['id']}):\n{long.strip()}" in w.launched[-1]
    w.svc.post("autonomy", "job-2", {"items": [], "raise": []})
    w.end("FAILED")
    assert [o["id"] for o in w.rec()["open"]] == [left["id"]]                  # still there after a failed look
    w.review({"items": [item(left["id"], "missed", "delete the copies"), item(left["id"], "handled", "where they are")],
              "raise": [flag(message=left["id"], quote="delete the old backup copies",
                             reminder='The operator said "delete the old backup copies". Nothing records it.')]}, "second")
    [now] = w.rec()["open"]
    assert (now["what"], now["state"]) == ("delete the copies", "missed") and len(w.rec()["flags"]) == 1


def test_two_messages_with_one_turn_number_are_two(w):
    """A short answer shares the turn before it, and holds the decision."""
    w.turns = [turn(1, "user", "Which of the two should we keep then", "20:00"), turn(1, "user", "No", "20:01"),
               turn(2, "claude", "Keeping the first.", "20:02")]
    _s, said = w.review({"items": [item("m1")], "raise": []})
    assert any("no item for m2" in p for p in said["problems"])
    assert [(o["quote"], o["state"]) for o in w.rec()["open"]] == [("No", "not_judged")]


def test_an_open_item_without_a_state_is_not_a_clean_run(w):
    w.review(result())
    w.turns.append(turn(8, "user", "Please move the returns box closer to the door.", "20:50"))
    w.review({"items": [item("m1")], "raise": []})
    assert w.reports[-1]["skipped"] == 1 and "nothing missed" not in ar.activity_line(w.reports[-1])


def test_letting_old_items_go_is_said_and_spares_what_was_not_judged(w):
    w.review(result())
    rec = w.rec()
    rec["open"] = [{**rec["open"][0], "id": f"old{n}", "since": n} for n in range(ar.OPEN_KEPT)]
    rec["open"][0]["state"] = "not_judged"
    w.rows[REF] = json.dumps(rec)
    w.turns.append(turn(8, "user", "Please move the returns box closer to the door.", "20:50"))
    w.review({"items": [item("m1", "missed", "returns box")], "raise": []})
    kept = {o["id"] for o in w.rec()["open"]}
    assert len(kept) == ar.OPEN_KEPT and "old0" in kept and "old1" not in kept
    assert "1 older open item let go" in ar.activity_line(w.reports[-1])


def test_a_result_whose_material_is_gone_before_it_settles_is_a_failure(w):
    w.svc.start("autonomy", REF)
    w.svc.post("autonomy", "job-1", result())
    w.files.clear()
    w.end()
    assert w.rec()["runs"][-1]["state"] == "failed" and not w.rec().get("reviewed_to")


def test_nothing_new_and_nothing_open_starts_nothing(w):
    w.review(result(item(1), item(3), item(6)))
    assert w.svc.start("autonomy", REF) == (False, "nothing said since the last review, and nothing open")


def test_a_split_session_is_reviewed_part_by_part(w):
    w.limit = 3000
    w.turns = [turn(n, "user", f"Request {n}: " + "label the shelf now. " * 50, f"20:{n:02d}") for n in range(1, 7)]
    seen = []
    while w.svc.start("autonomy", REF)[0]:
        kept = json.loads(w.files[w.rec()["runs"][-1]["id"]])
        seen += [m["turn"] for m in kept["messages"]]
        w.svc.post("autonomy", f"job-{len(w.launched)}", {"items": [item(m["id"]) for m in kept["messages"]], "raise": []})
        w.end()
        w.now += 60
        assert len(w.launched) < 10
    assert seen == [1, 2, 3, 4, 5, 6] and len(w.launched) > 1


@pytest.mark.parametrize("how", ["ended", "late", "launch"])
def test_a_failed_run_leaves_its_messages_unreviewed_and_says_so(w, how):
    w.broken = "launch" if how == "launch" else ""
    w.svc.start("autonomy", REF)
    if how == "ended":
        w.end("FAILED")
    elif how == "late":
        w.now += ar.RUN_TIMEOUT_S + 1
        w.svc.settle("autonomy")                # first seen running
        w.now += ar.RUN_TIMEOUT_S + 1
        w.svc.settle("autonomy")
    rec = w.rec()
    assert rec["runs"][-1]["state"] == "failed" and not rec.get("reviewed_to")
    assert "could not check" in ar.activity_line(w.reports[-1])
    w.broken = ""
    assert w.svc.start("autonomy", REF)[0]


def test_a_result_without_one_usable_item_is_not_nothing_missed(w):
    w.svc.start("autonomy", REF)
    assert w.svc.post("autonomy", "job-1", {"items": [], "raise": []})[0] == 400
    w.end()
    assert w.rec()["runs"][-1]["state"] == "failed" and not w.rec().get("reviewed_to")


def test_a_run_whose_material_is_gone_trusts_nothing(w):
    w.svc.start("autonomy", REF)
    w.files.clear()
    assert w.svc.post("autonomy", "job-1", result())[0] == 409


def test_three_failures_stop_this_session_until_it_is_reset(w):
    for _ in range(3):
        assert w.svc.start("autonomy", REF)[0]
        w.end("FAILED")
    assert w.reports[-1]["stopped"]
    assert "stopped" in w.svc.start("autonomy", REF)[1]
    assert w.svc.reset("autonomy", REF) and w.svc.start("autonomy", REF)[0]


@pytest.mark.parametrize("change", [{"on": "off"}, {"mine": False}, {"broken": "lost"}])
def test_nothing_starts_when_off_elsewhere_or_uncounted(w, change):
    vars(w).update(change)
    assert not w.svc.start("autonomy", REF)[0] and not w.launched


def test_an_unreadable_record_starts_nothing(w):
    w.broken = "read"
    with pytest.raises(OSError):
        w.svc.start("autonomy", REF)
    assert not w.launched


def test_two_reviews_in_one_second_keep_their_own_material(w):
    w.review(result())
    w.review({"items": [item(w.rec()["open"][0]["id"])], "raise": []}, "second")
    assert len(w.files) == 2 and len({r["id"] for r in w.rec()["runs"]}) == 2


def test_one_review_of_a_session_at_a_time(w):
    assert w.svc.start("autonomy", REF)[0]
    assert w.svc.start("autonomy", REF)[1] == "a review of this session is under way"


# ---- when it starts

HOUR = 3600


def seen(*minutes_ago, ended=False, to="", source="s-1"):
    return {"source": source, "times": sorted(NOW - 60 * m for m in minutes_ago), "ended": ended, "to": to}


def judge_all(w):
    """The running job gives every message an item, all handled."""
    run = next(r for rec in w.rows.values() for r in json.loads(rec)["runs"] if r["state"] == "open")
    names = [m["id"] for m in json.loads(w.files[run["id"]])["messages"]]
    assert w.svc.post("autonomy", run["run_id"], {"items": [item(n) for n in names], "raise": []})[1]["ok"]
    w.end()


def test_a_message_is_looked_at_an_hour_after_it_was_said_and_once(w):
    w.seen = {REF: seen(55)}
    w.svc.tick("autonomy")
    assert not w.launched
    w.now += 5 * 60
    w.svc.tick("autonomy")
    assert [r["kind"] for r in w.rec()["runs"]] == ["hourly"] and w.rec()["source"] == "s-1"
    judge_all(w)
    for _ in range(5):
        w.now += HOUR
        w.svc.tick("autonomy")
    assert len(w.launched) == 1


def test_without_input_nothing_starts(w):
    for _ in range(120):
        w.now += 60
        w.svc.tick("autonomy")
    assert not w.launched and not w.rows


@pytest.mark.parametrize("change", [{"on": "off"}, {"mine": False}])
def test_a_tick_does_nothing_when_off_or_elsewhere(w, change):
    vars(w).update(change)
    w.seen = {REF: seen(90)}
    w.svc.tick("autonomy")
    assert not w.launched and not w.rows


@pytest.mark.parametrize("how", [{"to": "auto-0114-203000@Desk"}, {"ended": True}])
def test_a_handover_or_an_end_is_looked_at_at_once_and_only_once(w, how):
    w.seen = {REF: seen(2, **how)}
    w.svc.tick("autonomy")
    assert w.rec()["runs"][-1]["kind"] == "handover"
    kept = json.loads(w.files[w.rec()["runs"][-1]["id"]])
    assert [m["turn"] for m in kept["messages"]] == [1, 3, 6]          # the whole session, not the last hour
    w.svc.post("autonomy", "job-1", {"items": [item(m["id"]) for m in kept["messages"]], "raise": []})
    w.end()
    w.now += 60
    w.svc.tick("autonomy")
    assert len(w.launched) == 1 and w.rec()["left"] == (how.get("to") or "ended")


def test_a_handover_too_long_for_one_run_is_looked_at_to_its_end(w):
    w.limit = 3000
    w.turns = [turn(n, "user", f"Request {n}: " + "label the shelf now. " * 50, f"20:{n:02d}") for n in range(1, 7)]
    w.rows[REF] = json.dumps({"session_ref": REF, "reviewed_to": NOW, "open": [], "flags": [], "runs": []})
    w.seen = {REF: seen(30, to="auto-0114-203000@Desk")}
    got = []
    for _ in range(12):
        n = len(w.launched)
        w.svc.tick("autonomy")
        if len(w.launched) == n:
            break
        assert not w.rec().get("left") and w.rec()["runs"][-1]["kind"] == "handover"
        kept = json.loads(w.files[w.rec()["runs"][-1]["id"]])
        got += [m["turn"] for m in kept["messages"]]
        w.svc.post("autonomy", f"job-{len(w.launched)}", {"items": [item(m["id"]) for m in kept["messages"]], "raise": []})
        w.end()
        w.now += 60
        w.seen[REF]["times"] = []                                      # only its place in the work keeps it due
    assert got == [1, 2, 3, 4, 5, 6] and len(w.launched) > 1
    assert w.rec()["left"] == "auto-0114-203000@Desk" and not w.rec()["whole_to"]


def looks(w, hours, raw):
    """When, in hours, each look started, ticking every ten minutes."""
    out = []
    for step in range(hours * 6):
        n = len(w.launched)
        w.svc.tick("autonomy")
        if len(w.launched) > n:
            out.append(step / 6)
            w.svc.post("autonomy", f"job-{len(w.launched)}", raw(w))
            w.end()
        w.now += 600
    return out


def test_something_open_is_looked_at_twice_more_then_left(w):
    w.review(result())
    got = looks(w, 24 * 6, lambda w: {"items": [item(w.rec()["open"][0]["id"], "missed")], "raise": []})
    assert got == [3, 27] and w.rec()["open"][0]["looks"] == 3


def test_a_message_no_job_judges_stays_due_but_never_more_than_once_an_hour(w):
    """Its session has something else open too, so each run has a usable item."""
    w.review({"items": [item(1), item(3, "missed")], "raise": []})
    other = next(o["id"] for o in w.rec()["open"] if o["state"] == "missed")
    got = looks(w, 24 * 5, lambda w: {"items": [item(other, "missed")], "raise": []})
    assert len(got) >= 5 and min(b - a for a, b in zip(got, got[1:])) >= 1
    assert "not_judged" in {o["state"] for o in w.rec()["open"]} and w.svc.health("autonomy")["not_judged"] == 1


def test_a_job_that_never_judges_the_only_open_message_stops_after_three(w):
    w.review({"items": [item(1), item(3)], "raise": []})
    got = looks(w, 24 * 3, lambda w: {"items": [], "raise": []})
    assert got == [3, 4, 5]
    assert w.svc.health("autonomy")["stopped"] == [REF]
    assert [o["state"] for o in w.rec()["open"]] == ["not_judged"]


def test_a_failed_review_waits_an_hour_before_the_next(w):
    w.seen = {REF: seen(90)}
    w.svc.tick("autonomy")
    w.end("FAILED")
    w.now += 59 * 60
    w.svc.tick("autonomy")
    assert len(w.launched) == 1
    w.now += 60
    w.svc.tick("autonomy")
    assert len(w.launched) == 2


@pytest.mark.parametrize("why", [None, OSError("database is locked")])
@pytest.mark.parametrize("how", [{}, {"ended": True}])
def test_a_session_that_cannot_be_read_is_said_and_never_blocks_the_others(w, why, how):
    w.unread, w.seen = {REF: why}, {REF: seen(200, **how), "auto-0114-200500@Desk": seen(90)}
    w.svc.tick("autonomy")
    assert len(w.launched) == 1 and json.loads(w.rows["auto-0114-200500@Desk"])["runs"][0]["state"] == "open"
    judge_all(w)
    assert "could not check" in ar.activity_line(w.reports[0]) and ar.UNREAD in ar.activity_line(w.reports[0])
    assert w.rec()["reviewed_to"] < min(w.seen[REF]["times"]) and not w.rec().get("left")
    oldest = w.svc.health("autonomy")["oldest"]
    assert oldest["session"] == REF and "tried again an hour after" in oldest["why"] and ar.UNREAD in oldest["why"]
    for _ in range(59):
        w.now += 60
        w.svc.tick("autonomy")
    assert len(w.rec()["runs"]) == 1                                   # an hour apart, like any failed review
    w.unread = {}
    w.now += 60
    w.svc.tick("autonomy")
    assert w.rec()["runs"][-1]["state"] == "open"


def test_a_session_that_stays_unreadable_stops_after_three_and_uses_up_no_starts(w):
    names = [f"auto-0114-3{i:05d}@Desk" for i in range(8)]
    w.unread, w.seen = dict.fromkeys(names), {n: seen(200) for n in names}
    for _ in range(5 * 60):
        w.svc.tick("autonomy")
        w.now += 60
    assert not w.launched and not w.svc.held("autonomy", w.now)
    assert all(len(json.loads(w.rows[n])["runs"]) == 3 for n in names)
    assert w.svc.health("autonomy")["stopped"] == names and w.svc.health("autonomy")["oldest"]["why"].startswith("stopped after")


def test_a_refused_start_does_not_go_down_the_line(w):
    """What refuses one start refuses them all."""
    crowd(w, 5)
    w.broken = "launch"
    w.svc.tick("autonomy")
    assert len(w.reports) == 1


def crowd(w, n):
    """*n* sessions, each with something said long enough ago."""
    w.seen = {f"auto-0114-1{i:05d}@Desk": seen(90 + i, source=f"s-{i}") for i in range(n)}


def through(w):
    n = len(w.launched)
    w.svc.tick("autonomy")
    if len(w.launched) > n:
        judge_all(w)


def test_the_seventh_start_in_an_hour_waits_and_is_not_lost(w):
    crowd(w, 8)
    for _ in range(20):
        through(w)
        w.now += 60
    assert len(w.launched) == 6 and "in the last hour" in w.svc.health("autonomy")["held"]
    w.now += HOUR
    through(w), through(w)
    assert len(w.launched) == 8


def test_forty_starts_a_day_are_the_most(w):
    crowd(w, 60)
    for _ in range(20 * 6):
        through(w)
        w.now += 600
    assert len(w.launched) == 40 and "in the last day" in w.svc.health("autonomy")["held"]


def test_every_start_of_one_busy_session_is_counted(w):
    w.rows[REF] = json.dumps({"session_ref": REF, "runs": [
        {"id": str(n), "state": "done", "started_at": NOW - 7200 - n, "finished_at": NOW - 7000} for n in range(39)]})
    assert w.svc.start("autonomy", REF)[0]
    w.end("FAILED")
    assert "in the last day" in w.svc.start("autonomy", REF)[1]


def test_two_at_once_are_the_most(w):
    crowd(w, 3)
    for _ in range(4):
        w.svc.tick("autonomy")
    assert len(w.launched) == 2


def test_handovers_go_first_then_what_waited_longest(w):
    w.seen = {"a@Desk": seen(90), "b@Desk": seen(200), "c@Desk": seen(5, ended=True)}
    assert [d[1] for d in w.svc.waiting("autonomy", w.now)] == ["c@Desk", "b@Desk", "a@Desk"]


def test_health_says_when_the_reviews_stopped_coming(w):
    w.seen = {REF: seen(90)}
    assert not w.svc.health("autonomy")["behind"]
    w.now += HOUR
    health = w.svc.health("autonomy")
    assert health["behind"] and health["oldest"] == {"session": REF, "said_at": NOW - 5400, "why": "its turn has not come"}


def test_the_look_finds_who_was_spoken_to_and_who_ended(monkeypatch):
    from tools.graph import ops
    ended, gone, asked = "auto-0114-120000@Desk", "auto-0114-130000@Attic", []
    monkeypatch.setattr(runtime, "_sessions_everywhere", lambda: {REF: {"graph_source_id": "s-1", "state": "idle"}})
    monkeypatch.setattr(runtime, "_attention_load", lambda org: {ended: {"source": "s-2"}, gone: {"source": "s-3"}})
    monkeypatch.setattr(ops, "list_attention", lambda **kw: asked.append(kw["org"]) or [
        {"source_id": s, "created_at": "2027-01-14T20:05:00Z", "content": text}
        for s, text in (("s-1", ASK), ("s-1", "Ok"), ("s-1", "<environment_context>"), ("s-2", ASK), ("s-9", ASK))])
    monkeypatch.setattr(runtime, "machine_label", lambda: "Desk")
    monkeypatch.setattr(runtime, "session_ended", lambda name: True)
    monkeypatch.setattr(runtime, "succession", lambda: type("S", (), {
        "records": lambda self, org: {}, "follow": lambda self, org, ref, taken: REF if ref == ended else ref})())
    got = runtime._attention_look("autonomy", [gone], NOW - 86400)
    assert asked == ["autonomy"] and set(got) == {REF, ended, gone}
    assert len(got[REF]["times"]) == 2 and not got[REF]["ended"] and not got[REF]["to"]
    assert got[ended]["ended"] and got[ended]["to"] == REF
    assert not got[gone]["ended"]                                      # its machine doesn't answer: not known to have ended


def test_only_the_operator_resets_and_an_organizations_session_reads_its_own(monkeypatch):
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.testclient import TestClient
    from tools.dashboard.plugins.summary.entrypoints import api
    asked = []
    monkeypatch.setattr(runtime, "attention_service", lambda: type("S", (), {
        "reset": staticmethod(lambda org, ref: asked.append((org, ref)) or True),
        "health": staticmethod(lambda org: {"mode": "shadow"}), "load": staticmethod(lambda org: {REF: {"session_ref": REF}})})())
    c = TestClient(Starlette(routes=api.routes))
    refused = JSONResponse({"error": "operator only"}, status_code=403)
    monkeypatch.setattr(api, "_operator_guard", lambda request: refused)
    assert c.post("/api/summary/attention/reset", json={"session": REF}).status_code == 403 and not asked
    monkeypatch.setattr(api, "_operator_guard", lambda request: None)
    assert c.post("/api/summary/attention/reset", json={"session": REF}).json() == {"ok": True, "was_stopped": True}
    assert c.post("/api/summary/attention/reset", json=[REF]).status_code == 400 and asked == [("autonomy", REF)]
    monkeypatch.setattr(api, "_caller_session", lambda request: refused)
    assert c.get("/api/summary/attention").status_code == 403
    monkeypatch.setattr(api, "_caller_session", lambda request: ("auto-0114-200000", "anchore"))
    assert c.get("/api/summary/attention").status_code == 404
    monkeypatch.setattr(api, "_caller_session", lambda request: ("auto-0114-200000", "autonomy"))
    assert c.get("/api/summary/attention").json() == {"mode": "shadow", "sessions": [{"session_ref": REF}]}


# ---- what others see

def test_activity_holds_counts_and_never_the_operators_words(w, monkeypatch):
    written = []
    monkeypatch.setattr(activity, "_write_run", lambda **kw: written.append(kw))
    monkeypatch.setattr(activity, "_tokens_of", lambda run: 31_000)
    monkeypatch.setattr(activity, "_machine", lambda: "Desk")
    w.review(result(flags=[flag()]))
    activity.record_attention_review("autonomy", REF, w.reports[-1])
    text = json.dumps(written)
    assert "1 may have been missed" in text and "31,000" in text
    assert "door light" not in text and "receipts" not in text


def test_the_record_stays_in_its_organization_and_only_the_dashboard_writes_it(org):  # noqa: F811
    """Against real, signed Settings: it quotes what was said in the
    organization, so it stays there."""
    assert declared_home(ATTENTION_SET_ID) == "organization" and declared_writer(ATTENTION_SET_ID) == "dashboard"
    rec = {"session_ref": REF, "reviewed_to": 5.0, "flags": [flag(id="f1", at=1.0, verdict="")]}
    runtime._attention_save(ORG, REF, rec)
    assert runtime._attention_load(ORG)[REF]["flags"][0]["quote"] == flag()["quote"]
    with settings_ops.generic_write(), pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.write_by_key(ATTENTION_SET_ID, 1, REF, rec, org=ORG)


def test_a_record_another_member_wrote_is_not_acted_on(org):  # noqa: F811
    org.signer["as"] = org.other.public_hex
    settings_ops.upsert_by_key(ATTENTION_SET_ID, 1, REF, {"session_ref": REF, "reviewed_to": 9e9}, org=ORG)
    org.signer["as"] = org.member.public_hex
    assert runtime._attention_load(ORG) == {}


def test_the_module_cannot_message_anyone():
    for source in (inspect.getsource(ar), inspect.getsource(runtime.attention_service)):
        for word in ("crosstalk send", "deliver(", "send_message", "session/send", "notify("):
            assert word not in source


def test_the_prompt_takes_material_with_braces():
    assert '{"a": 1}' in ar.ACTION["prompt_template"].format(custom_input='{"a": 1}')


# ---- gathering, one organization at a time

def test_gathering_reads_only_the_sessions_own_organization(monkeypatch):
    from tools.dashboard.dao import beads as dao_beads
    from tools.graph import ops
    asked = []
    stores = {"autonomy": {"s-1": TURNS + [turn(9, "claude", "Ask auto-0114-201500 and auto-0114-201600.", "20:40")],
                           "s-2": [turn(1, "claude", "Started.", "20:16")]},
              "anchore": {"s-3": [turn(1, "claude", "Their private work.", "20:17")]}}
    names = {"auto-0114-190000": "s-1", "auto-0114-201500": "s-2", "auto-0114-201600": "s-3"}

    def read(source, *, max_chars, org, peers):
        asked.append((org, peers))
        return {"entries": stores[org].get(source, [])}
    monkeypatch.setattr(ops, "read_source_full", read)
    monkeypatch.setattr(ops, "get_session", lambda name, org: {"id": names[name]} if names.get(name) in stores[org] else None)
    monkeypatch.setattr(ops, "list_notes", lambda **kw: asked.append((kw["org"], kw["peers"])) or [])
    monkeypatch.setattr(dao_beads, "get_beads_created_since", lambda since, org: asked.append((org, [])) or [])
    monkeypatch.setattr(runtime, "_sessions_everywhere", lambda: {
        REF: {"graph_source_id": "s-1", "state": "idle"},
        "auto-0114-201600@Desk": {"graph_source_id": "s-3", "state": "idle", "org": "anchore", "label": "Secret plan"}})
    monkeypatch.setattr(runtime, "succession", lambda: type("S", (), {"follow": lambda self, org, ref: ref})())
    [part] = runtime._attention_gather("autonomy", REF, {}, NOW, False)
    assert set(map(str, asked)) == {"('autonomy', [])"}
    assert "auto-0114-201500: not running, 1 turns" in part["text"]
    assert "auto-0114-201600:" not in part["text"] and "private work" not in part["text"]
    assert ASK in part["said"]


def test_an_unreadable_task_list_is_said_and_not_taken_for_none(monkeypatch):
    from tools.dashboard.dao import beads as dao_beads
    from tools.graph import ops

    def broken(*a, **kw):
        raise OSError("no tracker")
    monkeypatch.setattr(dao_beads, "get_beads_created_since", broken)
    monkeypatch.setattr(ops, "list_notes", lambda **kw: [])
    assert runtime._records_since("autonomy", NOW) == ["(the list of tasks could not be read)"]
