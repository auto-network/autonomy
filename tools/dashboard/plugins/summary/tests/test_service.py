import asyncio

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard.plugins.summary import librarian
from tools.dashboard.plugins.summary.entrypoints import api, schemas
from tools.summaryview.renderers import EchoRenderer

MD1 = "# Doing X\n\n## Plan\n- [x] first\n- [ ] second\n"
MD2 = "# Doing X\n\n## Plan\n- [x] first\n- [x] second\n"


def svc(**cfg):
    return librarian.SummaryService(librarian.MemoryStore({"min_interval_s": 0, "debounce_s": 0, "enabled": True, **cfg}),
                                    renderers=(EchoRenderer(), EchoRenderer()))


def test_schemas_register_and_defaults():
    d = librarian.config_defaults()
    assert d["keyframe_model"] == "anthropic/claude-sonnet-5.6" and d["delta_model"] == "anthropic/claude-haiku-5.5"
    assert d["keyframe_every"] == 10
    from tools.graph.schemas.registry import declared_home
    assert declared_home(schemas.OVERVIEW_SET_ID) == "organization"
    assert declared_home(schemas.GENERATION_SET_ID) == "organization"
    assert declared_home(schemas.CONFIG_SET_ID) == "personal"


def test_submit_store_unchanged_and_render():
    s = svc()

    async def go():
        r1 = await s.submit("org", "sess", MD1)
        r2 = await s.submit("org", "sess", MD1)
        return r1, r2
    r1, r2 = asyncio.run(go())
    assert r1 == {"status": "stored", "rev": 1} and r2 == {"status": "unchanged", "rev": 1}
    rows = s.render_once("org", "sess")
    assert [r["mode"] for r in rows] == ["keyframe"] and rows[0]["gen"] == 1
    assert s.render_once("org", "sess") == []          # nothing new: no generation


def test_coalescing_bounds_the_write_rate():
    s = svc(min_interval_s=0.3)

    async def go():
        a = await s.submit("org", "sess", MD1)
        b = await s.submit("org", "sess", MD1 + "\nmore")
        c = await s.submit("org", "sess", MD2)
        mid = [r["rev"] for r in s.store.revisions("org", "sess")]
        await asyncio.sleep(0.5)
        return a, b, c, mid
    a, b, c, mid = asyncio.run(go())
    assert a["status"] == "stored" and b["status"] == "coalesced" and c["status"] == "coalesced"
    assert c["absorbed"] == 2 and mid == [1]
    revs = s.store.revisions("org", "sess")
    assert [r["rev"] for r in revs] == [1, 2] and revs[-1]["markdown"] == MD2.strip() and revs[-1]["coalesced"] == 2


def test_submit_redacts_and_rejects():
    s = svc()
    out = asyncio.run(s.submit("org", "sess", MD1 + "\napi_key = sk-or-v1-abcdefghijklmnopqrstuvwx\n"))
    assert out["status"] == "stored"
    assert "sk-or" not in s.store.revisions("org", "sess")[-1]["markdown"]
    assert asyncio.run(s.submit("org", "sess", "   "))["status"] == "rejected"
    assert asyncio.run(s.submit("org", "sess", "x" * 20000))["status"] == "rejected"


def test_keyframe_every_n_and_forced_keyframe():
    s = svc(keyframe_every=2)
    modes = []
    for i in range(4):
        asyncio.run(s.submit("org", "sess", MD1 + f"\n- [ ] step {i}\n"))
        modes += [r["mode"] for r in s.render_once("org", "sess")]
    assert modes == ["keyframe", "delta", "keyframe", "delta"]
    s._forced[("org", "sess")] = "keyframe"
    assert [r["mode"] for r in s.render_once("org", "sess")] == ["keyframe"]


def test_worker_coalesces_notifications():
    s = svc()
    calls = []
    real = s.render_once

    def counting(org, session):
        calls.append(session)
        return real(org, session)
    s.render_once = counting

    async def go():
        await s.submit("org", "sess", MD1)
        for _ in range(5):
            s.notify("org", "sess")
        task = asyncio.create_task(s.worker())
        await asyncio.sleep(0.2)
        task.cancel()
    asyncio.run(go())
    assert calls == ["sess"]


@pytest.fixture
def client(monkeypatch):
    s = svc()
    monkeypatch.setattr(librarian, "_SERVICE", s)
    monkeypatch.setattr(api, "MOCK", True)
    app = Starlette(routes=api.routes)
    return TestClient(app), s


def test_routes_end_to_end(client):
    c, s = client
    r = c.put("/api/summary/overview?session=sess", json={"markdown": MD1})
    assert r.status_code == 200 and r.json()["status"] == "stored"
    body = c.get("/api/summary/session/sess").json()
    assert body["state"] in ("queued", "behind") and body["doc"] is None
    s.render_once("autonomy", "sess")
    body = c.get("/api/summary/session/sess").json()
    assert body["render"]["mode"] == "keyframe" and body["sandbox"] == "allow-scripts"
    assert "Content-Security-Policy" in body["doc"] and "<k-page>" in body["doc"]
    assert c.get(f"/api/summary/session/sess?known={body['stamp']}").json()["unchanged"] is True
    log = c.get("/api/summary/session/sess/log").json()
    assert log["totals"]["keyframes"] == 1 and "inputs" not in log["generations"][0]
    fb = c.post("/api/summary/session/sess/feedback", json={"gen": 1, "verdict": "down", "note": "too long"})
    assert fb.status_code == 200
    full = c.get("/api/summary/session/sess/generation/1").json()
    assert full["feedback"][0]["verdict"] == "down" and full["inputs"]["new_markdown"].startswith("# Doing X")
    assert c.post("/api/summary/session/sess/feedback", json={"gen": 1, "verdict": "meh"}).status_code == 400
    assert c.post("/api/summary/session/sess/render", json={"mode": "keyframe"}).json()["ok"] is True
    assert c.get("/api/summary/session/sess/history").json()["revisions"][0]["rev"] == 1


@pytest.mark.parametrize("name", ["page_orgs", "unattended_orgs"])
@pytest.mark.parametrize("orgs, ok", [([], True), (["alpha"], True), (["alpha", "personal"], True), (["machine"], False),
                                      (["Alpha!"], False), ([3], False), ("alpha", False), (None, False)])
def test_the_organizations_of_the_page_are_named_by_slug(name, orgs, ok):
    from tools.dashboard.plugins.summary.entrypoints.schemas import SummaryConfigV1
    from tools.graph.schemas.registry import SchemaValidationError
    if ok:
        SummaryConfigV1.validate({name: orgs})
    else:
        with pytest.raises(SchemaValidationError):
            SummaryConfigV1.validate({name: orgs})
