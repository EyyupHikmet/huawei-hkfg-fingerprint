"""Runs the shell scripts against stubs. Nothing here touches the real system."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = ("setup.sh", "provision-key.sh", "uninstall.sh", "libexec/helper",
           "libexec/install-root.sh", "data/hkfg-fingerprint")
NOT_ROOT = unittest.skipIf(os.geteuid() == 0, "must not run as root")


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


def stub(folder, name, body):
    write(folder / name, "#!/bin/sh\n" + body + "\n", 0o755)


def run(args, **kwargs):
    if "input" not in kwargs:
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(args, capture_output=True, text=True, timeout=30, **kwargs)


def rewritten(name, root):
    """A script's text with every absolute path moved under root, checked."""
    text = re.sub(r"(?<![\w.$}*])/(usr|etc|var|lib|sys)\b",
                  lambda m: f"{root}{m[0]}", (REPO / name).read_text())
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    code = re.sub(r'"\$\w+"', "X", code)
    for path in re.findall(r"(?<![\w.$}*])/[A-Za-z][\w./-]*", code):
        if path not in ("/dev/null", "/dev/gxfp") and not path.startswith(f"{root}/"):
            raise AssertionError(f"{name} would touch {path}")
    return text


class Syntax(unittest.TestCase):
    def test_every_script_parses(self):
        for name in SCRIPTS:
            with self.subTest(name):
                self.assertEqual(run(["sh", "-n", str(REPO / name)]).returncode, 0)


@NOT_ROOT
class ProvisionKey(unittest.TestCase):
    def provision(self, sudo):
        with tempfile.TemporaryDirectory() as d:
            stub(Path(d, "bin"), "sudo", sudo)
            env = {"HOME": d, "PATH": f"{d}/bin:/usr/bin:/bin"}
            done = run(["sh", str(REPO / "provision-key.sh")], env=env, cwd=d)
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("REPLACE", done.stdout + done.stderr)
        return done.stderr

    def test_refused_sudo_is_not_absent(self):
        self.assertIn("Couldn't check for an existing key. Nothing was changed.",
                      self.provision("exit 1"))

    def test_no_answer_is_not_absent(self):
        self.assertIn("Couldn't check for an existing key.", self.provision("exit 0"))

    def test_present_key_stops(self):
        self.assertIn("already has a sensor key", self.provision("echo present"))


@NOT_ROOT
class ProvisionKeyRootCommand(unittest.TestCase):
    """Runs the command handed to sudo, on a copy that only knows temporary paths."""

    def provision(self, key_exists):
        with tempfile.TemporaryDirectory() as d:
            text = (REPO / "provision-key.sh").read_text()
            text = re.sub(r"(?m)^TOOL=.*$", f"TOOL={d}/missing-tool", text)
            text = re.sub(r"(?m)^DEST=.*$", f"DEST={d}/key", text)
            text = text.replace("/var/lib", f"{d}/var/lib")
            self.assertNotRegex(text, rf"(?<!{d})/var/lib|/usr/local")
            write(Path(d, "provision-key.sh"), text)
            stub(Path(d, "bin"), "sudo", '[ "$1" = sh ] || exit 99\nexec "$@"')
            if key_exists:
                write(Path(d, "key"), "key")
            env = {"HOME": d, "PATH": f"{d}/bin:/usr/bin:/bin"}
            done = run(["sh", "provision-key.sh"], env=env, cwd=d)
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("REPLACE", done.stdout + done.stderr)
        return done.stderr

    def test_present(self):
        self.assertIn("already has a sensor key", self.provision(True))

    def test_absent_gets_past_the_check(self):
        self.assertEqual(self.provision(False), "Run ./setup.sh first.\n")


