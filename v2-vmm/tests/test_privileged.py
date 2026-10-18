from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_exit_status import LauncherFixture, VMM_DIR
from test_host_smoke import PRIV_SOURCES, priv_stamp


def write_command(path, body):
    path.write_text("#!/usr/bin/env bash\nset -eu\n" + body)
    path.chmod(0o755)


class HelperFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-priv-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.staging = self.root / "staging"
        self.staging.mkdir()
        self.calls = self.root / "calls"
        self.calls.write_text("")
        self.project = self.root / "project"
        self.project.mkdir()
        self.config = self.root / "config"
        self.config.mkdir()
        for tool in ("exportfs", "mount", "umount"):
            write_command(self.bin / tool, f'printf "{tool} %s\\n" "$*" >> "$TEST_CALLS"\n')
        write_command(self.bin / "ip", '[ -z "${TEST_NO_TAP:-}" ]\n')
        self.helper_dir = self.root / "priv"
        self.helper_dir.mkdir()
        shutil.copy(VMM_DIR / "vmm-priv", self.helper_dir / "vmm-priv")
        for name in PRIV_SOURCES[1:]:
            write_command(
                self.helper_dir / name,
                f'printf "{name} SUDO_USER=%s%s\\n" "${{SUDO_USER:-}}" "${{TAP_POOL_SIZE:+ TAP_POOL_SIZE=$TAP_POOL_SIZE}}" >> "$TEST_CALLS"\n',
            )
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "TEST_CALLS": str(self.calls),
            "VMM_PRIV_STAGING_ROOT": str(self.staging),
            "SUDO_UID": "4242",
            "SUDO_GID": "4343",
            "SUDO_USER": "alice",
        }

    def helper(self, *args, **env):
        return subprocess.run(
            ["bash", str(self.helper_dir / "vmm-priv"), *args],
            env=dict(self.env, **env), capture_output=True, text=True, timeout=10,
        )


