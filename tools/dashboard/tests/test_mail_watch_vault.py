"""After a restart the vault is locked until somebody signs in: the mailbox
isn't read then, and the session and the operator hear of it. The password, its
seal and every row are real here, the mail server is not."""
from __future__ import annotations

import sqlite3

from tools.dashboard import mail_watch as mw
from tools.dashboard.tests.test_mail_watch import ROW, WORDS, FakeServer, Person, letter
from tools.graph import settings_ops
from tools.graph.db import _org_db_path
from tools.graph.schemas import mail_watch as schemas
from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
from tools.vault.tests.test_machine_homed_vaulted_set import _publish_recipient, cold_vault  # noqa: F401  (fixture)


def test_a_locked_vault_is_said_after_3_and_30_minutes_and_opening_it_catches_up(cold_vault, monkeypatch):  # noqa: F811
    from agents.capabilities.mailbox.backend import api
    private_hex = _publish_recipient(cold_vault)
    settings_ops.add_setting(MACHINE_VAULT_AUDITED_SET_ID, 1, "mail-watch.help", {"value": "pw"}, org="machine")
    settings_ops.add_setting(schemas.WATCH_SET_ID, 1, "help", ROW, org="machine")
    settings_ops.add_setting(schemas.WORDS_SET_ID, 1, schemas.WORDS_KEY, WORDS, org="personal")
    [(stored,)] = sqlite3.connect(_org_db_path("machine")).execute("SELECT payload FROM settings WHERE set_id = ?", (MACHINE_VAULT_AUDITED_SET_ID,))
    assert "pw" not in stored.split('"')
    server, person, told, store = FakeServer(), Person(), [], mw.Store()
    monkeypatch.setattr(api, "_IMAP", server)
    watch = mw.MailWatch(store=store, operator=person, deliver=lambda s, t: told.append(t) or True, here=lambda: ("m1", {"m1": "Home"}))

    def look(first, last):
        for minute in range(first, last):
            watch.tick(1_800_000_000 + 60 * minute)
    settings_ops.set_personal_delegate_audited_key(private_hex)
    look(-1, 0)
    settings_ops.set_personal_delegate_audited_key(None)        # Home was restarted, and nobody has signed in
    server.add(letter())
    server.opened.clear()
    look(0, 3)
    assert store.rows(schemas.STATE_SET_ID, "personal")["m1:help"]["why"] == "vault-locked" and not told and not server.opened
    look(3, 30)
    assert len(told) == 1 and "vault on that computer is locked" in told[0] and not person.shown
    look(30, 31)
    assert person.shown["broken:help"][0]["why"].endswith("The vault on that computer is locked. Signing in there opens it.")
    settings_ops.set_personal_delegate_audited_key(private_hex)
    look(31, 32)
    assert not person.shown and len(store.rows(schemas.ARRIVAL_SET_ID, "personal")) == 1 and "1 new message" in told[-1]
