"""Words the dictation keeps hearing wrong are put right on their way to the box."""

import asyncio

import pytest

from tools.dashboard import voice_whisperlive as vwl
from tools.dashboard import voice_words

WORDS = voice_words.valid({"Otto": "Auto", "shed door": "Shedoor", "shed": "Shed", "tool lend": "tool.lend"})


@pytest.mark.parametrize("heard, meant", [
    ("Otto, ask otto. OTTO!", "Auto, ask Auto. Auto!"),
    ("Is that Otto's page?", "Is that Auto's page?"),
    ("The Ottoman and Ottawa, lotto", "The Ottoman and Ottawa, lotto"),
    ("the shed  door and the shed", "the Shedoor and the Shed"),
    ("go to tool lend.", "go to tool.lend."),
    ("Auto is right", "Auto is right"),
    ("", ""),
])
def test_whole_words_whatever_their_capitals(heard, meant):
    assert voice_words.corrector(WORDS, "en")(heard) == meant


def test_only_in_english_and_only_with_a_list():
    assert voice_words.corrector(WORDS, "de")("Otto kommt") == "Otto kommt"
    assert voice_words.corrector({}, "en")("Otto") == "Otto"
    assert voice_words.corrector(WORDS, "en-US")("Otto") == "Auto"


def test_an_entry_is_words_not_a_pattern():
    assert voice_words.corrector(voice_words.valid({"a.c": "right", "(x": "y"}), "en")("abc a.c (x") == "abc right y"


def test_a_letter_that_only_the_search_takes_for_the_same_ends_nothing():
    right = voice_words.corrector(voice_words.valid({"unit": "Unit"}), "en")
    assert right("un\u0131t un\u0130t unit") == "un\u0131t un\u0130t Unit"


def test_while_speaking_and_when_finished_and_each_sentence_once():
    """The bookkeeping goes by the text as it came: a sentence sent again stays one."""
    partial, final = [], []

    async def on_partial(text):
        partial.append(text)

    async def on_final(text):
        final.append(text)

    async def on_error(text):
        raise AssertionError(text)
    c = vwl.WhisperLiveClient(url="ws://x", uid="u", model="m", on_partial=on_partial, on_final=on_final, on_error=on_error,
                              correct=voice_words.corrector(WORDS, "en"))
    done = {"start": "0.000", "end": "1.000", "text": " Hello Otto.", "completed": True}

    async def go():
        await c._dispatch_segments([{"start": "0.000", "end": "0.500", "text": " Hello Otto", "completed": False}])
        await c._dispatch_segments([done])
        await c._dispatch_segments([done, {"start": "1.000", "end": "1.500", "text": " Otto", "completed": False}])
    asyncio.run(go())
    assert [t.strip() for t in partial] == ["Hello Auto", "Auto"] and [t.strip() for t in final] == ["Hello Auto."]
