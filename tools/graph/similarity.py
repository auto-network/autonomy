"""How alike two texts are, with a ceiling on what finding out may cost.

``difflib`` compares every pair of equal elements and can't be interrupted, so
its cost grows with the square of the length: one save of a note computed for
110 s, and one suggested correction stopped the dashboard for minutes
(2026-12-23). Every comparison on the way of a write goes through here.
"""

from __future__ import annotations

from difflib import SequenceMatcher
from time import thread_time
from typing import Sequence


class BudgetSpent(Exception):
    """The caller's computing time is used up, or this pair can't be compared
    within any reasonable one (:class:`TooManyPairs`)."""


class TooManyPairs(BudgetSpent):
    """These two repeat the same elements so often that one step, which
    nothing can interrupt, would take too long. It was not begun."""


class Budget:
    """*seconds* of this thread's own computing time: waiting for a busy
    machine doesn't count."""

    def __init__(self, seconds: float) -> None:
        self._deadline = thread_time() + seconds

    def check(self) -> None:
        if thread_time() > self._deadline:
            raise BudgetSpent


class _Matcher(SequenceMatcher):
    budget: Budget

    def find_longest_match(self, *args, **kwargs):
        self.budget.check()
        return super().find_longest_match(*args, **kwargs)


class Comparison:
    """Compares others with *text*: a string by characters, a list of words
    by words. Characters see through a misspelling, words cost a thousandth.
    *max_pairs*: about 0.1 s for each million."""

    def __init__(self, text: Sequence, budget: Budget, *, max_pairs: int = 3_000_000) -> None:
        self._text, self._budget, self._max_pairs = text, budget, max_pairs
        self._matcher = _Matcher(autojunk=False)
        self._matcher.budget = budget
        self._matcher.set_seq2(text)

    def ratio(self, other: Sequence, at_least: float) -> float | None:
        """0 to 1 as ``SequenceMatcher.ratio``, or None when it is below
        *at_least*. Raises :class:`BudgetSpent`."""
        self._budget.check()
        if other == self._text:
            return 1.0
        matcher = self._matcher
        matcher.set_seq1(other)
        # Cheap upper bounds first.
        if matcher.real_quick_ratio() < at_least or matcher.quick_ratio() < at_least:
            return None
        if sum(len(matcher.b2j.get(element, ())) for element in other) > self._max_pairs:
            raise TooManyPairs
        ratio = matcher.ratio()
        return ratio if ratio >= at_least else None
