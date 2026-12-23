"""The stall sampler ends with the app: a process that starts it often (this
suite) must not collect one thread per start (30 GB in one worker, 2026-12-23)."""
import inspect
import threading
import time

from tools.dashboard import server


def _alive():
    return [t for t in threading.enumerate() if t.name == "loop-stall-sampler" and t.is_alive()]


def test_it_ends_when_it_is_told_to():
    stop = threading.Event()
    t = threading.Thread(target=server._loop_stall_sampler, args=(stop,), name="this-one", daemon=True)
    t.start()
    time.sleep(0.15)
    assert t.is_alive()
    stop.set()
    t.join(2)
    assert not t.is_alive()


def test_replacing_sleep_does_not_make_it_spin(monkeypatch):
    seen = []
    monkeypatch.setattr(time, "sleep", seen.append)
    stop = threading.Event()
    t = threading.Thread(target=server._loop_stall_sampler, args=(stop,), daemon=True)
    t.start()
    t.join(0.4)
    stop.set()
    t.join(2)
    # Threads other tests left may sleep too; this one never does.
    assert "time.sleep(" not in inspect.getsource(server._loop_stall_sampler)
    assert not t.is_alive()


def test_an_app_that_shuts_down_leaves_none(test_app):
    from starlette.testclient import TestClient

    from tools.dashboard import server
    before = set(_alive())
    with TestClient(test_app):
        (mine,) = set(_alive()) - before
    mine.join(2)
    assert not mine.is_alive() and server._stall_sampler_stop is None
