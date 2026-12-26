"""Welcome page template: the workspace step must not claim a workspace that does not exist.

Windows walkthrough, 2026-09-26: after the organization step the page ticked
"First workspace: Open and waiting." before any session had been created, and
when the sign-in scan then failed nothing was open at all. The workspace step
(step 5, Software updates, whose Get started finishes onboarding; auto-ft7nt)
stays current until goToWorkspace() has created the session and navigated.
"""

from pathlib import Path
import re

TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "pages" / "welcome.html"


def _ready_block() -> str:
    text = TEMPLATE.read_text()
    # You, A home for your dashboard, Secure your account and Create an
    # organization done; Software updates current.
    start = text.index("step === 5")
    end = text.index("\n  </template>", start)
    return text[start:end]


def test_workspace_step_is_current_not_done():
    block = _ready_block()
    assert "Open and waiting" not in block
    # Current until an assistant is connected or picked; then it is ticked
    # and the button launches the first session (operator, Mac run 5).
    assert re.search(r'<div data-testid="welcome-step-workspace" :class="assistantReady \? \'done\' : \'current\'">', block)


def test_the_list_beside_every_step_comes_from_one_place():
    # Every step shows the one list of steps (design 9634b2aa), defined once.
    text = TEMPLATE.read_text()
    assert text.count("{% macro rail() -%}") == 1
    assert text.count('data-testid="welcome-rail"') == 1
    for step in ("step === 1 && splashSeen", "step === 2", "step === 'vault'", "step === 3", "step === 4", "step === 5"):
        start = text.index(step)
        end = text.index("\n  </template>\n", start)
        assert "{{ rail() }}" in text[start:end], step


def test_ones_own_second_computer_is_told_before_anything_is_made():
    # Whoever begins here becomes another person, and an install code given
    # afterwards is not used: the way for one's own second computer stands
    # under Begin, before the name and the password, and not with an invitation.
    # In either order of the set-up (onboarding.new_order).
    text = TEMPLATE.read_text()
    for order, on in (("newOrder", "welcome-name-continue"), ("!newOrder", "welcome-begin")):
        start = text.index(f'step === 1 && splashSeen && {order}"')
        block = text[start:text.index("\n  </template>", start)]
        assert block.index(f'data-testid="{on}"') < block.index('data-testid="welcome-second-computer"')
        assert 'x-show="!invited" data-testid="welcome-second-computer"' in block
        assert "Don’t start here. On that computer, open <strong>Synchronization</strong> and choose <strong>Add another computer</strong>." in block
