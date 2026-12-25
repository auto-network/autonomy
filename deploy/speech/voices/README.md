# How these recordings were made

The five voices here (`walt`, `june`, `pip`, `gus`, `hazel`) and
`../dictation.wav` are made by a model. No recording of any person was used at
any step.

1. Each voice was designed from a description in words by Qwen3-TTS 1.7B
   VoiceDesign (Apache License 2.0), on 25 December 2026.
2. From that made recording, Qwen3-TTS 1.7B Base (Apache License 2.0) let the
   same voice say the text here.

**What they say**, written down again by a machine (Whisper small.en) and
compared with the text:

- all five voices, the same words (`voices.json`, `text`): "The kettle is on,
  and the window is open. Two letters came this morning, and one of them made
  me smile. I'll read it to you after breakfast."
- `../dictation.wav`, spoken by Walt, Gus, June and Gus: "Good morning. The
  train leaves at a quarter past nine, so there is time for a second cup of
  coffee. Bring a warm coat, because the wind at the harbor is colder than it
  looks from the window. The library closes early today. If you want that book
  about bridges, call them before noon and ask them to keep it. Afterwards we
  could walk along the river, and buy bread, apples and a bit of cheese for the
  evening."
