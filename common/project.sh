# Project helpers shared by v1-docker/run.sh and v2-vmm/run.sh (host side).

PROJECT_SH_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=harness.sh
. "${PROJECT_SH_DIR}/harness.sh"

# worktree_prepare DIR BRANCH: create (or reuse) a worktree of DIR's repository for
# BRANCH at <repo>/.worktrees/BRANCH; a new BRANCH starts from the repo's HEAD.
# Sets WT_REPO (the repository root, to mount) and WT_DIR (where the agent starts).
# The worktrees live inside the repo so that one mount holds both them and the
# .git they point to.
WT_REPO=""
WT_DIR=""
WT_BRANCH=""
worktree_prepare() {
  local dir=$1 branch=$2 top common current
  command -v git >/dev/null 2>&1 || { echo "Error: -w needs git on the host." >&2; return 1; }
  top=$(git -C "${dir}" rev-parse --show-toplevel 2>/dev/null) \
    || { echo "Error: -w: '${dir}' is not a git repository." >&2; return 1; }
  common=$(git -C "${top}" rev-parse --path-format=absolute --git-common-dir) || return 1
  if [ "$(realpath "${common}")" != "$(realpath "${top}/.git")" ]; then
    echo "Error: -w: '${top}' is a linked worktree; run it from the main checkout." >&2
    return 1
  fi
  case "${branch}" in -*|'') echo "Error: -w: invalid branch name '${branch}'." >&2; return 1 ;; esac
  git check-ref-format "refs/heads/${branch}" \
    || { echo "Error: -w: invalid branch name '${branch}'." >&2; return 1; }
  top=$(realpath "${top}")
  sandbox_path_ok "${top}" || { sandbox_path_error "${top}"; return 1; }
  WT_DIR="${top}/.worktrees/${branch}"
  mkdir -p "${common}/info"
  grep -qxF '/.worktrees/' "${common}/info/exclude" 2>/dev/null \
    || printf '/.worktrees/\n' >> "${common}/info/exclude"
  if [ -e "${WT_DIR}/.git" ]; then
    current=$(git -C "${WT_DIR}" symbolic-ref --short -q HEAD || true)
    if [ "${current}" != "${branch}" ]; then
      echo "Error: -w: ${WT_DIR} has '${current:-a detached HEAD}' checked out, not '${branch}'." >&2
      return 1
    fi
  elif git -C "${top}" show-ref --verify --quiet "refs/heads/${branch}"; then
    git -C "${top}" worktree add --quiet "${WT_DIR}" "${branch}" || return 1
  else
    git -C "${top}" worktree add --quiet -b "${branch}" "${WT_DIR}" || return 1
  fi
  WT_REPO=${top}
  WT_BRANCH=${branch}
}

# worktree_cleanup: with WORKTREE_CLEANUP=1, remove the -w worktree (and its
# branch) if it has no uncommitted changes and is merged into the repo's HEAD.
# Callers must first make sure .git is unchanged: this runs git on the host.
worktree_cleanup() {
  local status
  [ -n "${WT_DIR}" ] && [ "${WORKTREE_CLEANUP:-0}" = 1 ] || return 0
  if [ "$(git -C "${WT_DIR}" symbolic-ref -q HEAD)" != "refs/heads/${WT_BRANCH}" ]; then
    echo "Kept worktree ${WT_DIR}: it is not on '${WT_BRANCH}' any more." >&2
  elif ! status=$(git -C "${WT_DIR}" status --porcelain) || [ -n "${status}" ]; then
    echo "Kept worktree ${WT_DIR}: it has uncommitted changes." >&2
  elif ! git -C "${WT_REPO}" merge-base --is-ancestor "refs/heads/${WT_BRANCH}" HEAD 2>/dev/null; then
    echo "Kept worktree ${WT_DIR}: '${WT_BRANCH}' is not merged into $(git -C "${WT_REPO}" rev-parse --abbrev-ref HEAD)." >&2
  elif git -C "${WT_REPO}" worktree remove "${WT_DIR}" >&2; then
    git -C "${WT_REPO}" branch -q -d "${WT_BRANCH}" >&2 || true
    echo "Removed worktree ${WT_DIR} and branch '${WT_BRANCH}'." >&2
  fi
}

