"""The parity boards' shared rules: Board A (the operator-side board,
tools/dashboard/tests/test_session_parity.py) and Board B (the in-session
probe's driver, tools/parity/board_b.py) report and judge alike.

* A board is a markdown table, one line per row marked green or red, and a
  last line counting the rows at parity (:func:`table`).
* A known gap names its bead. A red row without one is a regression (D2);
  a green row that still carries one must lose it (D3): the board never lies
  in either direction (:func:`gap_problems`).
"""

from __future__ import annotations

MARKS = {True: "🟢", False: "🔴"}


def gap_problems(items, *, field: str = "gap", prefix: str = "") -> list[str]:
    """D2 and D3 for ``(label, green, gap, why)`` items: ``REGRESSED <label>:
    <why>`` for a red one with no gap, ``NOW AT PARITY, delete its <field>
    (<gap>): <label>`` for a green one with one. *field* names the gap as the
    board writes it; *prefix* names the column a line is about (Board A's
    "VM ")."""
    out = []
    for label, green, gap, why in items:
        if not green and not gap:
            out.append(f"{prefix}REGRESSED {label}: {why}")
        elif green and gap:
            out.append(f"{prefix}NOW AT PARITY, delete its {field} ({gap}): {label}")
    return out


def table(headers: list[str], rows, *, what: str = "rows") -> str:
    """The board: *headers* after the mark column, then one line per
    ``(green, cells)`` in *rows*, then ``**<green>/<n> <what> at parity.**``.
    Cells are written as given: a board writes a ``|`` in its free text as
    ``/`` itself."""
    rows = list(rows)
    lines = ["| | " + " | ".join(headers) + " |",
             "|---|" + "---|" * len(headers)]
    for green, cells in rows:
        lines.append(f"| {MARKS[bool(green)]} | "
                     + " | ".join(str(c) for c in cells) + " |")
    lines.append(f"\n**{sum(bool(g) for g, _ in rows)}/{len(rows)} {what} at parity.**")
    return "\n".join(lines)
