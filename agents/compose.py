"""Agent prompt composer.

Assembles the full agent prompt from:
1. Dynamic context (bead-specific, generated from the graph) — pure context, no instructions
2. Shared instruction blocks (tool guidelines = single source of truth, experience report template)
3. Dispatcher directives (runtime-specific only: output paths, worktree info)

Usage:
    python -m agents.compose <bead-id> [--output FILE]
"""

from __future__ import annotations
import argparse
import sys
from pathlib import Path

SHARED_DIR = Path(__file__).parent / "shared"


def load_shared_blocks(labels: list[str] | None = None) -> list[str]:
    """Load shared markdown blocks.

    Always loads agents/shared/*.md. If the bead has labels matching
    subdirectory names (e.g. label "dashboard" → agents/shared/dashboard/),
    those are included too.
    """
    blocks = []
    if not SHARED_DIR.exists():
        return blocks
    for md_file in sorted(SHARED_DIR.glob("*.md")):
        blocks.append(md_file.read_text().strip())
    for label in (labels or []):
        subdir = SHARED_DIR / label
        if subdir.is_dir():
            for md_file in sorted(subdir.glob("*.md")):
                blocks.append(md_file.read_text().strip())
    return blocks


class NoText(RuntimeError):
    """The task can't be read, so nobody may be sent to do it."""


def compose_prompt(bead_id: str, *, tracker: str | None = None, org: str | None = None) -> str:
    """Compose the full agent prompt for a bead, read from the tracker of the
    organization *tracker* (none: the shared one), with notes of *org*.

    Returns a markdown string ready to be passed as the agent's prompt.

    Assembly order:
    1. format_for_agent(primer_data) — pure context with follow-on commands
    2. agents/shared/*.md — tool_guidelines.md (single source of truth for
       all tool instructions) + experience_report.md (template)
    3. Dispatcher directives — ONLY runtime-specific bits not already in
       tool_guidelines.md (readonly mode, output paths, etc.)
    """
    # Import here to avoid circular deps when running outside the repo
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from tools.graph.db import GraphDB, resolve_caller_db_path
    from tools.graph.primer import collect_primer_data, format_for_agent
    from tools.dashboard.dao.beads import get_bead

    sections = []

    # 1. Dynamic context — bead-specific data from the graph
    #    Pure context: task description, provenance, notes, pitfalls, siblings.
    #    No instructions, no CLI docs, no workflow guidance.
    bead = get_bead(bead_id, org=tracker)
    if not bead:
        raise NoText(f"{bead_id} can't be read from {tracker or 'the shared'} tracker")
    db = GraphDB(resolve_caller_db_path(org)) if org else None
    try:
        # Tasks alike are looked for in the shared tracker only.
        primer_data = collect_primer_data(bead_id, db=db, tracker=tracker, include_related_beads=tracker is None)
    finally:
        if db is not None:
            db.close()
    sections.append(format_for_agent(primer_data))

    # 2. Shared instruction blocks (tool_guidelines.md + experience_report.md)
    #    tool_guidelines.md is THE single source of truth for:
    #    - Workspace location, graph CLI, bd readonly commands
    #    - Decision file schema (status, scores, time_breakdown, etc.)
    #    - Working style guidance
    #    Label-matched subdirs (e.g. shared/dashboard/) are included when
    #    the bead has a matching label.
    # A bead with no labels stores null, and a dict default only covers an
    # absent key -- so this is None for such a bead unless asked for directly.
    labels = bead.get("labels") or []
    shared = load_shared_blocks(labels)
    if shared:
        sections.append("\n---\n")
        sections.extend(shared)

    # 3. Dispatcher directives — runtime-specific only
    #    Everything else (tool docs, decision schema, working style) is
    #    already covered by tool_guidelines.md. This section contains ONLY
    #    what's unique to this dispatch invocation.
    sections.append("""
---

# Dispatcher Directives

You are an autonomous agent dispatched by the Autonomy dispatcher.
Complete the task described above. See tool_guidelines.md sections above
for workspace layout, tool usage, decision file schema, and working style.
""")

    return "\n\n".join(sections)


def main():
    parser = argparse.ArgumentParser(description="Compose agent prompt for a bead")
    parser.add_argument("bead_id", help="Bead ID to generate prompt for")
    parser.add_argument("--output", "-o", help="Write to file instead of stdout")
    parser.add_argument("--tracker", default="", help="The organization whose tracker holds the bead; none: the shared one")
    parser.add_argument("--org", default="", help="The organization whose notes belong to the task")
    args = parser.parse_args()

    try:
        prompt = compose_prompt(args.bead_id, tracker=args.tracker or None, org=args.org or None)
    except NoText as exc:
        sys.exit(f"ERROR: {exc}")

    if args.output:
        Path(args.output).write_text(prompt)
        print(f"Wrote {len(prompt)} chars to {args.output}", file=sys.stderr)
    else:
        print(prompt)


if __name__ == "__main__":
    main()
