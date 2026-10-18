import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_exit_status import VMM_DIR


def write_hosts(path, gateway, hostname):
    source = (VMM_DIR / "vm-init.sh").read_text()
    match = re.search(r"^write_etc_hosts\(\) \{\n.*?^\}\n", source, re.S | re.M)
    assert match, "write_etc_hosts() not found in vm-init.sh"
    subprocess.run(
        ["bash", "-c", match.group(0) + 'write_etc_hosts "$@"', "bash", str(path), gateway, hostname],
        check=True,
    )
    return path.read_text()


class GuestHostsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.hosts = Path(temp.name) / "hosts"

    def entries(self, text):
        out = {}
        for line in text.splitlines():
            fields = line.split("#", 1)[0].split()
            for name in fields[1:]:
                out.setdefault(name, fields[0])
        return out

    def test_host_alias_points_at_the_gateway(self):
        entries = self.entries(write_hosts(self.hosts, "172.16.0.1", "copilot-fc-3"))
        self.assertEqual(entries["host.docker.internal"], "172.16.0.1")
        self.assertEqual(entries["localhost"], "127.0.0.1")
        self.assertEqual(entries["copilot-fc-3"], "127.0.1.1")

    def test_replaces_whatever_the_image_shipped(self):
        self.hosts.write_text("10.9.9.9 host.docker.internal\n")
        entries = self.entries(write_hosts(self.hosts, "172.16.5.1", "h"))
        self.assertEqual(entries["host.docker.internal"], "172.16.5.1")

    def test_bad_gateway_gets_no_alias(self):
        for gateway in ("", "nope", "1.2.3.4 evil.example", "1.2.3"):
            with self.subTest(gateway=gateway):
                entries = self.entries(write_hosts(self.hosts, gateway, "h"))
                self.assertNotIn("host.docker.internal", entries)
                self.assertNotIn("evil.example", entries)
                self.assertEqual(entries["localhost"], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
