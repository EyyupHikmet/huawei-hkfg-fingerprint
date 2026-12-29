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


class Launcher(unittest.TestCase):
    def test_ignores_modules_in_the_current_folder(self):
        with tempfile.TemporaryDirectory() as d:
            text = (REPO / "data/hkfg-fingerprint").read_text()
            write(Path(d, "launcher"),
                  text.replace("/usr/local/lib/hkfg-fingerprint", str(REPO)))
            write(Path(d, "argparse.py"), "raise SystemExit('planted module ran')\n")
            done = run(["sh", "launcher", "--version"], cwd=d)
        self.assertEqual((done.returncode, done.stdout), (0, "0.1.0\n"), done.stderr)


@NOT_ROOT
class InstallRoot(unittest.TestCase):
    FAILED = "The driver didn't build. The one already installed was kept."

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.root = self.dir / "root"
        self.src = self.root / "usr/src/gxfp-0.1.0"
        self.old = self.root / "usr/src/gxfp-0.1.0.old"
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
             'case $1 in\n'
             '  status) printf %s "${STATUS:-}" ;;\n'
             '  "${FAIL:-none}") exit 7 ;;\n'
             'esac')
        for name in ("depmod", "chown", "make", "systemctl", "modprobe"):
            stub(bin_, name, "exit 0")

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
        done = self.install(FAIL="build", STATUS="gxfp/0.1.0: installed")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(self.FAILED, done.stderr)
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

    def test_failed_first_build_claims_nothing(self):
        done = self.install(FAIL="build")
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn(self.FAILED, done.stderr)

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
        self.assertEqual(self.dkms_calls(), ["status", "add", "build", "install"])
        calls = self.log.read_text().splitlines()
        self.assertIn("build -m gxfp -v 0.1.0 --force", calls)
        self.assertIn("install -m gxfp -v 0.1.0 --force", calls)


if __name__ == "__main__":
    unittest.main()
