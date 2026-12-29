import argparse
import subprocess
import sys

from . import __version__, status

HELPER = "/usr/local/lib/hkfg-fingerprint/libexec/helper"


def show_status():
    checks = status.collect()
    marks = {status.OK: "OK  ", status.WARN: "WARN", status.FAIL: "FAIL"}
    for c in checks:
        print(f"{marks[c.state]}  {c.name}: {c.detail}")
    good = status.healthy(checks)
    try:
        from . import fprint
        device = fprint.open_device()
        fingers = fprint.enrolled(device)
        print(f"OK    Fingerprint service: {fprint.device_name(device)}")
        print("      Enrolled:", ", ".join(map(fprint.finger_label, fingers)) or "none")
    except Exception as e:  # shown to the user, whatever it is
        print(f"FAIL  Fingerprint service: {e}")
        good = False
    print("      sudo and password prompts:", "on" if status.sudo_enabled() else "off")
    return 0 if good else 1


def warn_unchecked(finger):
    print("Warning: this fingerprint is active but unchecked. The login screen may accept it.\n"
          f"Check it:   hkfg-fingerprint check {finger}\n"
          f"Delete it:  hkfg-fingerprint delete {finger}", file=sys.stderr)


def operate(kind, finger):
    """Run one operation. Returns the final result, or None on failure."""
    from gi.repository import GLib
    from . import fprint
    loop = GLib.MainLoop()
    state = {"result": None, "error": None}

    def on_status(result, done):
        print(" ", fprint.message(result))
        if done:
            state["result"] = result

    def on_end(error):
        state["error"] = error
        loop.quit()

    op = fprint.Operation(fprint.open_device(), on_status, on_end)
    getattr(op, kind)(finger)
    try:
        loop.run()
    except KeyboardInterrupt:
        op.cancel()
        GLib.timeout_add_seconds(3, loop.quit)
        try:
            loop.run()
        except KeyboardInterrupt:
            pass
        # A result that already arrived must not be lost: it may be an unsafe match.
        if not state["result"]:
            raise
    if state["error"]:
        print("Error:", state["error"], file=sys.stderr)
        return None
    return state["result"] or "ok"


def delete_unsafe(finger):
    deleted, state = None, "is still active"
    try:
        deleted = operate("delete", finger)
    except KeyboardInterrupt:
        state = "may still be active"  # the delete may have gone through
        raise
    finally:  # also after an error or Ctrl+C, which main() turns into the exit code
        if deleted:
            print("UNSAFE: a different finger matched, so this fingerprint was deleted.",
                  file=sys.stderr)
        else:
            print(f"UNSAFE: a different finger matched, and this fingerprint {state}. "
                  f"Delete it now:\n  hkfg-fingerprint delete {finger}", file=sys.stderr)


def safety_check(finger, just_enrolled=False):
    from .safety import SafetyCheck
    check = SafetyCheck()
    try:
        while not check.outcome:
            print(check.instruction())
            result = operate("verify", finger)
            if result not in ("verify-match", "verify-no-match"):
                return 1
            check.record(result == "verify-match")
    finally:
        if just_enrolled and not check.outcome:
            warn_unchecked(finger)
    if check.outcome == "passed":
        print("Passed. This is a small sample, so keep using a strong password.")
        return 0
    if check.outcome == "unsafe":
        delete_unsafe(finger)
    else:
        print("Your own finger is rarely recognized. Delete it and enroll again.",
              file=sys.stderr)
    return 1


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="hkfg-fingerprint",
        description="Fingerprint manager for the Huawei HKFG-XX. "
                    "Opens the app when run without a command.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command")
    sub.add_parser("status", help="check the driver and list enrolled fingers")
    for name, text in (("enroll", "enroll a finger"),
                       ("test", "try one scan"),
                       ("check", "check that other fingers are rejected; "
                                 "deletes the fingerprint if one matches"),
                       ("delete", "delete a fingerprint")):
        s = sub.add_parser(name, help=text)
        s.add_argument("finger", nargs=None if name == "delete" else "?",
                       default="right-index-finger")
    s = sub.add_parser("sudo", help="use fingerprints for sudo and password prompts")
    s.add_argument("state", choices=("on", "off"))
    sub.add_parser("repair", help="rebuild and reload the driver, e.g. after an update")
    a = p.parse_args(argv)

    try:
        if a.command is None:
            from .app import run
            return run()
        if a.command == "status":
            return show_status()
        if a.command == "repair":
            return subprocess.call(["pkexec", HELPER, "repair"])
        if a.command == "sudo":
            return subprocess.call(["pkexec", HELPER, "sudo-" + a.state])

        from .fprint import FINGERS
        if a.finger not in FINGERS:
            p.error("finger must be one of: " + ", ".join(FINGERS))
        if a.command == "check":
            return safety_check(a.finger)
        if a.command == "enroll":
            print("Touch and lift the sensor repeatedly. Don't press the button.")
            if operate("enroll", a.finger) != "enroll-completed":
                return 1
            print("\nThe login screen may accept this finger from now on. "
                  "Checking that it rejects others:")
            return safety_check(a.finger, just_enrolled=True)
        if a.command == "test":
            print("Touch the sensor.")
            return 0 if operate("verify", a.finger) == "verify-match" else 1
        return 0 if operate("delete", a.finger) else 1
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        print("Error:", e, file=sys.stderr)
        return 1
