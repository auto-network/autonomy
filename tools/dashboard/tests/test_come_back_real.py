"""Coming back to an unfinished set-up: the page's own code with the real key
part and the real server. Which page stands after each way of leaving."""

from tools.dashboard import unfinished_setup
from tools.dashboard.tests.test_first_setup import fresh  # noqa: F401 - fixture
from tools.dashboard.tests.test_setup_new_order import PASSWORD, _begun, dashboard  # noqa: F401 - fixture

LOOK = ["lookWhetherBack"]


def _page(browser, *taps):
    return browser.open(page=[tap if isinstance(tap, list) else [tap] for tap in taps])


def test_nobody_yet_and_nothing_stands(dashboard):  # noqa: F811
    [seen] = _page(dashboard, LOOK)
    assert seen["page"] == ""


def test_the_same_browser_is_welcomed_back_without_a_sign_in(dashboard):  # noqa: F811
    _begun(dashboard)
    dashboard.close_tab()
    dashboard.cookies = {}
    seen, after = _page(dashboard, LOOK, "goOn")
    assert (seen["page"], seen["title"], seen["error"]) == ("here", "Welcome back, Maya.", "")
    assert after["page"] == ""


def test_another_browser_without_a_saved_code(dashboard):  # noqa: F811
    _begun(dashboard)
    dashboard.forget_everything()
    seen, asked, back = _page(dashboard, LOOK, "askStartAgain", "backFromHere")
    assert (seen["page"], seen["saved"]) == ("elsewhere", False)
    assert (asked["page"], asked["name"]) == ("start-again", "none") and asked["title"] == "Start again?"
    assert back["page"] == "elsewhere" and unfinished_setup.unfinished()


def test_another_browser_goes_on_with_the_saved_code(dashboard):  # noqa: F811
    _begun(dashboard)
    code, _ = dashboard.open("newRecovery", "storeRecovery")
    dashboard.forget_everything()
    seen, _, wrong, right = _page(dashboard, LOOK, "askForCode", ["useCode", "nonsense"], ["useCode", code["printable"]])
    assert (seen["page"], seen["saved"]) == ("elsewhere", True)
    assert wrong["page"] == "code" and "recovery code" in wrong["error"]
    assert (right["page"], right["error"]) == ("", "")
    [again] = _page(dashboard, LOOK)                              # this browser holds it now
    assert again["page"] == "here"


def test_start_again_leaves_nothing_of_the_one_before(dashboard):  # noqa: F811
    _begun(dashboard)
    dashboard.forget_everything()
    *_, last = _page(dashboard, LOOK, "askStartAgain", "startAgain")
    assert last["error"] == "" and dashboard.ended
    [seen] = _page(dashboard, LOOK)
    assert seen["page"] == ""


def test_a_finished_account_never_sees_one(dashboard):  # noqa: F811
    _begun(dashboard)
    dashboard.open("newRecovery", "storeRecovery", ("savePassword", PASSWORD))
    dashboard.close_tab()
    [seen] = _page(dashboard, LOOK)
    assert seen["page"] == ""
    dashboard.forget_everything()
    [seen] = _page(dashboard, LOOK)
    assert seen["page"] == ""
