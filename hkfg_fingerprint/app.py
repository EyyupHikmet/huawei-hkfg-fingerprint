import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import fprint, status  # noqa: E402
from .cli import HELPER  # noqa: E402
from .safety import SafetyCheck  # noqa: E402

APP_ID = "io.github.EyyupHikmet.HkfgFingerprint"
ICONS = {status.OK: "emblem-ok-symbolic", status.WARN: "dialog-warning-symbolic",
         status.FAIL: "dialog-error-symbolic"}


def start_delete(device, finger, on_end):
    """Delete a fingerprint, keeping the app alive until the sensor is released.

    on_end(error) is always called once, also if the delete can't be started.
    """
    app = Gio.Application.get_default()

    def ended(error):
        try:
            on_end(error)
        finally:
            app.release()
    app.hold()
    try:
        op = fprint.Operation(device, lambda *_: None, ended)
        op.delete(finger)
    except Exception as e:  # shown to the user, whatever it is
        ended(str(e) or repr(e))
        return None
    return op


def notify(id_, title, body):
    """Tell the user something when there is no window left to show it in."""
    app = Gio.Application.get_default()
    note = Gio.Notification.new(title)
    note.set_body(body)
    app.send_notification(id_, note)
    bus = app.get_dbus_connection()
    if bus:
        try:
            bus.flush_sync(None)  # the app may exit right after this
        except GLib.Error:
            pass


def notify_still_active(finger):
    notify("delete-failed", "Fingerprint still active",
           f"{fprint.finger_label(finger)} couldn't be deleted. "
           "Open HKFG Fingerprint to try again.")


def notify_unchecked():
    notify("unchecked", "Fingerprint not checked",
           "The login screen may already accept it. Open HKFG Fingerprint to check it.")


