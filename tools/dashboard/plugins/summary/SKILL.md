# Asking the operator, and your overview (the `summary` plugin)

The operator reads and answers sessions from one page, `/summary`, on their
phone. A question you need them to decide reaches them as a card there: ask it
with `graph ask`, not buried in a chat turn. Approvals (signing, releasing a
secret, publishing) still go through their own approval requests in Central.

## Asking

One plain question per card, **at most 60 characters where it can be and never
more than 80** (it is the card's title; the rest goes in the why), with the answers as buttons, what each answer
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
  codename. It is shown under the name you give, whatever board group you are
  in. `--why` is two short lines at most (140 characters); put the rest in a
  detail block.
- `--holds-up "Saturday's workshop can't be announced"`: what stands still
  until they answer, in one plain sentence they could check. It puts your
  question first on their page and shows on the card as the reason. Not how
  urgent it feels, and not when you could go on with your default. One of your
  questions at a time.
- `--then ID=TITLE` is required for every option: the card turns into a
  receipt showing it the moment the operator taps. Add `--step ID=…` for the
  steps you will take, `--quiet ID` when nothing follows, `--final ID` when
  it cannot be undone once started.
- More context for the full screen: `--detail FILE` (JSON list of blocks:
  `{"type":"text","title":…,"body":[…]}`, `{"type":"quotes","title":…,"items":[{"text","source"}]}`,
  `{"type":"facts","title":…,"items":[{"label","value"}]}`), `--peek "Read the two rules=BLOCK-ID"`,
  `--look-first` to make the first tap open it. Or `--from ask.json` for the whole ask.
- **`--design ID` shows a design or a deck as a picture** that opens it. Give
  only the id: its title, newest version and machine come from the dashboard,
  and its picture is made for you. Never write an address in a question, a why
  or a detail; the operator would see it as raw text.
- `--link "Read the note=/graph/ID"` puts anything else to open on the card: a
  path on the dashboard, or https.
- **Text you want their opinion on goes in as a document they can talk over**:
  write it as a graph note, run `graph document take NOTE-ID` so that you are the
  one who answers, and give the question
  `--link "Read it and talk it over=/summary?document=NOTE-ID"`. They tap a
  sentence and say what they think; it reaches you with the command that
  answers, and they keep the new wording or put it back. Any note opens the
  same way from its own menu; when nobody took it, their first tap starts a session
  for it.
- **An open question** has no answers to choose from, only their own words,
  such as what they think of something you made. Use `--open` with `--design`,
  and leave out `--option` and `--default`. If a few options would do, give
  options. `--if-nothing` says what you do when they have nothing to say.

  ```bash
  graph ask "How does the new checkout screen feel on your phone?" --section "Lending desk" --open \
    --why "I'm holding the other two screens until you've tried this one." \
    --if-nothing "I build the other two screens the same way" --design ID
  ```
- **A card either asks something or tells something.** One that says there is
  nothing to say is not shown, and none asks the operator to start our own
  machinery.
- **Nothing on the page changes silently** under somebody who is reading it:
  what is new glows once and says when it was updated.
- No internal ids (session names, bead ids, hashes, paths) anywhere on the
  card, details included.
- The librarian checks every ask. If it is sent back you get a message with
  the reasons; resend with `--id ID`. After two returns it shows its own
  cleaned-up version; an open question it shows in your own words. Nothing is
  ever dropped.

**To have a question read without a card**, use `graph ask check` with the same
flags. The librarian's notes are printed, and nothing is shown to the operator.

**The answer** arrives in your session as an operator message. Then report
on the card as you work; it only moves when you do. **Every report carries an
update worth reading**, not "working on it":

```bash
graph ask progress ID --step 1 \
  --headline "Four members have overdue tools, and two of them share one drill." \
  --detail "I checked every loan since October. Blocking all four would also stop the Saturday workshop, so I'm adding a one-day grace period first. Next I turn the block on at the desk."
graph ask progress ID --done --result "Overdue tools now block checkouts" \
  --link "See the rule=/graph/NOTE-ID" --headline "…" --detail "…"   # turns the card green
graph ask progress ID --failed "two returns were never scanned" --headline "…" --detail "…"
graph ask progress ID --step 3 --yours --headline "…" --detail "…"   # this step waits on the operator
```

- `--headline`: what is true now, one or two sentences, at most 120
  characters. `--detail`: a light paragraph of 120 to 400 characters: what you
  found or did, what it means for them, what's next. Plain words, no ids.
- `--done` also needs `--result`: the card's new title, at most 60 characters
  where it can be, saying what they got.
  Add `--design ID` or `--link LABEL=URL` when there is something to open.
- **An answer in their own words has no plan.** Until your first report the
  card says you haven't read it. Within a few minutes, report with `--title
  "what the work is"` and `--plan "step"` once per step.
- A ring shows how far running work is, read from data that already exists. A
  test run lights your card by itself. For anything else that writes its
  progress to a Setting of your organization: `--live
  setting=SET-ID/KEY:DONE-FIELD/TOTAL-FIELD`. It goes out when that row has not
  changed for ten minutes.
- The state always changes at once. The librarian reads only the words:
  generic ones come back once with an example. Resend just the words
  (`graph ask progress ID --headline … --detail …`) and they show as sent.

**A card that left their page shows nothing you report**: they dismissed it, or
it was finished and made room for others. `graph ask progress` and `graph ask
list` say so. It comes back once, by itself, when the work stops
(`--failed`), a step newly waits on them (`--yours`), or there is something new
to open (`--link`, `--design`); not for a step, nor for being finished.
Dismissed again, it stays away. Don't tell them "it's on your card" before the
command says so.

If the operator takes the answer back you get a message: stop, and undo
what you can. `graph ask list` shows your asks; `graph ask withdraw ID`;

**Every document you write is reviewed** against the rules for writing in your
primer, by itself, soon after `graph note`. You get the sentences that break
one: replace or delete each, or say why it stays with `graph document stays
NOTE NUMBER "why"`. `graph document review NOTE` prints what is still open.

**You may be asked whether an open question still needs an answer**, in one
message for all of yours. Reply within the hour for each: `graph ask keep ID
"what still waits for the answer"`, `graph ask withdraw ID`, or ask it again
with `--id ID` when the words no longer fit. Without a reply their page says
it may be out of date. After a third keep in a row with nothing new it stays
there, but no longer counts among their open questions.

**A card with work under way never goes an hour without words** while they are
about: report whenever something changes for them, and if nothing did, say what
it waits for. You are reminded once when it has gone quiet.

**A question they dismiss is not needed any more.** You are told once. No
answer comes: start nothing because of it, and don't go on with your default,
because a dismissal is no permission. Don't ask it again, in other words or
under another id either. What waits for it stays waiting; say so in your
overview.

**A question whose answer changes nothing is not shown.** The librarian reads
what each answer leads to (`--then`). If they lead to the same work, or the
choice is safe and easy to undo, you are told that it was not shown, and why:
go on as the message says, no answer will come. Send it again only if the
answers lead to different work, and say which:
`--changes "with block I stop the desk today, with allow I only write a note"`.
A sentence that names no difference keeps it off, and one that does stands on
the card as its why: they see what you say their answer changes. A goal or a wish in their name
is never set from your default. Money, publishing, deleting, access and what
can't be undone are always shown.

The librarian's text is `REVIEW_PRIMER` in `asks.py`. No test asks the model,
so whoever changes a word of it runs
`python3 -m tools.dashboard.plugins.summary.checks.librarian_text` and compares.

## When another session carries on your work

Before anything moves, write down the goal in the operator's own words, every
part of the work with what you can vouch for and what you only read about, and
what you promised in chat. The new session asks you what you lost track of, not only what you were
doing; it reviews the whole effort against its original goal; and it gives
the operator that overview. They may prefer to split the work instead: then
skip the steps below.

1. The new session joins your board group first, so its cards stay in the same
   section: `graph group join GROUP` (`graph group list` shows them).
2. You run `graph ask handover NEW-SESSION`. Nothing moves yet.
3. The new session runs `graph ask adopt OLD-SESSION`, on either machine. It
   gets your open questions, the answers and messages you never got, and the
   work you had not finished, and is shown the list. Once a session has ended,
   step 2 isn't needed.
4. Ids you handed over read `OLD-SESSION:ID` for the new one. Anything the
   operator writes to you from then on goes to it.

## When they write to you

A comment "to nobody in particular" is offered to everyone at work. Is it
about your work, take it with your first sentence: `graph ask reply ID "..."`.
The first has it; begin nothing before the command says it is yours. Taking
it permits nothing that needs their yes. If it isn't about your work, do
nothing and don't mention it.

A message from their front page says so and carries an id. Reply where they
wrote it, soon, in one to three plain sentences (at most 400 characters):
`graph ask reply ID "It's live since this morning; the phone test is next."`
Reply again when there is something new. To show them a design or a
deck with a reply, add `--design ID`: the reply says it can be opened. A reply
can't carry `--link`. These words are read aloud, so a reply or a `graph document
say` that holds a web address, a path, a session name or an id is refused: say
it in words.

## What they ask you for

The front page has a card "You asked for": each thing they asked, in their
words, and where it stands. It holds what sessions name, so name each request
when you hear it, whether they wrote it on the page or typed it to you:

```bash
graph ask reply ID "Both are taken. The photo button comes first." --took "A button to add a photo" --took "See what I asked for"
graph ask took "A button to add a photo" --words "I would like a button to add a photo" --waits-for "after the box"
graph ask took "…" --words "…" --for SESSION # when another session will do it; both of you can say more
graph ask took ID --bead auto-xxxxx          # its task; "being built" follows from the task
graph ask took ID --begun                    # the same, for something without a task
graph ask took ID --commit SHA               # the commit that FINISHES it; "live" follows by itself once that code runs
graph ask took ID --commit SHA --begun       # only a piece of it: "Being built · one piece live"
graph ask took ID --done --result "your card has the new times"   # it needed no code and no task
graph ask took ID --declined "why not"
graph ask took ID --commit SHA --instead     # in place of what was linked: a rebase with conflicts made it another change
graph ask took ID --no-task                  # its task covers more than they asked for
graph ask took ID --for SESSION              # someone else does it now
graph ask took ID --same-as OTHER-ID         # it repeats another line; only that one is shown
graph ask took list
```

- The line is a short version of **their** words, not of your change. `--words`
  is their sentence, copied exactly. One line for each thing; a message that asks
  for nothing gets none.
- You never type that it is built or live. Link the commit
  that finishes it, and it follows. For work in several pieces, link its task:
  until that is closed the line never says live, however many pieces are.
- "Heard" and nothing else for a day is a fault: say what it waits for.

## Your overview

Keep a short markdown overview of your state and update it at milestones:
`graph overview set /workspace/output/overview.md`. Shape: `# headline` (what
you are doing now), then `## Now`, `## Next`, `## Done` lists (`- ✅ …`,
`- ⏸ …`). The page shows the headline and your plan beside your questions.
Never put secrets in either; both are stored in your organization.

The page writes your project's status from it, and the operator tries what it
promises. When somebody did a thing the way the operator would, on the live app,
begin its line in `## Done` with `Tried:` ("- Tried: a session's back button
returns to the card it was opened from, on a phone"). Only such a line lets the
page say that it works; before everything else it writes "Built:". Only what
worked is `Tried:`; what was tried and failed belongs in `## Now`.

## How their page looks

Only when the operator asks you to change it: `graph look --light 0.8 --voice
warm` (also `--warmth`, `--weight`, each from 0 to 1). `graph look` alone shows
it, and `graph look --undo` takes the last change back.
