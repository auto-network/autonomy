"""A linked design shows as a picture (operator, 2026-12-22: a card that said
"Open it at /design/4ef54226-..."). Everything about it comes from the
dashboard, the picture follows the newest version, and no raw address shows."""
import asyncio
import json
import sqlite3
import time

import pytest

from tools.dashboard.plugins.summary import asks, previews, updates
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, OPEN, Env

ID, V1, V2 = "4ef54226-e2ee-4ba0-899d-a183d231babe", "4ef54226-e2ee-4ba0-899d-a183d231babe", "bf1b029d-b17d-438d-9f6b-9f959fa8d0c3"
KEY = "s1@tag:q1"
Q = {k: v for k, v in GOOD.items() if k not in ("detail", "peek")}
#: The live card, as it was stored.
SPEND = {"type": "text", "id": "what-the-screen-shows", "title": "What the screen shows", "body": [
    "What is running now, the last 12 hours, and a guess at the next 12.",
    f"Open it at /design/{ID}?machine=SJC. The numbers are examples."]}


class Designs:
    def __init__(self):
        self.d = {"id": ID, "kind": "design", "title": "Spend", "machine": "SJC", "revision": V1, "picture": ""}
        self.asked, self.fail = [], False

    def __call__(self, org, ref):
        self.asked.append(ref)
        if self.fail:
            raise RuntimeError("Home did not answer")
        return dict(self.d) if self.d and ref["id"] == self.d["id"] else None


@pytest.fixture
def env():
    e = Env()
    e.now = time.time()
    e.designs = e.svc.designs = Designs()
    e.svc.here = lambda: "SJC"
    e.card = lambda key=KEY: asks.page_ask(e.svc.with_designs(key, e.store.get("autonomy", key)), key)
    e.pass_ = lambda: e.svc.refresh_previews("autonomy")
    return e


def shown(e, **more):
    r = e.submit({**Q, **more})
    e.svc.tick("autonomy")
    return r


def test_from_the_ask_to_its_picture_and_to_the_next_version(env):
    r = shown(env, design=ID)
    assert r["status"] == "review" and r["render"] == V1            # the session's container makes it
    p = env.card()["preview"]
    assert p == {"id": ID, "kind": "design", "title": "Spend", "state": "making", "image": "",
                 "href": f"/design/{ID}?machine=SJC"}
    before = env.card()["updated_at"]
    env.designs.d["picture"] = V1
    env.pass_()
    p = env.card()["preview"]
    assert p["state"] == "ready" and p["image"] == f"/api/design-studio/revisions/{V1}/thumbnail?_machine=SJC"
    env.designs.d.update(revision=V2, title="Spend, second try")    # a new version: its title now, its picture when made
    env.pass_()
    assert env.card()["preview"]["title"] == "Spend, second try" and env.card()["preview"]["image"] == p["image"]
    env.designs.d["picture"] = V2
    env.pass_()
    assert V2 in env.card()["preview"]["image"] and env.card()["updated_at"] == before      # never "new" again


def test_a_picture_that_never_comes_leaves_a_titled_link(env):
    shown(env, design=ID)
    p = env.store.get("autonomy", KEY)["preview"]
    at = asks._ts(p["since"])
    assert previews.for_page(p, at + previews.MAKING_S - 1)["state"] == "making"
    late = previews.for_page(p, at + previews.MAKING_S + 1)
    assert late["state"] == "none" and late["image"] == "" and late["title"] == "Spend"
    env.pass_()
    assert env.store.get("autonomy", KEY)["preview"]["since"] == p["since"]                 # looking again never restarts it


def test_a_picture_never_writes_a_card(env):
    """An answer given on another machine was erased by such a write."""
    shown(env, design=ID)
    writes, real = [], env.store.write
    env.store.write = lambda *a: writes.append(a) or real(*a)
    for pic in ("", V1, V2):
        env.designs.d["picture"] = pic
        env.pass_()
    assert writes == [] and env.card()["preview"]["state"] == "ready"


