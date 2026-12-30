"""Welcome page template: every screen of the set-up stands behind the same
conditions, nothing claims a session that doesn't exist, and one's own second
computer is told its way before anything is made."""

from pathlib import Path
import re

PAGES = Path(__file__).resolve().parents[1] / "templates"
TEMPLATE = PAGES / "pages" / "welcome.html"
WALK = PAGES / "partials" / "welcome-walk.html"


def test_every_screen_stands_behind_the_same_conditions_and_once():
    text = WALK.read_text()
    assert '{%- set on = "ready && !comeBack && !fleetEnrollment && !fleetSync"|safe %}' in text
    screens = re.findall(r"^<template x-if=\"\{\{ on \}\} && \(?walkScreen\(\) === '([a-z]+)'", text, re.M)
    assert sorted(screens) == sorted(set(screens))
    assert set(screens) == {"you", "meet", "picture", "reach", "coming", "ways", "vault", "lock", "org", "agents", "look"}
    assert len(re.findall(r"^<template x-if=", text, re.M)) == len(screens)
    assert "{% include 'partials/welcome-walk.html' %}" in TEMPLATE.read_text()


def test_nothing_claims_a_session_that_does_not_exist():
    text = WALK.read_text()
    assert "Open and waiting" not in text
    # The first session starts on the front page, with a card of theirs.
    assert "launchFirstSession" not in text and "'Launch Auto'" in text


def test_ones_own_second_computer_is_told_before_anything_is_made():
    # Whoever begins here becomes another person, and an install code given
    # afterwards is not used: the way stands on the first screen, and not with
    # an invitation. In either order of the set-up (onboarding.new_order).
    text = WALK.read_text()
    block = text[text.index("walkScreen() === 'you'"):text.index("walkScreen() === 'meet'")]
    assert 'x-show="!invited" :aria-expanded' in block and 'data-testid="welcome-second-computer-how"' in block
    assert "On that computer, open <strong>Synchronization</strong> and choose <strong>Add another computer</strong>." in block
    old = TEMPLATE.read_text()
    old = old[old.index('step === 1 && splashSeen && !newOrder"'):]
    assert 'x-show="!invited" data-testid="welcome-second-computer"' in old[:old.index("\n  </template>")]


def test_the_comparison_code_is_no_numbered_step():
    """On a phone the numbered steps are a grid, which squeezed the code into one letter per line."""
    text = TEMPLATE.read_text()
    box = text[text.index('fleet-compare"'):]
    assert 'data-testid="fleet-comparison-code"' in box[:box.index("Request sent")]
    css = (TEMPLATE.parents[2] / "static" / "css" / "onboarding.css").read_text()
    own = css.index(".step.current.fleet-compare { display: block !important;")
    assert own > css.rindex(".welcome.ob-theme .step.current { display: grid !important;")

