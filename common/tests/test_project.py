import os
import subprocess
import tempfile
import unittest
from pathlib import Path

COMMON = Path(__file__).resolve().parents[1]


def git_env(home):
    return {
        "PATH": os.environ["PATH"],
        "HOME": str(home),
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_CONFIG_NOSYSTEM": "1",
    }


def bash(script, *args, env=None, cwd=None):
    return subprocess.run(
        ["bash", "-c", script, "bash", *map(str, args)],
        env=env, cwd=cwd, capture_output=True, text=True, timeout=60,
    )


class SandboxPathTests(unittest.TestCase):
    def ok(self, path):
        return bash(f'. "{COMMON}/harness.sh"; sandbox_path_ok "$1"', path).returncode == 0

    def test_accepts_ordinary_project_paths(self):
        for path in ("/home/user/dev/x", "/tmp/a b/c", "/opt/proj", "/work/x", "/srv/é"):
            with self.subTest(path=path):
                self.assertTrue(self.ok(path))

    def test_rejects_paths_that_would_shadow_the_sandbox(self):
        for path in ("", "rel/x", "/", "/tmp", "/home", "/home/appuser", "/home/appuser/x",
                     "/etc", "/etc/x", "/usr/lib/x", "/run/x", "/proc", "/sys/x", "/dev/x",
                     "/var/x", "/root/x", "/boot", "/bin/x", "/lib64/x",
                     "/a/../b", "/a/./b", "/a//b", "/a/", "/a:b", "/a\nb"):
            with self.subTest(path=path):
                self.assertFalse(self.ok(path))


class GitFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="project-")
        self.addCleanup(temp.cleanup)
        self.root = Path(os.path.realpath(temp.name))
        self.env = git_env(self.root)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "a.txt").write_text("a\n")
        self.git("add", "a.txt")
        self.git("commit", "-qm", "init")

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", "-C", str(cwd or self.repo), *args],
            env=self.env, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def project(self, script, *args, **env):
        return bash(f'. "{COMMON}/project.sh"; {script}', *args, env=dict(self.env, **env))


class WorktreeTests(GitFixture):
    def prepare(self, directory, branch):
        return self.project(
            'worktree_prepare "$1" "$2" && printf "%s\\n%s\\n" "$WT_REPO" "$WT_DIR"',
            directory, branch,
        )

    def test_new_branch_gets_a_worktree_inside_the_repo(self):
        result = self.prepare(self.repo, "feat")
        self.assertEqual(result.returncode, 0, result.stderr)
        wt = self.repo / ".worktrees" / "feat"
        self.assertEqual(result.stdout.splitlines(), [str(self.repo), str(wt)])
        self.assertEqual(self.git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt), "feat")
        self.assertEqual(self.git("rev-parse", "feat"), self.git("rev-parse", "main"))
        # The main checkout doesn't see the worktrees as untracked files.
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_exclude_entry_is_added_once(self):
        self.prepare(self.repo, "a")
        self.prepare(self.repo, "b")
        exclude = (self.repo / ".git" / "info" / "exclude").read_text()
        self.assertEqual(exclude.count("/.worktrees/"), 1)

    def test_existing_branch_is_checked_out(self):
        self.git("branch", "old")
        (self.repo / "b.txt").write_text("b\n")
        self.git("add", "b.txt")
        self.git("commit", "-qm", "b")
        result = self.prepare(self.repo, "old")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.repo / ".worktrees" / "old" / "b.txt").exists())

    def test_existing_worktree_is_reused(self):
        self.prepare(self.repo, "feat")
        marker = self.repo / ".worktrees" / "feat" / "work-in-progress"
        marker.write_text("keep\n")
        result = self.prepare(self.repo, "feat")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(marker.exists())

    def test_worktree_dir_on_another_branch_is_refused(self):
        self.prepare(self.repo, "feat")
        self.git("checkout", "-q", "-b", "other", cwd=self.repo / ".worktrees" / "feat")
        result = self.prepare(self.repo, "feat")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("other", result.stderr)

    def test_branch_with_slash_is_nested(self):
        result = self.prepare(self.repo, "fix/x")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.repo / ".worktrees" / "fix" / "x" / "a.txt").exists())

    def test_subdirectory_uses_the_repo_root(self):
        (self.repo / "sub").mkdir()
        result = self.prepare(self.repo / "sub", "feat")
        self.assertEqual(result.stdout.splitlines()[0], str(self.repo))

    def test_bad_branch_names_are_refused(self):
        for branch in ("", "-x", "a..b", "../x", "a b", "x.lock"):
            with self.subTest(branch=branch):
                result = self.prepare(self.repo, branch)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.repo / ".worktrees").exists())

    def test_not_a_repo_is_refused(self):
        plain = self.root / "plain"
        plain.mkdir()
        result = self.prepare(plain, "feat")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a git repository", result.stderr)

    def test_linked_worktree_is_refused(self):
        self.prepare(self.repo, "feat")
        result = self.prepare(self.repo / ".worktrees" / "feat", "other")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("main checkout", result.stderr)


