"""The flag ``layout.css_app_height`` reaches the page, and is off by default."""

from __future__ import annotations

import pytest

from tools.dashboard import feature_flags, server


def _switch() -> str:
    page = server._load_template("base.html")
    return page.split("var fromCss = ", 1)[1].split(";", 1)[0]


@pytest.mark.parametrize("on, written", [(True, "true"), (False, "false")])
def test_the_flag_decides(monkeypatch, on, written):
    monkeypatch.setattr(
        feature_flags, "is_enabled", lambda name, **_: on if name == "layout.css_app_height" else False)
    assert _switch() == written


def test_off_when_nobody_has_set_it(monkeypatch):
    monkeypatch.setattr(feature_flags, "_flags_snapshot", lambda org: {})
    assert _switch() == "false"


def test_a_page_still_renders_when_flags_cannot_be_read(monkeypatch):
    def broken(name, **_):
        raise RuntimeError("no database")
    monkeypatch.setattr(feature_flags, "is_enabled", broken)
    assert _switch() == "false"
