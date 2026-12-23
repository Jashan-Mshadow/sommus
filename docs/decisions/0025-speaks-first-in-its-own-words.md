# 0025. Sommus speaks first, in its own words, and stops answering the room

Date: 2026-12-22 · Status: accepted (branch `alive`, not deployed yet)

## What the logs said

From 2026-11-09 to 12-16 Sommus spoke first a few hundred times: about 107 supplement nudges, 90 "Mac offline / back"
messages, 87 class nudges, 27 morning briefs. It never asked a single question. Every line came from a handful of
templates, and the brain was never told what had been said, so answering one ("it went badly") made no sense to it.

On 2026-12-03 Gemini Live dropped during a lab and the local fallback answered everyone in the room: 128 of that day's
133 requests, $0.72. The nightly diary then recorded Sommus's own training jobs as things he had done, and copied the
same follow-ups forward every night.

## Decisions

1. **One character** (`persona.py`). Text, voice and nudges share it; the text prompt used to say "not a butler" while
   the voice prompt said "butler".
2. **Facts from code, words from a small model** (`initiative.py`). Plain code decides whether to speak and what is
   true. Haiku 5.5 words it. A line with a number that isn't in the facts, a missing time, markup or too much length is
   thrown away and the template is used. So is anything slower than 6 s. The model can phrase a nudge badly; it can't
   lose one. The number check does not catch every wrong claim in words.
3. **Check-ins.** At most two a day, 11:00 to 21:30, at a different time each day, never in class, never within 20
   minutes of talking. Something due tonight first, then the diary's follow-ups, then a to-do he keeps skipping. Two
   ignored in a row: it waits two days.
4. **He can answer without the wake word** for 15 seconds after Sommus says something first. The words are transcribed
   on the Mac before anything is sent.
5. **Local fallback listens less.** Never in class without its name, and three unnamed sentences in a row at most.
6. **Less noise.** The Mac alert comes once a day. Ignored supplements come in one message with the last slot.

## Model: Haiku 5.5 for the brain

Command eval, 2026-12-22, every tool simulated, fast path off:

| Model | Same 12 commands | All 46 commands | Cost per command |
|---|---|---|---|
| Sonnet 5 | 11/12 | not run | $0.026 |
| Haiku 5.5 | 11/12 | 41/46 | $0.0009 |

Twelve commands can't show a small difference, and simulated tools say nothing about long chains. The cost figures also
depend on caching: Sonnet's run was shorter, so its cache writes were spread over fewer commands. To go back, set `model` in
`config.toml` to `claude-sonnet-5`. Not Sonnet 5.6: it can't turn thinking off, which the voice brains rely on.

Newer models bind each thinking block to everything sent before it, and Sommus edits its history (old results shortened,
the prompt rebuilt when a memory is saved). `Brain._drop_thinking` removes old thinking whenever that happens.

"Was that said to me?" on 32 lines, half of them from the lab: Haiku 4.5 dropped 7 of his 16 requests, Haiku 5.5 none.
It let 3 of 16 room lines through against 1. The shortcut that skipped the check let 7 room lines through; now 0.

## Not tested

Nothing here has run with a real microphone, on the server, or with Telegram.

## Found by rehearsing whole days (2026-12-22, later)

The real server and brain ran in a sandbox copy, with the clock stepped from 7:00 to 23:50 for up to three days.

- **No check-in ever fired, and "what's on my to-do list" gave 3 of 34 items.** The TODO note's first section had
  become a "When | What" table, and only ticks were read. `campus.task_sections` now reads the table's row for today,
  then every open task by its short name.
- **It thought aloud.** "I need the next 7 days section itself" was sent as part of the answer on the phone, on
  Telegram and out loud. Only what comes after the last tool is the answer now (`loop.Answer`).
- **The same joke came back a day later.** A line that shares four words in a row with a recent one is written again,
  once. If the second is no better it is still used: the template would repeat every day.
- **Supplement nudges tell, they don't ask.** Four "have you had it?" a day read like a form.
- **"Goodnight" before 23:30** now reaches the server, so its messages stop buzzing the phone from then on.