@NOT_ROOT
class ProvisionKeyUpload(unittest.TestCase):
    """Goes past the REPLACE prompt, so only with a stub tool and temporary paths."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = d = Path(temp.name)
        self.save, self.dest = d / "save", d / "var/lib/fprintd/gxfp/key"
        self.marker = self.save / "linux-psk.uploaded"
        text = (REPO / "provision-key.sh").read_text()
        for name, value in (("TOOL", d / "tool"), ("DEST", self.dest), ("SAVE", self.save)):
            text, count = re.subn(rf"(?m)^{name}=.*$", f"{name}={value}", text)
            self.assertEqual(count, 1)
        text = text.replace("/var/lib/fprintd/gxfp\n", f"{self.dest.parent}\n")
        text = text.replace("/dev/gxfp", "/dev/null")
        self.assertNotRegex(text, rf"(?<!{d})/var/lib|/usr/local|/dev/gxfp|\$HOME")
        write(d / "provision-key.sh", text)
        write(d / "tool", f"""#!/bin/sh
case $1 in
  --build-bb010002) echo blob > "$2"; printf %032d 0 > "$4" ;;
  --upload-bb010002) [ ! -e {self.marker} ] && [ -z "${{FAIL:-}}" ] ;;
  *) exit 98 ;;
esac
""", 0o755)
        stub(d / "bin", "sudo", f'case $1 in\n  sh|install|{d}/tool) exec "$@" ;;\n'
             '  systemctl) exit 0 ;;\n  *) exit 99 ;;\nesac')
        for name in ("systemctl", "sync"):
            stub(d / "bin", name, "exit 0")

    def provision(self, answer="", **env):
        env.update(HOME=str(self.dir), PATH=f"{self.dir}/bin:/usr/bin:/bin")
        return run(["sh", "provision-key.sh"], env=env, cwd=self.dir, input=answer)

    def saved_key_message(self):
        done = self.provision()
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("REPLACE", done.stdout + done.stderr)
        self.assertNotRegex(done.stderr.lower(), "delete|remove")
        self.assertIn(f"  sudo install -D -m 0600 {self.save}/linux-psk.bin {self.dest} "
                      "&& sudo systemctl restart fprintd\n", done.stderr)
        return done.stderr

    def test_saved_key_that_was_uploaded(self):
        write(self.marker, "")  # left from another key, so it says nothing about this one
        done = self.provision("REPLACE\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.dest.read_bytes(), (self.save / "linux-psk.bin").read_bytes())
        self.dest.unlink()
        message = self.saved_key_message()
        self.assertIn("The saved key is on the sensor.", message)
        self.assertNotIn("known", message)

    def test_failed_upload(self):
        done = self.provision("REPLACE\n", FAIL="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"Keep the key in {self.save}", done.stderr)
        self.assertIn("run this script again", done.stderr)
        self.assertNotIn("Done", done.stdout)
        self.assertTrue((self.save / "linux-psk.bin").exists())
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.dest.exists())
        message = self.saved_key_message()
        self.assertIn("It isn't known whether the saved key reached the sensor.", message)
        self.assertIn("  hkfg-fingerprint enroll\n", message)
        self.assertIn("before writing another key", message)
        self.assertIn("https://github.com/EyyupHikmet/huawei-hkfg-fingerprint/issues", message)


@NOT_ROOT
class Uninstall(unittest.TestCase):
    def test_removes_what_dkms_leaves_behind(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "root")
            write(Path(d, "uninstall.sh"), rewritten("uninstall.sh", root))
            modules = [root / "lib/modules" / k / "updates/dkms" for k in ("1-generic", "2-generic")]
            write(modules[0] / "gxfp.ko.zst", "")
            write(modules[1] / "gxfp.ko", "")
            write(modules[1] / "other.ko", "")
            write(root / "var/lib/dkms/gxfp/0.1.0/source", "")
            write(root / "var/lib/dkms/other/source", "")
            write(root / "var/lib/fprintd/gxfp/psk_raw32.bin", "key")
            for suffix in ("", ".old", ".discard"):
                write(root / f"usr/src/gxfp-0.1.0{suffix}/a.c", "")
            log = Path(d, "log")
            stub(Path(d, "bin"), "id", "echo 0")
            for name in ("pam-auth-update", "systemctl", "modprobe", "dkms"):
                stub(Path(d, "bin"), name, "exit 0")
            stub(Path(d, "bin"), "depmod", f'find "{root}" -name "gxfp.ko*" > "{log}"')
            done = run(["sh", "uninstall.sh"], cwd=d, env={"PATH": f"{d}/bin:/usr/bin:/bin"})
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(log.read_text(), "", "depmod ran with the module still there")
            left = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
        self.assertEqual(left, ["lib/modules/2-generic/updates/dkms/other.ko",
                                "var/lib/dkms/other/source",
                                "var/lib/fprintd/gxfp/psk_raw32.bin"])


class Launcher(unittest.TestCase):
    def test_ignores_modules_in_the_current_folder(self):
        with tempfile.TemporaryDirectory() as d:
            text = (REPO / "data/hkfg-fingerprint").read_text()
            text = text.replace("/usr/local/lib/hkfg-fingerprint", str(REPO))
            self.assertNotIn("/usr/local", text)
            write(Path(d, "launcher"), text)
            write(Path(d, "argparse.py"), "raise SystemExit('planted module ran')\n")
            done = run(["sh", "launcher", "--version"], cwd=d)
        self.assertEqual((done.returncode, done.stdout), (0, "0.1.0\n"), done.stderr)


@NOT_ROOT
class InstallRoot(unittest.TestCase):
    FAILED = "The driver didn't build."
    KEPT = "The one already installed was kept."
    NOT_INSTALLED = "The driver was built but couldn't be installed. Run ./setup.sh again."

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.root = self.dir / "root"
        self.src = self.root / "usr/src/gxfp-0.1.0"
        self.old = self.root / "usr/src/gxfp-0.1.0.old"
        self.discard = self.root / "usr/src/gxfp-0.1.0.discard"
        self.log = self.dir / "dkms.log"
        (self.root / "usr/share/polkit-1/actions").mkdir(parents=True)

        repo = self.dir / "repo"
        for name in ("hkfg_fingerprint", "libexec", "data"):
            shutil.copytree(REPO / name, repo / name)
        self.script = repo / "libexec/install-root.sh"
        self.script.write_text(rewritten("libexec/install-root.sh", self.root))

        write(self.dir / "driver/kernel/new.c", "new")
        write(self.dir / "driver/build/libfprint/libfprint/libfprint-2.so.2.0.0", "lib")
        write(self.dir / "driver/build/userspace/gxfp_psk_tool", "tool")

        bin_ = self.dir / "bin"
        stub(bin_, "id", "echo 0")
        stub(bin_, "dkms", f'echo "$*" >> "{self.log}"\n'
             '[ "$1" != "${INTERRUPT:-none}" ] || kill -INT $PPID\n'
             'case $1 in\n'
             '  status) printf %s "${STATUS:-}" ;;\n'
             '  "${FAIL:-none}") exit 7 ;;\n'
             'esac')
        for name in ("depmod", "chown", "make", "systemctl"):
            stub(bin_, name, "exit 0")
        self.loaded = self.root / "sys/module/gxfp"
        stub(bin_, "modprobe", f'mkdir -p "{self.loaded}"')
        stub(bin_, "modinfo", '[ -n "${INSTALLED:-}" ]')
        # KILL_RM stops the script partway through deleting a set-aside folder.
        stub(bin_, "rm", 'case "${KILL_RM:-}:$2" in\n'
             '  1:*0.1.0.*) [ ! -d "$2" ] || { /bin/rm -f "$2"/*; kill -9 $PPID; exit 1; } ;;\n'
             'esac\n'
             'exec /bin/rm "$@"')

    def install(self, **env):
        env["PATH"] = f"{self.dir}/bin:/usr/bin:/bin"
        return run(["sh", str(self.script), str(self.dir / "driver")], env=env)

    def dkms_calls(self):
        return [line.split()[0] for line in self.log.read_text().splitlines()]

    def names(self, folder):
        return sorted(p.name for p in folder.iterdir())

    def test_failed_build_keeps_the_old_source(self):
        write(self.src / "old.c", "old")
        done = self.install(FAIL="build", STATUS="gxfp/0.1.0: installed", INSTALLED="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(f"{self.FAILED} {self.KEPT}\n", done.stderr)
        self.assertEqual(self.names(self.src), ["old.c"])
        self.assertFalse(self.old.exists())
        self.assertEqual(self.dkms_calls(), ["status", "build"])

    def test_failed_add_keeps_the_old_source(self):
        write(self.src / "old.c", "old")
        done = self.install(FAIL="add")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(self.FAILED, done.stderr)
        self.assertEqual(self.names(self.src), ["old.c"])
        self.assertFalse(self.old.exists())

    def test_failed_first_installs_claim_nothing(self):
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                done = self.install(FAIL="build")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(self.FAILED, done.stderr)
                self.assertNotIn(self.KEPT, done.stderr)

    def test_failed_install_is_reported_as_such(self):
        write(self.src / "old.c", "old")
        done = self.install(FAIL="install", INSTALLED="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(self.NOT_INSTALLED, done.stderr)
        self.assertNotIn(self.FAILED, done.stderr)
        self.assertNotIn("kept", done.stderr)
        self.assertEqual(self.names(self.src), ["old.c"])
        self.assertFalse(self.old.exists())

    def test_source_left_by_an_interrupted_run_is_kept(self):
        write(self.old / "old.c", "old")
        write(self.src / "half.c", "half copied")
        done = self.install(FAIL="build", STATUS="gxfp/0.1.0: installed")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.names(self.src), ["old.c"])
        self.assertFalse(self.old.exists())

    def test_success_builds_then_installs(self):
        write(self.src / "old.c", "old")
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.names(self.src), ["new.c"])
        self.assertFalse(self.old.exists())
        self.assertFalse(self.discard.exists())
        self.assertEqual(self.dkms_calls(), ["status", "add", "build", "install"])
        calls = self.log.read_text().splitlines()
        self.assertIn("build -m gxfp -v 0.1.0 --force", calls)
        self.assertIn("install -m gxfp -v 0.1.0 --force", calls)

    def test_asks_for_a_restart_only_if_the_driver_was_loaded(self):
        text = "Restart the PC to use the updated driver.\n"
        self.assertNotIn(text, self.install().stdout)
        self.assertTrue(self.loaded.exists())
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.endswith(text), done.stdout)

    def test_success_when_already_registered_does_not_add(self):
        done = self.install(STATUS="gxfp/0.1.0: installed")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.dkms_calls(), ["status", "build", "install"])

    def test_success_clears_folders_left_by_earlier_runs(self):
        write(self.old / "old.c", "old")
        write(self.src / "half.c", "half copied")
        write(self.discard / "stale.c", "stale")
        done = self.install()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.names(self.src), ["new.c"])
        self.assertFalse(self.old.exists())
        self.assertFalse(self.discard.exists())

    def test_signal_during_a_successful_install_keeps_the_new_source(self):
        write(self.src / "old.c", "old")
        done = self.install(INTERRUPT="install")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.names(self.src), ["new.c"])
        self.assertFalse(self.old.exists())

    def test_kill_while_deleting_leaves_nothing_to_restore(self):
        write(self.src / "old.c", "old")
        self.assertNotEqual(self.install(KILL_RM="1").returncode, 0)
        self.assertFalse(self.old.exists())
        done = self.install(FAIL="build", STATUS="gxfp/0.1.0: installed")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.names(self.src), ["new.c"])
        self.assertFalse(self.discard.exists())


if __name__ == "__main__":
    unittest.main()
