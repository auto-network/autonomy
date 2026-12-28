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
                         dictating=voice_hush.dictating, key=machine_key, machine=this_machine_itself)
    return _RUNNER


MOCK = bool(os.environ.get("DASHBOARD_MOCK"))
