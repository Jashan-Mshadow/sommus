#!/bin/bash
# Teach Sommus your face from this Mac's webcam: scripts/face.sh learn | test | watch | status | forget
# Run it in Terminal (macOS asks once whether Terminal may use the camera). It borrows the main checkout's Python and
# adds the camera library only for this run, and puts what it learns in the main checkout's data folder, so it works
# from a branch's worktree and is still there after the branch is merged.
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
main="$(dirname "$(git -C "$here" rev-parse --path-format=absolute --git-common-dir)")"
export PYTHONPATH="$here/src" SOMMUS_DATA_DIR="${SOMMUS_DATA_DIR:-$main/data}"
exec uv run --no-sync --quiet --project "$main" --with "opencv-python-headless>=4.10" \
  python -c 'from sommus.interfaces.cli import main; main()' face "$@"
