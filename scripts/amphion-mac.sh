#!/bin/bash
# Try AmphionLive (an open, full-duplex voice that runs on the Mac) next to Sommus, on the M5 Pro only.
#   scripts/amphion-mac.sh setup   about 16 GB: their code at a pinned commit, its own Python, the 9B 4-bit model
#   scripts/amphion-mac.sh ask     one recorded question: writes the spoken answer and prints how long it took
#   scripts/amphion-mac.sh live    talk to it with the mic and speakers (their program, not Sommus)
#   scripts/amphion-mac.sh remove  delete all of it
# Nothing of Sommus runs or changes: no tools, no memory, no node. docs/decisions/0027 says why it isn't on the Air.
set -euo pipefail
COMMIT=6b43961e2940af7b560a617159b0d342f2df7f7b
MODEL=AmphionLive/AmphionLive-1.0-9B-MLX-4bit
MODEL_REV=efc9211ef8d07ef71815eeebb8ce330818c776ea
VOICE=mlx-community/Kokoro-82M-bf16
VOICE_REV=a71e4d38b236d968966a2002c4c895dbd12b1c3c
home="$HOME/AmphionLive"
export AMPHION_HOME="$home/models" HF_HOME="$home/hf" SIZE=9B
model="$AMPHION_HOME/mlx-v4.3-9b"
python="$home/code/mac/.venv/bin/python"

memory=$(( $(sysctl -n hw.memsize) / 1073741824 ))
if [ "${1:-}" != remove ] && [ "$memory" -lt 24 ]; then
  echo "This Mac has $memory GB of memory. On the 8 GB Air it filled the disk with swap; it needs the 24 GB M5 Pro." >&2
  exit 1
fi

case "${1:-}" in
  setup)
    free=$(df -g "$HOME" | awk 'NR==2 {print $4}')
    [ "$free" -ge 25 ] || { echo "Only $free GB free; it wants 25 to be comfortable." >&2; exit 1; }
    mkdir -p "$home"
    [ -d "$home/code/.git" ] || git clone -q https://github.com/AmphionTeam/AmphionLive "$home/code"
    git -C "$home/code" checkout -q "$COMMIT"
    bash "$home/code/mac/install.sh"
    "$home/code/mac/.venv/bin/hf" download "$MODEL" --revision "$MODEL_REV" --local-dir "$model"
    "$home/code/mac/.venv/bin/hf" download "$VOICE" --revision "$VOICE_REV"
    echo "Ready. Next: scripts/amphion-mac.sh ask"
    ;;
  ask)
    say -o "$home/question.wav" --data-format=LEI16@16000 \
      "${2:-Hey, I have three things to finish tonight and about two hours. How should I split it up?}"
    "$python" "$home/code/mac/run_wav.py" --model-dir "$model" --pair-listening --no-memory-tool --tail-silence-s 12 \
      --input "$home/question.wav" --output "$home/answer.wav" --stereo "$home/both.wav" --json-out "$home/report.json" \
      > "$home/ask.log" 2>&1 || { tail -20 "$home/ask.log"; exit 1; }
    "$python" - "$home/report.json" <<'PY'
import json, sys
for key, value in json.load(open(sys.argv[1])).items():
    if isinstance(value, str | int | float) or key == "load_timings_s":
        print(f"{key}: {value}")
PY
    afplay "$home/both.wav"
    ;;
  live) exec "$python" "$home/code/mac/live.py" --model-dir "$model" --pair-listening --no-memory-tool ;;
  remove)
    [ -d "$home" ] || { echo "Nothing to remove."; exit 0; }
    du -sh "$home"; read -r -p "Delete $home? [y/N] " yes; [ "$yes" = y ] && rm -rf "$home" && echo "Gone."
    ;;
  *) sed -n '2,7p' "$0" ;;
esac
