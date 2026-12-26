# Features

The one list of everything the app can do, on every system. Windows, Linux and Mac are one program;
the others are only planned. [PLATFORMS.md](PLATFORMS.md) says how each is built.

**The rule:** a change that adds, changes or removes a feature also changes this list. On the systems
where it does not exist yet, it is marked *Planned* or *No* in the same change, so nothing is
forgotten and nobody has to compare apps by hand. `tests/test_docs.py` fails if a setting or a file of the
program is missing here, or if this list names one that no longer exists.

| Mark | Meaning |
| --- | --- |
| Yes | It is there |
| Planned | It belongs in that version's first release |
| Later | Wanted, but not for the first release |
| System | The system does this itself; the app only points to it |
| No | Left out on purpose |

Android gets the simple screen and little else. iPhone has no app; its column says what the *Use on
your phone* panel proposed in PLATFORMS.md would cover.

## The simple screen

| Feature | Settings | Windows | Mac | Linux | Android | iPhone |
| --- | --- | --- | --- | --- | --- | --- |
| Choose a country, get its three best servers | `country` | Yes | Yes | Yes | Planned | Planned |
| Start from what you want to watch | | Yes | Yes | Yes | Planned | Planned |
| "Choose for me": connect to the best by itself | | Yes | Yes | Yes | Planned | No |
| Judge servers only by the ticked services | `services` | Yes | Yes | Yes | Planned | Planned |
| Test as soon as a country is chosen | `test_on_start` | Yes | Yes | Yes | Planned | No |
| Connect again to the last server | `last_server` | Yes | Yes | Yes | Planned | No |
| Favourites | `favourites` | Yes | Yes | Yes | Planned | No |
| Connect when the app starts | `connect_at_start` | Yes | Yes | Yes | Later | No |
| Explain once who runs the servers | `notice_accepted` | Yes | Yes | Yes | Planned | Planned |

## While connected

| Feature | Settings | Windows | Mac | Linux | Android | iPhone |
| --- | --- | --- | --- | --- | --- | --- |
| Show the address and country that websites see | | Yes | Yes | Yes | Planned | No |
| Check the streaming services over the real connection | `check_after_connect` | Yes | Yes | Yes | Planned | No |
| Buttons that open the streaming services | | Yes | Yes | Yes | Planned | No |
| Time connected and data used | | Yes | Yes | Yes | Planned | No |
| Go on to the next best server when one is lost | `reconnect`, `fallback_attempts` | Yes | Yes | Yes | Planned | No |
| Give up on a server after a while | `connect_seconds` | Yes | Yes | Yes | Planned | No |
| Prevent leaks through IPv6 and name lookups | `leak_protection`, `dns` | Yes | Yes | Yes | Planned | No |
| Kill switch | `kill_switch` | Yes | Yes | Yes | System | No |
| Choose which apps use the VPN | `split_mode`, `split_apps` | Yes | No | Later | Later | No |
| Icon beside the clock; closing only hides the window | `keep_in_tray`, `tray_explained` | Yes | Yes | Yes | System | No |
| Start together with the computer | `start_with_system` | Yes | Yes | Yes | System | No |

## Testing servers

| Feature | Settings | Windows | Mac | Linux | Android | iPhone |
| --- | --- | --- | --- | --- | --- | --- |
| Log in to every server and time it, without redirecting traffic | `parallel_tests`, `test_seconds` | Yes | Yes | Yes | Planned | Planned |
| Real download speed | `test_speed`, `speed_test_count` | Yes | Yes | Yes | Planned | Planned |
| Ask full servers again | `full_retries` | Yes | Yes | Yes | Planned | Planned |
| Netflix, Disney+ and Prime Video | | Yes | Yes | Yes | Planned | Planned |
| Services of single countries | `extra_services`, `removed_services`, `test_local` | Yes | Yes | Yes | Later | Planned |

## Where servers come from

| Feature | Settings | Windows | Mac | Linux | Android | iPhone |
| --- | --- | --- | --- | --- | --- | --- |
| VPN Gate and its mirrors | `use_mirrors` | Yes | Yes | Yes | Planned | Planned |
| VPNBook and Riseup | `sources` | Yes | Yes | Yes | Later | Planned |
| Own OpenVPN profiles | | Yes | Yes | Yes | Later | Planned |
| Own WireGuard profiles | | Yes | Later | Yes | Later | Planned |
| A browser window through Tor | `use_tor` | Yes | Yes | Yes | No | No |

## The advanced view

| Feature | Settings | Windows | Mac | Linux | Android | iPhone |
| --- | --- | --- | --- | --- | --- | --- |
| Table of all servers, sorting, details | `advanced`, `hidden_columns` | Yes | Yes | Yes | No | No |
| Filters and search | `filters` | Yes | Yes | Yes | No | No |
| Hide servers | `hidden` | Yes | Yes | Yes | No | No |
| Save a server's profile for another program | | Yes | Yes | Yes | No | Planned |
| Connection log | | Yes | Yes | Yes | Later | No |

## The app itself

| Feature | Settings | Windows | Mac | Linux | Android | iPhone |
| --- | --- | --- | --- | --- | --- | --- |
| Nine languages | `language` | Yes | Yes | Yes | Planned | Planned |
| Light and dark | `theme` | Yes | Yes | Yes | Planned | Planned |
| Settings in a file, or a shared folder, without an account | `sync_folder`, `changed` | Yes | Yes | Yes | Later | No |
| New versions found and installed from inside the app | `check_updates` | Yes | Later | Yes | System | No |
| Install and update OpenVPN and WireGuard | `skipped_program` | Yes | No | System | No | No |
| Report a problem, without addresses and logins | | Yes | Yes | Yes | Planned | No |
| No administrator rights for the app itself | | Yes | Yes | Yes | System | No |

On Linux, only the portable version installs a new version by itself; the installed one opens the download page,
and so does the Mac version. OpenVPN is part of the Mac app, so there is nothing to install there.

## Where it is in the code

"Shared" files know nothing about the system they run on, or about windows on the screen. They are what
another version has in common with this one.

| Files | Shared | Purpose |
| --- | --- | --- |
| `servers.py`, `config.py`, `sources.py`, `web.py` | Yes | Lists of servers, and profiles made only of checked values |
| `tunnel.py`, `tester.py`, `netcheck.py` | Yes | Testing servers |
| `services.py`, `netflix.py` | Yes | What to ask each streaming service |
| `filters.py`, `countries.py`, `i18n.py` | Yes | Filtering, country names, translations |
| `storage.py`, `backup.py`, `problems.py` | Yes | Saved data, settings on several computers, reports |
| `engine.py`, `wireguard.py`, `programs.py` | Partly | Running and installing the real VPN programs |
| `helper.py`, `rights.py`, `killswitch.py`, `splittunnel.py`, `layers.py`, `routes.py`, `unix.py`, `system.py` | No | What each system does in its own way |
| `updates.py`, `tor.py` | Partly | New versions; the browser through Tor |
| `window.py`, `choosing.py`, `connecting.py`, `updating.py`, `background.py`, `tray.py` | Desktop | Deciding what happens when |
| `simple.py`, `advanced.py`, `dialogs.py`, `widgets.py`, `theme.py` | Desktop | What you see |
