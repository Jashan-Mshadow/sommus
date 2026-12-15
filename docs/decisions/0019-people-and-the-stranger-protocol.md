# 0019: people learnt on the spot, and the stranger protocol

2026-12-15 (Jarvis goals B and C). "This is my sister": Sommus should know her next time. Someone it doesn't know
walks in: it should ask who they are and check with Jashan.

**People store (`people.py`), local only.** Per person: name, aliases ("sister"), level (owner / known / guest),
consent time, and up to 20 face and 20 voice embeddings (numbers only, never photos or recordings) in
`data/people/` (chmod 700, gitignored, never uploaded). Recognition is open-set: the nearest person counts only
above a threshold; with both a face and a voice they must agree. The threshold is **calibrated**, not guessed:
leave-one-out genuine scores against impostor scores (everyone else plus negative samples), lowest threshold with
false accepts at or under 1%. Each confirmed sighting adds a sample. "Forget my sister" (`forget_person` on the
Mac) deletes the row and every vector; the memory fast path leaves relationship words to it.

**Guests are limited in code.** `Brain.speaker_level = "guest"` blocks every tool outside `people.GUEST_TOOLS`
(music, sound, lights, the fan, brightness, weather, scenes). Known people are treated as before: the PIN still
guards personal tools.

**Stranger protocol (`stranger.py`).** On `UnknownPersonEntered` (events.py), only after 4 s of a face with
quality >= 0.6 that matches nobody and wasn't greeted in the last 30 min: say "Welcome to Jashan's room. I don't
know you yet. Who are you?" (not at night), and send Jashan one snapshot on Telegram with Known / Guest / Not OK.
That frame is the only one that ever leaves the Mac, only to his Telegram, and isn't kept. Known or Guest enrolls
them at that level and says out loud that their face is being remembered and how to undo it. Not OK, or no answer
in 3 minutes: quiet, logged, nothing outward. "That's my sister Didi" said in the room approves the newest visit.

**Measured:** only on synthetic embeddings (random identities in 512 dimensions): calibrated threshold ~0.14,
<= 1.2% held-out strangers accepted, 100% of known found. Synthetic data is far easier than real faces; this
checks the mechanics, not the accuracy.

**Not done:** no face model is wired yet (InsightFace-type, task 6); the camera adapter doesn't publish
`UnknownPersonEntered` yet; the Telegram button reaches the server, which forwards to a Mac `stranger_answer`
tool that doesn't exist yet (it answers "the camera side isn't running"); nothing sets `speaker_level` from a
live voice yet.
