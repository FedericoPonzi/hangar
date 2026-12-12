import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from test_exit_status import VMM_DIR, LauncherFixture

DOCKERFILE = VMM_DIR.parent / "common" / "Dockerfile"


class CopilotInstallTests(unittest.TestCase):
    def test_both_images_preinstall_ffmpeg(self):
        source = DOCKERFILE.read_text().replace("\\\n", "")
        toolchain, _, targets = source.partition("\nFROM toolchain AS v1\n")
        installs = re.findall(
            r"apt-get install -y --no-install-recommends ([^&\n]+)", toolchain,
        )
        self.assertTrue(any("ffmpeg" in install.split() for install in installs))
        self.assertIn("\nFROM toolchain AS v2\n", targets)

    def setUp(self):
        _, _, self.stage = DOCKERFILE.read_text().replace("\\\n", "").partition(
            "\nFROM toolchain AS v2\n"
        )

    def test_guest_provides_copilots_fallback_editor(self):
        install = next(
            line[4:] for line in self.stage.splitlines()
            if line.startswith("RUN apt-get update && apt-get install")
        ).split("&& rm", 1)[0]
        with tempfile.TemporaryDirectory(prefix="vmm-editor-install-") as temp:
            bin_dir = Path(temp)
            LauncherFixture.write_command(bin_dir / "apt-get", """
for package; do
  if [ "$package" = vim ]; then
    printf '#!/bin/sh\\nprintf "edited" > "$1"\\n' > "$TEST_BIN/vim"
    chmod +x "$TEST_BIN/vim"
    ln -s vim "$TEST_BIN/vi"
  fi
done
""")
            env = dict(
                os.environ, PATH=str(bin_dir), TEST_BIN=str(bin_dir),
            )
            for command in ("bash", "chmod", "ln"):
                (bin_dir / command).symlink_to(f"/usr/bin/{command}")
            result = subprocess.run(
                ["/bin/bash", "-ec", install], env=env,
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            prompt = bin_dir / "prompt"
            result = subprocess.run(
                ["/bin/bash", "-ec", 'vi "$1"', "editor", str(prompt)],
                env=env, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(prompt.read_text(), "edited")

    def test_copilot_updates_inside_the_guest_home(self):
        install = next(
            line[4:] for line in self.stage.splitlines()
            if line.startswith("RUN ") and "npm install" in line and "@github/copilot" in line
        )
        with tempfile.TemporaryDirectory(prefix="vmm-copilot-install-") as temp:
            root = Path(temp)
            home = root / "home"
            home.mkdir()
            bin_dir = root / "bin"
            bin_dir.mkdir()
            global_prefix = root / "global"
            (global_prefix / "bin").mkdir(parents=True)
            ownership = root / "ownership"
            LauncherFixture.write_command(bin_dir / "npm", """
prefix=$TEST_GLOBAL
while [ "$#" -gt 0 ]; do
  case "$1" in
    --prefix) prefix=$2; shift ;;
    --prefix=*) prefix=${1#--prefix=} ;;
  esac
  shift
done
package="$prefix/lib/node_modules/@github/copilot"
mkdir -p "$prefix/bin" "$package"
printf '#!/bin/sh\\ncd "$(dirname "$(readlink -f "$0")")" && mkdir .copilot-update-test\\n' > "$package/copilot"
chmod +x "$package/copilot"
ln -s "$package/copilot" "$prefix/bin/copilot"
""")
            LauncherFixture.write_command(
                bin_dir / "chown", 'printf "%s\\n" "$@" > "$TEST_OWNERSHIP"\n'
            )
            install = install.replace("/home/appuser", str(home))
            install = install.replace("/usr/local", str(global_prefix))
            result = subprocess.run(
                ["bash", "-ec", install],
                env=dict(
                    os.environ,
                    PATH=f"{bin_dir}:{os.environ['PATH']}",
                    COPILOT_VERSION="test",
                    TEST_GLOBAL=str(global_prefix),
                    TEST_OWNERSHIP=str(ownership),
                ),
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            executable = global_prefix / "bin/copilot"
            package = executable.resolve().parent
            self.assertTrue(package.is_relative_to(home), str(package))
            owned_paths = ownership.read_text().splitlines()
            self.assertIn("-R", owned_paths)
            self.assertIn("appuser:appuser", owned_paths)
            self.assertTrue(any(
                package.is_relative_to(Path(path)) for path in owned_paths
                if path.startswith("/")
            ))
            result = subprocess.run(
                [str(executable)], capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((package / ".copilot-update-test").is_dir())
            source = (VMM_DIR / "vm-init.sh").read_text()
            self.assertRegex(
                source,
                re.compile(r'chown -R "\$\{HOST_UID\}:\$\{HOST_GID\}" /home/appuser'),
            )


if __name__ == "__main__":
    unittest.main()
