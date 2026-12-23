"""A password becomes a key in its NFC form when sealed, and opens as typed
first, then NFC: an accented letter typed as one character or as a letter
plus a combining mark gives the same key, and secrets sealed before still
open exactly as they did (browser twin: static/js/ceremony/password-key.js)."""

from __future__ import annotations

import unicodedata

import pytest

from tools.network.idkit.keys import KeyPair
from tools.network.idkit.root_factor_policy import (
    RootFactorPolicyError,
    create_password_factor,
    open_password_factor,
)
from tools.vault import password_wrap

COMPOSED = "grün über Zürich"
DECOMPOSED = unicodedata.normalize("NFD", COMPOSED)


@pytest.mark.parametrize("sealed, opened", [(COMPOSED, DECOMPOSED), (DECOMPOSED, COMPOSED)],
                         ids=["sealed-composed", "sealed-decomposed"])
def test_identity_password_opens_in_either_form(sealed, opened):
    root = KeyPair.generate()
    factor, seed = create_password_factor(root.public_hex, "password", sealed, iterations=10_000)
    assert open_password_factor(root.public_hex, factor, opened) == seed


def test_identity_password_still_refuses_a_wrong_one():
    root = KeyPair.generate()
    factor, _ = create_password_factor(root.public_hex, "password", COMPOSED, iterations=10_000)
    with pytest.raises(RootFactorPolicyError):
        open_password_factor(root.public_hex, factor, "grun uber Zurich")


@pytest.mark.parametrize("sealed, opened", [(COMPOSED, DECOMPOSED), (DECOMPOSED, COMPOSED)],
                         ids=["sealed-composed", "sealed-decomposed"])
def test_vault_password_wrap_opens_in_either_form(sealed, opened):
    key = KeyPair.generate()
    envelope = password_wrap.wrap_password_factor(key, sealed, iterations=10_000)
    assert password_wrap.open_password_factor(envelope, opened).public_hex == key.public_hex


def test_an_old_wrap_sealed_decomposed_still_opens_as_typed(monkeypatch):
    """Before NFC sealing the bytes were exactly what was typed."""
    key = KeyPair.generate()
    monkeypatch.setattr(password_wrap.unicodedata, "normalize", lambda form, text: text)
    envelope = password_wrap.wrap_password_factor(key, DECOMPOSED, iterations=10_000)
    monkeypatch.undo()
    assert password_wrap.open_password_factor(envelope, DECOMPOSED).public_hex == key.public_hex
