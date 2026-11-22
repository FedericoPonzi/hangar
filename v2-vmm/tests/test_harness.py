import subprocess
import unittest

from test_exit_status import VMM_DIR, LauncherFixture

HARNESS_SH = VMM_DIR.parent / "common" / "harness.sh"
EXPECTED = {
    "copilot": ("@github/copilot", ".copilot", ["copilot", "--banner"], []),
    "claude": (
        "@anthropic-ai/claude-code",
        ".claude",
        ["claude"],
        ["CLAUDE_CONFIG_DIR=/home/u/.claude"],
    ),
    "gemini": ("@google/gemini-cli", ".gemini", ["gemini"], []),
    "codex": ("@openai/codex", ".codex", ["codex"], ["CODEX_HOME=/home/u/.codex"]),
}


def load(name):
    script = (
        'source "$1"; harness_load "$2" /home/u || exit 3; '
        'printf "%s\\n" "$HARNESS_PACKAGE" "$HARNESS_CONFIG"; '
        'printf "cmd:%s\\n" "${HARNESS_CMD[@]}"; '
        'printf "env:%s\\n" "${HARNESS_ENV[@]}"'
    )
    return subprocess.run(
        ["bash", "-c", script, "bash", str(HARNESS_SH), name],
        capture_output=True,
        text=True,
    )


class HarnessTableTests(unittest.TestCase):
    def test_known_harnesses(self):
        for name, (package, config, cmd, env) in EXPECTED.items():
            with self.subTest(harness=name):
                result = load(name)
                self.assertEqual(result.returncode, 0, result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(lines[:2], [package, config])
                self.assertEqual(
                    [l[4:] for l in lines if l.startswith("cmd:")], cmd
                )
                self.assertEqual(
                    [l[4:] for l in lines if l.startswith("env:") and l != "env:"], env
                )

    def test_list_and_unknown(self):
        result = subprocess.run(
            ["bash", "-c", 'source "$1"; printf "%s\\n" "$HARNESSES"', "bash", str(HARNESS_SH)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout.split(), list(EXPECTED))
        self.assertEqual(load("bogus").returncode, 3)

    def test_rootfs_installs_every_harness(self):
        dockerfile = (VMM_DIR.parent / "common" / "Dockerfile").read_text()
        base, _, targets = dockerfile.partition("\nFROM toolchain AS v1\n")
        _, _, v2 = targets.partition("\nFROM toolchain AS v2\n")
        for package, *_ in EXPECTED.values():
            self.assertIn(package, base + v2)


class LauncherHarnessTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.mkfs_log = self.root / "mkfs.log"
        self.env.update(TEST_META_DIR=str(self.meta), TEST_MKFS_LOG=str(self.mkfs_log))

    def exported_config(self):
        for line in self.calls.read_text().splitlines():
            args = line.split()
            if len(args) == 6 and args[1].endswith("/vmm-priv") and args[2] == "export":
                return args[5]
        self.fail(self.calls.read_text())

    def test_default_is_copilot(self):
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.meta / "harness").read_text(), "copilot\n")
        self.assertEqual(self.exported_config(), str(self.config))

    def test_other_harness_uses_its_own_config_dir(self):
        self.env["HARNESS"] = "claude"
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.meta / "harness").read_text(), "claude\n")
        default = self.root / "dev" / "claude_config"
        self.assertEqual(self.exported_config(), str(default))
        self.assertTrue(default.is_dir())

    def test_agent_config_dir_overrides(self):
        custom = self.root / "codex-cfg"
        self.env.update(HARNESS="codex", AGENT_CONFIG_DIR=str(custom))
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.exported_config(), str(custom))

    def test_unknown_harness_is_rejected_before_boot(self):
        self.env["HARNESS"] = "bogus"
        result = self.run_launcher(0, 1, "")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("copilot claude gemini codex", result.stderr)
        self.assertFalse((self.meta / "harness").exists())


if __name__ == "__main__":
    unittest.main()
