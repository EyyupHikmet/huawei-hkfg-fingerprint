"""Small client for fprintd, usable from both the app and the command line."""
import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

BUS = "net.reactivated.Fprint"
DEVICE = BUS + ".Device"
# Long, because enrolling may first show a password prompt.
TIMEOUT_MS = 120_000

FINGERS = [f"{side}-{finger}" for side in ("right", "left")
           for finger in ("thumb", "index-finger", "middle-finger",
                          "ring-finger", "little-finger")]

MESSAGES = {
    "enroll-completed": "Fingerprint saved",
    "enroll-stage-passed": "Good. Lift, then touch again",
    "enroll-failed": "Enrollment failed",
    "enroll-data-full": "The sensor has no space left",
    "enroll-duplicate": "This finger is already enrolled",
    "enroll-disconnected": "The sensor disconnected",
    "verify-match": "Match",
    "verify-no-match": "No match",
    "verify-disconnected": "The sensor disconnected",
}


def message(result):
    if result in MESSAGES:
        return MESSAGES[result]
    if "retry" in result or "short" in result or "centered" in result:
        return "Not read clearly. Lift, center your finger and try again"
    return "Something went wrong: " + result


def finger_label(name):
    return name.replace("-", " ").capitalize()


def error_text(error):
    return Gio.DBusError.get_remote_error(error) and \
        error.message.split(": ", 1)[-1] or error.message


def _proxy(path, interface):
    return Gio.DBusProxy.new_for_bus_sync(
        Gio.BusType.SYSTEM, Gio.DBusProxyFlags.NONE, None,
        BUS, path, interface, None)


def open_device():
    manager = _proxy("/net/reactivated/Fprint/Manager", BUS + ".Manager")
    path = manager.call_sync("GetDefaultDevice", None,
                             Gio.DBusCallFlags.NONE, 10_000, None).unpack()[0]
    return _proxy(path, DEVICE)


def device_name(device):
    value = device.get_cached_property("name")
    return value.unpack() if value else "Fingerprint sensor"


def enroll_stages(device):
    value = device.get_cached_property("num-enroll-stages")
    return max(value.unpack(), 1) if value else 16


def enrolled(device):
    try:
        return device.call_sync("ListEnrolledFingers", GLib.Variant("(s)", ("",)),
                                Gio.DBusCallFlags.NONE, 10_000, None).unpack()[0]
    except GLib.Error as e:
        if (Gio.DBusError.get_remote_error(e) or "").endswith("NoEnrolledPrints"):
            return []
        raise


class Operation:
    """One enroll, verify or delete, from Claim to Release.

    on_status(result, done) reports progress. on_end(error) is called exactly
    once, after the sensor is released; error is None on success.
    """

    def __init__(self, device, on_status, on_end):
        self.device = device
        self.on_status = on_status
        self.on_end = on_end
        self.kind = None
        self.claimed = self.started = self.ending = False
        self.handler = device.connect("g-signal", self._signal)

    def enroll(self, finger):
        self._begin("Enroll", finger)

    def verify(self, finger):
        self._begin("Verify", finger)

    def delete(self, finger):
        self._begin("Delete", finger)

    def cancel(self):
        if not self.ending:
            self._finish(None)

    def _call(self, method, args, then):
        def done(proxy, result):
            try:
                proxy.call_finish(result)
            except GLib.Error as e:
                then(error_text(e))
            else:
                then(None)
        self.device.call(method, args,
                         Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,
                         TIMEOUT_MS, None, done)

    def _begin(self, kind, finger):
        self.kind = kind
        args = GLib.Variant("(s)", (finger,))

        def claimed(error):
            if error:
                return self._finish(error)
            self.claimed = True
            if self.ending:
                return self._release(None)
            if kind == "Delete":
                return self._call("DeleteEnrolledFinger", args, self._finish)
            self._call(kind + "Start", args, started)

        def started(error):
            if error:
                return self._finish(error)
            self.started = True
            if self.ending:
                self._stop(None)

        self._call("Claim", GLib.Variant("(s)", ("",)), claimed)

    def _signal(self, _proxy, _sender, name, params):
        if self.ending or name != f"{self.kind}Status":
            return
        result, done = params.unpack()
        self.on_status(result, done)
        if done:
            self.started = True
            self._finish(None)

    def _finish(self, error):
        if self.ending:
            # Cancelled while a call was in flight: clean up now it returned.
            if self.claimed:
                self._release(error)
            else:
                self._end(error)
            return
        self.ending = True
        if self.started:
            self._stop(error)
        elif self.claimed and (error or self.kind == "Delete"):
            self._release(error)
        elif error:
            self._end(error)
        # Otherwise a call is still in flight, and its reply does the cleanup.

    def _stop(self, error):
        self._call(self.kind + "Stop", None, lambda _e: self._release(error))

    def _release(self, error):
        self._call("Release", None, lambda _e: self._end(error))

    def _end(self, error):
        if self.handler:
            self.device.disconnect(self.handler)
            self.handler = 0
            self.on_end(error)
