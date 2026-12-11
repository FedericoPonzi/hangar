# Hangar

Run a coding agent CLI (GitHub Copilot by default, or Claude Code, Gemini CLI
or Codex) in a sandbox that only sees the project you give it. The agent gets
its own toolchain, and its logins and history persist in a host directory.
Nothing of the agent is installed on your host.

## Pick a sandbox

|               | [v1-docker](v1-docker/README.md) | [v2-vmm](v2-vmm/README.md) |
|---------------|----------------------------------|----------------------------|
| Runs in       | Docker container                 | Firecracker microVM        |
| Isolation     | Shares the host kernel           | Own kernel and network; LAN blocked |
| Host needs    | Docker                           | Linux with KVM, Docker, NFS |
| Setup         | Build an image                   | One-time `doctor.sh --fix` |
| Startup       | Instant                          | About two seconds          |

```bash
./v1-docker/build.sh && ./v1-docker/run.sh ~/my-project   # Docker
./v2-vmm/doctor.sh --fix && ./v2-vmm/run.sh ~/my-project  # Firecracker
```

## Usage

```text
run.sh [-w BRANCH] [PROJECT] [COMMAND...]
```

- `PROJECT` defaults to the current directory. It appears at the same path in
  the sandbox, so git worktrees work on both sides, and new files keep your
  ownership. System directories (`/etc`, `/usr`, `/home`, ...) can't be mounted.
- `COMMAND` replaces the default `copilot --banner`, e.g. `run.sh ~/my-project bash`.
- Log in the first time with `run.sh ~/my-project copilot auth login --device`;
  other agents log in from inside.
- Pick the agent with `HARNESS` (`copilot`, `claude`, `gemini`, `codex`), e.g.
  `HARNESS=claude ./v2-vmm/run.sh ~/my-project`.
- Tip: `alias hangar=/abs/path/to/hangar/v2-vmm/run.sh`.

Both sandboxes share these features:

- **Worktrees:** `-w BRANCH` creates or reuses `PROJECT/.worktrees/BRANCH`
  (git-ignored via `.git/info/exclude`, branch created from `HEAD` if needed)
  and starts the agent there. With `WORKTREE_CLEANUP=1` it is removed on exit,
  but only if it's still on that branch, clean, merged into `HEAD`, and the git
  check passed.
- **Git check:** the agent can write to `.git`, and a planted hook would run on
  your host the next time you use git. On exit, Hangar compares each
  repository's config and hooks (including worktrees and submodules) and any
  new `.git` directories against launch, and prints a warning with a diff if
  they changed. Tracked hook directories (e.g. husky) aren't covered.
  `GIT_GUARD=0` turns it off.
- **Agent config:** logins, settings and history live in `~/dev/<agent>_config/`
  (e.g. `~/dev/copilot_config`, which is `~/.copilot` in the sandbox). Change it
  with `AGENT_CONFIG_DIR`.
- **Extra packages:** the agent can `sudo apt-get install` packages; they're gone
  when the sandbox exits. Add permanent ones to
  [`common/Dockerfile`](common/Dockerfile) and rebuild.
- **Clipboard:** copying in the agent reaches your host clipboard through a
  one-way bridge; the sandbox can't read it. Needs `wl-clipboard` (Wayland) or
  `xclip`/`xsel` (X11) on the host.
- **Versions:** Copilot (`1.0.112`) and Codex (`0.169.0`) are pinned. Build a
  different Copilot with `build.sh 1.2.3` or `COPILOT_VERSION=1.2.3`.

Don't run v1 and v2 on the same agent config at the same time: they write
Copilot's SQLite history differently, and concurrent writes from Docker and a VM
can corrupt it. Running them one after the other is fine.

## MCP servers

MCP servers running on your host can give the agent extra tools. Only
[Godot](mcps/godot/README.md) is available so far, and it registers with Copilot
only. See [mcps](mcps/README.md).

## TODO

- [ ] Selective network access: host-approved exceptions to v2's LAN block,
  and possibly an internet allowlist.

## License

[MIT](LICENSE)
