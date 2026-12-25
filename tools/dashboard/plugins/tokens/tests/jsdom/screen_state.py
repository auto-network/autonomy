"""The Spend screen's state with invented figures, in the shape GET
/api/tokens/screen has. Writes screen_state.json beside it; run it after a
change here. *now* is Wednesday 23 December 2026, 14:00 in Chicago."""
import json
from pathlib import Path

NOW, DAY = 1798056000, 86400
MIDNIGHT = 1798005600
SCAN, STATUS, REVIEW, BUILD = "librarian.disclosure_scanner", "summary.project-status", "summary.question-review", "bead.build"


def control(use, label, per_hour, per_day, org="tools", **more):
    return {"use": use, "org": org, "label": label, "state": "on", "by": None, "at": None, "per_hour": per_hour, "per_day": per_day, "machine": "Desk", "last_hour": 1, "last_day": 9, **more}


def agent(use, label, runs, used, cost, controls, where, hit=()):
    hours = [[0] * 24 for _ in range(7)]
    for d, n in enumerate(runs):
        for i in range(n):
            hours[d][8 + i % 10] += 1
    return {"id": use, "label": label, "runs": runs, "used": used, "cost": cost, "hit": list(hit), "controls": controls, "hours": hours, "where": where}


KEY = {"Desk": "aa11" * 16, "Home": "bb22" * 16}


def session(name, label, used, *, org="tools", plan="Work", machine="Desk", **more):
    return {"id": f"{name}@{machine}", "session": f"{name}@{KEY[machine]}", "label": label, "org": org, "plan": plan, "used": used, **more}


SESSIONS = [
    session("auto-1", "Lending desk", [1.2, 1.1, .4, .3, .9, 1.0, 1.3]), session("auto-2", "Garden website", [.6, .8, .4, .1, .7, .9, .8], org="seedlings"),
    session("auto-3", "Phone app", [.4, .6, .2, 0, .8, 1.3, 1.2], org="seedlings", plan="Personal"), session("auto-4", "Harvest planner", [.2, .4, .1, 0, .5, .9, 1.0], org="seedlings"),
    session("auto-5", "Volunteer rota", [.3, .5, .2, .1, .3, .6, .7], plan="Personal", machine="Home"), session("auto-6", "Launch plan", [0, .3, .3, .4, .6, .7, .7], org="seedlings"),
    session("auto-7", "Seed catalogue, with a title that is far too long for one line of a phone", [.1, .2, 0, 0, .3, .2, .3], org="seedlings", cost=[0, 0, 0, 0, 0, .31, 1.12]),
    session("auto-8", "Newsletter", [.2, .1, .1, 0, .4, .3, .4])]
AGENTS = [
    agent(SCAN, "Checks for private information", [22, 31, 20, 36, 33, 51, 48], [.2, .3, .2, .3, .3, .4, .4], None, [control(SCAN, "Checks for private information", 30, 150)], {"Desk": [20] * 6 + [40], "Home": [2] * 6 + [8]}),
    agent(STATUS, "Project status", [41, 52, 44, 150, 55, 70, 79], [.1, .1, .1, 2.1, .1, .1, .1], None, [control(STATUS, "Project status", 30, 150)], {"Home": [41, 52, 44, 150, 55, 70, 79]}, hit=[3]),
    agent(BUILD, "Building tasks", [0, 3, 0, 0, 4, 0, 1], [0, .4, 0, 0, .6, 0, .1], None, [control(BUILD, "Building tasks", 5, 20, state="stopped", by="operator", at=NOW - 900), control(BUILD, "Building tasks", 5, 20, org="seedlings")], {"Desk": [0, 3, 0, 0, 4, 0, 1]}),
    agent(REVIEW, "Question reviews", [9, 12, 8, 14, 18, 30, 38], None, [.01, .01, .01, .01, .01, .02, .003], [control(REVIEW, "Question reviews", 40, 200)], {"Desk": [6] * 6 + [26], "Home": [3] * 6 + [12]})]
AGENTS[3]["unknown"] = [0, 0, 0, 0, 0, 0, 2]


def total(rows, d):
    return round(sum((r["used"] or [0] * 7)[d] for r in rows), 2)


def bars(ats):
    return [{"at": at, "sessions": 2 + (i * 7) % 5, "background": .3 + (i % 3) / 4 if i > len(ats) - 3 else 0, "unknown": 0 if i > len(ats) - 3 else .6} for i, at in enumerate(ats)]


def day_hours(d):
    """The day's sums over the hours from eight on; today it is two in the afternoon."""
    to = 14 if d == 6 else 22
    share = lambda v, h: round(v / (to - 8), 3) if 8 <= h < to else 0         # noqa: E731
    return [{"sessions": share(total(SESSIONS, d) + .2, h), "background": share(total(AGENTS, d), h), "unknown": share(.5 if d == 0 else 0, h)} for h in range(24)]


def hours():
    this = NOW // 3600 * 3600
    return [{"t": this + (i - 12) * 3600, "sessions": None if i > 20 else 3 + i % 5, "background": None if i > 20 else i % 3, "guess": i > 12} for i in range(25)]


PARTS = {"org": [{"label": "seedlings", "part": .62}, {"label": "tools", "part": .38}], "model": [{"label": "claude-opus-5-6", "part": .8}, {"label": "claude-haiku-5-5", "part": .2}],
         "plan": [{"label": "Work", "part": .7}, {"label": "Personal", "part": .25}, {"label": None, "part": .05}]}
STATE = {
    "at": NOW, "machines": [{"label": "Desk", "missing": []}, {"label": "Home", "missing": []}],
    "left": [{"id": "a1", "kind": "plan", "name": "Work", "harness": "claude", "left": 67, "resets_at": NOW + 5 * DAY, "on": ["Desk", "Home"]},
             {"id": "a2", "kind": "plan", "name": "Personal", "harness": "claude", "left": 21, "resets_at": NOW + 30 * 3600, "on": ["Home"]},
             {"id": "a3", "kind": "plan", "name": None, "harness": "codex", "left": None, "resets_at": None, "on": []},
             {"id": "openrouter", "kind": "money", "name": "OpenRouter", "left": 2.91, "used": 7.09, "of": 10.0, "per": "monthly", "resets_at": "2027-01-01T00:00:00Z", "read_at": NOW - 600, "today": 1.4, "unexplained": .28}],
    "estimated": True, "week_known": True,
    "days": [{"at": MIDNIGHT - (6 - d) * DAY, "sessions": round(total(SESSIONS, d) + .2, 2), "background": total(AGENTS, d), "unknown": .5 if d == 0 else 0, "calls": 900 + d, "uncounted": 12 if d == 5 else 0, "hours": day_hours(d)} for d in range(7)],
    "background": {"agents": AGENTS, "most_in_a_day": 5.4}, "sessions": SESSIONS, "others": {"n": 3, "used": [.2] * 7},
    "local": [{"id": "voice.dictation", "label": "Dictation", "minutes": [12, 31, 8, 4, 25, 38, 42.4]}],
    "working": {"sessions": 8, "background": 1, "hours": hours()},
    "history": {"month": {"bars": bars([1797984000 - (29 - i) * DAY - DAY for i in range(30)]), "by": PARTS}, "year": {"bars": bars([1767225600 + int(30.44 * DAY) * i for i in range(12)]), "by": PARTS}}}

if __name__ == "__main__":
    Path(__file__).with_suffix(".json").write_text(json.dumps(STATE, indent=1) + "\n")
