#!/bin/bash
# Build the app for this kind of Mac, on a Mac with Apple's command line tools:
#   packaging/mac.sh openvpn    build/openvpn, which the app brings with it
#   packaging/mac.sh app        dist/ImmersionVPN-<version>-mac-<kind>.dmg
# A Mac has no OpenVPN of its own, and Homebrew's could be changed by any program of the user.
set -euo pipefail
cd "$(dirname "$0")/.."
export MACOSX_DEPLOYMENT_TARGET=12.0

# To update one, change its version and checksum together.
OPENVPN=2.7.10 OPENVPN_SUM=0584613ade97a5ab67bf3e7b99feaaf6a70d50f8a2600a66cc32ed2458d64d63
OPENSSL=3.5.10 OPENSSL_SUM=809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03

fetch() {  # address, checksum
  curl -fsSL -o "$(basename "$1")" "$1"
  echo "$2  $(basename "$1")" | shasum -a 256 -c -
  tar xzf "$(basename "$1")"
}

openvpn() {
  local here=$PWD work made cpus
  work=$(mktemp -d); made=$work/made; cpus=$(sysctl -n hw.ncpu)
  mkdir -p build
  cd "$work"
  fetch "https://github.com/openssl/openssl/releases/download/openssl-$OPENSSL/openssl-$OPENSSL.tar.gz" $OPENSSL_SUM
  fetch "https://github.com/OpenVPN/openvpn/releases/download/v$OPENVPN/openvpn-$OPENVPN.tar.gz" $OPENVPN_SUM
  (cd "openssl-$OPENSSL" && ./Configure "darwin64-$(uname -m)-cc" no-shared no-tests no-docs no-apps \
    --prefix="$made" --libdir=lib >/dev/null && make -j"$cpus" >/dev/null && make install_dev >/dev/null)
  (cd "openvpn-$OPENVPN" && ./configure --disable-lzo --disable-lz4 --disable-plugins \
    --disable-dependency-tracking OPENSSL_CFLAGS="-I$made/include" \
    OPENSSL_LIBS="-L$made/lib -lssl -lcrypto" >/dev/null && make -j"$cpus" >/dev/null)
  cp "openvpn-$OPENVPN/src/openvpn/openvpn" "$here/build/openvpn"
  { echo "OpenVPN $OPENVPN, unchanged. Source: https://github.com/OpenVPN/openvpn/releases/tag/v$OPENVPN"
    cat "openvpn-$OPENVPN/COPYING"
    printf '\n\nIt contains OpenSSL %s.\n\n' "$OPENSSL"
    cat "openssl-$OPENSSL/LICENSE.txt"; } > "$here/build/openvpn-license.txt"
  cd "$here"
  strip build/openvpn
  build/openvpn --version | head -1
  # Only what every Mac has: nothing of Homebrew.
  if otool -L build/openvpn | tail -n +2 | grep -v '/usr/lib/\|/System/'; then exit 1; fi
}

app() {
  local version kind disk
  version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' immersionvpn/__init__.py)
  kind=$([ "$(uname -m)" = arm64 ] && echo apple || echo intel)
  pyinstaller --noconfirm --log-level WARN packaging/immersionvpn.spec
  codesign --verify --deep --strict "dist/Immersion VPN.app"
  disk=$(mktemp -d)
  cp -R "dist/Immersion VPN.app" "$disk/"
  ln -s /Applications "$disk/Applications"
  cat > "$disk/If your Mac refuses to open it.txt" <<'TEXT'
Drag Immersion VPN into Applications, then open it from there.

Your Mac says that it cannot check the app, because Apple charges for that. To open it anyway:
1. Open the app once, and close the message.
2. Open System Settings, then Privacy & Security.
3. Scroll down to "Immersion VPN was blocked" and choose Open Anyway.
This is needed only once.
TEXT
  rm -f "dist/ImmersionVPN-$version-mac-$kind.dmg"
  hdiutil create -quiet -volname "Immersion VPN" -srcfolder "$disk" -format UDZO \
    "dist/ImmersionVPN-$version-mac-$kind.dmg"
}

"$1"
