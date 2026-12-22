# Immersion VPN

See the internet as it looks in another country. Immersion VPN is a simple Windows app for the
free volunteer servers of the [VPN Gate](https://www.vpngate.net/) academic project.

1. **Choose a country.** Its servers are tested at once, which takes about 10 seconds.
2. **Pick one of the three best.** Each shows its measured speed and whether Netflix,
   Disney+ and Prime Video accept it.
3. Untick a service you do not need, and the servers are judged without it. *Settings → Streaming
   services* chooses which services are offered at all: add U-NEXT or BBC iPlayer, or take off
   any of the first three.
4. Or press **Choose for me**, and the app connects you to the best server by itself.

Afterwards it shows which address and country websites really see. It has light and dark looks and
starts in your computer's language if it can: English, Español, Français, Deutsch, Português
(Brasil), 日本語, 한국어, 简体中文 or 繁體中文. Change it in *Settings → General*.

## Before you use it

Volunteers run these servers. They can see which sites you visit, and many keep logs. Do not use
them for banking or anything private, and follow the law where you live. If the connection drops
for good, the app warns you and your normal connection comes back, unless you turn on the kill
switch in *Settings → Connection*: it then blocks the internet until you connect again or choose
*Unblock the internet*. Your home network stays reachable. It uses a Windows Firewall rule, and
checks that the rule really blocks; if your firewall is off or run by another program, it says so
and stays off.

When it starts, the app asks GitHub whether a newer version exists. If one does, a button at the top
installs it: the app downloads it, checks it against the SHA-256 that GitHub lists for it, closes,
updates itself and starts again. Turn the question off in *Settings → General*.

## Get it

| File | For |
| --- | --- |
| `ImmersionVPN-Setup-….exe` | Most people. Installs the app, and OpenVPN if you do not have it |
| `ImmersionVPN-Portable.exe` | Runs without installing. Keeps its data beside itself in `ImmersionVPN-Data` |

The actual connection is made by [OpenVPN](https://openvpn.net/community-downloads/), which has to
be installed on the computer. The portable version offers to install it if it is missing.

Windows asks for administrator rights, which it needs to change where your internet traffic goes.
The files are not signed, so Windows may also warn about an unknown publisher.

## Where the servers come from

VPN Gate's own list is always used. *Settings → Server sources* has the rest:

| Source | At first | Good to know |
| --- | --- | --- |
| VPN Gate's mirror sites | On | Each lists different servers. The app asks four mirrors of different owners once each, at most every 30 minutes, and leaves one that refuses alone for a day. Servers not signed by VPN Gate are left out |
| [VPNBook](https://www.vpnbook.com/) | Off | United States, Canada, United Kingdom, Germany, France. Its published login is filled in for you. Streaming services often recognise it |
| [Riseup](https://riseup.net/vpn) | Off | France, Netherlands, Canada, United States. A non-profit that lives from donations: please give something if you use it |
| [Tor](https://www.torproject.org/) | Off | **Only for browsing, not a VPN.** See below |
| Your own profiles | – | *More → Import VPN profiles* adds OpenVPN (`.ovpn`) and WireGuard (`.conf`) files from any VPN service you have an account with |

Imported profiles and their passwords are saved encrypted for your Windows user, so a portable
copy cannot take them to another computer. Connecting with a WireGuard profile needs
[WireGuard](https://www.wireguard.com/install/); testing it does not.

**Tor** adds a button that opens one separate Chrome, Edge or Brave window through Tor, in the chosen
country if Tor has a way out there. Every other window, app and game keeps your usual address. The
first use downloads the Tor Project's own program (about 25 MB), which is checked before it is run. It
is slow, and most streaming services refuse it. An ordinary browser can still be recognised by its
settings, so use [Tor Browser](https://www.torproject.org/download/) if you need strong anonymity.

Few countries have many Tor exits: of about 3,000, Germany had 385 and Japan 2 when this was
written, and Russia, which blocks Tor, none. The app counts them once Tor runs and says at once if
the chosen country has none. While the app has administrator rights, Tor runs from a folder only
administrators can change, and the browser is started through Windows Explorer, so that it never
gets administrator rights itself.

Psiphon and URnetwork work only with their own apps, so the settings just link to them.
This app is not affiliated with any of these services.

## Advanced view

Shows every server with its ping, real speed, streaming services, address, users and more.

- Filter by several countries and several services at once: servers must work with all of the
  ticked services, or with at least one. *More filters* has speed, ping, users, uptime, tests
  passed, protocol, status, source, favourites and whether websites see the listed country. Filters are
  remembered. Sort by any column.
- In the search box every word must match, and `-word` leaves out what contains it: `ocn -udp`.
- Right-click a server to mark it as a favourite, hide it, copy its address or save its profile.
  Right-click the column titles to choose columns. Each service offered in the settings has a
  column. The star, country and server name stay in place while the table scrolls sideways.
- Test only the servers you selected, or everything that is shown. Services you filter by are
  tested too. Hold the pointer over a "–" to see why there is no value.
- *Settings* has the services to check, the number of simultaneous tests, time limits, DNS servers, leak protection,
  reconnecting and more.

| Status | Meaning |
| --- | --- |
| Works | The server let the app in and carried traffic |
| Server full | It is running, but every place is taken. It turned the app away several times, so nothing could be tested through it. Places often free up: try again later |
| No traffic | It answered, but nothing came through. Common in Russia, where networks seem to silence VPNs |
| Offline | It did not answer |
| Login refused | The user name or password of one of your own profiles is wrong |

Servers that did not work are hidden at first. A button below the list says how many, and shows them.

Only the most promising servers have a speed, because timing every one would take minutes and
slow the others down. *Test selected* times the servers you select, and *Settings → Testing* sets
how many are timed otherwise.

## How servers are tested

The app logs in to every server at the same time with a small OpenVPN client of its own, opens web
pages from there, and times a download through the best ones. Your own internet connection is not
redirected, so you stay online. VPN Gate also publishes speeds, but they say little about what you
will get, so they are not used.

## Streaming services

The main screen tests the services ticked there: **Netflix, Disney+ and Prime Video** at first.
Servers that work with more of them come first. *Settings → Streaming services* decides which
services are offered on the main screen and have a column in the advanced view; any of them can be
taken off, and these, which exist only in some countries, added. A newly added one is ticked if
the chosen country has it. The advanced view also tests every service of a server's own country:

| Country | Services |
| --- | --- |
| Australia | 7plus, 9Now, ABC iview, Network 10, SBS On Demand |
| Canada | CBC Gem, ICI Télé |
| France | Canal+, France.tv, Molotov, TF1+ |
| Germany | Sky, ZDF |
| Hong Kong | ViuTV |
| India | SonyLIV, ZEE5 |
| Italy | RaiPlay |
| Japan | ABEMA, d Anime Store, DMM TV, FOD, Lemino, radiko, TELASA, TVer, U-NEXT |
| Russia | Amediateka, Channel One, ivi, Wink |
| South Korea | KBS, MBC, SBS, TVING, Watcha |
| Spain | RTVE Play |
| Taiwan | 4GTV, Hami Video, KKTV |
| Thailand | Monomax |
| United Kingdom | BBC iPlayer, ITVX |
| United States | Fubo, NBC, Paramount+, Peacock, Pluto TV, The CW |
| Vietnam | Galaxy Play, VieON |
| France, Germany | ARTE |
| Hong Kong, Indonesia, Malaysia, Philippines, Singapore, Thailand | Viu |
| Several countries | DAZN |
| Several countries | Rakuten TV |

Most of these were seen to give the right answer both inside and outside their country. For ITVX,
Canal+, Molotov, Sky, Rakuten TV, RaiPlay, RTVE Play, 4GTV, Hami Video, KKTV, SonyLIV, ZEE5 and
Viu, only the refusal has been seen, because no suitable server was available.

| Result | Meaning |
| --- | --- |
| Likely works | The service accepts the server, in the right country |
| Right country | The service sees the right country, but does not say yet if it accepts a VPN |
| Wrong country | The service sees a different country from the one listed |
| Country unknown | The service answered, but did not say which country it sees |
| Originals only | Netflix has recognised the VPN and offers only its own titles |
| Blocked | The service has recognised the VPN and refuses it |
| Test failed | There was no clear answer. The service may still work |

Prime Video never gets further than *Right country*: it checks for VPNs only when a video starts.

You never need to enter a password. The app asks each service one small question that its own
website or player asks too. This is unofficial. It cannot promise that a video will play, and a
check may stop working when a service changes its website.

## Problems

- **Could not connect:** try another server. They come and go all day, and many are full.
- **Connected, but no internet:** try another server, or turn off *Prevent location leaks* in
  *Settings → Connection*. With it off, websites may be able to see your real location.
- **Testing slows your internet down:** lower *Servers to test at once* in *Settings → Testing*.
- **Anything else:** see *More → Connection log* and *More → Open data folder*.

## For developers

Needs Python 3.11 or newer. One test also uses OpenVPN, if it is installed. `OPENVPN_BIN` and
`WIREGUARD_BIN` choose other programs while developing; the built app ignores them, because it
runs those programs as administrator.

```
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
python -m immersionvpn
python -m pytest
pyinstaller --noconfirm packaging/immersionvpn.spec    # dist\ImmersionVPN and the portable .exe
iscc packaging\installer.iss                           # Inno Setup; the installer
```

| File | Purpose |
| --- | --- |
| `servers.py`, `config.py` | Download the list; rebuild each profile from checked values only |
| `sources.py` | VPN Gate's mirrors, VPNBook, Riseup and imported profiles |
| `tor.py` | The browser window that goes through Tor |
| `tunnel.py` | The small OpenVPN client used for testing |
| `wireguard.py` | The same for WireGuard, and running the real program |
| `tester.py`, `netcheck.py` | Test servers and rank them |
| `services.py`, `netflix.py` | What to ask each streaming service, and how to read its answer |
| `engine.py`, `openvpn_setup.py` | Run OpenVPN; install it |
| `killswitch.py` | The firewall rule that blocks the internet outside the VPN |
| `updates.py` | Whether a newer version has been published |
| `window.py` | Decides what happens when |
| `simple.py`, `advanced.py`, `dialogs.py`, `widgets.py`, `theme.py` | What you see |
| `filters.py` | Which servers the advanced view shows |
| `i18n.py`, `countries.py`, `languages/` | Translations and country names, one file per language |
| `storage.py`, `system.py`, `web.py` | Saved data, administrator rights, web requests |

## License

[MIT](LICENSE). Immersion VPN is not affiliated with VPN Gate, OpenVPN, WireGuard, the Tor
Project or any streaming service. OpenVPN, WireGuard and Tor are downloaded from their makers and
keep their own licenses.
