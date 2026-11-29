#!/bin/zsh
# For Jashan's other Macs (2026-11-28: the M5 Pro): serve this Mac's tools to the always-on brain with `sommus node`,
# from login, and keep it running. No voice, no wake word, no live mode: the main Mac (the Air) does that, and two
# Macs answering at once is what this avoids. A request that names this Mac ("on my Pro") is sent here.
#
# Needs SOMMUS_MAC=<name> in .env (the name in config.toml's [deploy] macs) and the same SOMMUS_NODE_TOKEN as the
# server. Like live mode it runs inside Terminal.app, the app macOS gives Accessibility and Automation to, so the
# login job only asks Terminal to open sommus-node.command, which restarts `sommus node` whenever it stops.
#
#   scripts/node-autostart.sh install     # from now on, every login (and right now)
#   scripts/node-autostart.sh uninstall   # stop doing that
set -euo pipefail

repo=${0:A:h:h}
label=com.sommus.node
plist=~/Library/LaunchAgents/$label.plist
command_file=$repo/scripts/sommus-node.command

case ${1:-} in
install)
  uv=$(command -v uv) || { echo "uv isn't on PATH"; exit 1; }
  grep -q '^SOMMUS_MAC=' "$repo/.env" 2>/dev/null || { echo "Add SOMMUS_MAC=<name> to .env first (e.g. SOMMUS_MAC=pro)."; exit 1; }
  if launchctl list 2>/dev/null | grep -q com.sommus.live; then
    echo "This Mac runs Sommus live (com.sommus.live). The main Mac serves its tools already; not installing."
    exit 1
  fi
  mkdir -p "$repo/data"
  cat >"$command_file" <<END_COMMAND
#!/bin/zsh
# sommus node: this Mac's tools for the always-on brain. Opened by Terminal at login (scripts/node-autostart.sh).
# If it stops it starts again in 10 s. Closing this window stops it.
cd "$repo"
mkdir -p "\$HOME/.sommus"
pidfile="\$HOME/.sommus/node.pid"
if [ -f "\$pidfile" ] && kill -0 "\$(cat "\$pidfile")" 2>/dev/null; then
  echo "sommus node is already running in another window."
  exit 0
fi
echo \$\$ >"\$pidfile"
trap 'rm -f "\$pidfile"' EXIT
while true; do
  "$uv" run --quiet --no-sync sommus node
  echo "sommus node stopped (\$(date +%H:%M)). Starting again in 10 s; close this window to stop it."
  sleep 10
done
END_COMMAND
  chmod +x "$command_file"
  mkdir -p ~/Library/LaunchAgents
  cat >"$plist" <<END_PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string><string>-c</string>
    <string>p=\$(cat "\$HOME/.sommus/node.pid" 2&gt;/dev/null); if [ -n "\$p" ] &amp;&amp; /bin/ps -p "\$p" -o command= 2&gt;/dev/null | /usr/bin/grep -q sommus-node; then exit 0; fi; /usr/bin/open -g -a Terminal "$command_file"</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>120</integer>
</dict>
</plist>
END_PLIST
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$plist"
  echo "Installed: sommus node opens in Terminal at every login (and just now), and a check every 2 minutes reopens it."
  ;;
uninstall)
  launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
  rm -f "$plist" "$command_file"
  echo "Removed: sommus node no longer starts at login."
  ;;
*)
  echo "usage: scripts/node-autostart.sh install|uninstall"
  exit 2
  ;;
esac
