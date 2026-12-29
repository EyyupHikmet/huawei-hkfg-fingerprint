#!/bin/sh
# Creates a sensor key, saves it, then writes it to the sensor. PERMANENT.
set -eu
umask 077
TOOL=/usr/local/lib/hkfg-fingerprint/libexec/gxfp_psk_tool
DEST=/var/lib/fprintd/gxfp/psk_raw32.bin
SAVE="$HOME/gxfp-key-backup"

[ "$(id -u)" -ne 0 ] || { echo "Run without sudo. It asks when needed." >&2; exit 1; }
[ -x "$TOOL" ] || { echo "Run ./setup.sh first." >&2; exit 1; }
[ -c /dev/gxfp ] || { echo "/dev/gxfp is missing, the driver isn't loaded." >&2; exit 1; }
if sudo test -e "$DEST"; then
  echo "This PC already has a sensor key. Nothing to do." >&2; exit 1
fi
if [ -e "$SAVE/linux-psk.bin" ]; then
  echo "Found a saved key in $SAVE." >&2
  echo "If it's the one on the sensor, install it instead of writing a new one:" >&2
  echo "  sudo install -D -m 0600 $SAVE/linux-psk.bin $DEST && sudo systemctl restart fprintd" >&2
  exit 1
fi

cat <<'MSG'
This PERMANENTLY replaces the key stored on the fingerprint sensor.
- Windows' current key stops working. If you dual-boot, stop here and import
  the Windows key instead (see the README).
- On another laptop with this firmware, the sensor stopped detecting fingers
  until Windows set a new key.
MSG
printf 'Type REPLACE to continue: '
read -r answer
[ "$answer" = REPLACE ] || { echo "Nothing was changed."; exit 1; }

mkdir -p "$SAVE"
"$TOOL" --build-bb010002 "$SAVE/linux-blob.bin" --out-psk-raw32 "$SAVE/linux-psk.bin"
[ "$(stat -c %s "$SAVE/linux-psk.bin")" = 32 ] || { echo "Bad key, stopping." >&2; exit 1; }
sync
sudo systemctl stop fprintd
sudo "$TOOL" --upload-bb010002 "$SAVE/linux-blob.bin"
sudo install -d -m 0700 /var/lib/fprintd/gxfp
sudo install -m 0600 "$SAVE/linux-psk.bin" "$DEST"
sudo systemctl start fprintd
echo "Done. Keep $SAVE private and don't delete linux-psk.bin."
echo "Next: hkfg-fingerprint enroll"