def test_a_design_that_is_not_there_comes_back_and_one_that_cannot_be_asked_about_does_not(env):
    env.designs.d = None
    r = env.submit({**Q, "design": ID})
    assert r["status"] == "returned" and "No design or deck with that id" in " ".join(r["notes"])
    r = env.submit({**Q, "id": "q3", "design": "my design"})
    assert "--design takes" in " ".join(r["notes"])
    env.designs.fail = True
    assert env.submit({**Q, "id": "q4", "design": ID})["status"] == "review"                 # shows; looked up again later
    env.svc.tick("autonomy")
    assert "preview" not in env.card("s1@tag:q4")
    env.designs.fail, env.designs.d = False, Designs().d
    env.pass_()
    assert env.card("s1@tag:q4")["preview"]["title"] == "Spend"


def test_the_live_card_with_an_address_in_its_detail_becomes_a_picture(env):
    """spend-screen, as it is stored on the operator's page today."""
    env.submit(Q)
    env.svc.tick("autonomy")
    row = env.store.get("autonomy", KEY)
    env.store.write("autonomy", KEY, {**row, "detail": [SPEND]})
    assert "/design/" in json.dumps(env.card())
    env.designs.d["picture"] = V2
    env.pass_()
    card = env.card()
    assert card["preview"]["state"] == "ready" and card["preview"]["href"] == f"/design/{ID}?machine=SJC"
    assert card["detail"][0]["body"] == [SPEND["body"][0], "The numbers are examples."]
    assert "/design/" not in json.dumps({k: v for k, v in card.items() if k != "preview"})


def test_a_link_that_opens_a_design_or_a_deck_is_a_picture_too(env):
    env.submit({**OPEN, "link": {"label": "Compare", "href": f"/present/{ID}?machine=SJC"}})
    env.svc.tick("autonomy")
    p = env.card("s1@tag:feel")["preview"]
    assert env.designs.asked[-1] == {"id": ID, "path": "present", "machine": "SJC"} and p["id"] == ID


@pytest.mark.parametrize("change,where", [
    ({"why": f"See /design/{ID}?machine=SJC."}, "why"),
    ({"why": "The note is at /graph/abc-1."}, "why"), ({"ask": "Is /present/abc right?"}, "question"),
    ({"detail": [SPEND]}, "What the screen shows"),
    ({"detail": [{"type": "facts", "id": "f", "title": "Facts", "items": [{"label": "Note", "value": "/graph/abc-1"}]}]}, "Facts"),
    ({"detail": [{"type": "quotes", "id": "q", "title": "Said", "items": [{"text": "look at /session/x@SJC", "source": "you"}]}]}, "Said"),
    ({"detail": [{"type": "text", "id": "t", "title": "Why", "body": ["Fixed in auto-abc12."]}]}, "Why"),
])
def test_an_address_or_id_in_a_cards_text_comes_back_with_the_way_to_show_it(env, change, where):
    r = env.submit({**Q, **change})
    note = next(n for n in r["notes"] if where in n)
    assert r["status"] == "returned" and "--design ID" in note and "--link" in note


def test_ordinary_text_with_slashes_and_quotes_of_their_words_pass(env):
    ok = [{"type": "text", "id": "t", "title": "Either/or", "body": ["Open 9/10 to 5, and/or by appointment. 24/7 is out."]},
          {"type": "quotes", "id": "q", "title": "Said", "items": [{"text": "why is it in main.html", "source": "you, today"}]}]
    assert env.submit({**Q, "detail": ok})["status"] == "review"


def test_a_report_can_show_a_design_and_the_trail_stays_words(env):
    shown(env)
    env.svc.answer("autonomy", KEY, "coord", "", "op")
    words = updates.EXAMPLE["working"]
    r = env.svc.progress("autonomy", KEY, step=1, design=f"/design/{ID}", **words)
    assert r["render"] == V1 and "preview" not in json.dumps(r["work"])
    env.svc.tick("autonomy")
    w = env.card()["answer"]["work"]
    assert w["update"]["preview"]["state"] == "making" and "preview" not in w["updates"][-1]
    env.designs.d["picture"] = V1
    env.pass_()
    assert env.card()["answer"]["work"]["update"]["preview"]["state"] == "ready"
    env.designs.d = None
    r = env.svc.progress("autonomy", KEY, step=2, design=V2, headline="The block is on at the desk.", detail=words["detail"])
    assert any("No design" in n for n in r["words"]["notes"])