class ScanDialog(Adw.Dialog):
    """Enrolls a finger and/or runs the safety check, one scan at a time.

    on_close(dialog) is called once, after the dialog is closed and the sensor
    is released. By then these are set:
    unchecked: no check has had an outcome since enrolling began
    completed: enrolling is known to have saved the fingerprint
    delete_error: why a delete failed after closing
    unsafe_deleted: an unsafe fingerprint was deleted after closing
    """

    def __init__(self, device, finger, enroll, on_close, unchecked=False):
        super().__init__(title=fprint.finger_label(finger),
                         content_width=380, content_height=380)
        self.device, self.finger, self.on_close = device, finger, on_close
        self.op = self.check = self.delete_error = None
        self.closed = self.deleting = False
        self.unchecked = enroll or unchecked
        self.completed = unchecked
        self.unsafe_deleted = False
        self.page = Adw.StatusPage(icon_name="auth-fingerprint-symbolic")
        self.bar = Gtk.ProgressBar(margin_start=24, margin_end=24, visible=False)
        self.button = Gtk.Button(halign=Gtk.Align.CENTER, visible=False)
        self.button.add_css_class("pill")
        self.action = None
        self.button.connect("clicked", lambda _b: self.action())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      margin_bottom=24, valign=Gtk.Align.CENTER)
        for w in (self.page, self.bar, self.button):
            box.append(w)
        view = Adw.ToolbarView(content=box)
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        self.connect("closed", self._closed)
        self.start_enroll() if enroll else self.start_check()

    def show_step(self, title, text="", button=None, action=None):
        self.page.set_title(title)
        self.page.set_description(text)
        self.button.set_visible(button is not None)
        if button:
            self.button.set_label(button)
            self.action = action

    def run(self, kind, on_status, on_end):
        # While the fingerprint is unchecked, the app must live until the sensor
        # is released, so on_close can report it even if the window is gone.
        held = Gio.Application.get_default() if self.unchecked else None
        if held:
            held.hold()

        def ended(error):
            try:
                finish(error)
            finally:
                if held:
                    held.release()

        def finish(error):
            self.op = None
            if self.check and self.check.outcome == "unsafe":
                try:
                    self.delete()  # even if the dialog was closed
                finally:
                    Gio.Application.get_default().release()
            elif self.closed:
                self.on_close(self)
            elif error:
                self.bar.set_visible(False)
                self.show_step("Couldn't use the sensor", GLib.markup_escape_text(error),
                               "Close", self.close)
            else:
                on_end()
        try:
            self.op = fprint.Operation(
                self.device, lambda r, d: None if self.closed else on_status(r, d), ended)
            getattr(self.op, kind)(self.finger)
        except Exception:
            if held:
                held.release()
            raise

    def start_enroll(self):
        stages, passed, final = fprint.enroll_stages(self.device), 0, None
        self.bar.set_visible(True)
        self.show_step("Touch the sensor", "Touch lightly, then lift. Don't press the button.")

        def on_status(result, done):
            nonlocal passed, final
            if result == "enroll-stage-passed":
                passed += 1
            elif result == "enroll-completed":
                self.completed = True
            self.bar.set_fraction(1 if result == "enroll-completed"
                                  else min(passed / stages, 1))
            self.page.set_description(fprint.message(result))
            if done:
                final = result

        def on_end():
            self.bar.set_visible(False)
            if final == "enroll-completed":
                self.show_step(
                    "Fingerprint saved",
                    "The login screen may accept it from now on. "
                    "Check that it rejects your other fingers.",
                    "Start safety check", self.start_check)
            else:
                self.show_step("Not enrolled", fprint.message(final or "enroll-failed"),
                               "Close", self.close)
        self.run("enroll", on_status, on_end)

    def start_check(self):
        self.check = SafetyCheck()
        self.next_scan("")

    def next_scan(self, last):
        self.show_step(self.check.instruction(), last)
        final = None

        def on_status(result, done):
            nonlocal final
            self.page.set_description(fprint.message(result))
            if done:
                final = result
                if final in ("verify-match", "verify-no-match"):
                    self.check.record(final == "verify-match")
                    if self.check.outcome:
                        self.unchecked = False
                    if self.check.outcome == "unsafe":
                        # The delete follows the release, in run().
                        Gio.Application.get_default().hold()

        def on_end():
            if final not in ("verify-match", "verify-no-match"):
                self.show_step("Check stopped", fprint.message(final or "verify-disconnected"),
                               "Close", self.close)
                return
            if not self.check.outcome:
                # Give the finger time to lift before the next scan.
                self.show_step("Lift your finger", fprint.message(final))
                GLib.timeout_add(1200, self.resume, fprint.message(final))
            elif self.check.outcome == "passed":
                self.show_step("Check passed",
                               "Your finger matched and the others were rejected. This is a "
                               "small sample, so keep using a strong password.",
                               "Done", self.close)
            else:
                self.show_step("Rarely recognized",
                               "Delete this fingerprint and enroll it again, keeping your "
                               "finger flat and centered.",
                               "Delete fingerprint", self.delete)
        self.run("verify", on_status, on_end)

    def resume(self, last):
        if not self.closed:
            self.next_scan("Last scan: " + last.lower())
        return GLib.SOURCE_REMOVE

    def delete(self):
        def ended(error):
            self.op = None
            self.deleting = False
            if self.closed:
                self.delete_error = error
                self.unsafe_deleted = not error and self.check.outcome == "unsafe"
                self.on_close(self)
            elif error:
                self.show_step("Fingerprint still active", GLib.markup_escape_text(error),
                               "Try again", self.delete)
            elif self.check.outcome == "unsafe":
                self.show_step("Fingerprint deleted",
                               "A different finger matched, so it wasn't safe to use.",
                               "Close", self.close)
            else:
                self.close()
        self.show_step("Deleting this fingerprint")
        self.deleting = True
        self.op = start_delete(self.device, self.finger, ended)

    def _closed(self, _dialog):
        self.closed = True
        if not self.op:
            self.on_close(self)
        elif not self.deleting:  # a delete must finish
            self.op.cancel()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="HKFG Fingerprint",
                         default_width=520, default_height=760)
        self.device = None
        self.busy = self.updating = False
        self.rows = []

        self.fingers = Adw.PreferencesGroup(title="Fingerprints")
        add = Gtk.Button(icon_name="list-add-symbolic", tooltip_text="Add a fingerprint",
                         valign=Gtk.Align.CENTER)
        add.add_css_class("flat")
        add.connect("clicked", lambda _b: self.choose_finger())
        self.fingers.set_header_suffix(add)
        self.add_button = add

        use = Adw.PreferencesGroup(
            title="Use fingerprints for",
            description="Your password always keeps working.")
        login = Adw.ActionRow(
            title="Login and lock screen",
            subtitle="Controlled by Ubuntu: normally on once a finger is enrolled")
        use.add(login)
        self.sudo = Adw.SwitchRow(title="sudo and password prompts",
                                  subtitle="One try, then it asks for your password")
        self.sudo.connect("notify::active", self.toggle_sudo)
        use.add(self.sudo)

        self.health = Adw.PreferencesGroup(title="Driver")
        repair = Gtk.Button(label="Repair", valign=Gtk.Align.CENTER,
                            tooltip_text="Rebuild and reload the driver")
        repair.connect("clicked", lambda _b: self.helper("repair", "Driver repaired"))
        self.health.set_header_suffix(repair)

        page = Adw.PreferencesPage()
        for group in (self.fingers, use, self.health):
            page.add(group)
        self.toasts = Adw.ToastOverlay(child=page)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(Adw.HeaderBar())
        self.set_content(view)
        self.refresh()

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text)))

    def add_row(self, group, title, subtitle="", icon=None):
        row = Adw.ActionRow(title=title, subtitle=GLib.markup_escape_text(subtitle))
        if icon:
            row.add_prefix(Gtk.Image(icon_name=icon))
        group.add(row)
        self.rows.append((group, row))
        return row

    def refresh(self):
        for group, row in self.rows:
            group.remove(row)
        self.rows = []
        try:
            self.device = fprint.open_device()
            names = fprint.enrolled(self.device)
        except GLib.Error as e:
            self.device, names = None, []
            self.add_row(self.fingers, "Sensor not available", fprint.error_text(e),
                         "dialog-error-symbolic")
        self.enrolled = names
        self.add_button.set_sensitive(self.device is not None)
        if self.device and not names:
            self.add_row(self.fingers, "No fingerprints yet", "Use + to add one")
        for name in names:
            row = self.add_row(self.fingers, fprint.finger_label(name),
                               icon="auth-fingerprint-symbolic")
            test = Gtk.Button(label="Check", valign=Gtk.Align.CENTER,
                              tooltip_text="Check that other fingers are rejected")
            test.connect("clicked", lambda _b, n=name: self.scan(n, False))
            trash = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                               tooltip_text="Delete")
            trash.add_css_class("flat")
            trash.connect("clicked", lambda _b, n=name: self.confirm_delete(n))
            row.add_suffix(test)
            row.add_suffix(trash)
        for c in status.collect():
            self.add_row(self.health, c.name, c.detail, ICONS[c.state])
        self.updating = True
        self.sudo.set_active(status.sudo_enabled())
        self.updating = False

    def sensor_ready(self):
        if self.busy:
            return False
        if not self.device:
            self.toast("The sensor isn't available")
            return False
        return True

    def scan(self, finger, enroll, unchecked=False):
        if not self.sensor_ready():
            return
        self.busy = True

        def closed(dialog):
            self.busy = False
            if not self.get_application():  # the window was closed too
                if dialog.delete_error:
                    notify_still_active(finger)
                elif dialog.unchecked and (dialog.completed or self.is_enrolled(finger)):
                    notify_unchecked()
                return
            self.refresh()
            if dialog.delete_error:
                self.toast(f"{fprint.finger_label(finger)} is still active. "
                           f"Couldn't delete it: {dialog.delete_error}")
            elif dialog.unsafe_deleted:
                self.toast("A different finger matched, so the fingerprint was deleted")
            elif dialog.unchecked and finger in self.enrolled:
                self.ask_unchecked(finger)
            elif dialog.unchecked and dialog.completed and not self.device:
                self.toast("The new fingerprint may be active but hasn't been checked")
        try:
            dialog = ScanDialog(self.device, finger, enroll, closed, unchecked)
        except Exception:
            self.busy = False
            raise
        dialog.present(self)

    def is_enrolled(self, finger):
        try:
            return finger in fprint.enrolled(self.device)
        except GLib.Error:
            return False

    def ask_unchecked(self, finger):
        dialog = Adw.AlertDialog(heading="This fingerprint hasn't been checked",
                                 body="The login screen may already accept it.")
        dialog.add_response("keep", "Keep")
        dialog.add_response("delete", "Delete")
        dialog.add_response("check", "Check now")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("check", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("check")
        dialog.set_close_response("keep")

        def response(_d, r):
            if r == "delete":
                self.delete(finger)
            elif r == "check":
                self.scan(finger, False, unchecked=True)
        dialog.connect("response", response)
        dialog.present(self)

    def choose_finger(self):
        free = [f for f in fprint.FINGERS if f not in self.enrolled]
        if not free:
            return self.toast("All ten fingers are enrolled")
        drop = Gtk.DropDown.new_from_strings([fprint.finger_label(f) for f in free])
        if "right-index-finger" in free:
            drop.set_selected(free.index("right-index-finger"))
        dialog = Adw.AlertDialog(heading="Which finger?", extra_child=drop)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("next", "Continue")
        dialog.set_response_appearance("next", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("next")
        dialog.connect("response", lambda _d, r: r == "next" and
                       self.scan(free[drop.get_selected()], True))
        dialog.present(self)

    def confirm_delete(self, finger):
        dialog = Adw.AlertDialog(heading="Delete this fingerprint?",
                                 body=fprint.finger_label(finger))
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)

        dialog.connect("response", lambda _d, r: r == "delete" and self.delete(finger))
        dialog.present(self)

    def delete(self, finger):
        if not self.sensor_ready():
            return
        self.busy = True

        def ended(error):
            self.busy = False
            if self.get_application():  # the window may be closed by now
                self.toast(error or "Fingerprint deleted")
                self.refresh()
            elif error:
                notify_still_active(finger)
        start_delete(self.device, finger, ended)

    def toggle_sudo(self, row, _param):
        if not self.updating:
            on = row.get_active()
            self.helper("sudo-on" if on else "sudo-off",
                        "Turned on" if on else "Turned off")

    def helper(self, action, success):
        if self.busy:
            return self.refresh()
        self.busy = True

        def done(process, result):
            self.busy = False
            try:
                ok = process.wait_check_finish(result)
            except GLib.Error:
                ok = False
            self.toast(success if ok else
                       f"Not changed. Run 'hkfg-fingerprint {action.replace('-', ' ')}' for details")
            self.refresh()
        try:
            process = Gio.Subprocess.new(["pkexec", HELPER, action], Gio.SubprocessFlags.NONE)
        except GLib.Error as e:
            self.busy = False
            self.toast(e.message)
            return
        process.wait_check_async(None, done)


def run():
    app = Adw.Application(application_id=APP_ID)
    app.connect("activate", lambda a: (a.get_active_window() or Window(a)).present())
    return app.run([])
