"""What is read aloud holds no web address, path, session name or id (tools/dashboard/spoken.py)."""
import pytest

from tools.dashboard.spoken import refusal, speakable, unsayable


@pytest.mark.parametrize("text, what, read", [
    ("Please open http://localhost:8098 in Safari.", "a web address", "Please open in Safari."),
    ("Go to example.com/start, then tell me.", "a web address", "Go to, then tell me."),
    ("The plan (graph://00000000-000) is ready.", "a web address", "The plan is ready."),
    ("Look at /session/auto-0101-000001@studio now.", "a session name", "Look at now."),
    ("It is running in host-0101-000002@studio.", "a session name", "It is running in."),
    ("The task auto-zz9zz is closed.", "an id", "The task is closed."),
    ("Studio has 0a1b2c3d4 since noon.", "an id", "Studio has since noon."),
    ("The words are in tools/dashboard/spoken.py for you.", "a path", "The words are in for you."),
    ("Read /workspace/output/report first.", "a path", "Read first."),
])
def test_what_a_voice_would_spell_out(text, what, read):
    assert unsayable(text) == what and what in refusal(text) and "--design ID" in refusal(text) and "--link" in refusal(text)
    assert speakable(text) == read and not unsayable(read)


@pytest.mark.parametrize("text", [
    "I'm ready at 4 PM, and/or 24/7, on 12/28/2026.",
    "auto.network is set up, and Claude.ai too.",
    "The auto-save and auto-reply work, and nothing is defaced.",
    "You have 1000000 words, e.g. in the read/write folder.",
    "It works on iPhone/iPad/Mac now.",
    "Choose yes/no/maybe.",
    "Mon/Tue/Wed are free.",
    "You have version 2.0.1.4 now.",
])
def test_ordinary_words_pass_unchanged(text):
    assert (unsayable(text), refusal(text), speakable(text)) == ("", "", text)
