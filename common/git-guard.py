#!/usr/bin/env python3
"""Spot git settings an agent changed that would run code on the host.

The agent can write anywhere in the project, including .git: a hook, or a config
key such as core.fsmonitor, runs on your host the next time you use git there. A
planted .git folder in a subdirectory works the same way for git commands run in
that subdirectory.

  git-guard.py snapshot PROJECT STATE   record them at launch
  git-guard.py check PROJECT STATE      warn (with a diff) about changes since

check exits 0 if nothing changed, 1 if it warned or couldn't check.
"""
import difflib
import hashlib
import json
import os
import re
import stat
import sys

SKIP_DIRS = {"node_modules"}
# Files that point git at config/hooks or hold them (also in worktrees/* and modules/*).
GIT_FILES = {"config", "config.worktree", "commondir", "gitdir"}
MAX_SHOWN = 64 * 1024
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def read(path):
    """A comparable description of PATH; never follows symlinks or blocks."""
    try:
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            return "symlink -> " + os.readlink(path)
        if not stat.S_ISREG(st.st_mode):
            return "<not a regular file: mode %o>" % st.st_mode
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            digest, head, size = hashlib.sha256(), b"", 0
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
                if size <= MAX_SHOWN:
                    head += chunk[:MAX_SHOWN + 1 - size]
                size += len(chunk)
    except OSError as e:
        return "<unreadable: %s>" % (e.strerror or e)
    if size > MAX_SHOWN or b"\0" in head:
        return "<%d bytes, sha256 %s>" % (size, digest.hexdigest())
    return head.decode("utf-8", "replace")


def watched(git_dir):
    """Files in a .git directory that make git run commands, or point it elsewhere."""
    files = []
    for top, dirs, names in os.walk(git_dir):
        in_hooks = "hooks" in os.path.relpath(top, git_dir).split(os.sep)
        for n in dirs + names:
            path = os.path.join(top, n)
            if os.path.islink(path) or n in names and (
                    n in GIT_FILES if not in_hooks else not n.endswith(".sample")):
                files.append(path)
    return files


def scan(project):
    """{relative path: content} for every watched file, plus each .git itself."""
    found = {}
    for top, dirs, names in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and d != ".git"]
        path = os.path.join(top, ".git")
        if os.path.islink(path) or os.path.isfile(path):
            found[os.path.relpath(path, project)] = "gitfile: " + read(path).strip()
        elif os.path.isdir(path):
            found[os.path.relpath(path, project)] = "repository"
            for f in watched(path):
                found[os.path.relpath(f, project)] = read(f)
    return found


def shown(text):
    return CONTROL.sub(lambda m: "\\x%02x" % ord(m.group()), text)


def report(project, before, after):
    lines = []
    new_repos = [p for p, k in after.items() if k == "repository" and before.get(p) != "repository"]
    for path in sorted(set(before) | set(after)):
        old, new = before.get(path), after.get(path)
        if old == new or new == "repository" or old == "repository" and new is None:
            continue
        if any(path.startswith(r + os.sep) for r in new_repos):
            continue
        if new is None:
            lines.append("removed: " + path)
            continue
        lines.append(("new: " if old is None else "changed: ") + path)
        lines += list(difflib.unified_diff(
            (old or "").splitlines(), new.splitlines(), "before", "after", lineterm="", n=1))[2:]
    for repo in sorted(new_repos):
        lines.append("new repository: " + repo)
        for path in sorted(p for p in after if p.startswith(repo + os.sep)):
            lines.append("  " + path + ":")
            lines += ["    " + l for l in after[path].splitlines()]
    if not lines:
        return ""
    bar = "=" * 72
    return shown("\n".join([
        bar,
        "WARNING: git settings in %s changed during this session." % project,
        "Git runs hooks and some config (fsmonitor, aliases, filters, pager...) on",
        "your host. Review these before running git there:",
        "",
        *lines,
        bar,
    ])) + "\n"


def main(argv):
    if len(argv) != 4 or argv[1] not in ("snapshot", "check"):
        sys.stderr.write(__doc__)
        return 2
    action, project, state = argv[1], os.path.realpath(argv[2]), argv[3]
    manifest = os.path.join(state, "git-guard.json")
    try:
        if action == "snapshot":
            os.makedirs(state, exist_ok=True)
            with open(manifest, "w") as f:
                json.dump(scan(project), f)
            return 0
        try:
            with open(manifest) as f:
                before = json.load(f)
        except (OSError, ValueError):
            sys.stderr.write("git-guard: no snapshot in %s; .git was not checked.\n" % state)
            return 1
        warning = report(project, before, scan(project))
        sys.stderr.write(warning)
        return 1 if warning else 0
    except OSError as e:
        sys.stderr.write("git-guard: %s failed: %s\n" % (action, e))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
