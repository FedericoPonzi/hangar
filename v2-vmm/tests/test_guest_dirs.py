import re
import subprocess
import unittest

from test_exit_status import VMM_DIR


def guest_dirs(project, workdir):
    source = (VMM_DIR / "vm-init.sh").read_text()
    match = re.search(r"^guest_dirs\(\) \{\n.*?^\}\n", source, re.S | re.M)
    assert match, "guest_dirs() not found in vm-init.sh"
    script = (f'. "{VMM_DIR.parent}/common/harness.sh"\n' + match.group(0)
              + 'guest_dirs "$@" && printf "%s\\n%s\\n" "$PROJECT_DIR" "$AGENT_CWD"')
    result = subprocess.run(["bash", "-c", script, "bash", project, workdir],
                            capture_output=True, text=True, check=False)
    return result.stdout.splitlines() if result.returncode == 0 else None


class GuestDirsTests(unittest.TestCase):
    def test_project_at_its_host_path(self):
        self.assertEqual(guest_dirs("/home/u/p", "/home/u/p"), ["/home/u/p", "/home/u/p"])

    def test_agent_starts_in_a_worktree_inside_the_project(self):
        self.assertEqual(guest_dirs("/home/u/p", "/home/u/p/.worktrees/a/b"),
                         ["/home/u/p", "/home/u/p/.worktrees/a/b"])

    def test_workdir_outside_the_project_falls_back_to_it(self):
        for workdir in ("", "/etc", "/home/u/pp", "/home/u/p/../x", "/home/u"):
            with self.subTest(workdir=workdir):
                self.assertEqual(guest_dirs("/home/u/p", workdir), ["/home/u/p", "/home/u/p"])

    def test_unusable_project_path_fails(self):
        for project in ("", "project", "/", "/etc", "/home/appuser", "/run/x"):
            with self.subTest(project=project):
                self.assertIsNone(guest_dirs(project, project))


if __name__ == "__main__":
    unittest.main()
