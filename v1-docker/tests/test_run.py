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
        for tool in ("dirname", "basename", "mkdir", "id", "realpath", "git", "python3",
                     "mktemp", "rm", "grep", "cat"):
            (self.bin / tool).symlink_to(shutil.which(tool))
        docker = self.bin / "docker"
        docker.write_text(
            '#!/bin/bash\nprintf "%s\\0" "$@" > "$TEST_DOCKER_ARGV"\n'
            '[ -z "${TEST_DOCKER_HOOK:-}" ] || eval "$TEST_DOCKER_HOOK"\n'
            'exit "${TEST_DOCKER_STATUS:-0}"\n'
        )
        docker.chmod(0o755)
        self.env = {
            "PATH": str(self.bin),
            "HOME": str(self.root),
            "XDG_RUNTIME_DIR": str(self.root / "xdg"),
            "TEST_DOCKER_ARGV": str(self.argv_out),
        }

    def run_sh(self, *args, project=None, options=(), cwd=None, **env):
        project = [] if project == "" else [str(project or self.project)]
        return subprocess.run(
            ["/bin/bash", str(V1_DIR / "run.sh"), *options, *project, *args],
            env=dict(self.env, **env),
            cwd=cwd,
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

    def mounts(self):
        argv = self.docker_argv()
        return [argv[i + 1] for i, a in enumerate(argv) if a == "-v"], argv[argv.index("-w") + 1]

    def test_project_is_mounted_at_its_host_path(self):
        self.assertEqual(self.run_sh().returncode, 0)
        real = os.path.realpath(self.project)
        volumes, workdir = self.mounts()
        self.assertIn(f"{real}:{real}", volumes)
        self.assertEqual(workdir, real)

    def test_relative_and_default_paths_are_resolved(self):
        real = os.path.realpath(self.project)
        for project, cwd in ((".", self.project), ("", self.project), ("proj", self.root)):
            with self.subTest(project=project):
                result = self.run_sh(project=project, cwd=cwd)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.mounts()[1], real)

    def test_paths_that_would_shadow_the_container_are_refused(self):
        result = self.run_sh(project="/etc")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("/etc", result.stderr)
        self.assertFalse(self.argv_out.exists())

    def test_exit_status_is_returned(self):
        self.assertEqual(self.run_sh(TEST_DOCKER_STATUS="3").returncode, 3)

    def init_repo(self):
        git = ["git", "-C", str(self.project)]
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t", HOME=str(self.root))
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "i"]):
            subprocess.run(git + args, env=env, check=True)
        self.env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")

    def test_worktree_option(self):
        self.init_repo()
        result = self.run_sh("bash", options=("-w", "feat"))
        self.assertEqual(result.returncode, 0, result.stderr)
        real = os.path.realpath(self.project)
        volumes, workdir = self.mounts()
        self.assertIn(f"{real}:{real}", volumes)
        self.assertEqual(workdir, f"{real}/.worktrees/feat")
        self.assertTrue(Path(workdir, ".git").is_file())
        self.assertEqual(self.docker_argv()[-1], "bash")

    def test_worktree_cleanup(self):
        self.init_repo()
        result = self.run_sh(options=("-w", "feat"), WORKTREE_CLEANUP="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.project / ".worktrees" / "feat").exists())

    def test_worktree_needs_a_repo(self):
        result = self.run_sh(options=("-w", "feat"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a git repository", result.stderr)
        self.assertFalse(self.argv_out.exists())

    def test_git_changes_are_reported_at_exit(self):
        self.init_repo()
        hook = f"echo evil > '{self.project}/.git/hooks/post-checkout'"
        result = self.run_sh(TEST_DOCKER_HOOK=hook, TEST_DOCKER_STATUS="4")
        self.assertEqual(result.returncode, 4)
        self.assertIn("WARNING", result.stderr)
        self.assertIn(".git/hooks/post-checkout", result.stderr)

    def test_image_installs_every_harness(self):
        dockerfile = (V1_DIR.parent / "common" / "Dockerfile").read_text()
        v1, _, _ = dockerfile.partition("\nFROM toolchain AS v2\n")
        for package in PACKAGES:
            self.assertIn(package, v1)

    def test_build_selects_v1_and_preserves_version_override(self):
        repo = V1_DIR.parent
        for args, env, version in (
            ([], {}, None),
            ([], {"COPILOT_VERSION": "1.2.3"}, "1.2.3"),
            (["2.3.4"], {"COPILOT_VERSION": "1.2.3"}, "2.3.4"),
        ):
            with self.subTest(args=args, env=env):
                result = subprocess.run(
                    ["/bin/bash", str(V1_DIR / "build.sh"), *args],
                    cwd=self.root,
                    env=dict(self.env, **env),
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                argv = self.docker_argv()
                self.assertEqual(argv[0], "build")
                self.assertEqual(Path(argv[-1]).resolve(), repo)
                for option, value in (
                    ("--file", str(repo / "common/Dockerfile")),
                    ("--target", "v1"),
                    ("-t", "fponzi-copilot"),
                ):
                    self.assertEqual(argv[argv.index(option) + 1], value)
                if version is None:
                    self.assertNotIn("--build-arg", argv)
                else:
                    self.assertEqual(argv[argv.index("--build-arg") + 1], f"COPILOT_VERSION={version}")


if __name__ == "__main__":
    unittest.main()
