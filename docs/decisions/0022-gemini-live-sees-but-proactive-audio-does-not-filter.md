# 0022: Gemini Live can see; its proactive audio does not keep it quiet

2026-12-15 (task 7). A spike, not wired into `sommus live`: `scripts/gemini_video_spike.py`.

**What Google's docs say today** (read 2026-12-15, AI Studio pages for `gemini-3.8-live`): video goes in as JPEG
or PNG frames, at most 1 per second, with `send_realtime_input(video=Blob(..., "image/jpeg"))`; proactive audio
is *permanently on* for 3.8 Live (sending `proactive_audio: false` is an error); affective dialog was *removed*
(omit `enable_affective_dialog`); audio+video sessions are limited to about 2 minutes (audio only: 15). LiveKit's
docs still describe both settings as optional, which is out of date for 3.8. The Vertex page in the plan is a 404.
`gemini-4-live` exists and adds "Proactive Video"; not tried.

**Measured on the M5 Pro** (prompts said by macOS `say` into the session, a still photo as the 1 fps video,
Sommus's own live instructions, no tools):

| Test | Result |
|---|---|
| "what do you see", "what colour is the tie", "how many people" with frames | all right, first audio 0.90 to 0.98 s |
| same, no frames | "I see nothing but your screen": it knows when there's no picture |
| 5 lines not meant for it (talk to someone else, "Volume.", "mm-hm") | **answered 5 of 5**: "I understand.", "No response needed." (said aloud), "I'm checking the status of that lab report now" (an action it can't do) |
| 2 lines meant for it | answered both, 0.98 s |

It also named the two (famous) people in the photo: it recognises public figures from a frame.

**Decision:** vision through Live is worth wiring later for "what am I holding", "watch my screen", at 1 fps and
in short sessions (the 2-minute limit). Proactive audio is no addressee filter: keep `room_filter` and the
attention step; never rely on Gemini choosing silence. Its false claims of actions (also seen in the talk/live
A/B: "I've set the volume" with no tools) argue for checking tool results before it speaks, as live already
tells it to.

**Not done:** a webcam source (on purpose: he was asleep), the 2-minute limit verified, `gemini-4-live`.
