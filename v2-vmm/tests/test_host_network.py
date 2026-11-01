import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid


VMM_DIR = Path(__file__).resolve().parents[1]
SERVER = """
import socket, sys
s = socket.socket(socket.AF_INET6 if ':' in sys.argv[1] else socket.AF_INET)
if s.family == socket.AF_INET6:
    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
s.bind((sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 8765))
s.listen()
print('ready', flush=True)
while True:
    c, _ = s.accept()
    c.sendall(b'ok')
    c.close()
"""
CONNECT = """
import socket, sys
try:
    port = int(sys.argv[3]) if len(sys.argv) > 3 else 8765
    with socket.create_connection((sys.argv[1], port), timeout=float(sys.argv[2])) as s:
        assert s.recv(2) == b'ok'
except OSError as error:
    print(f'{type(error).__name__}: {error}', file=sys.stderr)
    sys.exit(1)
"""


class ConnectionDiagnosticsTests(unittest.TestCase):
    def test_connection_failure_reports_the_socket_error(self):
        with patch("sys.argv", ["connect", "fd00:1::1", "1"]), \
                patch("socket.create_connection", side_effect=OSError(101, "Network is unreachable")), \
                patch("sys.stderr") as stderr:
            with self.assertRaises(SystemExit) as exit_status:
                exec(CONNECT)
        self.assertEqual(exit_status.exception.code, 1)
        self.assertIn("Network is unreachable",
                      "".join(call.args[0] for call in stderr.write.call_args_list))


