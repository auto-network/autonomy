"""The librarians of this computer, wired to the dashboard."""
from __future__ import annotations

import os

from tools.dashboard.plugins.librarians.librarian import Librarian
from tools.dashboard.plugins.librarians.run import Runner, Settings, machine_key

_RUNNER: Runner | None = None


def librarians() -> tuple[Librarian, ...]:
    """Every librarian there is. A new one is imported and named here."""
    from tools.dashboard.plugins.librarians.passwords import SECRETS
    return (SECRETS,)


def runner() -> Runner:
    global _RUNNER
    if _RUNNER is None:
        from agents import use_gate
        from tools.dashboard import token_ledger, voice_hush
        from tools.dashboard.vault_open_central import this_machine_itself

        def admit(use: str, org: str) -> tuple[bool, str]:
            got = use_gate.admit(use, org=org, kind="call", label=next((one.label for one in librarians() if one.use == use), ""))
            return got.allowed, got.reason
        _RUNNER = Runner(Settings(), admit=admit, record=lambda call, use, org: token_ledger.record_call(call, use=use, org=org),
                         dictating=voice_hush.dictating, key=machine_key, machine=this_machine_itself,
                         ask_operator=lambda one, rows: desk().raise_for(one, rows), settle=lambda one: desk().settle(one))
    return _RUNNER


def fingerprint(name: str, identity: str) -> str:
    return runner().fingerprint(name, identity)


_DESK = None


def desk():
    global _DESK
    if _DESK is None:
        import time

        from tools.dashboard.plugins.librarians.central import Desk
        from tools.dashboard.vault_open_central import this_machine_label

        def approvals():
            from tools.dashboard.attention_routes import approval_runtime
            return approval_runtime().approvals
        _DESK = Desk(Settings(), approvals=approvals, librarians=librarians, machine=this_machine_label,
                     count=lambda one, part: runner().count(one, part), clock=time.time)
    return _DESK


MOCK = bool(os.environ.get("DASHBOARD_MOCK"))
