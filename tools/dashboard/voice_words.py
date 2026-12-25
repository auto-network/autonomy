"""Words the dictation keeps hearing wrong, put right in the text that comes back.

The transcription server takes no list of known words. So the operator's own list
(``words`` in ``dashboard.voice.transcription``) is applied to what it returns,
while they speak and when a sentence is finished. Nothing else changes: how the
audio travels, and which piece of it a text belongs to, go by the text as it came.
"""

from __future__ import annotations

import re
from typing import Callable

MOST, LONGEST = 200, 80


def valid(words: object) -> dict[str, str]:
    """The entries that can be used; anything else in the row is left out."""
    if not isinstance(words, dict):
        return {}
    good = {" ".join(k.split()).casefold(): v.strip() for k, v in words.items() if isinstance(k, str) and isinstance(v, str)}
    return {k: v for k, v in list(good.items())[:MOST] if k and v and len(k) <= LONGEST and len(v) <= LONGEST}


def corrector(words: dict[str, str], language: str) -> Callable[[str], str]:
    """What puts a text right. Whole words only, the longest entry first; one that
    is right already stays, and what was put in is not looked at again."""
    if not words or not language.casefold().startswith("en"):
        return lambda text: text
    each = "|".join(r"\s+".join(map(re.escape, k.split())) for k in sorted(words, key=len, reverse=True))
    find = re.compile(rf"(?<!\w)(?:{each})(?!\w)", re.IGNORECASE)
    # Upper and lower case aren't the same to the search and to casefold() for every letter: what isn't found stays as it came.
    return lambda text: find.sub(lambda m: words.get(" ".join(m[0].split()).casefold(), m[0]), text)