@unittest.skipUnless(
    os.environ.get("VMM_NETWORK_TEST") == "1",
    "opt in as root with VMM_NETWORK_TEST=1 (isolated network namespaces)",
)
class LanIsolationTests(unittest.TestCase):
    def setUp(self):
        if os.geteuid() != 0:
            self.fail("run this test with sudo; it changes only temporary network namespaces")
        for tool in ("ip", "iptables", "ip6tables", "sysctl"):
            if shutil.which(tool) is None:
                self.fail(f"missing prerequisite: {tool}")
        temp = tempfile.TemporaryDirectory(prefix="vmm-net-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        suffix = uuid.uuid4().hex[:8]
        self.host, self.guest, self.lan = (f"cw2-{name}-{suffix}" for name in ("h", "g", "l"))
        for ns in (self.host, self.guest, self.lan):
            self.ip("netns", "add", ns)
            self.addCleanup(self.ip, "netns", "del", ns)
            self.ip("-n", ns, "link", "set", "lo", "up")
        self.ip("-n", self.host, "link", "add", "wan", "type", "veth",
                "peer", "name", "lan", "netns", self.lan)
        for ns, dev, addr in ((self.host, "wan", "192.168.50.1/24"),
                              (self.lan, "lan", "192.168.50.2/24")):
            self.ip("-n", ns, "addr", "add", addr, "dev", dev)
            self.ip("-n", ns, "link", "set", dev, "up")
        self.ip("-n", self.host, "route", "add", "default", "via", "192.168.50.2")
        self.setup_network()
        self.ip("-n", self.host, "link", "add", "guest-port", "type", "veth",
                "peer", "name", "eth0", "netns", self.guest)
        self.ip("-n", self.host, "link", "set", "guest-port", "master", "fcbr0")
        self.ip("-n", self.host, "link", "set", "guest-port", "up")
        self.ip("-n", self.guest, "addr", "add", "172.16.0.10/24", "dev", "eth0")
        self.ip("-n", self.guest, "link", "set", "eth0", "up")
        self.ip("-n", self.guest, "route", "add", "default", "via", "172.16.0.1")
        # A public destination exists only inside the test namespace: no LAN or
        # internet server outside these namespaces receives any test traffic.
        self.ip("-n", self.lan, "addr", "add", "93.184.216.34/32", "dev", "lo")
        self.server(self.lan, "0.0.0.0")
        self.server(self.host, "0.0.0.0")

    def ip(self, *args):
        return subprocess.run(["ip", *args], check=True, capture_output=True, text=True, timeout=15)

    def inside(self, ns, *args, check=True):
        return subprocess.run(["ip", "netns", "exec", ns, *map(str, args)],
                              check=check, capture_output=True, text=True, timeout=20)

    def setup_network(self):
        self.inside(self.host, "env", f"STATE_DIR={self.root / 'state'}",
                    "TAP_POOL_SIZE=1", "bash", VMM_DIR / "setup-net.sh")

    def server(self, ns, address, port=8765):
        log = self.root / f"{ns}-{address.replace(':', '_')}-{port}.log"
        with log.open("w") as output:
            process = subprocess.Popen(
                ["ip", "netns", "exec", ns, sys.executable, "-u", "-c", SERVER, address, str(port)],
                stdout=output, stderr=subprocess.STDOUT,
            )
        def stop():
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=5)
        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while "ready" not in log.read_text():
            if process.poll() is not None or time.monotonic() >= deadline:
                self.fail(f"test server failed: {log.read_text()}")
            time.sleep(0.02)

    def reachable(self, ns, address, timeout=1, port=8765):
        return self.inside(ns, sys.executable, "-c", CONNECT, address, timeout, port,
                           check=False).returncode == 0

    def test_only_host_emulator_adbd_is_reachable_at_docker_gateway(self):
        self.ip("-n", self.host, "addr", "add", "172.17.0.1/32", "dev", "lo")
        for port in (5555, 5037):
            self.server(self.host, "172.17.0.1", port)
            self.assertTrue(self.reachable(self.host, "172.17.0.1", port=port))
        self.assertTrue(self.reachable(self.guest, "172.17.0.1", port=5555))
        self.assertFalse(self.reachable(self.guest, "172.17.0.1", port=5037))
        self.assertFalse(self.reachable(self.guest, "172.17.0.1"))
        self.setup_network()
        self.assertTrue(self.reachable(self.guest, "172.17.0.1", port=5555))
        # Moving the same endpoint off-host must not create a LAN exception.
        self.ip("-n", self.host, "addr", "del", "172.17.0.1/32", "dev", "lo")
        self.ip("-n", self.lan, "addr", "add", "172.17.0.1/32", "dev", "lo")
        self.server(self.lan, "172.17.0.1", 5555)
        self.assertTrue(self.reachable(self.host, "172.17.0.1", port=5555))
        self.assertFalse(self.reachable(self.guest, "172.17.0.1", port=5555))

    def assert_ipv6_reachable(self, ns, address):
        result = self.inside(ns, sys.executable, "-c", CONNECT, address, 10, check=False)
        if result.returncode == 0:
            return
        details = [f"{ns} -> {address}: {result.stdout}{result.stderr}"]
        for namespace in (self.host, self.guest, self.lan):
            for command in (("ip", "-6", "addr"), ("ip", "-6", "route", "show", "table", "all"),
                            ("ip", "-6", "neigh"), ("ip6tables", "-nvL"),
                            ("ip", "-d", "link", "show")):
                state = self.inside(namespace, *command, check=False)
                details.append(f"{namespace}: {' '.join(command)}\n{state.stdout}{state.stderr}")
        self.fail("\n".join(details))

    def test_public_internet_and_gateway_work_but_lan_does_not(self):
        self.assertTrue(self.reachable(self.host, "192.168.50.2"), "LAN test server must be working")
        self.assertTrue(self.reachable(self.guest, "93.184.216.34"))
        self.assertTrue(self.reachable(self.guest, "172.16.0.1"))
        self.assertFalse(self.reachable(self.guest, "192.168.50.2"))
        self.assertFalse(self.reachable(self.guest, "192.168.50.1"))
        self.inside(self.host, "iptables", "-D", "FORWARD", "-i", "fcbr0", "-j", "CW2-LAN")
        self.inside(self.host, "iptables", "-D", "INPUT", "-i", "fcbr0", "-j", "CW2-HOST")
        self.assertTrue(self.reachable(self.guest, "192.168.50.2"))
        self.assertTrue(self.reachable(self.guest, "192.168.50.1"))

    def test_connected_public_lan_is_blocked_and_setup_is_idempotent(self):
        self.ip("-n", self.lan, "addr", "add", "203.0.113.2/24", "dev", "lan")
        self.ip("-n", self.host, "addr", "add", "203.0.113.1/24", "dev", "wan")
        self.setup_network()
        self.assertTrue(self.reachable(self.host, "203.0.113.2"))
        self.assertFalse(self.reachable(self.guest, "203.0.113.2"))
        self.assertTrue(self.reachable(self.guest, "93.184.216.34"))
        rules = self.inside(self.host, "iptables", "-S", "FORWARD").stdout
        self.assertEqual(rules.count("-A FORWARD -i fcbr0 -j CW2-LAN\n"), 1)
        self.inside(self.host, "env", f"STATE_DIR={self.root / 'state'}",
                    "bash", VMM_DIR / "teardown-net.sh")
        self.assertFalse((self.root / "state" / "lan-block-v2").exists())
        rules = self.inside(self.host, "iptables", "-S").stdout
        self.assertNotIn("CW2-LAN", rules)
        self.assertNotIn("CW2-HOST", rules)

    def test_guest_configured_ipv6_cannot_reach_host_or_lan(self):
        for ns, dev, address in ((self.host, "fcbr0", "fd00:1::1/64"),
                                 (self.guest, "eth0", "fd00:1::10/64"),
                                 (self.host, "wan", "fd00:2::1/64"),
                                 (self.lan, "lan", "fd00:2::2/64")):
            self.ip("-n", ns, "-6", "addr", "add", address, "dev", dev, "nodad")
        self.inside(self.host, "sysctl", "-w", "net.ipv6.conf.all.forwarding=1")
        self.ip("-n", self.guest, "-6", "route", "add", "default", "via", "fd00:1::1")
        self.ip("-n", self.lan, "-6", "route", "add", "fd00:1::/64", "via", "fd00:2::1")
        self.server(self.host, "::")
        self.server(self.lan, "::")
        self.assert_ipv6_reachable(self.host, "fd00:2::2")
        # Establish that the topology works before testing denial; otherwise
        # broken IPv6 connectivity could make the DROP assertions pass falsely.
        for chain in ("INPUT", "FORWARD"):
            self.inside(self.host, "ip6tables", "-D", chain, "-i", "fcbr0", "-j", "DROP")
        self.assert_ipv6_reachable(self.guest, "fd00:1::1")
        self.assert_ipv6_reachable(self.guest, "fd00:2::2")
        for chain in ("INPUT", "FORWARD"):
            self.inside(self.host, "ip6tables", "-I", chain, "1", "-i", "fcbr0", "-j", "DROP")
        self.assertFalse(self.reachable(self.guest, "fd00:1::1"))
        self.assertFalse(self.reachable(self.guest, "fd00:2::2"))
        for chain in ("INPUT", "FORWARD"):
            self.inside(self.host, "ip6tables", "-D", chain, "-i", "fcbr0", "-j", "DROP")
        self.assert_ipv6_reachable(self.guest, "fd00:1::1")
        self.assert_ipv6_reachable(self.guest, "fd00:2::2")


if __name__ == "__main__":
    unittest.main()
