# 0018: learning on the spot, confirmed in a few words

2026-12-15 (Jarvis goal A). Sommus could already `remember` facts, but only when the model chose to, and he
never heard it happen. He wants "Oh, okay, got it": the fact saved at once and used from then on.

**Decision:** `brain/learning.py`, a $0 fast path in front of the model. "Remember (that) X", "note that X",
"keep in mind X", "from now on X" and "I don't like it when you X" are rewritten in the third person ("my" →
"Jashan's", "I go" → "Jashan goes"; "you" stays, since the memory sits in Sommus's own prompt) and saved with the
vault's `remember` tool, then confirmed with one of six short lines, never the same twice in a row. The memory
file is part of the prompt's cache key, so the next turn already has it. "What do you know about me" lists the
facts (the newest six out loud, all of them in writing); "forget that" removes the last fact learned in this
conversation (by the fast path or by the model); "forget my X" removes the matching one. Anything less clear
still goes to the model, whose prompt (and Gemini Live's) now says to remember lasting facts at once and confirm
briefly, and to store the corrected version after a correction.

**Corrections** ("no, I meant...", "that's not what I asked") are appended to `data/training/corrections.jsonl`
(what he asked, what Sommus said, the correction; secret-looking rows are dropped), then handled as usual.

**Must not match** (tests): "remember to buy milk" (a reminder), "do you remember what I said", "remember when
...", "I don't like this song", a plain "no thanks".

**Not done:** the nightly own-model pipeline doesn't read corrections.jsonl yet (it needs a format for a
two-turn example). Live mode depends on Gemini passing the words to `ask_sommus`; not measured on real use.
