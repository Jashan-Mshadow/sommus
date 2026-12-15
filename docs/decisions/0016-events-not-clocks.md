# 0016: events instead of clocks

2026-12-15, the `live-and-aware` branch. Design for "another person next to him": Sommus speaks up when something
happens and it's a good moment, not at fixed times.

## 1. How nudges and voice work today (read on 2026-12-15)

**Who decides when to talk: one 30-second loop on the server** (`server.py: Server.scheduler`, `TICK_SECONDS =
30`). Each tick, unless hard sleep is on, it runs `tick()` (brief, greeting, heads-up, class nudges, supplements),
`check_mac()` (Mac down for a while), `fire_reminders()`, `run_waiting()` (Mac actions that waited for the Mac),
the contacts copy every 6 h, the activity note every 10 min and the diary at 03:30.

| What | When it fires | How it gets to him | Source |
|---|---|---|---|
| Morning brief | `[brief] morning` 07:00, within 3 h | Telegram (written) | `brief.morning` |
| Good-morning greeting | first tick after 07:00 when the Mac can speak, before noon and the first class | spoken only; Telegram if muted and no brief | `Server.greet` |
| Due-tomorrow heads-up | `[brief] evening` 20:00, within 1 h | herald: spoken, else Telegram | `brief.due_tomorrow` |
| Class nudge | 15 min before each class (`nudge_minutes`) | herald | `brief.classes_starting` |
| Supplements | each `[supplements]` slot (10:00, 17:00, 18:00, 22:30), within 2 h, only for items with no row in the vault log today | herald, with Took them / Skip buttons | `supplements.slots_due` |
| Reminders | the time he asked for | Telegram, spoken too | `reminders.py` |
| Wake-ups | the time he asked for | spoken (volume up), even at night; Telegram; repeats | `wakeup.py` |
| Mac down | after a while unreachable | Telegram | `check_mac` |
| Hard sleep still on (new) | once a day after 09:00 | Telegram, silent | `still_asleep` |

**The herald** (`herald.py`) is the only router: speak on the Mac (`announce`) if speaking is on, it isn't quiet
hours (23:00 to 07:30), the Mac is reachable, and he isn't in a class or calendar event (unless headphones), else
Telegram. The Mac's `announce` refuses when muted, quiet mode is on, or (new) it's night.

**The fixed clocks, the static part:** the greeting, the 20:00 heads-up and the four supplement slots are said at
a time, whatever he is doing. Class nudges and reminders are tied to real events (a class, his own request), so
they stay. Nothing on the server knows what's happening in the room.

**Voice, two paths on the always-on Mac** (`data/voice-engine`):
- `sommus live` (`interfaces/cli.py: live`, `interfaces/live.py`): Gemini 3.8 Live hears and speaks; Sommus keeps the
  wake word ("Hey Sommus" by Whisper, the Jarvis model), the PIN, hard sleep and the tools. Gemini calls quick Mac
  tools itself and `ask_sommus` (the server's Claude brain, `client.RemoteBrain`) for everything personal. Audio
  only: no frames, no proactivity setting. Until this branch its instructions were built once at start.
- `sommus talk` (`interfaces/talk.py`, Pipecat): Whisper ear, Smart Turn v3 end of turn, Flash-Lite brain with the
  same tools and `ask_sommus`, Pocket TTS butler voice. It answers only after he stops.
- The brain (`brain/loop.py`): fast path ($0) first, then Sonnet (Haiku past 90% of the budget), memory and diary in
  the cached prompt, PIN gate and permission tiers in code.

**Addressee check:** live relies on its prompt ("only reply when he is talking to you") plus Gemini's proactive
audio; the voice loop uses `room_filter` (`addressee.said_to_sommus`, a small model call). Both let classroom talk
through in the daily reviews.

## 2. The design

```
 sources                         bus (events.py)          listeners                      out
 camera adapter (task 6) ─┐                         ┌─► attention.py (decide) ──► speak now (Mac announce)
 plug wattage (SwitchBot) ├─► typed events ─────────┼─► stranger.py (goal C)      ├─► Telegram (silent at night)
 Mac idle / meeting       │   + text log (10 min)   ├─► supplements-as-events    ├─► later (next time he talks)
 calendar / campus / vault┘                         └─► "what was I just doing?"  └─► drop (logged)
```

**Event bus** (`events.py`, built): in-process publish/subscribe, typed frozen dataclasses (`PersonEntered`,
`PersonLeft`, `UnknownPersonEntered`, `ObjectDropped`, `DeviceOnRoomEmpty`, `SupplementDue`, `SatDownToEat`,
`EnteredRoom`). A failing listener is logged and skipped. `EventLog` keeps the last ~200 events as text lines.
`FakeSource` replays scripts in tests. One bus per process; the camera runs on the Mac, so the bus lives in the
`sommus live`/`talk` process there; the server gets results (Telegram, buttons) over the existing node link.

**Sources** (in order of cost): the camera adapter's local detector (YOLO-World or YOLOE + a tracker + rules; no
model call unless a rule fires), SwitchBot plug watts (already reported), the Mac (idle, a meeting), calendar,
campus engine and vault (food log empty at 14:00, supplements not taken).

**The decision step** (`attention.py`, task 4): plain rules first, every decision logged, later a training target
for his own model. Inputs: the event's urgency and whether it's personal, night, hard sleep, quiet mode, in class
or an event, headphones, a guest in the room, whether he's in the room, a conversation open, Sommus spoke in the
last minute. Outputs: `speak` now, `telegram`, `later` (said the next time he talks to Sommus), `drop`. Scored by
`evals/attention.toml` (about 50 labelled situations), `sommus eval attention`. Research says timing is hard
(EgoVoice found existing models time interventions badly; Duet admits urgency is subjective), hence the eval.

**Routing rules, in order** (the first that applies wins):
1. Hard sleep: drop (a critical safety event still goes to Telegram).
2. Critical (stove on, nobody there): Telegram with sound, and spoken if he's in the room and it isn't night.
3. Night: Telegram silently if it matters (normal or higher), else later.
4. He's not in the room: Telegram for normal or higher, else later ("you left the fan on" reaches his phone).
5. In class or an event: spoken only with headphones; else Telegram (normal) or later (low).
6. A guest in the room and the event is personal (supplements, stress, his schedule): later.
7. Quiet mode: Telegram (normal) or later (low).
8. A conversation is open or Sommus spoke in the last 60 s: later for low, speak for normal and up (it waits its
   turn: the herald queues).
9. Otherwise: speak.

**Privacy:** frames are never stored; the detector keeps tracks and labels only; the event log is text; the one
frame that ever leaves the Mac is the stranger snapshot, to his own Telegram. Hard off switch: `[camera] enabled =
false` stops the adapter; `[attention] enabled = false` sends every event to `drop` with a log line.

**Retiring the fixed slots:** supplements first (task 5). `[supplements] events = true` makes `SupplementDue` come
from `EnteredRoom(kitchen)` or `SatDownToEat`, through attention; the clock slots stay behind `events = false`
for at least a week of side-by-side logs. Jashan decides when to delete them. Then the greeting (on `PersonEntered`
him, the first time in the morning) and the 20:00 heads-up (when he sits down at the desk in the evening).

**What stays on the clock:** reminders and wake-ups (he asked for a time), class nudges (the class is the event),
the morning brief on Telegram (silent, read when he wants), the diary.
