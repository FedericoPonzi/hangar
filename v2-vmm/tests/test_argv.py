import subprocess
import unittest

from test_exit_status import VMM_DIR, LauncherFixture
from test_host_smoke import TRICKY_ARGV


def decode(data):
    assert data == b"" or data.endswith(b"\0"), data
    return [part.decode() for part in data.split(b"\0")[:-1]]


def guest_decode(cmd_file):
    lines = [
        line
        for line in (VMM_DIR / "vm-init.sh").read_text().splitlines()
        if "/run/vm-meta/cmd" in line and "ARGV+=" in line
    ]
    assert len(lines) == 1, lines
    script = (
        "declare -a ARGV=()\n"
        + lines[0].replace("/run/vm-meta/cmd", '"$1"')
        + '\nprintf "%s\\0" "${#ARGV[@]}" "${ARGV[@]}"\n'
    )
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(cmd_file)],
        check=True,
        capture_output=True,
    )
    count, *argv = decode(result.stdout)
    assert int(count) == len(argv), (count, argv)
    return argv


class ArgvTests(LauncherFixture):
    def test_launcher_encodes_argv_losslessly(self):
        result = self.run_launcher(0, 1, "", argv=TRICKY_ARGV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(decode(self.meta_cmd.read_bytes()), list(TRICKY_ARGV))

    def test_guest_decodes_launcher_output(self):
        result = self.run_launcher(0, 1, "", argv=TRICKY_ARGV)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(guest_decode(self.meta_cmd), list(TRICKY_ARGV))

    def test_no_argv_selects_guest_default(self):
        result = self.run_launcher(0, 1, "", argv=())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.meta_cmd.read_bytes(), b"")
        self.assertEqual(guest_decode(self.meta_cmd), [])


if __name__ == "__main__":
    unittest.main()
