import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_exit_status import VMM_DIR
from test_host_smoke import PRIV_SOURCES, ROOTFS_SOURCES, copy_sources, priv_stamp, rootfs_stamp

REAL_TOOLS = ("bash", "sh", "cat", "cut", "sha256sum", "id", "dirname", "mkdir", "touch", "cp", "chmod", "rm")
FAKE_TOOLS = ("iptables", "ip6tables", "flock", "realpath", "mkfs.ext4", "exportfs", "docker", "curl", "python3", "wl-copy")


class DoctorFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.vm = self.root / "vm"
        self.bin = self.root / "bin"
        self.priv = self.root / "priv"
        self.staging = self.root / "staging"
        self.kvm = self.root / "kvm"
        self.calls = self.root / "calls"
        self.net_up = self.root / "net-up"
        self.allow = self.root / "sudo-allowed"
        for d in (self.vm, self.bin, self.priv, self.staging):
            d.mkdir()

        doctor = (VMM_DIR / "doctor.sh").read_text().replace("/dev/kvm", str(self.kvm))
        (self.vm / "doctor.sh").write_text(doctor)
        copy_sources(self.vm, ("stamps.sh", *ROOTFS_SOURCES, *PRIV_SOURCES))

        for tool in REAL_TOOLS:
            (self.bin / tool).symlink_to(shutil.which(tool))
        for tool in FAKE_TOOLS:
            self.write(self.bin / tool, "exit 0")
        self.write(self.bin / "sudo", f"""
            [ "$1" = -n ] && [ "$2" = -l ] && {{ [ -e "{self.allow}" ]; exit; }}
            echo "sudo $*" >> "{self.calls}"
            [ "$1" = -n ] && shift
            exec "$@"
        """)
        self.taps = self.root / "taps"
        self.write(self.bin / "ip", f'''
            [ "$1 $2" = "link show" ] && [ -e "{self.net_up}" ] || exit 1
            n=${{3#fc-tap}}
            [ "$n" -lt "$(cat "{self.taps}" 2>/dev/null || echo 1)" ]
        ''')

        self.helper = self.write(self.root / "vmm-priv", f"""
            echo "helper $1" >> "{self.calls}"
            case "$1" in
              setup-net) touch "{self.net_up}" "{self.staging}/lan-block-v2"; [ -z "${{2:-}}" ] || echo "$2" > "{self.taps}" ;;
              setup-nfs) touch "{self.staging}/nfs-ready" ;;
            esac
        """)
        self.write(self.vm / "install-firecracker.sh", f"""
            echo install-firecracker >> "{self.calls}"
            touch "{self.vm}/vmlinux"; cp "{self.bin}/flock" "{self.vm}/firecracker"
        """)
        self.write(self.vm / "build.sh", f"""
            echo build >> "{self.calls}"
            touch "{self.vm}/rootfs.ext4"
            echo {rootfs_stamp(self.vm)} > "{self.vm}/rootfs.ext4.buildinfo"
        """)
        self.write(self.vm / "install-privileged.sh", f"""
            echo install-privileged >> "{self.calls}"
            cp "{self.helper}" "{self.priv}/vmm-priv"
            echo {priv_stamp(self.vm)} > "{self.priv}/VERSION"
            touch "{self.allow}"
        """)
        self.make_ready()

    def write(self, path, body):
        assert not path.is_symlink(), path
        path.write_text("#!/bin/bash\n" + body.strip() + "\n")
        path.chmod(0o755)
        return path

    def make_ready(self):
        self.kvm.write_text("")
        self.kvm.chmod(0o600)
        shutil.copy(self.bin / "flock", self.vm / "firecracker")
        (self.vm / "vmlinux").touch()
        (self.vm / "rootfs.ext4").touch()
        (self.vm / "rootfs.ext4.buildinfo").write_text(rootfs_stamp(self.vm) + "\n")
        shutil.copy(self.helper, self.priv / "vmm-priv")
        (self.priv / "VERSION").write_text(priv_stamp(self.vm) + "\n")
        self.allow.touch()
        self.net_up.touch()
        (self.staging / "lan-block-v2").touch()
        (self.staging / "nfs-ready").touch()

    def doctor(self, *args, **env):
        result = subprocess.run(
            ["bash", str(self.vm / "doctor.sh"), *args],
            env={
                **env,
                "PATH": str(self.bin),
                "HOME": str(self.root),
                "USER": "alice",
                "VMM_PRIV_DIR": str(self.priv),
                "STAGING_ROOT": str(self.staging),
                "SBIN_PATH": "",
            },
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        return result.returncode, result.stdout + result.stderr, calls


class DoctorCheckTests(DoctorFixture):
    def test_existing_network_with_old_policy_requires_upgrade(self):
        (self.staging / "lan-block-v2").unlink(missing_ok=True)
        (self.staging / "lan-block-v1").touch()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertIn("LAN blocking", out)
        rc, out, calls = self.doctor("--fix")
        self.assertEqual(rc, 0, out)
        self.assertIn("helper setup-net", calls)
        self.assertTrue((self.staging / "lan-block-v2").is_file())

    def test_existing_network_needs_lan_policy_upgrade(self):
        (self.staging / "lan-block-v2").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertIn("LAN blocking", out)
        rc, out, calls = self.doctor("--fix")
        self.assertEqual(rc, 0, out)
        self.assertIn("helper setup-net", calls)
        self.assertTrue((self.staging / "lan-block-v2").is_file())

    def test_ready_host_reports_ready(self):
        rc, out, calls = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertIn("Ready", out)
        self.assertNotIn("FAIL", out)
        self.assertNotIn("todo", out)
        self.assertEqual(calls, [])

    def test_missing_kvm_fails(self):
        self.kvm.unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL", out)
        self.assertIn("virtualization", out)

    @unittest.skipIf(os.geteuid() == 0, "root can open any file")
    def test_inaccessible_kvm_fails_with_group_hint(self):
        self.kvm.chmod(0)
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 1, out)
        self.assertIn("usermod -aG kvm", out)

    def test_missing_required_tool_fails_with_package(self):
        (self.bin / "flock").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 1, out)
        self.assertIn("util-linux", out)

    def test_missing_iptables_fails(self):
        (self.bin / "iptables").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 1, out)
        self.assertIn("iptables", out)

    def test_stale_rootfs_is_left_to_build(self):
        (self.vm / "rootfs.ext4.buildinfo").write_text("old\n")
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"todo .*rootfs")
        self.assertIn("build.sh", out)

    def test_stale_rootfs_without_docker_fails(self):
        (self.vm / "rootfs.ext4.buildinfo").write_text("old\n")
        (self.bin / "docker").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r"FAIL .*docker")

    def test_missing_docker_with_fresh_rootfs_only_warns(self):
        (self.bin / "docker").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"warn .*docker")

    def test_stale_helper_points_at_installer(self):
        (self.priv / "VERSION").write_text("old\n")
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"todo .*helper")
        self.assertIn(f"sudo {self.vm}/install-privileged.sh", out)

    def test_network_and_nfs_down_are_todo(self):
        self.net_up.unlink()
        (self.staging / "nfs-ready").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"todo .*network")
        self.assertRegex(out, r"todo .*NFS")
        self.assertIn("--fix", out)

    def test_reports_the_slot_count(self):
        self.taps.write_text("8\n")
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"ok +VM network \(8 slots\)")

    def test_fewer_slots_than_requested_is_todo(self):
        self.taps.write_text("8\n")
        rc, out, _ = self.doctor(TAP_POOL_SIZE="16")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"todo .*8 slots.*16")

    def test_more_slots_than_requested_is_fine(self):
        self.taps.write_text("8\n")
        rc, out, _ = self.doctor(TAP_POOL_SIZE="4")
        self.assertNotIn("todo", out)

    def test_bad_pool_size_fails(self):
        for size in ("0", "201", "abc"):
            with self.subTest(size=size):
                rc, out, _ = self.doctor(TAP_POOL_SIZE=size)
                self.assertEqual(rc, 1, out)
                self.assertRegex(out, r"FAIL .*TAP_POOL_SIZE")

    def test_optional_features_warn(self):
        (self.bin / "python3").unlink()
        (self.bin / "wl-copy").unlink()
        rc, out, _ = self.doctor()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"warn .*python3")
        self.assertRegex(out, r"warn .*clipboard")

    def test_rejects_unknown_arguments(self):
        rc, out, _ = self.doctor("--bogus")
        self.assertEqual(rc, 2, out)

    def test_refuses_to_run_as_root(self):
        (self.bin / "id").unlink()
        self.write(self.bin / "id", 'echo 0')
        rc, out, _ = self.doctor()
        self.assertNotEqual(rc, 0, out)
        self.assertIn("not as root", out)


