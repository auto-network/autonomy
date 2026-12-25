"""The shared browser's sign-in secrets stored with the older access get
today's in one unlock (vault_routes.browser_sign_ins)."""
import json

import pytest

from tools.dashboard import attention_routes, vault_routes
from tools.dashboard.tests.test_vault_access_change import (  # noqa: F401 - fixtures
    VALUE, _deposit_client, audited, central_runtime, personal_store,
)
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION
from tools.network.settingskit.envelope import sign_record

URL = "/api/vault/browser-sign-ins"
OLD = ["k" + "a" * 40, "k-" + "B" * 42, "k_" + "c" * 42 + "-username"]


def _put(key, value, access=None):
    return settings_ops.write_by_key(VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, key,
                                     {"value": value}, org=None, vault_access=access)


def _is(key):
    m = settings_ops.read_set_member(VAULT_AUDITED_SET_ID, key, org=None)
    return m.payload["value"], m.vault_access


@pytest.fixture
def asks(audited, monkeypatch):  # noqa: F811
    """The person, signed in at their dashboard; three old ones, a new one, and secrets of other kinds."""
    _approvals, persona, _first = audited
    monkeypatch.setattr(attention_routes, "_operator_guard", lambda _r: None)
    monkeypatch.setattr(attention_routes, "_same_origin_guard", lambda _r: None)
    monkeypatch.setattr(vault_routes, "_SIGN_INS_CHANGE", None)
    for n, key in enumerate(OLD):
        _put(key, f"{VALUE}{n}")
    _put("k" + "d" * 40, "new", "dashboard"), _put("kitchen.token", "mine"), _put("autonomy:k" + "e" * 40, "theirs")
    with _deposit_client(monkeypatch) as client:
        yield client, persona


def test_all_of_them_in_one_go_and_nothing_else(asks):
    client, persona = asks
    assert client.get(URL).json() == {"older": 3}
    change = client.post(URL, json={})
    assert change.status_code == 200 and VALUE not in change.text
    change = change.json()
    assert [_is(k)[1] for k in OLD] == ["all"] * 3                  # nothing without the person
    assert client.post(URL, json={"id": change["id"], "signatures": [
        sign_record(persona, r) for r in change["sign"]]}).json() == {"done": 3, "left": 0}
    assert [_is(k) for k in OLD] == [(f"{VALUE}{n}", "dashboard") for n in range(3)]
    assert client.get(URL).json() == {"older": 0}
    assert _is("kitchen.token") == ("mine", "all") and _is("autonomy:k" + "e" * 40) == ("theirs", "all")
    assert _is("autonomy:github.token") == (VALUE, "all")


def test_one_stored_anew_meanwhile_stays_the_new_one(asks):
    client, persona = asks
    change = client.post(URL, json={}).json()
    _put(OLD[0], "changed meanwhile")
    signed = [sign_record(persona, r) for r in change["sign"]]
    assert client.post(URL, json={"id": change["id"], "signatures": signed}).json() == {"done": 2, "left": 1}
    assert _is(OLD[0]) == ("changed meanwhile", "all")


def test_a_signature_that_is_none_changes_nothing_and_the_others_dont_wait_for_it(asks):
    client, persona = asks
    change = client.post(URL, json={}).json()
    signed = ["00" * 64, *(sign_record(persona, r) for r in change["sign"][1:])]
    for wrong in ({"id": "another", "signatures": signed}, {"id": change["id"], "signatures": signed[:2]}):
        assert client.post(URL, json=wrong).status_code == 409
    assert client.post(URL, json={"id": change["id"], "signatures": signed}).json() == {"done": 2, "left": 1}
    assert client.post(URL, json={"id": change["id"], "signatures": signed}).status_code == 409      # once
    for wrong in ({"id": 1, "signatures": []}, {"id": "x"}, {"names": OLD}, [], {"id": "x", "signatures": [1]}):
        assert client.post(URL, json=wrong).status_code == 400


def test_signatures_that_come_too_late_count_no_more(asks, monkeypatch):
    client, persona = asks
    change = client.post(URL, json={}).json()
    monkeypatch.setattr(vault_routes, "_SIGN_INS_WAIT_S", 0)
    monkeypatch.setattr(vault_routes, "_SIGN_INS_CHANGE", (change["id"], 0.0, vault_routes._SIGN_INS_CHANGE[2]))
    assert client.post(URL, json={"id": change["id"], "signatures": [
        sign_record(persona, r) for r in change["sign"]]}).status_code == 409
    assert client.get(URL).json() == {"older": 3}


def test_only_the_person_is_answered(audited, monkeypatch):  # noqa: F811
    _put(OLD[0], VALUE)
    with _deposit_client(monkeypatch) as client:                    # an organization's session, as `audited` has it
        assert client.get(URL).status_code in (401, 403)
        refused = client.post(URL, json={})
    assert refused.status_code in (401, 403) and "older" not in json.dumps(refused.json()) and _is(OLD[0])[1] == "all"
