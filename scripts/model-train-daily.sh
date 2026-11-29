#!/bin/zsh
# Daily own-model training on the M5 Pro (the only Mac with the 16 GB it needs; the server only collects data).
# The model is benched (Jashan, 2026-11-28): it trains every day on the newest data but nothing routes to it yet.
#
#   scripts/model-train-daily.sh install     # every day at 13:00 (if the Pro sleeps through it, it runs on wake)
#   scripts/model-train-daily.sh uninstall
#   scripts/model-train-daily.sh run         # what the job does: train, score, commit the vault note
set -uo pipefail

repo=${0:A:h:h}
vault=~/Documents/Jashans_Brain
label=com.sommus.train
plist=~/Library/LaunchAgents/$label.plist
# launchd can't read ~/Documents (macOS privacy: the same trap as scripts/autostart.sh), so the job only asks
# Terminal, which has that permission, to open this file; it runs the training and closes.
command_file=$repo/scripts/sommus-train.command
log=~/.sommus/train.log

case ${1:-} in
run)
  mkdir -p ~/.sommus
  echo "=== $(date '+%Y-%m-%d %H:%M') ===" >>"$log"
  git -C "$vault" pull --rebase -q >>"$log" 2>&1
  "$repo/scripts/model-train-mac.sh" >>"$log" 2>&1
  note="Portfolio/Projects/Sommus Model Training (Mac).md"
  if ! git -C "$vault" diff --quiet -- "$note" 2>/dev/null || [ -n "$(git -C "$vault" ls-files --others -- "$note")" ]; then
    git -C "$vault" add -- "$note" &&
      git -C "$vault" commit -q -m "Sommus model: daily training $(date +%Y-%m-%d)" -- "$note" &&
      git -C "$vault" pull --rebase -q && git -C "$vault" push -q
  fi >>"$log" 2>&1
  tail -n 2 "$log"
  ;;
install)
  mkdir -p ~/Library/LaunchAgents ~/.sommus
  printf '#!/bin/zsh\n# Daily own-model training (scripts/model-train-daily.sh). Closes when done.\n"%s" run\nexit 0\n' \
    "$repo/scripts/model-train-daily.sh" >"$command_file"
  chmod +x "$command_file"
  cat >"$plist" <<END_PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array><string>/usr/bin/open</string><string>-g</string><string>-a</string><string>Terminal</string><string>$command_file</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>13</integer><key>Minute</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>LowPriorityIO</key><true/>
  <key>Nice</key><integer>10</integer>
</dict>
</plist>
END_PLIST
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "Installed: the own model trains every day at 13:00 on this Mac (log: $log)."
  ;;
uninstall)
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$plist" "$command_file"
  echo "Removed: no daily training."
  ;;
*)
  echo "usage: scripts/model-train-daily.sh install|uninstall|run"
  exit 2
  ;;
esac
