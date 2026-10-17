#!/usr/bin/env python3
"""Host-side clipboard bridge for copilot-wrapper.

Listens on a unix socket and pipes anything received into the real system
clipboard tool. The container only ever sends bytes to copy: it cannot read the
clipboard, snoop input, or touch the display server.

Usage: clip-bridge.py <socket-path> [owner-pid]

With owner-pid, the bridge exits once that process is gone (the Firecracker
wrapper passes its own PID so a killed launcher can't leak the bridge).
"""
import os
import socket
import subprocess
import sys

# Clipboard writers in preference order: (binary, argv).
WRITERS = [
    ("wl-copy", ["wl-copy", "--type", "text/plain"]),
    ("xclip", ["xclip", "-selection", "clipboard"]),
    ("xsel", ["xsel", "--clipboard", "--input"]),
]


def pick_writer():
    from shutil import which
    for binary, argv in WRITERS:
        if which(binary):
            return argv
    return None


def owner_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def serve(sock_path, argv, owner=None):
    if os.path.exists(sock_path):
        os.unlink(sock_path)
    old = os.umask(0o177)  # socket created mode 0600 (owner only)
    try:
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
    finally:
        os.umask(old)
    srv.listen(8)
    if owner is not None:
        srv.settimeout(1)
    while True:
        try:
            conn, _ = srv.accept()
        except socket.timeout:
            if not owner_alive(owner):
                return
            continue
        conn.settimeout(None)
        # Double-fork: the intermediate child exits immediately (reaped here) and
        # the grandchild is reparented to init, so we never accumulate zombies and
        # don't need SIGCHLD tricks that break subprocess waiting.
        pid = os.fork()
        if pid != 0:                # parent: reap the short-lived child, keep serving
            conn.close()
            os.waitpid(pid, 0)
            continue
        if os.fork() != 0:          # intermediate child: exit, orphaning grandchild
            os._exit(0)
        srv.close()                 # grandchild: handle one copy then exit
        data = b""
        with conn:
            while True:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                data += chunk
        try:
            subprocess.run(argv, input=data, check=False)
        finally:
            os._exit(0)


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit("usage: clip-bridge.py <socket-path> [owner-pid]")
    argv = pick_writer()
    if argv is None:
        sys.exit("clip-bridge: no clipboard tool found (wl-copy/xclip/xsel)")
    owner = int(sys.argv[2]) if len(sys.argv) == 3 else None
    serve(sys.argv[1], argv, owner)


if __name__ == "__main__":
    main()
