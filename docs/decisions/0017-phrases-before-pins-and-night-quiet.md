# 0017: sleep phrases are checked before PINs, and night means no sound

2026-12-15. Sommus had been in hard sleep since Dec 6, 20:47 (9 days) without Jashan knowing. At 01:11 he typed the
wake phrase into the `sommus live` window: it answered "wrong PIN" twice and locked the PIN for 5 minutes. Saying
it by voice worked. Afterwards he turned quiet mode on by hand so nothing would be said out loud while he slept.

**Cause:** both phrases contain a PIN word and digits. The typed line, `talk.screen` and the voice PIN prompt
asked the PIN gate first, so a phrase was a wrong PIN. Telegram and the iPhone `/ask` already checked sleep first.

**Decision 1, phrases before PINs, in code:** `sleepmode.resembles()` recognises either phrase in either state
(or one with the digits right and the words at least half alike). The PIN gate itself refuses to count anything
that resembles a phrase (local `Gate` and the Mac's `RemoteGate`), so no path, present or future, can add a
phrase to the lockout. Every typed or heard path checks the phrase first. A phrase that changes nothing (the wake
phrase while awake) never reaches the model or the log: it is a secret.

**Decision 2, say that hard sleep is on:** one silent Telegram line a day while it's on (from the day after it
started, not before `[sleep] note_at`), and "in hard sleep since Dec 6, 20:47 (9 days)" in every status.

**Decision 3, night quiet (`sommus/night.py`):** `[night] quiet_hours` (default 23:30 to 08:00), or from
"good night" / "I'm going to sleep" (the goodnight scene, `set_quiet until_morning`) until the window ends.
No sound on the Mac: `announce` refuses (nudges fall back to Telegram), chimes are skipped, lockout and
"going dark" lines stay on the screen, and Telegram messages are sent with `disable_notification`. A reply to
something he asks out loud is still spoken, but the live and talk instructions ask for one short, soft sentence.
Wake-up alarms he set pass `alarm=True` and still ring.

**Cost:** $0. Tests: `tests/test_phrase_not_pin.py`, `tests/test_night.py`, two in `tests/test_sleepmode.py`.
Tests pin night off by default (`tests/conftest.py`), since it follows the clock.

**Not done:** the server doesn't see the Mac's goodnight flag, so between "good night" at 22:00 and 23:30 a
Telegram fallback still buzzes the phone (the Mac itself stays silent). The `cli` typed-line and voice-PIN order
are fixed but only covered through the units they call; the live loop has no test harness.
