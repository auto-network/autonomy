"""The lease's notification service (notifications.py): what Chrome sends,
measured in a lease, and the ring the agent reads."""

import threading

from tools.browser_broker import notifications
from tools.browser_broker.notifications import Ring, parse, reply_for

# Exactly what Chrome 156 sent the lease's service (the spike, 2026-10-29).
CHROME_BODY = '<a href="http://127.0.0.1:8000/">127.0.0.1:8000</a>\n\nPush body: hello'


def test_chrome_body_gives_origin_title_and_text():
    assert parse("Push title", CHROME_BODY) == {
        "origin": "http://127.0.0.1:8000", "title": "Push title", "body": "Push body: hello"}


def test_markup_is_unescaped_and_site_text_kept_literally():
    body = '<a href="https://site.example/">site.example</a>\n\nA &amp; B &lt;b&gt;hi&lt;/b&gt;'
    assert parse("Q&amp;A", body) == {"origin": "https://site.example", "title": "Q&A",
                                      "body": "A & B <b>hi</b>"}


def test_a_body_without_the_origin_link_has_no_origin():
    assert parse("Chrome", "Something Chrome itself says")["origin"] is None
    assert parse("x", '<a href="javascript:alert(1)">x</a>\n\ny')["origin"] is None


def test_fields_are_bounded():
    out = parse("t" * 5000, "b" * 5000)
    assert len(out["title"]) == notifications.TITLE_CHARS
    assert len(out["body"]) == notifications.BODY_CHARS


def test_ring_reads_since_and_counts_what_was_missed():
    ring = Ring(size=3)
    for n in range(5):
        ring.add(f"t{n}", CHROME_BODY, now=100.0 + n)
    out = ring.since(0)
    assert [e["title"] for e in out["notifications"]] == ["t2", "t3", "t4"]
    assert out["next"] == 5 and out["missed"] == 2
    later = ring.since(3)
    assert [e["id"] for e in later["notifications"]] == [4, 5] and later["missed"] == 0
    assert ring.since(5) == {"notifications": [], "next": 5, "missed": 0}
    assert Ring().since(0) == {"notifications": [], "next": 0, "missed": 0}


def test_ring_is_safe_across_threads():
    ring = Ring(size=10_000)
    threads = [threading.Thread(target=lambda: [ring.add("t", "b") for _ in range(500)])
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = [e["id"] for e in ring.since(0)["notifications"]]
    assert ids == list(range(1, 2001))


def test_replies_chrome_relies_on():
    ring, ids = Ring(), [0]
    assert reply_for("GetCapabilities", notifications.NAME, (), ring, ids) == \
        ("return", "as", (notifications.CAPABILITIES,))
    assert reply_for("GetServerInformation", None, (), ring, ids)[0] == "return"
    args = ("Google Chrome", 0, "", "Title", CHROME_BODY, ["default", "Activate"], {}, -1)
    assert reply_for("Notify", notifications.NAME, args, ring, ids) == ("return", "u", (1,))
    assert reply_for("Notify", notifications.NAME, args, ring, ids) == ("return", "u", (2,))
    # A replacement keeps its id and is still recorded.
    replaced = ("Google Chrome", 1, "", "Title 2", CHROME_BODY, [], {}, -1)
    assert reply_for("Notify", notifications.NAME, replaced, ring, ids) == ("return", "u", (1,))
    assert [e["title"] for e in ring.since(0)["notifications"]] == ["Title", "Title", "Title 2"]
    assert reply_for("CloseNotification", notifications.NAME, (1,), ring, ids) == ("return", None, ())
    assert reply_for("Nope", notifications.NAME, (), ring, ids)[0] == "error"
    assert reply_for("Notify", "org.example.Other", args, ring, ids)[0] == "error"


def test_a_malformed_notify_is_an_error_not_a_crash():
    ring, ids = Ring(), [0]
    for args in [(), ("app", 0, "", "title"), ("app", "0", "", "t", "b"), ("app", 0, "", 1, "b")]:
        assert reply_for("Notify", notifications.NAME, args, ring, ids)[0] == "error"
    assert ring.latest() == 0
    assert reply_for("Notify", notifications.NAME, ("app", 0, "", "t", "b", [], {}, -1),
                     ring, ids)[0] == "return"
    assert ring.latest() == 1
