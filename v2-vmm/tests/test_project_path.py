import os
import subprocess
import unittest

from test_exit_status import LauncherFixture

GIT_ENV = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


class ProjectPathTests(LauncherFixture):
    def setUp(self):
        super().setUp()
        self.meta = self.root / "meta"
        self.meta.mkdir()
        self.env.update(TEST_META_DIR=str(self.meta), **GIT_ENV)
        self.real = os.path.realpath(self.project)

    def meta_value(self, name):
        return (self.meta / name).read_text().rstrip("\n")

    def exported(self):
        calls = self.calls.read_text().splitlines() if self.calls.exists() else []
        return [l for l in calls if "vmm-priv export " in l]

    def init_repo(self):
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "i"]):
            subprocess.run(["git", "-C", str(self.project), *args],
                           env=dict(os.environ, HOME=str(self.root), **GIT_ENV), check=True)

    def test_project_keeps_its_host_path(self):
        result = self.run_launcher(0, 1, "")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.meta_value("project_path"), self.real)
        self.assertEqual(self.meta_value("workdir"), self.real)
        self.assertFalse((self.meta / "project_name").exists())

    def test_paths_that_would_shadow_the_vm_are_refused(self):
        result = self.run_launcher(0, 1, "", project="/etc")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("/etc", result.stderr)
        self.assertEqual(self.exported(), [])

    def test_worktree_option(self):
        self.init_repo()
        result = self.run_launcher(0, 1, "", options=("-w", "feat"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.meta_value("project_path"), self.real)
        self.assertEqual(self.meta_value("workdir"), f"{self.real}/.worktrees/feat")
        self.assertIn(f" {self.real} ", self.exported()[0])

    def test_worktree_cleanup_after_the_vm_exits(self):
        self.init_repo()
        self.env["WORKTREE_CLEANUP"] = "1"
        result = self.run_launcher(0, 1, "", options=("-w", "feat"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.project / ".worktrees" / "feat").exists())

    def test_worktree_needs_a_repo(self):
        result = self.run_launcher(0, 1, "", options=("-w", "feat"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("not a git repository", result.stderr)
        self.assertEqual(self.exported(), [])

    def test_git_changes_are_reported_at_exit(self):
        self.init_repo()
        self.env["TEST_FC_HOOK"] = f"echo evil > '{self.project}/.git/hooks/post-checkout'"
        result = self.run_launcher(5, 1, "")
        self.assertEqual(result.returncode, 5)
        self.assertIn("WARNING", result.stderr)
        self.assertIn(".git/hooks/post-checkout", result.stderr)


if __name__ == "__main__":
    unittest.main()
