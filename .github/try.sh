# The built app, as a user has it, on GitHub's Mac. Only the password window is answered beforehand.
sudo security authorizationdb write system.privilege.admin allow
D=~/Library/Application\ Support/ImmersionVPN; mkdir -p "$D"
echo '{"notice_accepted": true, "language": "en", "country": "JP", "connect_at_start": true, "keep_in_tray": false, "check_updates": false, "kill_switch": true}' > "$D/settings.json"
rm -rf "/Applications/Immersion VPN.app"; hdiutil attach -quiet -mountpoint /tmp/disk dist/*.dmg; cp -R "/tmp/disk/Immersion VPN.app" /Applications/
HOMEIP=$(curl -4 -s -m 8 https://api.ipify.org)
see() { A=$(curl -4 -s -m 6 https://api.ipify.org); [ -z "$A" ] && echo none || { [ "$A" = "$HOMEIP" ] && echo home || echo vpn; }; }
count() { grep -c "Initialization Sequence Completed" "$D/app.log"; }
open "/Applications/Immersion VPN.app"; T=$SECONDS
for i in $(seq 1 90); do [ "$(count)" -ge 1 ] && break; sleep 1; done; sleep 6
echo "== $((SECONDS-T)) s, connected $(count) times, seen as $(see), mark $(ls /var/run/immersionvpn.blocked)"; screencapture -x screen1.png
ps -axo user,args | grep -i "immersion\|openvpn" | grep -v grep | cut -c1-150
sudo pfctl -a com.apple/immersionvpn -s rules; sudo pfctl -s rules; sudo pfctl -s info | head -2; scutil --dns | head -12
sudo pkill -9 openvpn; sleep 1; echo "== after a drop: $(see)"
for i in $(seq 1 60); do [ "$(count)" -ge 2 ] && break; sleep 1; done; sleep 5; echo "== connected $(count) times, seen as $(see)"; screencapture -x screen2.png
osascript -e 'tell application "Immersion VPN" to quit' || pkill -TERM -f "Immersion VPN.app"; sleep 8
echo "== after quitting: $(see); left: $(ls /var/run/immersionvpn.blocked) $(pgrep -lf 'openvpn|Immersion VPN')"; scutil --dns | head -8
grep -v "vpn: \|MANAGEMENT\|VERIFY" "$D/app.log" | cut -c1-200 | tail -60; sudo tail -20 /var/log/ImmersionVPN-helper.log
