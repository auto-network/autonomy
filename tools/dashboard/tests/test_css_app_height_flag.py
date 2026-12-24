"""The iPhone app's layout switches reach the page: ``layout.css_app_height``
and ``layout.follow_keyboard``, both off by default."""

from __future__ import annotations

import pytest

from tools.dashboard import feature_flags, server


def _switch(after: str = "var fromCss = ") -> str:
    page = server._load_template("base.html")
    return page.split(after, 1)[1].split(";", 1)[0]


FOLLOW = "window.__followKeyboard = "


@pytest.mark.parametrize("on, written", [(True, "true"), (False, "false")])
def test_the_flag_decides(monkeypatch, on, written):
    monkeypatch.setattr(
        feature_flags, "is_enabled", lambda name, **_: on if name == "layout.css_app_height" else False)
    assert _switch() == written


def test_off_when_nobody_has_set_it(monkeypatch):
    monkeypatch.setattr(feature_flags, "_flags_snapshot", lambda org: {})
    assert _switch() == "false"
    assert _switch(FOLLOW) == "false"


@pytest.mark.parametrize("on, written", [(True, "true"), (False, "false")])
def test_the_keyboard_part_can_be_switched_on(monkeypatch, on, written):
    monkeypatch.setattr(feature_flags, "_flags_snapshot",
                        lambda org: {"layout.follow_keyboard": {"enabled": on}})
    assert _switch(FOLLOW) == written


def test_a_page_still_renders_when_flags_cannot_be_read(monkeypatch):
    def broken(name, **_):
        raise RuntimeError("no database")
    monkeypatch.setattr(feature_flags, "is_enabled", broken)
    assert _switch() == "false"
    assert _switch(FOLLOW) == "false"
