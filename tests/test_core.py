import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hkfg_fingerprint import fprint, status
from hkfg_fingerprint.safety import SafetyCheck


class Pam(unittest.TestCase):
    def test_detects_only_active_lines(self):
        line = "auth\t[success=3 default=ignore]\tpam_fprintd.so max-tries=1"
        self.assertTrue(status.pam_enabled("# x\n" + line))
        self.assertFalse(status.pam_enabled("# " + line))
        self.assertFalse(status.pam_enabled("auth required pam_unix.so"))


class Status(unittest.TestCase):
    def test_empty_system_is_unhealthy(self):
        with tempfile.TemporaryDirectory() as d:
            checks = status.collect(d, run=lambda *a: (1, ""), release="x")
        self.assertFalse(status.healthy(checks))

    def test_complete_system_and_missing_library(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("sys/class/dmi/id/product_name", "dev/gxfp", status.LIBRARY,
                         status.DROPIN, "sys/bus/acpi/devices/GXFP5130:00"):
                p = Path(d, name)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("HKFG-XX\n")
            good = status.collect(d, run=lambda *a: (0, ""), release="x")
            self.assertEqual({c.state for c in good}, {status.OK})
            bad = status.collect(
                d, run=lambda *a: (0, "\tlibopencv_core.so.410 => not found\n"), release="x")
            self.assertFalse(status.healthy(bad))


class Safety(unittest.TestCase):
    def run_check(self, *scans):
        c = SafetyCheck()
        for s in scans:
            c.record(s)
        return c.outcome

    def test_outcomes(self):
        self.assertEqual(self.run_check(True, True, False, False, False, False), "passed")
        self.assertEqual(self.run_check(False, True, True, False, False, False, False), "passed")
        self.assertEqual(self.run_check(True, True, False, True), "unsafe")
        self.assertEqual(self.run_check(False, False, False, False), "unreliable")
        self.assertIsNone(self.run_check(True, True, False))


class FakeDevice:
    """Records D-Bus calls. The test answers them one at a time."""

    def __init__(self):
        self.calls, self.pending = [], []

    def connect(self, _name, handler):
        self.handler = handler
        return 1

    def disconnect(self, _id):
        pass

    def call(self, method, _args, _flags, _timeout, _cancel, done):
        self.calls.append(method)
        self.pending.append(done)

    def call_finish(self, result):
        if result:
            raise fprint.GLib.Error(result)

    def reply(self, error=None):
        self.pending.pop(0)(self, error)

    def drain(self):
        while self.pending:
            self.reply()

    def signal(self, name, result, done):
        params = fprint.GLib.Variant("(sb)", (result, done))
        self.handler(self, None, name, params)


class Operations(unittest.TestCase):
    def setUp(self):
        self.dev, self.ends, self.seen = FakeDevice(), [], []
        self.op = fprint.Operation(self.dev, lambda r, d: self.seen.append(r), self.ends.append)
        p = mock.patch.object(fprint, "error_text", lambda e: e.message)
        p.start()
        self.addCleanup(p.stop)

    def test_verify_releases_sensor(self):
        self.op.verify("right-thumb")
        self.dev.reply()
        self.dev.reply()
        self.dev.signal("VerifyStatus", "verify-match", True)
        self.dev.drain()
        self.assertEqual(self.dev.calls, ["Claim", "VerifyStart", "VerifyStop", "Release"])
        self.assertEqual((self.seen, self.ends), (["verify-match"], [None]))

    def test_claim_failure(self):
        self.op.verify("right-thumb")
        self.dev.reply("denied")
        self.assertEqual((self.dev.calls, self.ends), (["Claim"], ["denied"]))

    def test_start_failure_releases(self):
        self.op.enroll("right-thumb")
        self.dev.reply()
        self.dev.reply("denied")
        self.dev.drain()
        self.assertEqual(self.dev.calls, ["Claim", "EnrollStart", "Release"])
        self.assertEqual(self.ends, ["denied"])

    def test_cancel_at_every_point_ends_once(self):
        for kind in ("enroll", "verify", "delete"):
            for replies in range(3):
                with self.subTest(kind=kind, replies=replies):
                    self.setUp()
                    getattr(self.op, kind)("right-thumb")
                    for _ in range(replies):
                        self.dev.reply()
                    self.op.cancel()
                    self.op.cancel()
                    self.dev.drain()
                    self.assertEqual(len(self.ends), 1)
                    self.assertEqual(self.dev.calls[-1], "Release")


if __name__ == "__main__":
    unittest.main()
