"""Drives the real windows with a fake sensor. Never touches fprintd."""
import time
import unittest
import warnings
from contextlib import contextmanager
from unittest import mock

try:
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
except (ImportError, ValueError) as e:
    raise unittest.SkipTest(f"GTK 4 or libadwaita is missing: {e}")
if not Gtk.init_check() or not Gdk.Display.get_default():
    raise unittest.SkipTest("No display")

from hkfg_fingerprint import app, fprint
from test_core import FakeDevice

FINGER = "right-thumb"
UNCHECKED = "This fingerprint hasn't been checked"


def blocked(*_args):
    raise AssertionError("A test tried to reach the real system")


def setUpModule():
    global application
    # PyGObject warns about its own asyncio code on every main loop iteration.
    warnings.filterwarnings("ignore", category=DeprecationWarning, module=r"gi\.events")
    for target, name, new in (
            (fprint, "_proxy", blocked),
            (Gio.Subprocess, "new", blocked),
            (Gio.Application, "send_notification", blocked),
            (fprint, "error_text", lambda e: e.message),
            (app.status, "collect", lambda: []),
            (app.status, "sudo_enabled", lambda: False),
            # No pause between scans.
            (app.GLib, "timeout_add", lambda _ms, f, *args: f(*args))):
        p = mock.patch.object(target, name, new)
        p.start()
        unittest.addModuleCleanup(p.stop)
    application = Adw.Application(application_id="io.github.EyyupHikmet.HkfgFingerprint.Tests",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
    application.register(None)
    Gtk.Settings.get_default().set_property("gtk-enable-animations", False)


class Sensor(FakeDevice):
    def __init__(self):
        super().__init__()
        self.names = []

    def get_cached_property(self, _name):
        return None

    def call_sync(self, method, *_args):
        assert method == "ListEnrolledFingers", method
        return GLib.Variant("(as)", (self.names,))


def widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child:
        yield from widgets(child)
        child = child.get_next_sibling()


class Dialogs(unittest.TestCase):
    def setUp(self):
        self.dev = Sensor()
        p = mock.patch.object(fprint, "open_device", lambda: self.dev)
        p.start()
        self.addCleanup(p.stop)
        self.window = app.Window(application)
        self.addCleanup(self.window.destroy)
        self.toasts = []
        self.window.toast = self.toasts.append
        self.window.present()
        self.wait(self.window.get_mapped)

    def wait(self, condition, seconds=5):
        end = time.monotonic() + seconds
        while not condition():
            self.assertLess(time.monotonic(), end, "Timed out")
            if not GLib.MainContext.default().iteration(False):
                time.sleep(0.002)

    def click(self, label):
        """Clicks once, when the button is on screen.

        On a dialog that is still opening, an alert's button would send its
        response but leave the alert open.
        """
        root = self.window.get_visible_dialog() or self.window
        button = next(w for w in widgets(root)
                      if isinstance(w, Gtk.Button) and w.get_label() == label)
        self.assertTrue(button.get_visible())
        self.wait(button.get_mapped)
        button.emit("clicked")

    def start(self, enroll):
        if enroll:
            self.window.scan(FINGER, True)
        else:
            self.dev.names = [FINGER]
            self.window.refresh()
            self.click("Check")
        self.dialog = self.window.get_visible_dialog()
        self.assertIsInstance(self.dialog, app.ScanDialog)

    def enroll(self):
        self.start(True)
        self.dev.reply()
        self.dev.reply()
        self.dev.names = [FINGER]
        self.dev.signal("EnrollStatus", "enroll-completed", True)

    def scan(self, *results, release=True):
        for i, matched in enumerate(results):
            self.dev.reply()
            self.dev.reply()
            self.dev.signal("VerifyStatus", "verify-match" if matched else "verify-no-match",
                            True)
            if release or i < len(results) - 1:
                self.dev.reply()
                self.dev.reply()

    def unsafe(self, enroll=False):
        if enroll:
            self.enroll()
            self.dev.drain()
            self.click("Start safety check")
        else:
            self.start(False)
        self.scan(True, True, True)

    def close_with(self, request):
        """Calls request() until the visible dialog closes.

        libadwaita 1.5 ignores it while the dialog is still opening, so it is
        repeated, but never once the dialog has closed.
        """
        dialog, closed = self.window.get_visible_dialog(), []
        handler = dialog.connect("closed", closed.append)
        again = 0

        def gone():
            nonlocal again
            if self.window.get_visible_dialog() is not dialog:
                return True
            if not closed and time.monotonic() >= again:
                request()
                again = time.monotonic() + 0.1
            return False
        self.wait(gone)
        dialog.disconnect(handler)

    def close(self):
        self.close_with(self.window.get_visible_dialog().close)

    def close_window(self):
        """Closes the open dialog, or the window itself if there is none."""
        if self.window.get_visible_dialog():
            self.close_with(self.window.close)
        else:
            self.window.close()

    def shows(self, title, text=None, button=None):
        page = self.dialog.page
        self.assertEqual(page.get_title(), title)
        if text is not None:
            self.assertEqual(page.get_description(), text)
        self.assertEqual(self.dialog.button.get_visible(), button is not None)
        if button:
            self.assertEqual(self.dialog.button.get_label(), button)

    def alert(self):
        dialog = self.window.get_visible_dialog()
        return dialog if isinstance(dialog, Adw.AlertDialog) else None

    def deletes(self):
        return self.dev.calls.count("DeleteEnrolledFinger")

    # Unsafe outcome

    def test_unsafe_is_deleted_without_a_click(self):
        self.unsafe()
        self.shows("Deleting this fingerprint")
        self.dev.reply()
        self.assertEqual(self.deletes(), 1)
        self.dev.names = []
        self.dev.drain()
        self.shows("Fingerprint deleted",
                   "A different finger matched, so it wasn't safe to use.", "Close")
        self.click("Close")
        self.wait(lambda: not self.window.busy)
        self.assertIsNone(self.window.get_visible_dialog())
        self.assertEqual(self.window.enrolled, [])

    def test_failed_delete_can_be_retried(self):
        self.unsafe()
        self.dev.reply()
        self.dev.reply("denied <1>")
        self.dev.drain()
        self.shows("Fingerprint still active", "denied &lt;1&gt;", "Try again")
        self.click("Try again")
        self.shows("Deleting this fingerprint")
        self.dev.drain()
        self.shows("Fingerprint deleted", button="Close")
        self.assertEqual(self.deletes(), 2)

    def test_unreliable_waits_for_a_click(self):
        self.start(False)
        self.scan(False, False, False, False)
        self.shows("Rarely recognized", button="Delete fingerprint")
        self.assertEqual(self.dev.pending, [])
        self.click("Delete fingerprint")
        self.dev.drain()
        self.assertEqual(self.deletes(), 1)
        self.wait(lambda: not self.window.busy)

    # Closing

    def test_closing_never_cancels_a_delete(self):
        for replies in range(3):  # Claim, delete or Release still pending
            with self.subTest(replies=replies):
                self.unsafe()
                before = self.deletes()
                for _ in range(replies):
                    self.dev.reply()
                self.close()
                self.assertTrue(self.window.busy)
                self.dev.drain()
                self.assertEqual(self.deletes(), before + 1)
                self.assertEqual(self.dev.calls[-3:],
                                 ["Claim", "DeleteEnrolledFinger", "Release"])
                self.assertFalse(self.window.busy)
                self.assertEqual(
                    self.toasts, ["A different finger matched, so the fingerprint was deleted"])
                self.toasts.clear()
                self.assertIsNone(self.alert())

    def test_unsafe_match_is_deleted_if_closed_before_release(self):
        self.start(False)
        self.scan(True, True, True, release=False)
        self.close()
        self.dev.drain()
        self.assertEqual(self.deletes(), 1)
        self.assertFalse(self.window.busy)

    def test_failure_after_closing_is_reported(self):
        for replies in range(2):  # Claim fails, delete fails
            with self.subTest(replies=replies):
                self.toasts.clear()
                self.unsafe(enroll=True)
                for _ in range(replies):
                    self.dev.reply()
                self.close()
                self.dev.reply("denied")
                self.dev.drain()
                self.assertEqual(len(self.toasts), 1)
                self.assertIn("still active", self.toasts[0])
                self.assertIsNone(self.alert())

    def test_closing_cancels_enroll_and_verify(self):
        for enroll in (True, False):
            with self.subTest(enroll=enroll):
                self.dev.calls.clear()
                self.start(enroll)
                self.dev.reply()
                self.dev.reply()
                self.close()
                self.dev.drain()
                kind = "Enroll" if enroll else "Verify"
                self.assertEqual(self.dev.calls,
                                 ["Claim", kind + "Start", kind + "Stop", "Release"])
                self.assertFalse(self.window.busy)
                self.assertIsNone(self.alert())

    # Closing the main window

    def test_holds_the_app_while_deleting(self):
        held = 0

        class Holder:
            def hold(self):
                nonlocal held
                held += 1

            def release(self):
                nonlocal held
                held -= 1
        with mock.patch.object(app.Gio.Application, "get_default", Holder):
            for error in (None, "denied"):
                for closed in (False, True):
                    with self.subTest(error=error, closed=closed):
                        self.start(False)
                        self.scan(True, True, True, release=False)
                        self.assertGreater(held, 0)  # already before the release
                        self.dev.reply()
                        self.dev.reply()
                        if closed:
                            self.close()
                        self.dev.reply()
                        self.dev.reply(error)
                        self.assertGreater(held, 0)
                        self.dev.reply()  # Release
                        self.assertEqual(held, 0)
                        if error and not closed:
                            self.click("Try again")
                            self.assertGreater(held, 0)
                            self.dev.drain()
                            self.assertEqual(held, 0)
                        if not closed:
                            self.close()
                        self.assertFalse(self.window.busy)
            for error in (None, "denied"):
                with self.subTest(row=True, error=error):
                    self.window.confirm_delete(FINGER)
                    self.click("Delete")
                    self.assertEqual(held, 1)
                    self.dev.reply(error)
                    self.dev.drain()
                    self.assertEqual(held, 0)
                    self.wait(lambda: self.window.get_visible_dialog() is None)

    def test_result_with_the_window_closed(self):
        for row in (False, True):
            for error in ("denied", None):
                with self.subTest(row=row, error=error):
                    self.closed_window(row, error)

    @contextmanager
    def fake_app(self):
        """A new window, with the application's calls recorded in self.events."""
        self.window.destroy()
        self.window = app.Window(application)
        self.window.toast = self.toasts.append
        self.window.present()
        self.default, self.events = default, events = mock.Mock(), []
        for name in ("hold", "send_notification", "release"):
            getattr(default, name).side_effect = lambda *a, n=name: events.append(n)
        default.get_dbus_connection().flush_sync.side_effect = \
            lambda *_: events.append("flush")
        with mock.patch.object(app.Gio.Application, "get_default", lambda: default), \
                mock.patch.object(app.Gio, "Notification") as self.notification:
            yield
        self.assertEqual(events.count("hold"), events.count("release"))
        self.assertEqual(self.toasts, [])
        self.assertFalse(self.window.busy)

    def notified(self, id_, title, body):
        self.assertEqual(self.events[-3:], ["send_notification", "flush", "release"])
        self.notification.new.assert_called_once_with(title)
        self.notification.new().set_body.assert_called_once_with(body)
        self.default.send_notification.assert_called_once_with(id_, self.notification.new())

    def closed_window(self, row, error):
        with self.fake_app():
            if row:
                self.dev.names = [FINGER]
                self.window.delete(FINGER)
            else:
                self.unsafe()
                self.close_window()
            self.close_window()
            self.assertIsNone(self.window.get_application())
            self.dev.reply()
            self.dev.reply(error)
            self.dev.drain()
        if error:
            self.notified("delete-failed", "Fingerprint still active",
                          "Right thumb couldn't be deleted. Open HKFG Fingerprint to try again.")
        else:
            self.assertNotIn("send_notification", self.events)

    def leave(self):
        """Close the scan and the window, then let the sensor finish."""
        self.close_window()
        self.close_window()
        self.assertIsNone(self.window.get_application())
        self.assertGreater(self.events.count("hold"), self.events.count("release"))
        self.dev.drain()

    def notified_unchecked(self):
        self.notified("unchecked", "Fingerprint not checked",
                      "The login screen may already accept it. Open HKFG Fingerprint to check it.")

    def test_unchecked_with_the_window_closed(self):
        with self.subTest("completed, list unreadable"), self.fake_app(), \
                mock.patch.object(fprint, "enrolled", return_value=[]) as enrolled:
            self.enroll()
            enrolled.side_effect = GLib.Error("gone")
            self.leave()
        self.notified_unchecked()
        for names in ([FINGER], [], GLib.Error("gone")):
            with self.subTest("completed signal dropped", names=names):
                with self.fake_app(), \
                        mock.patch.object(fprint, "enrolled", return_value=[]) as enrolled:
                    self.start(True)
                    self.dev.reply()
                    self.dev.reply()
                    enrolled.side_effect = [names]
                    self.leave()
                if names == [FINGER]:
                    self.notified_unchecked()
                else:
                    self.assertNotIn("send_notification", self.events)

    def test_check_after_enrolling_with_the_window_closed(self):
        for scans in ([True], [True, True, False, False, False, False]):
            with self.subTest(scans=scans):
                with self.fake_app():
                    self.enroll()
                    self.dev.drain()
                    self.click("Start safety check")
                    self.scan(*scans, release=False)
                    self.leave()
                if len(scans) == 1:
                    self.notified_unchecked()
                else:
                    self.assertNotIn("send_notification", self.events)

    def test_enroll_that_cannot_start_releases_the_app(self):
        for name in ("Operation", "Operation.enroll"):
            with self.subTest(name), self.fake_app():
                with mock.patch(f"hkfg_fingerprint.fprint.{name}",
                                side_effect=RuntimeError("broken")), \
                        self.assertRaises(RuntimeError):
                    self.window.scan(FINGER, True)
                self.assertEqual(self.events, ["hold", "release"])

    def test_delete_that_cannot_start(self):
        default = mock.Mock()
        self.start(False)
        with mock.patch.object(app.Gio.Application, "get_default", lambda: default):
            self.scan(True, True, True, release=False)
            self.dev.reply()
            with mock.patch.object(fprint, "Operation", side_effect=RuntimeError("broken")):
                self.dev.reply()
                self.shows("Fingerprint still active", "broken", "Try again")
                self.close()
                self.assertFalse(self.window.busy)
                self.window.delete(FINGER)
        self.assertEqual(self.toasts, ["broken"])
        self.assertFalse(self.window.busy)
        self.assertEqual(default.hold.call_count, 3)
        self.assertEqual(default.release.call_count, 3)

    def test_scan_that_cannot_start(self):
        with mock.patch.object(fprint, "Operation", side_effect=RuntimeError("broken")):
            with self.assertRaises(RuntimeError):
                self.window.scan(FINGER, False)
        self.assertFalse(self.window.busy)

    def test_without_a_sensor(self):
        self.window.device = None
        self.window.delete(FINGER)
        self.window.scan(FINGER, True)
        self.assertEqual(self.toasts, ["The sensor isn't available"] * 2)
        self.assertFalse(self.window.busy)
        self.assertIsNone(self.window.get_visible_dialog())

    def test_app_runs_until_the_sensor_is_released(self):
        delete = ["Claim", "DeleteEnrolledFinger", "Release"]
        for what, calls in (("row", delete), ("unsafe", delete),
                            ("enroll", ["EnrollStart", "EnrollStop", "Release"])):
            with self.subTest(what):
                self.run_app(what, calls)

    def run_app(self, what, calls):
        other = Adw.Application(application_id=application.get_application_id() + ".Run",
                                flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.dev.calls.clear()

        def answer():  # one call at a time, long after the window is gone
            self.dev.reply()
            return bool(self.dev.pending)

        def activate(_app):
            self.window = app.Window(other)
            self.window.present()
            if what == "row":
                self.dev.names = [FINGER]
                self.window.delete(FINGER)
            else:
                self.unsafe() if what == "unsafe" else self.enroll()
                self.close_window()
            self.close_window()
            self.assertEqual(other.get_windows(), [])
            GLib.timeout_add_seconds(1, answer)

        other.connect("activate", activate)
        timeout = GLib.timeout_add_seconds(15, other.quit)
        with mock.patch.object(app.Gio.Application, "get_default", lambda: other), \
                mock.patch.object(other, "send_notification") as send:
            other.run([])
        self.assertEqual(send.call_count, what == "enroll")
        self.assertTrue(GLib.source_remove(timeout), "The app didn't end by itself")
        self.assertEqual(self.dev.pending, [])
        self.assertEqual(self.dev.calls[-3:], calls)

    # Unchecked fingerprint

    def unchecked(self):
        self.enroll()
        self.dev.drain()
        self.close()
        self.wait(self.alert)
        return self.alert()

    def test_unchecked_alert(self):
        alert = self.unchecked()
        self.assertEqual((alert.get_heading(), alert.get_body()),
                         (UNCHECKED, "The login screen may already accept it."))
        for response, label in (("keep", "Keep"), ("delete", "Delete"), ("check", "Check now")):
            self.assertEqual(alert.get_response_label(response), label)
        self.assertEqual(alert.get_response_appearance("delete"),
                         Adw.ResponseAppearance.DESTRUCTIVE)
        self.assertEqual(alert.get_response_appearance("check"),
                         Adw.ResponseAppearance.SUGGESTED)
        self.assertEqual(alert.get_default_response(), "check")
        self.assertEqual(alert.get_close_response(), "keep")

    def test_dismissing_or_keep_keeps(self):
        for dismiss in (True, False):
            with self.subTest(dismiss=dismiss):
                self.unchecked()
                calls = len(self.dev.calls)
                self.close() if dismiss else self.click("Keep")
                self.wait(lambda: self.window.get_visible_dialog() is None)
                self.assertEqual(len(self.dev.calls), calls)
                self.assertFalse(self.window.busy)

    def test_alert_delete(self):
        self.unchecked()
        self.click("Delete")
        self.dev.drain()
        self.assertEqual(self.dev.calls[-3:], ["Claim", "DeleteEnrolledFinger", "Release"])
        self.assertEqual(self.toasts, ["Fingerprint deleted"])

    def test_alert_check_now_asks_again_if_closed(self):
        self.unchecked()
        self.click("Check now")
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), app.ScanDialog))
        self.dev.reply()
        self.assertEqual(self.dev.calls[-2:], ["Claim", "VerifyStart"])
        self.close()
        self.dev.drain()
        self.wait(self.alert)
        self.assertEqual(self.alert().get_heading(), UNCHECKED)

    def test_enrolled_list_decides(self):
        for saved in (True, False):
            with self.subTest(saved=saved):
                self.start(True)
                self.dev.reply()
                self.dev.reply()
                self.close()  # cancels, so a late enroll-completed is not seen
                self.dev.signal("EnrollStatus", "enroll-completed", True)
                self.dev.names = [FINGER] if saved else []
                self.assertIsNone(self.alert())
                self.dev.drain()
                if saved:
                    self.wait(self.alert)
                    self.close()
                    self.wait(lambda: self.window.get_visible_dialog() is None)
                else:
                    self.assertFalse(self.window.busy)
                    self.assertIsNone(self.alert())

    def test_unreadable_list_after_enrolling(self):
        text = "The new fingerprint may be active but hasn't been checked"
        for completed, toasts in ((True, [text]), (False, [])):
            with self.subTest(completed=completed):
                self.toasts.clear()
                self.window.refresh()
                if completed:
                    self.enroll()
                else:
                    self.start(True)
                with mock.patch.object(fprint, "enrolled", side_effect=GLib.Error("gone")):
                    self.close()
                    self.dev.drain()
                self.assertEqual(self.toasts, toasts)
                self.assertIsNone(self.alert())

    def test_unreadable_list_after_check_now(self):
        self.unchecked()
        self.click("Check now")
        self.wait(lambda: isinstance(self.window.get_visible_dialog(), app.ScanDialog))
        with mock.patch.object(fprint, "enrolled", side_effect=GLib.Error("gone")):
            self.close()
            self.dev.drain()
        self.assertEqual(len(self.toasts), 1)

    def test_alert_waits_for_release(self):
        self.enroll()
        self.close()
        for _ in range(2):  # EnrollStop, Release
            self.assertIsNone(self.alert())
            self.dev.reply()
        self.wait(self.alert)

    def test_alert_when_check_is_closed_or_stops(self):
        for error in (None, "denied"):
            with self.subTest(error=error):
                self.enroll()
                self.dev.drain()
                self.click("Start safety check")
                self.scan(True)
                self.dev.reply(error)
                if error:
                    self.shows("Couldn't use the sensor", button="Close")
                self.close()
                self.dev.drain()
                self.wait(self.alert)
                self.close()
                self.wait(lambda: self.window.get_visible_dialog() is None)

    def test_no_alert_after_an_outcome(self):
        self.enroll()
        self.dev.drain()
        self.click("Start safety check")
        self.scan(True, True, False, False, False, False)
        self.shows("Check passed", button="Done")
        self.close()
        self.assertFalse(self.window.busy)
        self.assertIsNone(self.alert())


if __name__ == "__main__":
    unittest.main()