# ---- looking it up ---------------------------------------------------------

def finder(here="SJC", local=None, remote=None, deck=False):
    async def ask(org, design_id, pub):
        got = (remote or {}).get(pub)
        if isinstance(got, Exception):
            raise got
        return got
    return previews.Finder(here=lambda: here, peers=lambda: {"Home": "pub-h", "Studio": "pub-s"}, run=asyncio.run,
                           local=lambda org, i: local, remote=ask, is_deck=lambda org, i: deck)


FOUND = {"id": ID, "title": " Four  packages ", "revision": V2, "picture": V1}


def test_it_is_found_on_the_machine_that_has_it():
    f = finder(remote={"pub-s": FOUND})
    p = f.find("autonomy", {"id": ID, "path": "present", "machine": ""})
    assert p == {"id": ID, "kind": "deck", "title": "Four packages", "machine": "Studio", "revision": V2, "picture": V1}
    assert previews.needs_picture(p, "SJC") == "" and previews.needs_picture({**p, "machine": "SJC"}, "SJC") == V2
    assert previews.for_page({**p, "since": asks.now_iso()})["image"].endswith("?_machine=Studio")
    assert finder(remote={"pub-s": FOUND}).find("autonomy", {"id": ID, "path": "", "machine": "Home"}) is None
    assert finder(local=FOUND, deck=True).find("autonomy", {"id": ID, "path": "", "machine": ""})["kind"] == "deck"
    with pytest.raises(RuntimeError, match="Home did not answer"):
        finder(remote={"pub-h": OSError("away")}).find("autonomy", {"id": ID, "path": "", "machine": ""})


def test_another_organizations_design_is_the_same_as_none(tmp_path, monkeypatch):
    from agents import design_db
    from tools.dashboard import design_thumbnails
    db = tmp_path / "d.db"

    def conn():
        c = sqlite3.connect(db)
        c.row_factory = sqlite3.Row
        return c
    c = conn()
    c.execute("CREATE TABLE designs (id, design_id, title, org, revision_seq, created_at)")
    c.executemany("INSERT INTO designs VALUES (?,?,?,?,?,?)", [(V1, V1, "Spend", "autonomy", 1, "1"),
                                                              (V2, V1, "Spend 2", "autonomy", 2, "2"),
                                                              ("a" * 8, "a" * 8, "Secret", "anchore", 1, "1")])
    c.commit()
    monkeypatch.setattr(design_db, "_get_conn", conn)
    monkeypatch.setattr(design_thumbnails, "thumbnail_path", lambda rev: rev == V1 or None)
    assert previews.local("autonomy", ID) == {"id": V1, "title": "Spend 2", "revision": V2, "picture": V1}
    assert previews.local("autonomy", V2)["id"] == V1                # a version's id names the design
    assert previews.local("autonomy", "a" * 8) is None and previews.local("autonomy", "nope") is None


def test_the_cli_starts_the_picture_and_does_not_wait(monkeypatch, capsys):
    import argparse
    import shutil
    import subprocess

    from tools.dashboard.plugins.summary.entrypoints import cli
    from tools.graph import cli as graph_cli
    sent, started = [], []
    monkeypatch.setattr(cli, "_api", lambda: lambda m, p, b=None: sent.append(b) or {"status": "review", "ask": "q", "render": V1})
    monkeypatch.setattr(graph_cli, "_resolve_crosstalk_token", lambda: "tok")
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/agent-browser")
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: started.append((cmd, kw)))
    p = argparse.ArgumentParser()
    cli.register(p.add_subparsers())
    a = p.parse_args(["ask", "Does it feel right?", "--open", "--design", ID])
    a.func(a)
    assert sent[0]["design"] == ID and sent[0]["open"] is True
    cmd, kw = started[0]
    assert cmd[-2:] == ["--revision", V1] and kw["start_new_session"] and kw["env"]["CROSSTALK_TOKEN"] == "tok"
    assert "tok" not in " ".join(cmd) and "picture" in capsys.readouterr().out
