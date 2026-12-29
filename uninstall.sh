#!/bin/sh
# Removes the app and driver. Keeps the sensor key and enrolled fingerprints.
set -eu
[ "$(id -u)" -eq 0 ] || { echo "Run with sudo" >&2; exit 1; }
DEBIAN_FRONTEND=noninteractive pam-auth-update --disable fprintd
systemctl stop fprintd || true
rm -f /etc/systemd/system/fprintd.service.d/gxfp.conf
rm -rf /usr/local/lib/gxfp-fprint /usr/local/lib/hkfg-fingerprint
rm -f /usr/local/bin/hkfg-fingerprint
rm -f /usr/local/share/applications/io.github.EyyupHikmet.HkfgFingerprint.desktop
rm -f /usr/share/polkit-1/actions/io.github.EyyupHikmet.HkfgFingerprint.policy
systemctl daemon-reload
modprobe -r gxfp || true
dkms remove -m gxfp -v 0.1.0 --all || true
# After a failed rebuild, DKMS forgets the module it installed and leaves it.
rm -f /lib/modules/*/updates/dkms/gxfp.ko*
rm -rf /var/lib/dkms/gxfp
rm -rf /usr/src/gxfp-0.1.0 /usr/src/gxfp-0.1.0.old /usr/src/gxfp-0.1.0.discard
depmod -a
echo "Removed. The sensor key is still in /var/lib/fprintd/gxfp."
