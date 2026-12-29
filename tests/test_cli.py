import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from hkfg_fingerprint import cli, fprint

MATCH, REJECT = "verify-match", "verify-no-match"
UNSAFE = [MATCH, MATCH, REJECT, MATCH]
CHECK = "hkfg-fingerprint check left-thumb"
DELETE = "hkfg-fingerprint delete left-thumb"
DELETED = "UNSAFE: a different finger matched, so this fingerprint was deleted."


def blocked(*_args):
    raise AssertionError("A test tried to reach the real system")


class Cli(unittest.TestCase):
    def setUp(self):
        for target, name in ((fprint, "_proxy"), (cli.subprocess, "call")):
            p = mock.patch.object(target, name, blocked)
            p.start()
            self.addCleanup(p.stop)

    def main(self, command, *results):
        """Run a command. Each result answers one call to operate."""
        self.out, self.err = io.StringIO(), io.StringIO()
        with mock.patch.object(cli, "operate", side_effect=results) as operate, \
                redirect_stdout(self.out), redirect_stderr(self.err):
            code = cli.main([command, "left-thumb"])
        self.assertEqual({c.args[1] for c in operate.call_args_list}, {"left-thumb"})
        self.kinds = [c.args[0] for c in operate.call_args_list]
        self.err = self.err.getvalue()
        return code

    def test_help_says_check_can_delete(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["--help"])
        self.assertIn("check that other fingers are rejected; deletes the fingerprint if one "
                      "matches", " ".join(out.getvalue().split()))

    def test_unsafe_is_deleted(self):
        self.assertEqual(self.main("check", *UNSAFE, "ok"), 1)
        self.assertEqual(self.kinds, ["verify"] * 4 + ["delete"])
        self.assertIn(DELETED, self.err)
        self.assertNotIn("still active", self.err)

    def test_failed_delete_says_still_active(self):
        for failure, code, text in (
                (None, 1, "is still active"), (RuntimeError("no sensor"), 1, "is still active"),
                (KeyboardInterrupt(), 130, "may still be active")):
            with self.subTest(failure=failure):
                self.assertEqual(self.main("check", *UNSAFE, failure), code)
                self.assertIn(text, self.err)
                self.assertIn(DELETE, self.err)
                self.assertNotIn("was deleted", self.err)
                self.assertNotIn("Error: \n", self.err)

    def test_unreliable_is_kept(self):
        self.assertEqual(self.main("check", *[REJECT] * 4), 1)
        self.assertNotIn("delete", self.kinds)

    def test_enroll_warns_when_check_has_no_outcome(self):
        for end, code in ((None, 1), ("verify-disconnected", 1),
                          (RuntimeError("no sensor"), 1), (KeyboardInterrupt(), 130)):
            with self.subTest(end=end):
                self.assertEqual(self.main("enroll", "enroll-completed", MATCH, end), code)
                self.assertIn("active", self.err)
                self.assertIn(CHECK, self.err)
                self.assertIn(DELETE, self.err)

    def test_no_unchecked_warning_otherwise(self):
        passed = [MATCH] * 2 + [REJECT] * 4
        for command, results, code in (
                ("enroll", ["enroll-completed", *passed], 0),
                ("enroll", ["enroll-completed", *UNSAFE, "ok"], 1),
                ("enroll", ["enroll-failed"], 1),
                ("check", [None], 1)):
            with self.subTest(command=command, results=results):
                self.assertEqual(self.main(command, *results), code)
                self.assertNotIn(CHECK, self.err)

    def operate(self, script, runs):
        """Run the real operate. script maps a kind to its final result, runs is
        what each main loop run does."""
        class Operation:
            def __init__(self, _device, on_status, _on_end):
                self.on_status = on_status

            def __getattr__(self, kind):
                def start(*_args):
                    kinds.append(kind)
                    if script.get(kind):
                        self.on_status(script[kind].pop(0), True)
                return start

        kinds = []
        loop = mock.Mock()
        loop.run.side_effect = runs
        self.err = io.StringIO()
        with mock.patch.object(fprint, "open_device"), \
                mock.patch.object(fprint, "Operation", Operation), \
                mock.patch.object(fprint.GLib, "MainLoop", return_value=loop), \
                mock.patch.object(fprint.GLib, "timeout_add_seconds"), \
                redirect_stdout(io.StringIO()), redirect_stderr(self.err):
            code = cli.main(["check", "left-thumb"])
        self.err = self.err.getvalue()
        return code, kinds

    def test_interrupt_after_unsafe_match_still_deletes(self):
        stop = KeyboardInterrupt
        for runs in ([stop, None], [stop, stop]):  # once, and again while releasing
            with self.subTest(runs=runs):
                code, kinds = self.operate({"verify": UNSAFE[:]}, [None] * 3 + runs + [None])
                self.assertEqual(kinds, ["verify"] * 4 + ["cancel", "delete"])
                self.assertEqual(code, 1)
                self.assertIn(DELETED, self.err)

    def test_interrupt_before_a_result_stops(self):
        code, kinds = self.operate({}, [KeyboardInterrupt, None])
        self.assertEqual((code, kinds), (130, ["verify", "cancel"]))

    def test_interrupted_delete_says_may_still_be_active(self):
        code, kinds = self.operate({"verify": UNSAFE[:]}, [None] * 4 + [KeyboardInterrupt, None])
        self.assertEqual((code, kinds[-2:]), (130, ["delete", "cancel"]))
        self.assertIn("may still be active", self.err)
        self.assertIn(DELETE, self.err)


if __name__ == "__main__":
    unittest.main()
