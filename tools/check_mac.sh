#!/bin/bash
# Try the built app on a Mac of GitHub, the way a user has it: it connects, the connection
# is lost, it connects again, and it is closed. Not for your own Mac: it answers the
# password window beforehand, for every program.
set -u
[ "${GITHUB_ACTIONS:-}" = true ] || { echo "Only for GitHub's Macs"; exit 1; }
DATA=~/Library/Application\ Support/ImmersionVPN APP="/Applications/Immersion VPN.app"
MARK=/var/run/immersionvpn.blocked FAILED=0
sudo security authorizationdb write system.privilege.admin allow
rm -rf "$APP" "$DATA"; mkdir -p "$DATA"
hdiutil attach -quiet -mountpoint /tmp/disk dist/*.dmg
cp -R "/tmp/disk/Immersion VPN.app" /Applications/
hdiutil detach -quiet /tmp/disk
echo '{"notice_accepted": true, "language": "en", "country": "JP", "connect_at_start": true,
       "keep_in_tray": false, "check_updates": false, "kill_switch": true}' > "$DATA/settings.json"
touch "$DATA/app.log"

seen() {  # Without showing the address: logs are public.
  local address; address=$(curl -4 -s -m 8 https://api.ipify.org)
  if [ -z "$address" ]; then echo none; elif [ "$address" = "$HOME_ADDRESS" ]; then echo home; else echo vpn; fi
}
check() {  # what, found, wanted
  if [ "$2" = "$3" ]; then echo "ok    $1"; else echo "FAIL  $1: $2"; FAILED=1; fi
}
connections() { grep -c "Initialization Sequence Completed" "$DATA/app.log"; }
wait_for() { for _ in $(seq 1 90); do [ "$(connections)" -ge "$1" ] && break; sleep 1; done; sleep 6; }

HOME_ADDRESS=$(curl -4 -s -m 8 https://api.ipify.org)
open "$APP"
wait_for 1
check "it connects by itself" "$(seen)" vpn
check "the kill switch is on" "$(ls $MARK)" $MARK
screencapture -x dist/screen-connected.png
sudo pkill -9 openvpn
LEAKED=no
for _ in $(seq 1 8); do [ "$(seen)" = home ] && LEAKED=yes; sleep 1; done
check "after a drop your own address never shows" $LEAKED no
wait_for 2
check "it connects again" "$(seen)" vpn
osascript -e 'tell application "Immersion VPN" to quit'
echo "      asked to quit, and the answer was $?"
sleep 3
check "quitting puts everything back" "$(seen)" home
check "nothing is left" "$(pgrep -f 'Immersion VPN.app|openvpn'; ls $MARK 2>/dev/null)" ""
[ $FAILED = 0 ] || grep -v "vpn: \|MANAGEMENT\|VERIFY" "$DATA/app.log" | cut -c1-200 | tail -40
exit $FAILED