class DoctorFixTests(DoctorFixture):
    def test_fix_provisions_everything_in_order(self):
        for path in (
            self.vm / "firecracker", self.vm / "vmlinux", self.vm / "rootfs.ext4",
            self.vm / "rootfs.ext4.buildinfo", self.priv / "vmm-priv", self.priv / "VERSION",
            self.allow, self.net_up, self.staging / "nfs-ready",
        ):
            path.unlink()
        rc, out, calls = self.doctor("--fix")
        self.assertEqual(rc, 0, out)
        self.assertIn("Ready", out)
        self.assertEqual(calls, [
            "install-firecracker",
            "build",
            f"sudo {self.vm}/install-privileged.sh",
            "install-privileged",
            f"sudo -n {self.priv}/vmm-priv setup-net",
            "helper setup-net",
            f"sudo -n {self.priv}/vmm-priv setup-nfs",
            "helper setup-nfs",
        ])

    def test_fix_grows_the_pool(self):
        self.taps.write_text("8\n")
        rc, out, calls = self.doctor("--fix", TAP_POOL_SIZE="16")
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls, [f"sudo -n {self.priv}/vmm-priv setup-net 16", "helper setup-net"])
        self.assertIn("16 slots", out)

    def test_fix_reports_a_failed_step(self):
        (self.vm / "rootfs.ext4.buildinfo").write_text("old\n")
        self.write((self.vm / "build.sh"), 'echo build >> "%s"; exit 1' % self.calls)
        rc, out, calls = self.doctor("--fix")
        self.assertEqual(rc, 1, out)
        self.assertEqual(calls, ["build"])
        self.assertNotIn("Nothing blocks", out)

    def test_fix_does_nothing_when_ready(self):
        rc, out, calls = self.doctor("--fix")
        self.assertEqual(rc, 0, out)
        self.assertEqual(calls, [])

    def test_fix_cannot_fix_kvm(self):
        self.kvm.unlink()
        rc, out, _ = self.doctor("--fix")
        self.assertEqual(rc, 1, out)


if __name__ == "__main__":
    unittest.main()
