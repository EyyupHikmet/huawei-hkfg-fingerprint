"""Read-only checks. Nothing here needs root or changes the system."""
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

MODEL = "HKFG-XX"
SENSOR = "GXFP5130"
LIBRARY = "usr/local/lib/gxfp-fprint/libfprint-2.so.2"
DROPIN = "etc/systemd/system/fprintd.service.d/gxfp.conf"

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    name: str
    state: str
    detail: str


def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ""


def _run(*cmd):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                           env={**os.environ, "LC_ALL": "C"})
        return p.returncode, p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def pam_enabled(text):
    """True if common-auth has an active pam_fprintd line."""
    return any(re.match(r"\s*auth\s.*\bpam_fprintd\.so\b", line)
               for line in text.splitlines())


def sudo_enabled(root="/"):
    return pam_enabled(_read(Path(root) / "etc/pam.d/common-auth"))


def missing_libraries(ldd_output):
    return re.findall(r"^\s*(\S+) => not found", ldd_output, re.M)


def collect(root="/", run=_run, release=None):
    root = Path(root)
    release = release or os.uname().release
    checks = []

    def add(name, good, yes, no, bad=FAIL):
        checks.append(Check(name, OK if good else bad, yes if good else no))

    model = _read(root / "sys/class/dmi/id/product_name")
    add("Laptop model", model == MODEL, model,
        f"{model or 'unknown'}: this tool is only tested on {MODEL}", WARN)

    add("Sensor", (root / f"sys/bus/acpi/devices/{SENSOR}:00").exists(),
        f"Goodix {SENSOR} found", f"Goodix {SENSOR} not found")

    code, _ = run("modinfo", "-k", release, "gxfp")
    add("Kernel driver", code == 0, f"installed for {release}",
        f"not installed for {release}; try Repair")

    add("Driver loaded", (root / "dev/gxfp").exists(),
        "/dev/gxfp is present", "/dev/gxfp is missing; try Repair")

    library = root / LIBRARY
    if not library.exists():
        checks.append(Check("Fingerprint library", FAIL, "not installed; run setup.sh"))
    else:
        _, out = run("ldd", str(library))
        missing = missing_libraries(out)
        add("Fingerprint library", not missing, "installed",
            "needs rebuilding with setup.sh, missing " + ", ".join(missing))

    add("Service settings", (root / DROPIN).exists(), "installed",
        "missing; run setup.sh")
    return checks


def healthy(checks):
    return all(c.state != FAIL for c in checks)
