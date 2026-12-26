"""Write the files that Windows' package manager needs, for a version published on GitHub.

    python tools/winget.py 0.10.0 dist/winget
    winget validate dist/winget

Then offer them to https://github.com/microsoft/winget-pkgs, in the folder
manifests/s/SevenStop/ImmersionVPN/0.10.0. Once accepted: winget install SevenStop.ImmersionVPN
"""
from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

NAME, REPO, SCHEMA = "SevenStop.ImmersionVPN", "SevenStop/immersion-vpn", "1.9.0"
HEAD = "# yaml-language-server: $schema=https://aka.ms/winget-manifest.{kind}.{schema}.schema.json\n\n" \
       "PackageIdentifier: {name}\nPackageVersion: {version}\n"
FILES = {
    "": ("version", "DefaultLocale: en-US\n"),
    ".installer": ("installer", """\
InstallerType: inno
Scope: machine
MinimumOSVersion: 10.0.0.0
InstallModes:
- interactive
- silent
- silentWithProgress
UpgradeBehavior: install
ElevationRequirement: elevatesSelf
ProductCode: '{{6E0C5B0E-9C0B-4B0E-8B57-2C1D7B5C2A41}}_is1'
Installers:
- Architecture: x64
  InstallerUrl: {url}
  InstallerSha256: {sha}
"""),
    ".locale.en-US": ("defaultLocale", """\
PackageLocale: en-US
Publisher: SevenStop
PublisherUrl: https://github.com/SevenStop
PublisherSupportUrl: https://github.com/{repo}/issues
PackageName: Immersion VPN
PackageUrl: https://github.com/{repo}
License: MIT
LicenseUrl: https://github.com/{repo}/blob/main/LICENSE
ShortDescription: See the internet as it looks in another country, with the free volunteer servers of VPN Gate.
Tags:
- openvpn
- streaming
- vpn
- vpngate
- wireguard
ReleaseNotesUrl: https://github.com/{repo}/releases/tag/v{version}
"""),
}


def main() -> None:
    version, folder = sys.argv[1], Path(sys.argv[2])
    with urllib.request.urlopen(
            f"https://api.github.com/repos/{REPO}/releases/tags/v{version}", timeout=20) as page:
        release = json.load(page)
    setup = next(a for a in release["assets"] if a["name"] == f"ImmersionVPN-Setup-{version}.exe")
    folder.mkdir(parents=True, exist_ok=True)
    values = dict(name=NAME, version=version, repo=REPO, schema=SCHEMA,
                  url=setup["browser_download_url"],
                  sha=setup["digest"].removeprefix("sha256:").upper())
    for part, (kind, body) in FILES.items():
        text = (HEAD + body + "ManifestType: {kind}\nManifestVersion: {schema}\n").format(
            kind=kind, **values)
        (folder / f"{NAME}{part}.yaml").write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
