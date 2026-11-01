import fcntl
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_exit_status import VMM_DIR, LauncherFixture


class SlotTests(LauncherFixture):
    # The fixture's TAP_POOL_SIZE=1 must no longer cap the launcher: it uses
    # however many taps setup-net.sh created.
    def setUp(self):
        super().setUp()
        self.write_command(
            self.bin / "ip",
            'case "$*" in "link show fc-tap"*) n=${3#fc-tap}; [ "$n" -lt "${TEST_TAPS}" ] ;; esac\n',
        )
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.env["TEST_META_DIR"] = str(self.meta)
        (self.vm / "run" / "locks").mkdir(parents=True)

    def hold(self, *slots):
        for slot in slots:
            f = open(self.vm / "run" / "locks" / f"fc-tap{slot}.lock", "w")
            self.addCleanup(f.close)
            fcntl.flock(f, fcntl.LOCK_EX)

    def test_uses_every_tap_that_exists(self):
        self.env["TEST_TAPS"] = "3"
        self.hold(0, 1)
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.meta / "guest_ip").read_text(), "172.16.0.12\n")

    def test_all_busy_explains_how_to_grow(self):
        self.env["TEST_TAPS"] = "2"
        self.hold(0, 1)
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("all 2 VM slots are busy", result.stderr)
        self.assertIn("TAP_POOL_SIZE=", result.stderr)
        self.assertIn("doctor.sh --fix", result.stderr)

    def test_no_taps_points_at_setup(self):
        self.env["TEST_TAPS"] = "0"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertNotIn("busy", result.stderr)
        self.assertIn("doctor.sh --fix", result.stderr)


class NetScriptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "calls"
        self.calls.write_text("")
        self.taps = self.root / "taps"
        self.taps.mkdir()
        for name, body in {
            "id": 'case "$*" in -u) echo 0 ;; *) echo root ;; esac',
            "iptables": 'echo "iptables $*" >> "$CALLS"; [ "$1" != -C ]',
            "ip6tables": 'echo "ip6tables $*" >> "$CALLS"; [ "$1" != -C ]',
            "sysctl": "echo 0",
            # Taps are files in $TAPS; everything else is logged.
            "ip": r'''
case "$*" in
  "route show default") echo "default via 10.0.0.1 dev eth0" ;;
  "-4 route show scope link") printf '192.168.1.0/24 dev eth0\n203.0.113.0/24 dev lan0\n' ;;
  "-o link show") for t in "$TAPS"/*; do [ -e "$t" ] && echo "9: $(basename "$t"): <UP>"; done; echo "1: lo: <UP>" ;;
  "link show fcbr0") exit 1 ;;
  "link show "*) [ -e "$TAPS/$3" ] ;;
  "tuntap add dev "*) touch "$TAPS/$4"; echo "ip $*" >> "$CALLS" ;;
  "link del "*) rm -f "$TAPS/$3"; echo "ip $*" >> "$CALLS" ;;
  *) echo "ip $*" >> "$CALLS" ;;
esac''',
        }.items():
            path = self.bin / name
            path.write_text("#!/bin/bash\n" + body + "\n")
            path.chmod(0o755)

    def run_script(self, name, **env):
        return subprocess.run(
            ["bash", str(VMM_DIR / name)],
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "CALLS": str(self.calls), "TAPS": str(self.taps),
                 "STATE_DIR": str(self.root / "state"), "SUDO_USER": "alice", **env},
            capture_output=True, text=True, timeout=20,
        )

    def tap_names(self):
        return sorted(p.name for p in self.taps.iterdir())

    def test_setup_creates_the_requested_pool(self):
        result = self.run_script("setup-net.sh", TAP_POOL_SIZE="3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tap_names(), ["fc-tap0", "fc-tap1", "fc-tap2"])

    def test_setup_rejects_bad_pool_sizes(self):
        for size in ("0", "201", "abc", "2;x", "-1"):
            with self.subTest(size=size):
                result = self.run_script("setup-net.sh", TAP_POOL_SIZE=size)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.tap_names(), [])

    def test_setup_blocks_local_destinations_before_allowing_internet(self):
        result = self.run_script("setup-net.sh", TAP_POOL_SIZE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text().splitlines()
        for subnet in ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8",
                       "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
                       "224.0.0.0/4", "240.0.0.0/4",
                       "192.168.1.0/24", "203.0.113.0/24"):
            self.assertIn(f"iptables -A CW2-LAN -d {subnet} -j DROP", calls)
        jump = "iptables -I FORWARD 1 -i fcbr0 -j CW2-LAN"
        self.assertIn(jump, calls)
        self.assertLess(calls.index(jump), calls.index(
            "iptables -A FORWARD -i fcbr0 -o eth0 -j ACCEPT"))
        self.assertIn("iptables -A CW2-HOST -d 172.16.0.1 -j RETURN", calls)
        self.assertIn("iptables -A CW2-HOST -j DROP", calls)
        self.assertIn("iptables -I INPUT 1 -i fcbr0 -j CW2-HOST", calls)
        for chain in ("INPUT", "FORWARD"):
            self.assertIn(f"ip6tables -I {chain} 1 -i fcbr0 -j DROP", calls)
        self.assertTrue((self.root / "state" / "lan-block-v2").is_file())

    def test_failed_firewall_setup_does_not_leave_a_ready_marker(self):
        state = self.root / "state"
        state.mkdir()
        (state / "lan-block-v2").touch()
        (self.bin / "ip6tables").write_text("#!/bin/bash\nexit 1\n")
        result = self.run_script("setup-net.sh", TAP_POOL_SIZE="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((state / "lan-block-v2").exists())

    def test_emulator_exception_is_only_for_the_host_adbd_tcp_endpoint(self):
        result = self.run_script("setup-net.sh", TAP_POOL_SIZE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text().splitlines()
        exception = "iptables -A CW2-HOST -d 172.17.0.1 -p tcp --dport 5555 -j RETURN"
        self.assertIn(exception, calls)
        self.assertLess(calls.index(exception), calls.index("iptables -A CW2-HOST -j DROP"))
        self.assertEqual([call for call in calls if "172.17.0.1" in call], [exception])
        self.assertIn("iptables -A CW2-LAN -d 172.16.0.0/12 -j DROP", calls)

    def test_teardown_removes_only_the_wrappers_firewall_rules(self):
        result = self.run_script("teardown-net.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.calls.read_text().splitlines()
        self.assertIn("iptables -D FORWARD -i fcbr0 -j CW2-LAN", calls)
        self.assertIn("iptables -D INPUT -i fcbr0 -j CW2-HOST", calls)
        for chain in ("CW2-LAN", "CW2-HOST"):
            self.assertIn(f"iptables -F {chain}", calls)
            self.assertIn(f"iptables -X {chain}", calls)
        for chain in ("INPUT", "FORWARD"):
            self.assertIn(f"ip6tables -D {chain} -i fcbr0 -j DROP", calls)
        self.assertNotIn("iptables -F", calls)

    def test_nfs_accept_cannot_bypass_the_host_lan_block(self):
        source = (VMM_DIR / "setup-nfs.sh").read_text()
        rules = source[source.index("iptables -C INPUT"):source.index("# Verify the kernel")]
        result = subprocess.run(
            ["bash", "-ec", rules],
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "CALLS": str(self.calls),
                 "BRIDGE": "fcbr0", "BRIDGE_IP": "172.16.0.1", "VM_SUBNET": "172.16.0.0/24"},
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "iptables -I INPUT 1 -i fcbr0 -s 172.16.0.0/24 -d 172.16.0.1 -p tcp --dport 2049 -j ACCEPT",
            self.calls.read_text().splitlines(),
        )

    def test_teardown_removes_every_tap_whatever_the_size(self):
        for name in ("fc-tap0", "fc-tap1", "fc-tap12", "other0"):
            (self.taps / name).touch()
        result = self.run_script("teardown-net.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.tap_names(), ["other0"])


if __name__ == "__main__":
    unittest.main()
