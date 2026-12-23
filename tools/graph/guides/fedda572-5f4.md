---
id: fedda572-5f43-4cb7-9b8a-3162c432721c
version: 3
created: 2026-07-28T02:28:18Z
tags: architecture, platform, cross-org
---
# Platform Baseline — what every org needs to operate on Autonomy

The guides an agent needs to work on Autonomy, whichever organization it works for. They come with the software and can be read from every session. When the platform does something you can't explain, look here before you read its source.

## Read before you act

| When | Guide |
|---|---|
| You change a note | `graph://843a8137-3c7`. `graph note update` stops until you have read it. |
| You write a task (a bead) | `graph://294ae4a8-e7a`. `graph bead` stops until you have read it. |
| You show the operator a file or a picture | `graph://3570406f-29a` |
| You write a note with a diagram in HTML | `graph://c62b0142-fb3`. `graph note --html` stops until you have read it. |
| You want to know who can see what you write | `graph://8cf067e3-ca3` |
| You want to change what new sessions are told | `graph://6acb146f-d16` |

## What a missing hit means

Notes of another organization can be read only when that organization published them. So a search without a hit doesn't prove that nobody knows it: the answer may be in a note that wasn't published.

The same holds for a link. `graph://<id>` in a text that several organizations read is dead for everybody who can't see that note.