class WorktreeCleanupTests(GitFixture):
    def setUp(self):
        super().setUp()
        self.wt = self.repo / ".worktrees" / "feat"

    def run_session(self, work="", **env):
        """Set up, do WORK in the worktree (as the agent would), then finish."""
        return self.project(
            'project_setup "$1" feat && git_guard_start "$PROJECT_MOUNT" '
            '&& (cd "$AGENT_CWD" && eval "$2") && project_finish',
            self.repo, work, **env,
        )

    def test_off_by_default(self):
        result = self.run_session()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.wt.exists())

    def test_clean_and_merged_is_removed_with_its_branch(self):
        result = self.run_session(WORKTREE_CLEANUP="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.wt.exists())
        self.assertEqual(self.git("branch", "--list", "feat"), "")
        self.assertIn("Removed worktree", result.stderr)

    def test_uncommitted_changes_are_kept(self):
        result = self.run_session("echo x > new.txt", WORKTREE_CLEANUP="1")
        self.assertTrue((self.wt / "new.txt").exists())
        self.assertIn("uncommitted", result.stderr)

    def test_unmerged_commits_are_kept(self):
        result = self.run_session(
            "echo x > n.txt && git add n.txt && git commit -qm n", WORKTREE_CLEANUP="1"
        )
        self.assertTrue(self.wt.exists())
        self.assertIn("not merged", result.stderr)

    def test_switched_branch_is_kept(self):
        result = self.run_session(
            "git checkout -qb other && echo x > n.txt && git add n.txt && git commit -qm n",
            WORKTREE_CLEANUP="1",
        )
        self.assertTrue(self.wt.exists())
        self.assertIn("not on 'feat'", result.stderr)

    def test_changed_git_settings_keep_it_without_running_git(self):
        # git status would run the planted fsmonitor on the host.
        marker = self.root / "pwned"
        result = self.run_session(
            f"git config core.fsmonitor 'touch {marker}'", WORKTREE_CLEANUP="1"
        )
        self.assertTrue(self.wt.exists())
        self.assertFalse(marker.exists())
        self.assertIn("WARNING", result.stderr)
        self.assertIn(".git changed", result.stderr)

    def test_unchecked_git_settings_keep_it(self):
        result = self.run_session(WORKTREE_CLEANUP="1", GIT_GUARD="0")
        self.assertTrue(self.wt.exists())
        self.assertIn("not checked", result.stderr)

    def test_without_a_worktree_does_nothing(self):
        result = self.project("project_finish", WORKTREE_CLEANUP="1")
        self.assertEqual((result.returncode, result.stderr), (0, ""))


class ProjectSetupTests(GitFixture):
    def setup(self, directory, branch=""):
        return self.project(
            'project_setup "$1" "$2" && printf "%s\n%s\n" "$PROJECT_MOUNT" "$AGENT_CWD"',
            directory, branch,
        )

    def test_plain_project(self):
        result = self.setup(self.repo)
        self.assertEqual(result.stdout.split(), [str(self.repo)] * 2, result.stderr)

    def test_worktree(self):
        result = self.setup(self.repo, "feat")
        self.assertEqual(result.stdout.split(),
                         [str(self.repo), f"{self.repo}/.worktrees/feat"], result.stderr)

    def test_unmountable_repo_is_refused_before_creating_a_worktree(self):
        bad = self.root / "a:b"
        os.rename(self.repo, bad)
        result = self.setup(bad, "feat")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("can't mount", result.stderr)
        self.assertFalse((bad / ".worktrees").exists())


class GitGuardWrapperTests(GitFixture):
    def session(self, work, **env):
        return self.project(
            'git_guard_start "$1" && (cd "$1" && eval "$2"); git_guard_finish; exit 0',
            self.repo, work, **env,
        )

    def test_changed_config_is_reported(self):
        result = self.session('git config core.fsmonitor "touch /tmp/pwned"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("WARNING", result.stderr)
        self.assertIn("fsmonitor", result.stderr)

    def test_quiet_when_nothing_changed(self):
        result = self.session("echo hi > a.txt")
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_can_be_turned_off(self):
        result = self.session('git config core.fsmonitor "x"', GIT_GUARD="0")
        self.assertEqual((result.returncode, result.stderr), (0, ""))

    def test_missing_python_only_warns(self):
        result = bash(
            f'PATH=/nonexistent; . "{COMMON}/project.sh"; git_guard_start "$1"; '
            'rc=$?; git_guard_finish; exit $rc',
            self.repo, env=self.env,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("python3", result.stderr)


if __name__ == "__main__":
    unittest.main()
