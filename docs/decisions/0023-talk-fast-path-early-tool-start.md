# 0023: talk starts quick tools at once through the fast path

2026-12-15 (task 8, and goal E). Measured with `scripts/voice_ab.py` on the M5 Pro, the same recorded requests
("turn the volume down to thirty", "set the brightness to fifty", "pause the music"), 3 runs each, fake tools
(so tool time is ~0 and the difference is all pipeline and model):

| | first audio after he stops, median (range) | right tool |
|---|---|---|
| talk today (Flash-Lite calls the tool, then words the result) | 2.39 s (1.44 to 5.01) | 7 of 9 (it chose set_volume and ask_sommus for "pause the music") |
| talk with `fast_path` | **0.63 s** (0.57 to 0.70) | 9 of 9 |
| live (Gemini, for reference, no tools wired) | 1.01 s median over 13 runs of plain questions | n/a |

About 1.76 s saved per quick request, plus no model call at all. A real tool adds its own time: ~0.1 to 0.5 s on
the Mac, ~4 s for the Bluetooth plug. For plain questions talk's median was 2.16 s (0.83 to 6.47) against live's
1.01 s: talk does not win the A/B yet, so it stays off as the default (goal E1).

**Decision:** `[talk] fast_path` (off by default; `sommus talk --fast-path` to try): when the brain's $0 fast path
claims the final transcript and the tool is one of `talk.FAST_TOOLS` with fixed arguments, run it immediately via
the server (same permission tiers, overheard and class checks), say a fixed line, and add the exchange to the
model's context. Not done: a true early start on *partial* transcripts before he finishes (Whisper here is
segment-based, so there are no partials to act on); relative changes ("a bit louder"), which need the level first.
