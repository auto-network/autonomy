---
name: prior-art-analysis
description: Find and evaluate existing internal and external solutions before designing or implementing non-trivial functionality. Use before proposing a new feature, service, schema, store, protocol, control plane, authentication or cryptographic mechanism, reusable UI primitive, workflow abstraction, agent skill, or bead specification, and whenever the requested capability may already exist under another name.
---

# Prior Art Analysis

Treat prior art as a design gate, not background reading. Do not introduce a
new primitive until the evidence shows why an existing one cannot be consumed
or extended.

## Start at the signposts

The platform's design rules are already written down. Read them before you
search code, and never re-derive a rule from code that a signpost states.

1. Open the Signpost Index: `graph read 38c10838-094`. Find every domain the
   work touches: Settings, identity and signed settings, organizations and the
   ledger, vault, workspaces and capabilities, plugins, fleet.
2. Read each domain's signpost and its **required reading** in full, including
   open comments and the trailer. Open comments are the newest corrections
   and haven't been folded into the body yet.
3. Treat what those documents state as binding. Code shows what exists today;
   it is evidence of current state, not the source of design rules. Where code
   and a signpost disagree, add a comment on the signpost naming the drift
   (`graph comment <id> "..."`). Don't silently follow either side.
4. If the index has no signpost for the domain, or the signpost doesn't
   answer your question, say so in the Prior art output and add a comment on
   the index. Then continue with the search below.

Touching any Setting (a new set, a schema change, a read or write path, or
who may read or write it) requires the Settings required reading in the
index first, starting with **How to Write a Setting** (`graph://d72e25ec-a41`)
and the **Authority contract** (`graph://7ee2983a-0c8`). Who may read or
write a Setting is declared by its schema and enforced by the substrate and
by cryptographic verification. A hard-coded allowlist of set ids, sessions or
agents in a route or write path is never the answer. Proposing one is a gate
failure.

## Run the gate

1. State the need without naming a preferred solution. Search for the problem,
   not only the proposed component name.
2. Search every relevant local surface:
   - source and tests with `rg` / `rg --files`;
   - graph notes, sessions, and beads with one high-signal term at a time;
   - open and closed work in `bd`;
   - product catalogs or registries when the task creates a named artifact.
3. Search synonyms, predecessor names, and adjacent domains. A mechanism may
   already exist for another product, as an internal helper, or only as a
   landed foundation beneath an aspirational design.
4. Read the strongest candidates completely. Include graph-note comments and
   the trailer. Verify current status in code, tests, commits, or the running
   system; a design note is not proof that an implementation exists.
   Close every lead, the reviewers' and your own: read and disposition it,
   never drop it. Search with the problem's words and synonyms, not the
   author's vocabulary (`graph://f23ee0c7-ac7` §3 item 4).
5. Consult current external primary sources when the decision depends on a
   third-party API, standard, algorithm, provider, or legal/operational rule.
   External novelty does not excuse skipping internal reuse.
6. Compare candidates against the actual requirements. For each candidate,
   record:
   - evidence and current state (`live`, `landed`, `partial`, `design`, or
     `stale`);
   - the seam that can be reused;
   - what fits and what remains missing;
   - the decision: `consume`, `extend`, `replace`, or `reject`, with a reason.
7. Choose the narrowest delta. Prefer consuming a working primitive, then
   extending a shared primitive, then replacing one with a migration plan.
   Create a new mechanism only when the comparison demonstrates the gap.

## Required output

Before a design note, bead, or implementation that adds architecture, include
a short **Prior art** section containing:

- the signposts and required reading you read (graph ids), and any rule in
  them that constrains the design;
- search scope and the useful terms;
- candidates and evidence references;
- the reusable seam selected;
- the precise missing delta;
- rejected candidates and the requirement each fails.

If no candidate survives, state what was searched. “Nothing exists” is not
supported by one query or by an empty result: graph visibility is org-scoped,
names drift, and peer notes may be unpublished.

## Proportionality

Keep the pass small for a local, well-bounded defect in a known function. Make
it deep for a new schema, identity or authorization rule, cryptography,
storage, synchronization, billing, control plane, or reusable abstraction.
This gate composes with every domain skill; another skill never replaces it.
