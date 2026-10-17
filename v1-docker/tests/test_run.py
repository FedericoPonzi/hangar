import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

V1_DIR = Path(__file__).resolve().parents[1]
PACKAGES = (
    "@github/copilot",
    "@anthropic-ai/claude-code",
    "@google/gemini-cli",
    "@openai/codex",
)


class RunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="v1-run-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.project = self.root / "proj"
        self.project.mkdir()
        self.argv_out = self.root / "docker-argv"
        # Only the tools run.sh needs, so a real host clipboard tool (and the
        # shared bridge daemon it would start) stays out of the test.
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for tool in ("dirname", "basename", "mkdir", "id"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        docker = self.bin / "docker"
        docker.write_text(
            '#!/bin/bash\nprintf "%s\\0" "$@" > "$TEST_DOCKER_ARGV"\n'
        )
        docker.chmod(0o755)
        self.env = {
            "PATH": str(self.bin),
            "HOME": str(self.root),
            "XDG_RUNTIME_DIR": str(self.root / "xdg"),
            "TEST_DOCKER_ARGV": str(self.argv_out),
        }

    def run_sh(self, *args, **env):
        return subprocess.run(
            ["/bin/bash", str(V1_DIR / "run.sh"), str(self.project), *args],
            env=dict(self.env, **env),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def docker_argv(self):
        return self.argv_out.read_bytes().decode().split("\0")[:-1]

    def assert_run(self, result, config, mount, env, command):
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.docker_argv()
        self.assertIn(f"{config}:/home/appuser/{mount}", argv)
        self.assertTrue(Path(config).is_dir())
        passed = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        self.assertEqual([e for e in passed if e.split("=")[0] not in ("PUID", "PGID")], env)
        image = argv.index("fponzi-copilot")
        self.assertEqual(argv[image + 1 :], command)

    def test_default_is_copilot(self):
        self.assert_run(
            self.run_sh(),
            self.root / "dev" / "copilot_config",
            ".copilot",
            [],
            ["copilot", "--banner"],
        )

    def test_host_copilot_home_still_works(self):
        legacy = self.root / "legacy"
        self.assert_run(
            self.run_sh(HOST_COPILOT_HOME=str(legacy)), legacy, ".copilot", [], ["copilot", "--banner"]
        )

    def test_claude(self):
        self.assert_run(
            self.run_sh(HARNESS="claude"),
            self.root / "dev" / "claude_config",
            ".claude",
            ["CLAUDE_CONFIG_DIR=/home/appuser/.claude"],
            ["claude"],
        )

    def test_agent_config_dir_and_args(self):
        custom = self.root / "codex-cfg"
        self.assert_run(
            self.run_sh("codex", "exec", "a b", "", HARNESS="codex", AGENT_CONFIG_DIR=str(custom)),
            custom,
            ".codex",
            ["CODEX_HOME=/home/appuser/.codex"],
            ["codex", "exec", "a b", ""],
        )

    def test_unknown_harness_is_rejected(self):
        result = self.run_sh(HARNESS="bogus")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("copilot claude gemini codex", result.stderr)
        self.assertFalse(self.argv_out.exists())

    def test_image_installs_every_harness(self):
        dockerfile = (V1_DIR / "Dockerfile").read_text()
        for package in PACKAGES:
            self.assertIn(package, dockerfile)


if __name__ == "__main__":
    unittest.main()
