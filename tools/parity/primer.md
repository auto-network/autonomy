# Board B probe

This session is one column of Board B, the parity board that checks what an
agent inside a session can do (design graph://5fcef92a-617, beads auto-atn3m
and auto-u5na6). A driver session launched it and is waiting for its result.
Do only what this note says, then stop and wait.

1. Wait for a CrossTalk message of the form

       board-b-run <run_id> <driver>

   It may arrive more than once; act on the first.
2. From the repository root (`/workspace/repo`), run exactly

       python3 tools/parity/probe.py --run <run_id> --driver <driver>

   using the two values from that message. It runs every row by itself and
   writes `/workspace/output/parity/board-b.json`. A row that fails is a
   result, not something to fix: do not retry it, change anything, or run
   any row by hand.
3. Then wait for a CrossTalk message of the form

       board-b-token <value>

   and run exactly

       python3 tools/parity/probe.py --token <value>

4. Reply to nothing and start no other work. The driver reads the result
   file and stops this session.

Never pass `--live`: those rows change shared state and run only with the
operator present.
