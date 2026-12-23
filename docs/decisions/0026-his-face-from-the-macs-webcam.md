# 0026. His face, learnt from the Mac's webcam until the room camera is up

Date: 2026-12-22 · Status: accepted, off by default (branch `alive`, not deployed yet)

## Why

The room camera (0021) and the people store (0019) were built with no model that turns a face into numbers, and no
camera to try it with. The Mac has one.

## Decisions

1. **YuNet and SFace from OpenCV's zoo** (`nodes/camera/faces.py`), 39 MB, on the CPU. YuNet is MIT, SFace is marked
   Apache-2.0. InsightFace's models score higher and are for non-commercial use only. Both files are pinned to a commit
   and a checksum.
2. **Each look has a quality** (size, sharpness, facing the camera). Under 0.5 it decides nothing, under 0.6 it teaches
   nothing: a blur is neither him nor a stranger.
3. **`sommus face learn`**: six poses, about 19 looks, a minute. Another person close by, a bad look, or a face unlike
   the others is refused. A new run replaces the old looks.
4. **What is kept, in the gitignored `data/` on his Mac:** the numbers, and 112x112 pictures of his own face (19 at
   learning, then at most one per ten minutes, 500 in all) so a better model can learn from them without him sitting
   again. Never a frame, never anyone else's face. `sommus face forget` deletes both.
5. **A laptop isn't a room camera.** It is open in a family home and in lectures, so there is no stranger protocol, no
   greeting and no alert from it. Other people are counted, nothing else.
6. **What it is for now:** "who's here" (`who_is_here`), and small-talk check-ins wait until he is at the desk.
   Something due tonight doesn't wait. `[face] enabled` keeps the camera on (and its green light) while `sommus live`
   runs; it is `false` until he turns it on.

## Measured

3,769 public press photos (LFW), 12 looks learnt per person, 13 people, on the M1 Air: 7 ms a photo, a face found in
every one.

| threshold | strangers taken for someone known (48,265 tries) | known person missed (576 tries) |
|---|---|---|
| 0.40 | 0.19% | 0% |
| **0.45** | **0.01% (5)** | **0%** |
| 0.50 | 0% | 0.17% |

0.45, the guess already in `people.py`, stays.

## Not known yet

Those are posed press photos. His own face, this webcam, a dark room and close relatives have not been tested;
relatives are the hard case. The whole flow was run on a video made from one public-domain portrait, not on a live
camera.
