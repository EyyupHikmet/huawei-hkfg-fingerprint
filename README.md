# Huawei HKFG-XX fingerprint reader on Ubuntu

[![Tests](https://github.com/EyyupHikmet/huawei-hkfg-fingerprint/actions/workflows/test.yml/badge.svg)](https://github.com/EyyupHikmet/huawei-hkfg-fingerprint/actions/workflows/test.yml)

Gets the fingerprint reader of the **Huawei HKFG-XX** working on Ubuntu, with a
small app to manage it. Out of the box, Ubuntu says "No devices available"
because it has no driver for this laptop's Goodix GXFP5130 sensor.

![The app, showing one enrolled finger and a healthy driver](docs/screenshot.png)

The driver itself is the work of
[Metrohan/gxfp5130-linux](https://github.com/Metrohan/gxfp5130-linux) and
[Void755](https://github.com/Void755). This repository adds setup for this
laptop, the app, and one small patch. It is not affiliated with Huawei or Goodix.

## Tested on

| | |
|---|---|
| Laptop | Huawei HKFG-XX (M1010, board HKFG-XX-PCB, SKU C170), BIOS 1.13 |
| Sensor | `GXFP5130:00`, firmware `GF_GCC_EC_20055` |
| System | Ubuntu 26.04.1, kernel 7.0.0-48-generic, Secure Boot off |
| Driver | `gxfp5130-linux` at `57da948` |

This is one laptop. On it, enrolling worked first time, the enrolled finger
matched 2 of 3 tries, and 6 of 6 tries with other fingers were rejected.

For other models, start with the driver project's
[compatibility table](https://github.com/Metrohan/gxfp5130-linux#supported-hardware).

## Before you start

- **It's experimental.** The matching hasn't been independently evaluated.
  Treat it as a convenience and keep a strong password.
- **Setting up the sensor key is permanent.** See [The sensor key](#the-sensor-key).
- It installs a third-party kernel module. Ubuntu's own `libfprint` isn't
  replaced: a patched copy is used only by the fingerprint service.

## Install

```sh
git clone https://github.com/EyyupHikmet/huawei-hkfg-fingerprint.git
cd huawei-hkfg-fingerprint
./setup.sh           # builds the driver, then installs with sudo
./provision-key.sh   # first time only, read the next section first
```

Then open **HKFG Fingerprint** from the app menu.

To update later, run this in the same folder, and restart the PC if it asks:

```sh
git pull
./setup.sh
```

Updating keeps your fingerprints and the sensor key. Don't run
`provision-key.sh` again.

## The sensor key

The sensor and the PC share a secret key. `provision-key.sh` creates one, saves
it in `~/gxfp-key-backup`, and writes it to the sensor.

- The old key can't be read back in a restorable form, so this can't be undone
  from Linux.
- **If you dual-boot Windows, don't run it.** Import the Windows key instead,
  as described [below](#using-the-windows-key).
- On [a MateBook D16 with the same firmware](https://github.com/Metrohan/gxfp5130-linux/issues/17),
  a key made on Linux left the sensor unable to detect fingers until Windows set
  a new one. That didn't happen on the HKFG-XX tested here.
- Keep `linux-psk.bin` private, and don't delete it.

### Using the Windows key

Follow "Dual-Boot with Windows" in the driver project's
[PSK guide](https://github.com/Metrohan/gxfp5130-linux/blob/main/userspace/PSK.md)
to get `psk_raw32.bin`. Then, in the folder with that file:

```sh
sudo install -d -m 0700 /var/lib/fprintd/gxfp
sudo install -m 0600 psk_raw32.bin /var/lib/fprintd/gxfp/psk_raw32.bin
sudo systemctl restart fprintd
```

This hasn't been tested on the HKFG-XX. Keep the file private.

## Use

The app adds, checks and deletes fingerprints, turns them on for `sudo`, and
repairs the driver. After you add a finger, it offers to check that your other
fingers are rejected, and warns you if you close it before that check is done.
If a different finger matches, the fingerprint is deleted automatically, because
it isn't safe to use. If deleting fails, it tells you.

The same from a terminal:

```sh
hkfg-fingerprint status
hkfg-fingerprint enroll right-index-finger
hkfg-fingerprint check right-index-finger    # deletes it if another finger matches
hkfg-fingerprint delete right-index-finger
hkfg-fingerprint sudo on                     # or off
hkfg-fingerprint repair                      # after a kernel update, if needed
```

Good to know:

- Once a finger is enrolled, Ubuntu's login screen normally accepts it, whatever
  the `sudo` setting is.
- With `sudo` on, you get one try, then it asks for your password. If you don't
  touch the sensor, that takes up to 10 seconds.
- You still need your password for disk encryption at startup, and usually for
  saved passwords (the login keyring).
- Websites can't use this sensor directly for passkeys. A password manager that
  stores passkeys and unlocks with your fingerprint can fill that gap.

If the library check fails after a system upgrade, run `./setup.sh` again.

## Remove

```sh
sudo ./uninstall.sh
```

This keeps your enrolled fingerprints and the sensor key.

## What the patch does

Stops the reader from switching itself off after about 10 minutes on the lock
screen, as reported with the fix in
[issue #21](https://github.com/Metrohan/gxfp5130-linux/issues/21).

## Development

```sh
/usr/bin/python3 -m unittest discover -s tests    # run the tests
/usr/bin/python3 -m hkfg_fingerprint status
```

The tests use fakes and stubs, not your sensor or system. The app tests need
GTK 4, libadwaita and a display, and are skipped without them. Some script tests
are skipped when run as root.

## License

MIT, except `patches/`, which modifies libfprint and is LGPL-2.1-or-later. The
driver is downloaded during setup and has its own licenses.
