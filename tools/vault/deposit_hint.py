"""The command that asks the person for a secret one of the brokers needs.

The mailbox and Jira brokers read their password or token from the person's
own audited vault, under ``<org>:<name>``. ``graph vault request`` is what
puts it there: it works from a session of the organization and from a host
terminal, and the person types the value in Central. ``graph vault seal
--org`` writes into the organization's vault, which the brokers don't read.
"""

from __future__ import annotations

import re
import shlex

_ACCOUNT = re.compile(r"[A-Za-z0-9._%+@-]{1,100}")


def deposit_command(name: str, org: str, what: str, account: str = "") -> str:
    """The command, ready to run. *what* says what the person is asked for
    ("The mailbox password"); *account* is added when it is a plain name."""
    text = f"{what} of {account}" if _ACCOUNT.fullmatch(account or "") else what
    return shlex.join(["graph", "vault", "request", name, "--org", org, "--tier", "audited",
                       "--description", text])


def deposit_hint(name: str, org: str, what: str, account: str = "") -> str:
    """One sentence with the command as its last part."""
    return ("ask for it from a session of the organization or a host terminal, the person "
            f"types it in Central: {deposit_command(name, org, what, account)}")
