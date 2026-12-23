"""Published prices, for one purpose: weighing plan tokens against each other.

A Claude or Codex plan reports only a percentage used. To say which work used
it, calls of different models and token kinds need one scale, and what the
provider would charge for them is the best published one: an output token of
Opus counts for far more than a cached token of Haiku. The result is a share,
always an estimate, and never shown as money: nobody is billed these amounts.

A priced call needs none of this. Its cost is what the provider reported.

Dollars per million tokens: input, cache write, cache read, output. Read from
openrouter.ai/api/v1/models on 2026-12-22, the GPT-6 models and Mythos on 2026-12-23. Where no price is listed for
writing to the cache, the provider bills those tokens as input.
"""
from __future__ import annotations

import re

PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-mythos-5-2": (8.0, 10.0, 0.2, 40.0),
    "claude-mythos-5-1": (10.0, 12.5, 0.25, 50.0),
    "claude-mythos-5": (10.0, 12.5, 1.0, 50.0),
    "claude-fable-5-2": (8.0, 10.0, 0.2, 40.0),
    "claude-fable-5-1": (10.0, 12.5, 0.25, 50.0),
    "claude-fable-5": (10.0, 12.5, 1.0, 50.0),
    "claude-opus-5-6": (4.0, 5.0, 0.2, 20.0),
    "claude-opus-5-5": (4.0, 5.0, 0.2, 20.0),
    "claude-opus-5": (5.0, 6.25, 0.5, 25.0),
    "claude-opus-4-8": (5.0, 6.25, 0.5, 25.0),
    "claude-opus-4-7": (5.0, 6.25, 0.5, 25.0),
    "claude-opus-4-6": (5.0, 6.25, 0.5, 25.0),
    "claude-opus-4-5": (5.0, 6.25, 0.5, 25.0),
    "claude-opus-4-1": (15.0, 18.75, 1.5, 75.0),
    "claude-sonnet-5-6": (2.0, 2.5, 0.1, 10.0),
    "claude-sonnet-5-5": (2.0, 2.5, 0.1, 10.0),
    "claude-sonnet-5": (2.0, 2.5, 0.2, 10.0),
    "claude-sonnet-4-6": (3.0, 3.75, 0.3, 15.0),
    "claude-sonnet-4-5": (3.0, 3.75, 0.3, 15.0),
    "claude-haiku-5-5": (0.1, 0.125, 0.01, 0.5),
    "claude-haiku-4-5": (1.0, 1.25, 0.1, 5.0),
    "gpt-6-sol-pro": (2.0, 2.5, 0.2, 10.0),
    "gpt-6-sol": (2.0, 2.5, 0.2, 10.0),
    "gpt-6-luna-pro": (0.1, 0.125, 0.01, 0.5),
    "gpt-6-luna": (0.1, 0.125, 0.01, 0.5),
    "gpt-6-astra-pro": (10.0, 12.5, 1.0, 50.0),
    "gpt-6-astra": (10.0, 12.5, 1.0, 50.0),
    "gpt-6-3-astra": (8.0, 10.0, 0.4, 40.0),
    "gpt-6-2-sol-pro": (2.0, 2.5, 0.1, 10.0),
    "gpt-6-2-sol": (2.0, 2.5, 0.1, 10.0),
    "gpt-6-2-cyber": (40.0, 50.0, 2.0, 200.0),
    "gpt-6-2-astra-pro": (8.0, 10.0, 0.4, 40.0),
    "gpt-6-2-astra": (8.0, 10.0, 0.4, 40.0),
    "gpt-6-1-terra-pro": (1.0, 1.25, 0.05, 5.0),
    "gpt-6-1-terra": (1.0, 1.25, 0.05, 5.0),
    "gpt-6-1-sol-pro": (2.0, 2.5, 0.1, 10.0),
    "gpt-6-1-sol": (2.0, 2.5, 0.1, 10.0),
    "gpt-5-6-terra-pro": (2.0, 2.5, 0.2, 12.0),
    "gpt-5-6-sol-pro": (5.0, 6.25, 0.5, 30.0),
    "gpt-5-6-luna-pro": (0.2, 0.25, 0.02, 1.2),
    "gpt-5-6-cyber": (12.5, 15.625, 1.25, 75.0),
    "gpt-5-6-sol": (5.0, 6.25, 0.5, 30.0),
    "gpt-5-6-terra": (2.0, 2.5, 0.2, 12.0),
    "gpt-5-6-luna": (0.2, 0.25, 0.02, 1.2),
    "gpt-5-5": (5.0, 5.0, 0.5, 30.0),
    "gpt-5-4": (2.5, 2.5, 0.25, 15.0),
    "gpt-5-4-mini": (0.75, 0.75, 0.075, 4.5),
    "gpt-5-3-codex": (1.75, 1.75, 0.175, 14.0),
    "gpt-5-2-codex": (1.75, 1.75, 0.175, 14.0),
    "gpt-5-2": (1.75, 1.75, 0.175, 14.0),
    "gpt-5-1-codex-max": (1.25, 1.25, 0.125, 10.0),
    "gpt-5-1-codex-mini": (0.25, 0.25, 0.03, 2.0),
    "gpt-5-1-codex": (1.25, 1.25, 0.13, 10.0),
    "gpt-5-1": (1.25, 1.25, 0.125, 10.0),
    "gpt-5": (1.25, 1.25, 0.125, 10.0),
    "grok-4-7": (2.0, 2.0, 0.5, 6.0),
    "grok-4-6": (2.0, 2.0, 0.5, 6.0),
    "grok-4-5": (2.0, 2.0, 0.3, 6.0),
}


def model_key(model: str | None) -> str:
    """The table's name for a reported model id: no vendor, no context-window
    mark, no release date, dots as dashes."""
    name = str(model or "").strip().lower().rsplit("/", 1)[-1]
    name = re.sub(r"\[[^\]]*\]$", "", name).replace(".", "-")
    return re.sub(r"-20\d{6}$", "", name)


def weight(model: str | None, tokens: tuple[int, int, int, int]) -> float | None:
    """What *tokens* (input, cache write, cache read, output) weigh, or None
    for a model with no price here: it is reported as unweighted, not guessed."""
    prices = PRICES.get(model_key(model))
    return None if prices is None else sum(n * p for n, p in zip(tokens, prices)) / 1e6