# git_guard_start PROJECT / git_guard_finish: warn at exit if the session changed
# git hooks or config in PROJECT (see git-guard.py). GIT_GUARD=0 turns it off.
GIT_GUARD_STATE=""
GIT_GUARD_PROJECT=""
GIT_GUARD_PID=""
git_guard_start() {
  [ "${GIT_GUARD:-1}" != 0 ] || return 0
  if ! command -v python3 >/dev/null 2>&1; then
    echo "Note: python3 not found; .git changes made by the agent won't be checked." >&2
    return 0
  fi
  GIT_GUARD_STATE=$(mktemp -d "${TMPDIR:-/tmp}/git-guard.XXXXXX") || return 0
  GIT_GUARD_PROJECT=$1
  if [ "${2:-}" = async ]; then
    python3 "${PROJECT_SH_DIR}/git-guard.py" snapshot "${GIT_GUARD_PROJECT}" "${GIT_GUARD_STATE}" &
    GIT_GUARD_PID=$!
  else
    python3 "${PROJECT_SH_DIR}/git-guard.py" snapshot "${GIT_GUARD_PROJECT}" "${GIT_GUARD_STATE}"
  fi
}
git_guard_wait() {
  local rc=0
  [ -n "${GIT_GUARD_PID}" ] || return 0
  while kill -0 "${GIT_GUARD_PID}" 2>/dev/null; do
    wait "${GIT_GUARD_PID}" || true
  done
  wait "${GIT_GUARD_PID}" || rc=$?
  GIT_GUARD_PID=""
  return "${rc}"
}
# Fails if .git changed or wasn't checked.
git_guard_finish() {
  local rc=0
  git_guard_wait || rc=1
  [ -n "${GIT_GUARD_STATE}" ] || return 1
  python3 "${PROJECT_SH_DIR}/git-guard.py" check "${GIT_GUARD_PROJECT}" "${GIT_GUARD_STATE}" || rc=1
  rm -rf "${GIT_GUARD_STATE}"
  GIT_GUARD_STATE=""
  return "${rc}"
}

sandbox_path_error() {
  echo "Error: can't mount '$1' at the same path in the sandbox (system dir, the agent's home, or a ':' in the path)." >&2
}

# project_setup DIR [BRANCH]: sets PROJECT_MOUNT (mounted at the same path in the
# sandbox, so git's absolute worktree paths work on both sides) and AGENT_CWD.
# With BRANCH, mounts the whole repo and starts the agent in its worktree.
PROJECT_MOUNT=""
AGENT_CWD=""
project_setup() {
  if [ -n "${2:-}" ]; then
    worktree_prepare "$1" "$2" || return 1
    PROJECT_MOUNT=${WT_REPO}
    AGENT_CWD=${WT_DIR}
  else
    sandbox_path_ok "$1" || { sandbox_path_error "$1"; return 1; }
    PROJECT_MOUNT=$1
    AGENT_CWD=$1
  fi
}

# project_finish: once the sandbox is gone, report .git changes, then clean up
# the worktree only if .git is known to be unchanged (git would run its hooks).
project_finish() {
  if git_guard_finish; then
    worktree_cleanup
  elif [ -n "${WT_DIR}" ] && [ "${WORKTREE_CLEANUP:-0}" = 1 ]; then
    if [ "${GIT_GUARD:-1}" = 0 ] || ! command -v python3 >/dev/null 2>&1; then
      echo "Kept worktree ${WT_DIR}: .git was not checked (GIT_GUARD=0 or no python3)." >&2
    else
      echo "Kept worktree ${WT_DIR}: .git changed or was not checked (see above)." >&2
    fi
  fi
  return 0
}
