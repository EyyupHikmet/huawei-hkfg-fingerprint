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
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=30, **kwargs)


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


class Uninstall(unittest.TestCase):
    def test_removes_every_source_folder(self):
        text = (REPO / "uninstall.sh").read_text()
        for suffix in ("", ".old", ".discard"):
            self.assertRegex(text, rf"rm -rf .*/usr/src/gxfp-0\.1\.0{re.escape(suffix)}(\s|$)")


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
        text = re.sub(r"/(usr/src|usr/local|usr/share|etc|var/lib)\b",
                      lambda m: f"{self.root}{m[0]}", self.script.read_text())
        self.assert_contained(text)
        self.script.write_text(text)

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
        for name in ("depmod", "chown", "make", "systemctl", "modprobe"):
            stub(bin_, name, "exit 0")
        stub(bin_, "modinfo", '[ -n "${INSTALLED:-}" ]')
        # KILL_RM stops the script partway through deleting a set-aside folder.
        stub(bin_, "rm", 'case "${KILL_RM:-}:$2" in\n'
             '  1:*0.1.0.*) [ ! -d "$2" ] || { /bin/rm -f "$2"/*; kill -9 $PPID; exit 1; } ;;\n'
             'esac\n'
             'exec /bin/rm "$@"')

    def assert_contained(self, text):
        """No absolute path in the copy may point outside the temporary folder."""
        code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        code = re.sub(r'"\$\w+"', "X", code)
        for path in re.findall(r"(?<![\w.$}])/[A-Za-z][\w./-]*", code):
            if path not in ("/dev/null", "/dev/gxfp"):
                self.assertTrue(path.startswith(f"{self.root}/"), path)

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
