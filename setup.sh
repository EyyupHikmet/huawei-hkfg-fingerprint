#!/bin/sh
# Downloads, patches and builds the driver as you, then installs with sudo.
set -eu
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
URL=https://github.com/Metrohan/gxfp5130-linux.git
COMMIT=57da948bc32245d814b9fa5152676ba36a4d57c8
WORK="$HERE/.build/driver"
JOBS=$(nproc)

[ "$(id -u)" -ne 0 ] || { echo "Run without sudo. It asks when needed." >&2; exit 1; }
[ -e /sys/bus/acpi/devices/GXFP5130:00 ] || { echo "No GXFP5130 sensor found." >&2; exit 1; }
model=$(cat /sys/class/dmi/id/product_name)
if [ "$model" != HKFG-XX ] && [ "${1:-}" != --other-model ]; then
  echo "This is a $model. Only the HKFG-XX is tested here." >&2
  echo "See https://github.com/Metrohan/gxfp5130-linux for other models," >&2
  echo "or run ./setup.sh --other-model to continue at your own risk." >&2
  exit 1
fi
if command -v mokutil >/dev/null && mokutil --sb-state 2>/dev/null | grep -q 'SecureBoot enabled'; then
  echo "Note: Secure Boot is on. DKMS may ask you to enroll a signing key and reboot."
fi

packages="build-essential dkms git cmake meson ninja-build pkg-config linux-headers-$(uname -r)
  libmbedtls-dev libgusb-dev libpixman-1-dev libnss3-dev libgudev-1.0-dev libcairo2-dev
  libopencv-dev libglib2.0-dev libglib2.0-dev-bin libssl-dev doctest-dev
  fprintd libpam-fprintd python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 pkexec"
missing=
for p in $packages; do
  dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q 'install ok installed' || missing="$missing $p"
done
if [ -n "$missing" ]; then
  echo "Installing:$missing"
  # shellcheck disable=SC2086
  sudo apt-get install -y $missing
fi

rm -rf "$WORK"
mkdir -p "$HERE/.build"
git clone --quiet "$URL" "$WORK"
git -C "$WORK" -c advice.detachedHead=false checkout --quiet "$COMMIT"
for patch in "$HERE"/patches/*.patch; do
  git -C "$WORK" apply "$patch"
done

echo "Building. Full log: $HERE/.build/build.log"
if ! JOBS="$JOBS" "$WORK/scripts/build.sh" > "$HERE/.build/build.log" 2>&1; then
  tail -30 "$HERE/.build/build.log" >&2
  exit 1
fi

echo "Installing with sudo"
sudo "$HERE/libexec/install-root.sh" "$WORK"
