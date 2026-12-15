# 0020: a stress guess from context, opt-in, never from one sentence

2026-12-15 (Jarvis goal D, v1). He wants "I know you're stressed, but here's this, this and this", with his real
data, and never therapy-speak.

**Decision:** `stress.py` scores the last few days from free signals: an exam or final in the next 3 days (the
campus schedule's EXAM sessions and any deadline named final/exam/midterm), requests between 01:00 and 05:00 on
the last 3 nights (the turn log), more than 15 open TODO items, and his own words in the last day ("I'm cooked",
"so stressed", "haven't slept"). Research says stress shows over time and that words plus context beat either
alone, so one sentence alone never reaches the threshold (0.5), and words with any context get a +0.1 bonus.

When it's high, one note goes on the **request** (not the cached system prompt, so the cache is untouched), at most
once per 90 minutes: be short and concrete, name the next real step from his data, no therapy-speak, and if he
says it's more than stress, point to UW Counselling Services or Good2Talk (1-866-925-5454). The score itself is
never said.

**Opt-in:** `[stress] enabled = false` until Jashan says yes. The guess lives only in the brain's request.

**Not done:** the voice-tone signal (EmoNet-Voice) is a spike, report only; the attention step (task 4) will read
`Tracker.last` once it exists.
