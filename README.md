# Copilot Wrapper

Run an AI coding agent CLI — GitHub Copilot by default, or Claude Code, Gemini CLI
or Codex — sandboxed away from your host. The agent works on the one project you
give it and gets its own toolchain, with its logins and history kept in a host
directory (`~/dev/<agent>_config`) that persists across runs. Nothing of the agent
is installed on your host.

Pick the agent with `HARNESS` (`copilot`, `claude`, `gemini`, `codex`), e.g.
`HARNESS=claude ./v2-vmm/run.sh ~/my-project`.

There are two ways to run it. The following is the same for both wrappers.

- **Usage:** `run.sh [-w BRANCH] [PROJECT] [COMMAND...]`. No path means the current directory;
  anything after the path replaces the default `copilot --banner`, passed through
  exactly (e.g. `run.sh ~/my-project bash`). Log in the first time, e.g.
  `run.sh ~/my-project copilot auth login --device`; for the other agents log in
  inside them.
- **Your project** is at the same path inside the sandbox as on your host, so
  git worktrees work on both sides. Files you create keep your user's ownership.
  System dirs (`/etc`, `/usr`, `/home`, ...) can't be mounted. Sessions recorded
  before this change are listed under their old `/work/<project-name>` path.
- **Worktrees:** `run.sh -w BRANCH ~/repo` creates (or reuses) a git worktree at
  `~/repo/.worktrees/BRANCH` (git-ignored via `.git/info/exclude`), mounts the repo
  and starts the agent there. The branch is created from `HEAD` if it doesn't exist.
  With `WORKTREE_CLEANUP=1` the worktree and branch are removed on exit, but only
  if it's still on that branch, has no uncommitted changes, is merged into `HEAD`
  and the git check below found `.git` unchanged.
- **Git check:** the agent can write to `.git`, so on exit the wrapper compares
  each repository's config, hooks (also of worktrees and submodules) and any new
  `.git` dirs in the project against launch, and prints a WARNING with a diff if they changed (a planted hook
  would run on your host next time you use git). It only runs at exit, and doesn't
  cover tracked files such as a husky hooks dir. `GIT_GUARD=0` turns it off.
- **Agent config:** logins, settings and history live in `~/dev/<agent>_config/` on
  the host (e.g. `~/dev/copilot_config`, shown as `~/.copilot` in the sandbox).
  Change it with `AGENT_CONFIG_DIR`.
- **Extra packages:** the agent can `sudo apt-get install` them, but they're gone
  when the sandbox exits. Put permanent ones in [`common/Dockerfile`](common/Dockerfile)
  and rebuild.
- **Clipboard:** copying in the agent lands on your host clipboard through a
  one-way bridge (the sandbox can't read it). It needs `wl-clipboard` (Wayland) or
  `xclip`/`xsel` (X11) on the host; without it, copying is off.
- **Versions:** `COPILOT_VERSION` (default `1.0.112`) picks the Copilot CLI built
  into the image, or run `build.sh 1.2.3`.
  Copilot and Codex (`0.169.0`) are pinned to stable releases at least seven days
  old at the time of this update, rather than floating `latest`. These may be
  older than an existing installation; Copilot's runtime self-updater is unchanged.
- **Aliases:** e.g. `alias copilot-wrapper='/abs/path/to/copilot-wrapper/v1-docker/run.sh'`.

## v1-docker: in a Docker container

```bash
./v1-docker/build.sh
./v1-docker/run.sh ~/my-project
```

- **Pros:** needs only Docker; nothing else to set up; starts instantly.
- **Cons:** weaker isolation — the container shares your host kernel, so a kernel
  or Docker escape reaches the host; no per-run network isolation.

See the [v1-docker README](v1-docker/README.md).

## v2-vmm: in a Firecracker microVM

```bash
./v2-vmm/doctor.sh --fix
./v2-vmm/run.sh ~/my-project
```

- **Pros:** much stronger isolation — each run is its own VM with its own kernel and
  network, and only your project and the agent config are shared (over NFS, to that
  VM only); boots in about two seconds; no password prompts once set up.
- **Cons:** Linux with KVM only; one-time host setup (Docker to build the image, an
  NFS server, networking); while a VM runs, new Copilot sessions in it only reach
  the shared history (`/resume`) when it exits.

See the [v2-vmm README](v2-vmm/README.md).

Don't run v1 and v2 on the same agent config at the same time. v1 writes
Copilot's SQLite history database in place, while v2 merges its VMs' private
copies into it on exit. SQLite can't coordinate those two writers across
Docker and a VM, and the database can get corrupted. Running them one after
the other is fine.

## MCP servers

The agent can use MCP servers that run on your host. Only Godot is available so far.
Each MCP has one folder per wrapper, `mcps/<name>/v1-docker/` or
`mcps/<name>/v2-vmm/`; follow the one matching the wrapper you use, since the
networking differs (e.g. [Godot](mcps/godot/README.md)). They currently register
with Copilot only. See [mcps](mcps/README.md).

There is also an [Ubuntu Docker installer](common/README.md).

## TODO

- [ ] Selective network access: host-approved exceptions to v2's default LAN block,
  and potentially an internet destination allowlist.
