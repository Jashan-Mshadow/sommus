# 0027. AmphionLive is worth a trial, on the M5 Pro only

Date: 2026-12-22 · Status: trial prepared, not run

AmphionLive-1.0 (Apache-2.0) is an open voice that listens while it talks and runs on the Mac, so it could replace
Gemini Live: free, private, no session limits. Its README asks for 16 GB of memory and was tested with the 9B model on
a 24 GB M4, the same memory as the M5 Pro.

**On the 8 GB Air it doesn't work.** The smallest model (1.7B, 4-bit) loaded in 4.1 s with 2.1 GB active. Swap then
grew until the disk was nearly full, and it was stopped before it answered one question. Not to be tried there again.

`scripts/amphion-mac.sh setup | ask | live | remove` runs it on the M5 Pro in its own folder, at a pinned commit,
without touching Sommus. It refuses to start on a Mac with less than 24 GB. The script's checks were run; the rest of
it has not been, because the M5 Pro is out of reach until 2026-12-30.

Worth wiring in only if, on the M5 Pro: it starts answering within about a second, it stops when he talks over it, it
can call Sommus's tools reliably (its `<tool_call>` support is untested here), and it leaves enough memory for his
other work.