class HelperTests(HelperFixture):
    def test_export_derives_everything_from_the_slot_and_caller(self):
        link = self.root / "link"
        link.symlink_to(self.project)
        result = self.helper("export", "3", str(link), str(self.config))
        self.assertEqual(result.returncode, 0, result.stderr)
        staging = self.staging / "3" / "project"
        config = self.staging / "3" / "config"
        self.assertEqual(result.stdout.splitlines(), [str(staging), str(config)])
        self.assertTrue(staging.is_dir())
        self.assertTrue(config.is_dir())
        calls = self.calls.read_text().splitlines()
        self.assertIn(f"mount --no-canonicalize --bind /proc/self/fd/3 {staging}", calls)
        self.assertIn(f"mount --no-canonicalize --bind /proc/self/fd/4 {config}", calls)
        self.assertEqual((self.staging / "3").stat().st_mode & 0o777, 0o700)
        opts = "rw,sync,no_subtree_check,sec=sys,all_squash,anonuid=4242,anongid=4343"
        self.assertIn(f"exportfs -o {opts},fsid=103 172.16.0.13:{staging}", calls)
        self.assertIn(f"exportfs -o {opts},fsid=403 172.16.0.13:{config}", calls)

    def test_export_rejects_bad_arguments(self):
        afile = self.root / "file"
        afile.write_text("x")
        inside = self.staging / "inside"
        inside.mkdir()
        p, c = str(self.project), str(self.config)
        cases = {
            "non-numeric slot": ("export", "abc", p, c),
            "negative slot": ("export", "-1", p, c),
            "injected slot": ("export", "1;x", p, c),
            "huge slot": ("export", "9999", p, c),
            "relative project": ("export", "0", "project", c),
            "missing project": ("export", "0", str(self.root / "nope"), c),
            "file project": ("export", "0", str(afile), c),
            "filesystem root": ("export", "0", "/", c),
            "staging root": ("export", "0", str(inside), c),
            "no config": ("export", "0", p),
            "relative config": ("export", "0", p, "config"),
            "missing config": ("export", "0", p, str(self.root / "nope")),
            "file config": ("export", "0", p, str(afile)),
            "root config": ("export", "0", p, "/"),
            "staging config": ("export", "0", p, str(inside)),
            "extra args": ("export", "0", p, c, "x"),
            "unknown command": ("chmod", "0"),
            "no command": (),
        }
        for name, args in cases.items():
            with self.subTest(name):
                result = self.helper(*args)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(self.calls.read_text(), "")

    def test_export_rejects_project_the_caller_cannot_read(self):
        locked = self.root / "locked"
        locked.mkdir()
        (locked / "inner").mkdir()
        locked.chmod(0o000)
        self.addCleanup(locked.chmod, 0o755)
        for path in (locked, locked / "inner"):
            for args in ((str(path), str(self.config)), (str(self.project), str(path))):
                with self.subTest(args=args):
                    result = self.helper("export", "0", *args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.calls.read_text(), "")

    def test_export_requires_existing_tap_and_sudo_caller(self):
        for name, env in {
            "missing tap": {"TEST_NO_TAP": "1"},
            "no SUDO_UID": {"SUDO_UID": ""},
            "root caller": {"SUDO_UID": "0"},
        }.items():
            with self.subTest(name):
                result = self.helper("export", "0", str(self.project), str(self.config), **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls.read_text(), "")

    def test_unexport_tears_down_the_slot(self):
        exported = self.helper("export", "2", str(self.project), str(self.config))
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.calls.write_text("")
        result = self.helper("unexport", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        for kind in ("project", "config"):
            staging = self.staging / "2" / kind
            self.assertIn(f"exportfs -u 172.16.0.12:{staging}", self.calls.read_text())
        self.assertFalse((self.staging / "2").exists())

    def test_setup_and_teardown_run_the_installed_scripts(self):
        for args, expected in {
            ("setup-net",): ["setup-net.sh SUDO_USER=alice"],
            ("setup-net", "16"): ["setup-net.sh SUDO_USER=alice TAP_POOL_SIZE=16"],
            ("setup-nfs",): ["setup-nfs.sh SUDO_USER=alice"],
            ("teardown",): ["teardown-nfs.sh SUDO_USER=alice", "teardown-net.sh SUDO_USER=alice"],
        }.items():
            with self.subTest(args):
                self.calls.write_text("")
                result = self.helper(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.calls.read_text().splitlines(), expected)

    def test_setup_rejects_bad_arguments(self):
        for args in (("setup-net", "0"), ("setup-net", "201"), ("setup-net", "abc"),
                     ("setup-net", "8;x"), ("setup-net", "-1"), ("setup-net", "8", "8"),
                     ("setup-nfs", "8"), ("teardown", "8")):
            with self.subTest(args):
                result = self.helper(*args, TAP_POOL_SIZE="99")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls.read_text(), "")


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="vmm-install-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.calls.write_text("")
        write_command(self.bin / "chown", 'printf "chown %s\\n" "$*" >> "$TEST_CALLS"\n')
        write_command(
            self.bin / "visudo",
            'printf "visudo %s\\n" "$*" >> "$TEST_CALLS"; [ -z "${TEST_VISUDO_FAIL:-}" ]\n',
        )
        self.priv = self.root / "libexec" / "copilot-wrapper-v2"
        self.sudoers = self.root / "sudoers.d" / "copilot-wrapper-v2"
        self.sudoers.parent.mkdir()
        self.env = {
            "PATH": f"{self.bin}:/usr/bin:/bin",
            "TEST_CALLS": str(self.calls),
            "PRIV_DIR": str(self.priv),
            "SUDOERS_FILE": str(self.sudoers),
            "SUDO_USER": "alice",
            "INSTALL_PRIVILEGED_TEST": "1",
        }

    def install(self, *args, **env):
        return subprocess.run(
            ["bash", str(VMM_DIR / "install-privileged.sh"), *args],
            env=dict(self.env, **env), capture_output=True, text=True, timeout=10,
        )

    def test_install_copies_helper_and_grants_only_it(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        for name in PRIV_SOURCES:
            self.assertEqual(
                (self.priv / name).read_bytes(), (VMM_DIR / name).read_bytes(), name
            )
            self.assertEqual((self.priv / name).stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.priv / "VERSION").read_text().strip(), priv_stamp(VMM_DIR))
        self.assertEqual(
            self.sudoers.read_text(),
            f"alice ALL=(root) NOPASSWD: {self.priv}/vmm-priv\n",
        )
        self.assertEqual(self.sudoers.stat().st_mode & 0o777, 0o440)
        calls = self.calls.read_text()
        self.assertIn(f"chown -R root:root {self.priv}", calls)
        self.assertIn("visudo -cf ", calls)

    def test_invalid_sudoers_is_not_installed(self):
        result = self.install(TEST_VISUDO_FAIL="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.sudoers.exists())
        self.assertEqual(list(self.sudoers.parent.iterdir()), [])

    def test_requires_root_and_a_target_user(self):
        result = self.install(INSTALL_PRIVILEGED_TEST="")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("root", result.stderr)
        for user in ("", "root", "bad user"):
            with self.subTest(user=user):
                result = self.install(SUDO_USER=user)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.sudoers.exists())

    def test_uninstall_removes_everything(self):
        self.assertEqual(self.install().returncode, 0)
        result = self.install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.priv.exists())
        self.assertFalse(self.sudoers.exists())


class LauncherHelperTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.priv = self.root / "priv"
        self.priv.mkdir()
        for name in PRIV_SOURCES:
            shutil.copy(VMM_DIR / name, self.priv / name)
        (self.priv / "VERSION").write_text(priv_stamp(VMM_DIR) + "\n")
        # Like sudo with a NOPASSWD rule for the helper only.
        self.write_command(
            self.bin / "sudo",
            f"""
printf 'sudo %s\\n' "$*" >> "$TEST_CALLS"
helper={self.priv}/vmm-priv
if [ "$*" = "-n -l $helper" ]; then [ -z "${{TEST_NO_RULE:-}}" ]; exit; fi
[ "${{1:-}}" != "-n" ] || shift
case "${{1:-}}" in
  */vmm-priv) SUDO_UID=$(id -u) SUDO_GID=$(id -g) SUDO_USER=$(id -un) exec "$@" ;;
  -v) exit 0 ;;
  *) echo "Unexpected sudo command: $*" >&2; exit 99 ;;
esac
""",
        )
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.env.update(VMM_PRIV_DIR=str(self.priv), TEST_META_DIR=str(self.meta))

    def sudo_calls(self):
        return [l for l in self.calls.read_text().splitlines() if l.startswith("sudo ")]

    def test_installed_helper_needs_no_password(self):
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        helper = self.priv / "vmm-priv"
        staging = self.staging / "0" / "project"
        self.assertEqual(
            self.sudo_calls(),
            [
                f"sudo -n -l {helper}",
                f"sudo -n {helper} export 0 {self.project} {self.config}",
                f"sudo -n {helper} unexport 0",
            ],
        )
        self.assertIn(f"--bind /proc/self/fd/3 {staging}", self.calls.read_text())
        self.assertEqual((self.meta / "project_export").read_text().strip(), str(staging))
        self.assertEqual(
            (self.meta / "config_export").read_text().strip(), str(self.staging / "0" / "config")
        )
        self.assertFalse((self.staging / "0").exists())
        self.assertNotIn("install-privileged", result.stderr)

    def test_helper_used_for_teardown(self):
        self.env["AUTO_TEARDOWN"] = "1"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sudo -n {self.priv}/vmm-priv teardown", self.sudo_calls())

    def test_helper_used_for_per_boot_setup(self):
        # Stand-in setup-nfs.sh (same in repo copy and install, so the stamp matches).
        for directory in (self.vm, self.priv):
            self.write_command(
                directory / "setup-nfs.sh", f'touch {self.staging}/nfs-ready\n'
            )
        (self.priv / "VERSION").write_text(priv_stamp(self.priv) + "\n")
        (self.staging / "nfs-ready").unlink()
        del self.env["NO_AUTO_SETUP"]
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"sudo -n {self.priv}/vmm-priv setup-nfs", self.sudo_calls())
        self.assertNotIn("sudo -v", self.sudo_calls())

    def test_falls_back_to_sudo_with_a_hint(self):
        version = (self.priv / "VERSION").read_text()
        for name, change in {
            "stale install": lambda: (self.priv / "VERSION").write_text("old\n"),
            "no sudoers rule": lambda: self.env.update(TEST_NO_RULE="1"),
            "not installed": lambda: shutil.rmtree(self.priv),
        }.items():
            with self.subTest(name):
                self.calls.write_text("")
                (self.priv / "VERSION").write_text(version)
                self.env.pop("TEST_NO_RULE", None)
                change()
                result = self.run_launcher(0, 1, "")
                self.assertEqual(result.returncode, 0, result.stderr)
                calls = self.sudo_calls()
                self.assertIn("sudo -v", calls)
                self.assertIn(f"sudo -n {self.vm}/vmm-priv export 0 {self.project} {self.config}", calls)
                self.assertFalse([c for c in calls if f"{self.priv}/vmm-priv " in c], calls)
                if name == "no sudoers rule":
                    self.assertIn(f"sudo -n -l {self.priv}/vmm-priv", calls)
                self.assertIn("sudo ./install-privileged.sh", result.stderr)



class StopTests(LauncherFixture):
    def test_stop_cleans_both_exports_of_a_killed_run(self):
        firecracker = self.bin / "firecracker"
        shutil.copy("/bin/sleep", firecracker)
        vmm = subprocess.Popen([str(firecracker), "30"])
        self.addCleanup(vmm.kill)
        run = self.vm / "run"
        run.mkdir()
        (run / "fc-0.pid").write_text(f"{vmm.pid}\n")
        for kind in ("project", "config"):
            (self.staging / "0" / kind).mkdir(parents=True)
        result = subprocess.run(
            ["bash", str(self.vm / "stop.sh"), "0"],
            env=self.env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        vmm.wait(timeout=5)
        calls = self.calls.read_text()
        for kind in ("project", "config"):
            self.assertIn(f"exportfs -u 172.16.0.10:{self.staging}/0/{kind}", calls)
        self.assertFalse((self.staging / "0").exists())
        self.assertNotIn("config merge", result.stdout)

if __name__ == "__main__":
    unittest.main()
