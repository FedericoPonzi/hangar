# Agent CLIs ("harnesses") the wrappers can run, and the sandbox path check.
# Sourced by both run.sh scripts on the host and by vm-init in the guest, so both
# sides agree.

# shellcheck disable=SC2034  # consumed by the sourcing script
HARNESSES="copilot claude gemini codex"

# harness_load NAME HOME
#   HARNESS_PACKAGE  npm package installed in the rootfs
#   HARNESS_CONFIG   state/auth directory, relative to HOME (persisted via the host)
#   HARNESS_CMD      default command (array) when no command is given
#   HARNESS_ENV      extra VAR=value for the command, pinning its state into HARNESS_CONFIG
#   HARNESS_SQLITE   WAL SQLite files in HARNESS_CONFIG that each microVM gets a private
#                    copy of (merged back on exit): VMs can't share one over NFS
# Returns 1 for an unknown NAME.
harness_load() {
  local home=$2
  HARNESS_ENV=(); HARNESS_SQLITE=()
  case "$1" in
    copilot)
      HARNESS_PACKAGE=@github/copilot; HARNESS_CONFIG=.copilot
      HARNESS_CMD=(copilot --banner); HARNESS_SQLITE=(session-store.db) ;;
    claude)
      # Without CLAUDE_CONFIG_DIR, Claude Code also keeps ~/.claude.json outside ~/.claude.
      HARNESS_PACKAGE=@anthropic-ai/claude-code; HARNESS_CONFIG=.claude
      HARNESS_CMD=(claude); HARNESS_ENV=("CLAUDE_CONFIG_DIR=${home}/.claude") ;;
    gemini)
      HARNESS_PACKAGE=@google/gemini-cli; HARNESS_CONFIG=.gemini
      HARNESS_CMD=(gemini) ;;
    codex)
      HARNESS_PACKAGE=@openai/codex; HARNESS_CONFIG=.codex
      HARNESS_CMD=(codex); HARNESS_ENV=("CODEX_HOME=${home}/.codex") ;;
    *) return 1 ;;
  esac
}

# sandbox_path_ok PATH: PATH can be mounted at the same path inside the sandbox, so
# git's absolute worktree paths work on both sides. It must be absolute and
# canonical, and must not cover the sandbox's system dirs or the agent's home.
sandbox_path_ok() {
  case "$1" in
    /*) ;;
    *) return 1 ;;
  esac
  case "$1" in
    *[[:cntrl:]]* | *:* | */./* | */../* | */. | */.. | *//* | */) return 1 ;;
    /proc | /proc/* | /sys | /sys/* | /dev | /dev/* | /run | /run/* | /etc | /etc/* | \
    /usr | /usr/* | /bin | /bin/* | /sbin | /sbin/* | /lib | /lib/* | /lib32 | /lib32/* | \
    /lib64 | /lib64/* | /libx32 | /libx32/* | /boot | /boot/* | /var | /var/* | \
    /root | /root/* | /home | /home/appuser | /home/appuser/* | /tmp) return 1 ;;
  esac
}
