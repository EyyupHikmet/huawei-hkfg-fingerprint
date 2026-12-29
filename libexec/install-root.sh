#!/bin/sh
# Root half of setup.sh. Installs the built driver and the app.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run through setup.sh" >&2; exit 1; }
HERE=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
DRIVER=${1:?driver build folder missing}
SRC=/usr/src/gxfp-0.1.0
LIB=/usr/local/lib/gxfp-fprint
APP=/usr/local/lib/hkfg-fingerprint
loaded=
[ ! -e /sys/module/gxfp ] || loaded=1

# Kernel driver, rebuilt by DKMS for new kernels. The installed one is only
# replaced after the new one builds.
built=
restore() {
  code=$?
  if [ -d "$SRC.old" ]; then
    rm -rf "$SRC" && mv "$SRC.old" "$SRC"
  fi
  if [ -n "$built" ]; then
    echo "The driver was built but couldn't be installed. Run ./setup.sh again." >&2
  elif modinfo -n gxfp >/dev/null 2>&1; then
    echo "The driver didn't build. The one already installed was kept." >&2
  else
    echo "The driver didn't build." >&2
  fi
  exit "$code"
}
trap restore EXIT
trap 'exit 130' HUP INT TERM
rm -rf "$SRC.discard"
# If $SRC.old is already there, a run was interrupted: it holds the good source.
if [ -d "$SRC.old" ]; then
  rm -rf "$SRC"
elif [ -d "$SRC" ]; then
  mv "$SRC" "$SRC.old"
fi
install -d "$SRC"
cp -r "$DRIVER/kernel/." "$SRC/"
chown -R root:root "$SRC"
make -C "$SRC" clean >/dev/null 2>&1 || true
registered=$(dkms status -m gxfp -v 0.1.0)
[ -n "$registered" ] || dkms add -m gxfp -v 0.1.0
dkms build -m gxfp -v 0.1.0 --force
built=1
# From here the exit status alone decides: a signal must not restore old source.
trap '' HUP INT TERM
dkms install -m gxfp -v 0.1.0 --force
trap - EXIT
# Renamed first, so a partly deleted folder is never taken for the good copy.
if [ -d "$SRC.old" ]; then
  mv "$SRC.old" "$SRC.discard"
  rm -rf "$SRC.discard"
fi
trap - HUP INT TERM
depmod -a

# Patched library, used by fprintd only. Ubuntu's libfprint is untouched.
install -d "$LIB"
install -m 0644 "$DRIVER/build/libfprint/libfprint/libfprint-2.so.2.0.0" "$LIB/libfprint-2.so.2"
install -d /etc/systemd/system/fprintd.service.d
cat > /etc/systemd/system/fprintd.service.d/gxfp.conf <<CONF
[Service]
DeviceAllow=/dev/gxfp rw
Environment=LD_LIBRARY_PATH=$LIB
CONF

# The app
rm -rf "$APP"
install -d "$APP/hkfg_fingerprint" "$APP/libexec"
install -m 0644 "$HERE"/hkfg_fingerprint/*.py "$APP/hkfg_fingerprint/"
install -m 0755 "$HERE/libexec/helper" "$APP/libexec/helper"
install -m 0755 "$DRIVER/build/userspace/gxfp_psk_tool" "$APP/libexec/gxfp_psk_tool"
install -d /usr/local/bin
install -m 0755 "$HERE/data/hkfg-fingerprint" /usr/local/bin/hkfg-fingerprint
install -d /usr/local/share/applications
install -m 0644 "$HERE/data/io.github.EyyupHikmet.HkfgFingerprint.desktop" /usr/local/share/applications/
install -m 0644 "$HERE/data/io.github.EyyupHikmet.HkfgFingerprint.policy" /usr/share/polkit-1/actions/

systemctl daemon-reload
modprobe gxfp
systemctl restart fprintd || true
echo "Installed."
[ -e /var/lib/fprintd/gxfp/psk_raw32.bin ] || cat <<'MSG'

The sensor has no key on this PC yet, so scanning won't work.
Read "The sensor key" in README.md, then run ./provision-key.sh
MSG
# The old driver stays in memory: modprobe doesn't replace a loaded one.
[ -z "$loaded" ] || echo "Restart the PC to use the updated driver."
