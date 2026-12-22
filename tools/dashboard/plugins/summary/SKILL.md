# Asking the operator, and your overview (the `summary` plugin)

The operator reads and answers sessions from one page, `/summary`, on their
phone. A question you need them to decide reaches them as a card there: ask it
with `graph ask`, not buried in a chat turn. Approvals (signing, releasing a
secret, publishing) still go through their own approval requests in Central.

## Asking

One plain question per card, with the answers as buttons, what each answer
leads to, and the default you will act on if nobody answers.

```bash
graph ask "Should overdue tools block new checkouts?" --section "Lending rules" \
  --why "Four members have overdue drills; the volunteers disagree on the rule." \
  --option block="Block them" \
     --then block="Turning the block on" --done-title block="Overdue tools block checkouts" \
     --step block="Add the check at the desk" --step block="Tell the volunteers" \
  --option allow="Allow them" --then allow="Leaving checkouts open" --quiet allow \
  --default block
```

- `--section` names the part of the page it belongs to: two or three plain
  words a person would use ("Front page", "Lending rules"), never a project
  codename. `--why` is two short lines at most (140 characters); put the
  rest in a detail block.
- `--then ID=TITLE` is required for every option: the card turns into a
  receipt showing it the moment the operator taps. Add `--step ID=…` for the
  steps you will take, `--quiet ID` when nothing follows, `--final ID` when
  it cannot be undone once started.
- More context for the full screen: `--detail FILE` (JSON list of blocks:
  `{"type":"text","title":…,"body":[…]}`, `{"type":"quotes","title":…,"items":[{"text","source"}]}`,
  `{"type":"facts","title":…,"items":[{"label","value"}]}`), `--peek "Read the two rules=BLOCK-ID"`,
  `--look-first` to make the first tap open it. Or `--from ask.json` for the whole ask.
- No internal ids (session names, bead ids, hashes, paths) in the question,
  why or labels; put them in a detail block.
- The librarian checks every ask. If it is sent back you get a message with
  the reasons; resend with `--id ID`. After two returns it shows its own
  cleaned-up version. Nothing is ever dropped.

**The answer** arrives in your session as an operator message. Then report
on the card as you work; it only moves when you do:

```bash
graph ask progress ID --step 1          # step 1 under way
graph ask progress ID --step 2 --by "Builder"
graph ask progress ID --done            # turns the card green
graph ask progress ID --failed "tests fail on master"
graph ask progress ID --step 3 --yours   # this step waits on the operator
```

If the operator takes the answer back you get a message: stop, and undo
what you can. `graph ask list` shows your asks; `graph ask withdraw ID`;
before you end, `graph ask handover NEW-SESSION` names your successor, which
then takes over your asks and waiting answers with `graph ask adopt OLD-SESSION`
(adopting works without a handover only once the old session has ended).

## Your overview

Keep a short markdown overview of your state and update it at milestones:
`graph overview set /workspace/output/overview.md`. Shape: `# headline` (what
you are doing now), then `## Now`, `## Next`, `## Done` lists (`- ✅ …`,
`- ⏸ …`). The page shows the headline and your plan beside your questions.
Never put secrets in either; both are stored in your organization.
