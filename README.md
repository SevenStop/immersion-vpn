# Immersion VPN

See the internet as it looks in another country. Immersion VPN is a free and simple app
for Windows, Linux and Mac that uses the volunteer servers of the [VPN Gate](https://www.vpngate.net/) academic project. There is
no account, nothing to pay, and no advertising.

<p align="center">
  <img src="docs/images/simple.png" width="49%" alt="The main screen: choose a country, and the three best servers are offered with their speed and the streaming services they work with">
  <img src="docs/images/connected.png" width="49%" alt="Connected: the country and address websites see, time and data used, and buttons that open the streaming services">
</p>

1. **Choose a country**, or **what you want to watch**: pick BBC iPlayer, and you get servers in the
   United Kingdom that it accepts. Servers are tested at once, which takes about 10 seconds.
2. **Pick one of the three best.** Each shows its measured speed and whether Netflix,
   Disney+ and Prime Video accept it. Untick what you do not need.
3. Or press **Choose for me**, and the app connects you to the best server by itself.

Once connected, it shows which address and country websites really see, how long you have been
connected and how much data you used, and has a button that opens each streaming service. If a
server goes away, the app moves on to the next best one. The star beside a server keeps it as a
favourite, one click away on the main screen, together with the last one you used.

Closing the window while connected leaves the app running beside the clock; right-click its icon to
connect, disconnect or quit. It has light and dark looks and starts in your computer's language if
it can: English, Español, Français, Deutsch, Português (Brasil), 日本語, 한국어, 简体中文 or
繁體中文.

## Before you use it

Volunteers run these servers. They can see which sites you visit, and many keep logs. Do not use
them for banking or anything private, and follow the law where you live. If the connection drops
for good, the app warns you and your normal connection comes back, unless you turn on the kill
switch in *Settings → Connection*: it then blocks the internet until you connect again or choose
*Unblock the internet*. Your home network stays reachable. It uses the firewall of your
system, and checks that it really blocks; if your firewall is off or run by another program, it says so
and stays off. Restarting the computer always unblocks the internet.

When it starts, the app asks GitHub whether a newer version exists. If one does, a button at the top
installs it: the app downloads it, checks it against the SHA-256 that GitHub lists for it, closes,
updates itself and starts again. On a Mac, and for the Linux package, it opens the download page
instead. Turn the question off in *Settings → General*.

## Get it

| File | For |
| --- | --- |
| `ImmersionVPN-Setup-….exe` | **Windows**, most people. Installs the app, and OpenVPN if you do not have it |
| `ImmersionVPN-Portable-….exe` | **Windows**, without installing. Keeps its data beside itself in `ImmersionVPN-Data` |
| `ImmersionVPN-…-mac-apple.dmg` | **Mac** with an Apple chip (M1 or newer), macOS 12 or newer |
| `ImmersionVPN-…-mac-intel.dmg` | **Mac** with an Intel processor, macOS 12 or newer |
| `ImmersionVPN-…-linux-amd64.deb` | **Ubuntu 22.04, Debian 12, Linux Mint 21** or newer. Brings OpenVPN along |
| `ImmersionVPN-Portable-…-linux-amd64.tar.gz` | **Other Linux systems.** Unpack it and start `ImmersionVPN-Portable`. Keeps its data beside itself |

The actual connection is made by [OpenVPN](https://openvpn.net/community-downloads/). It is part of the
Mac app. On Windows and Linux it has to be installed, and the portable versions offer to do that if it
is missing.

Changing where your internet traffic goes needs administrator rights. The app itself never has them:
a small helper does only that part. With the installed app, Windows asks once, during setup, and Linux only
when you install the package. A Mac and the portable versions ask when you first connect after starting the app.

The files are not signed, so your computer may warn you:

- **Windows** may say that the publisher is unknown. Choose *More info*, then *Run anyway*.
- **Mac:** drag the app into *Applications* and open it. Your Mac refuses, because it could not check the app.
  Close the message, open *System Settings → Privacy & Security*, scroll down and choose *Open Anyway*.
  This is needed once for each new version.

The Mac version is new, and has only been tried on GitHub's Macs so far. It cannot connect with WireGuard
profiles, and choosing which apps use the VPN is for Windows only.

## Choose which apps use the VPN

Windows only. An option for advanced users, in *Settings → Apps*. Either everything uses the VPN except the apps
you list, or only those apps do: watch in one browser, for example, while games and downloads
keep your normal connection. It needs a driver, which is installed when you turn this on, or by the
installer if you tick it there. It is the
[open-source driver of Mullvad VPN](https://github.com/mullvad/win-split-tunnel), signed by them; this app is
not affiliated with Mullvad. If Mullvad's own app is installed, this option cannot be used. If the
connection drops and the kill switch blocks the internet, apps that go around the VPN stay online, but may not find
new websites until you are connected again.

## Your settings on several computers

*Settings → Data* keeps your settings and favourites the same on all your computers, without an
account: choose a folder that Google Drive, OneDrive, Dropbox or a similar program already
synchronises. The app stores one small file there, and the newest change wins. To move them by hand,
use *More → Save settings to a file*. Imported VPN profiles contain keys and passwords, so they are left out
unless you set a password, which encrypts them.

## Where the servers come from

VPN Gate's own list is always used. *Settings → Server sources* has the rest:

| Source | At first | Good to know |
| --- | --- | --- |
| VPN Gate's mirror sites | On | Each lists different servers. The app asks four mirrors of different owners once each, at most every 30 minutes, and leaves one that refuses alone for a day. Servers not signed by VPN Gate are left out |
| [VPNBook](https://www.vpnbook.com/) | Off | United States, Canada, United Kingdom, Germany, France. Its published login is filled in for you. Streaming services often recognise it |
| [Riseup](https://riseup.net/vpn) | Off | France, Netherlands, Canada, United States. A non-profit that lives from donations: please give something if you use it |
| [Tor](https://www.torproject.org/) | Off | **Only for browsing, not a VPN.** See below |
| Your own profiles | – | *More → Import VPN profiles* adds OpenVPN (`.ovpn`) and WireGuard (`.conf`) files from any VPN service you have an account with |

On Windows, imported profiles and their passwords are saved encrypted for your user, so a portable copy cannot
take them to another computer. On Linux and Mac they are in a folder that only your user can open.
Connecting with a WireGuard profile needs [WireGuard](https://www.wireguard.com/install/) (on Linux,
the package `wireguard-tools`); testing it does not.

**Tor** adds a button that opens one separate Chrome, Edge or Brave window through Tor, in the chosen
country if Tor has a way out there. Every other window, app and game keeps your usual address. The
first use downloads the Tor Project's own program (about 25 MB), which is checked before it is run. It
is slow, and most streaming services refuse it. An ordinary browser can still be recognised by its
settings, so use [Tor Browser](https://www.torproject.org/download/) if you need strong anonymity.

Few countries have many Tor exits: of about 3,000, Germany had 385 and Japan 2 when this was
written, and Russia, which blocks Tor, none. The app counts them once Tor runs and says at once if
the chosen country has none.

**With a free account elsewhere**, more servers can be added as your own profiles: Proton VPN and
URnetwork both let you download a WireGuard file, and the settings link to the right pages. Psiphon
works only with its own app.
This app is not affiliated with any of these services.

## Advanced view

![The advanced view: a table of all servers with status, ping, speed and streaming services](docs/images/advanced.png)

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
| Taiwan | Hami Video, KKTV |
| Thailand | Monomax |
| United Kingdom | BBC iPlayer, ITVX |
| United States | Fubo, NBC, Paramount+, Peacock, Pluto TV, The CW |
| Vietnam | Galaxy Play, VieON |
| France, Germany | ARTE |
| Hong Kong, Indonesia, Malaysia, Philippines, Singapore, Thailand | Viu |
| Several countries | DAZN |
| Several countries | Rakuten TV |

Most of these were seen to give the right answer both inside and outside their country. For ITVX,
Canal+, Molotov, Sky, Rakuten TV, RaiPlay, RTVE Play, Hami Video, KKTV, SonyLIV, ZEE5 and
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
- **No internet after the app ended unexpectedly:** start it again and choose *Unblock the internet*,
  or restart the computer.
- **Anything else:** *More → Report a problem* opens a form on GitHub with the technical details filled
  in. Addresses, names and logins are taken out, and you see everything before you send it.

## For developers

Needs Python 3.11 or newer. One test also uses OpenVPN, if it is installed. `OPENVPN_BIN` and
`WIREGUARD_BIN` choose other programs while developing; the built app ignores them, because it
runs those programs as administrator.

```
python -m venv .venv
.venv\Scripts\activate        # Linux and Mac: source .venv/bin/activate
pip install -e ".[dev]"
python -m immersionvpn
python -m pytest
```

| To build for | Run |
| --- | --- |
| Windows | `pyinstaller --noconfirm packaging/immersionvpn.spec`, then `iscc packaging\installer.iss` ([Inno Setup](https://jrsoftware.org/isinfo.php)) |
| Linux | `pyinstaller --noconfirm packaging/immersionvpn.spec`, then `python packaging/linux.py`. Build on the oldest system it should run on |
| Mac | `packaging/mac.sh openvpn` once, then `packaging/mac.sh app` |

GitHub builds all of them for every change, and publishes them for a tag such as `v0.10.0`.

| File | Purpose |
| --- | --- |
| `servers.py`, `config.py` | Download the list; rebuild each profile from checked values only |
| `sources.py` | VPN Gate's mirrors, VPNBook, Riseup and imported profiles |
| `tor.py` | The browser window that goes through Tor |
| `tunnel.py` | The small OpenVPN client used for testing |
| `wireguard.py` | The same for WireGuard, and running the real program |
| `tester.py`, `netcheck.py` | Test servers and rank them |
| `services.py`, `netflix.py` | What to ask each streaming service, and how to read its answer |
| `engine.py`, `programs.py` | Run OpenVPN; install and update the programs that connect |
| `helper.py`, `rights.py` | The part with administrator rights, and how the app asks it for something |
| `killswitch.py` | The firewall rule that blocks the internet outside the VPN |
| `splittunnel.py` | Choosing which apps use the VPN |
| `layers.py` | The kill switch while chosen apps go around the VPN |
| `routes.py` | Removing what a crashed OpenVPN left behind on Windows |
| `unix.py` | How Linux and Mac do what needs administrator rights |
| `updates.py`, `updating.py` | Finding and installing a newer version |
| `window.py` with `choosing.py`, `connecting.py`, `background.py` | Decides what happens when |
| `tray.py` | The icon beside the clock, and starting with the computer |
| `backup.py` | Settings in a file or a shared folder |
| `problems.py` | Reports of unexpected errors |
| `simple.py`, `advanced.py`, `dialogs.py`, `widgets.py`, `theme.py` | What you see |
| `filters.py` | Which servers the advanced view shows |
| `i18n.py`, `countries.py`, `languages/` | Translations and country names, one file per language |
| `storage.py`, `system.py`, `web.py` | Saved data, administrator rights, web requests |

[docs/FEATURES.md](docs/FEATURES.md) lists every feature and where it exists, and
[docs/PLATFORMS.md](docs/PLATFORMS.md) says how each system is supported and what is planned. A feature is added to that list
in the same change; a test checks it.

`tools/check_services.py` asks every streaming service from where it runs, and GitHub does that every
Monday, because the services change their websites without notice.
`tools/check_connecting.py` makes a real connection on Linux or Mac, and tries the kill switch.
`tools/check_mac.sh` does the same with the built Mac app, on GitHub only. `tools/winget.py <version>` writes the
files for [winget](https://github.com/microsoft/winget-pkgs) from a published release.

## License

[MIT](LICENSE). Immersion VPN is not affiliated with VPN Gate, OpenVPN, WireGuard, the Tor
Project, Mullvad or any streaming service. OpenVPN, WireGuard, Tor and Mullvad's driver are downloaded
from their makers and keep their own licenses. The Mac app contains an unchanged OpenVPN (GPL version 2) and
OpenSSL (Apache License 2.0), with their licenses and where to get the source.
