# The systems

Windows and Linux are finished. The Mac version is written and new. Android is still a plan. This says how each is
made, and how all of them stay the same app. [FEATURES.md](FEATURES.md) is the list of what each one has.

## In short

- **Windows, Mac and Linux: one program**, in Python and Qt. Only what
  touches the system differs: starting the VPN, the kill switch, administrator rights. `unix.py` has
  that part for Linux and Mac.
- **Android: a small app of its own**, in Kotlin, with the simple screen only.
- **What must be the same is data, not code**: streaming services, translations, and examples of
  right answers that every version is tested against.
- **iPhone: no app.** A panel in the desktop app prepares servers for the phone.

## Why not one framework for everything

| | Python and Qt for desktop, Kotlin for Android | Flutter for the screens, Rust for the core |
| --- | --- | --- |
| Work before Mac and Linux exist | Small: the program already runs on the same toolkit there | Everything is written again, about 11,000 lines and 500 tests |
| Work for Android | A new, small app. Screens and testing are written a second time | Screens and core are shared; the VPN part is still Kotlin |
| Adding a feature later | Once for desktop, once more for Android if it belongs there | Once, plus the parts of each system |
| Risk | The two apps drift apart. The rules below are against that | Months without anything new for users, and old bugs come back |

The parts that differ most between systems are the ones no framework shares: every system has its own way
to redirect traffic, block leaks and ask for rights. Android's app is meant to be small. So sharing
the code saves less than it seems, and a rewrite costs everything at once.

This should be decided again if Android is to have the advanced view too, or if an iPhone app becomes
real. Then two phone apps would repeat each other, and Flutter with a shared core is the better choice.

Python on Android was considered as well. PyQt has no support for it. Its sibling PySide has a tool,
which cannot be used from Windows, and the app would be large and unlike other Android apps.

## How the versions stay the same

1. **One list of features.** FEATURES.md has a row for each feature and a column for each system. A change to
   a feature changes its row. A test compares the list with the program.
2. **One repository.** Everything stays here, so that one change can cover all versions, and one
   release has one version number for all of them.
3. **One folder of shared data**, to be made as the first step of the Android version:

   | In `shared/` | Today | Used for |
   | --- | --- | --- |
   | Translations | `languages/*.json` | Every text and country name. They are plain data already |
   | Services | `services.py`, `netflix.py` | Name, countries, address to ask, and how to read the answer |
   | Defaults | `storage.py` | Each setting with its default and limits |
   | Examples | in `tests/` | Input and right answer: server lists, profiles good and bad, answers of services |

4. **The same examples test every version.** If a service changes its website, its rule and an example are
   changed once, and the tests of each app show whether it understands them. The most important examples are the
   profiles that must be refused, because they protect the user.
5. **One weekly check** of the streaming services (`services.yml`) covers all versions, because they ask the
   same questions.
6. **The same words.** A feature has the same name on every system. A new text goes into the shared translations.

## What each system needs

| | Mac | Linux | Android |
| --- | --- | --- | --- |
| Making the connection | OpenVPN, inside the app. WireGuard later | OpenVPN and `wg-quick`, from the system's packages | OpenVPN 3 and WireGuard's library, inside the app |
| Rights | A helper; the password is asked once each time the app is started | A helper through polkit. The package allows it, so nobody is asked | The system asks once |
| Kill switch | `pf` | `nftables` | Built in: "Always-on VPN" and "Block connections without VPN" |
| Choosing apps | Not at first. It needs an extension that Apple has to approve | Possible with `cgroups` | Built in, and easy |
| Published as | `.dmg` | `.deb`, and one file for other systems | Google Play, and `.apk` on GitHub |
| Costs | Nothing, or 99 USD a year; see below | Nothing | 25 USD once, for Google Play |

**Mac:** the app is published without Apple's paid membership, so Apple has not checked ("notarized") it. Users
have to open *System Settings → Privacy & Security* once and choose *Open Anyway*. The membership would remove
that hurdle, allow a helper that is installed once instead of asking for the password, and cover an iPhone app.

**Linux:** a Flatpak was considered. Its apps are locked in and may not change the network, which is this app's
whole job, so a package it is.

**Android:** the best-known OpenVPN app for Android is under the GPL and is not meant as a building block;
using it would put the whole Android app under the GPL. OpenVPN 3 (Mozilla Public License 2.0) and WireGuard's library
(Apache 2.0) can be used in an MIT-licensed app. Google Play accepts VPN apps, but asks for a declaration, a
clear notice inside the app and a short video. Google is also introducing identity checks for developers whose
apps are installed from outside Google Play.

## The order

1. **Linux.** Done.
2. **Mac.** Written. GitHub's Macs build it and try a real connection; it still needs people who use it every day.
3. **Shared data.** Move services, defaults and examples into `shared/`, with the desktop app reading them.
4. **Android.** Simple screen, testing, OpenVPN, one tile to switch it on. Nothing else in its first version.

Each step is useful by itself, and none forces the next.

## iPhone, without an app

An iPhone can use these servers through apps that are in the App Store already. What is missing is knowing which
server is good at the moment, and that is what this program finds out. **Proposal: a panel *Use on your
phone*** in the advanced view. It tests as usual, and then offers three ways:

| Way | On the phone | Good for |
| --- | --- | --- |
| **Profiles in a shared folder.** The desktop app keeps the best three servers of the chosen country as `.ovpn` files in the folder it already uses for settings (iCloud Drive, Google Drive …) | Install OpenVPN Connect once; then add a profile from that folder | Most people: no typing, and always fresh servers |
| **A QR code** for WireGuard profiles of your own | Scan it with the WireGuard app | Proton VPN, URnetwork or your own server |
| **Text to type:** server, and `vpn` as user name, password and secret, as VPN Gate prescribes | *Settings → VPN → Add*, type L2TP. No app needed | Trying it once |

Limits to be honest about: the phone does not switch servers by itself when one disappears, and VPN Gate's list
does not say which servers accept L2TP, so the third way needs a check of its own first. An OpenVPN profile is too
long for a QR code. The same panel would help Android users until there is an app.

The first way is small: saving a profile and the shared folder both exist. It has to be tried on a real
iPhone before it is built.
