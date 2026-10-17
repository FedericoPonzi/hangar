#!/usr/bin/env python3
"""Forward host terminal resizes into the v2 microVM over vsock.

Firecracker's serial console carries no window size, so run.sh only seeds the
guest tty with the size at launch. This keeps it in sync afterwards:

  winsize.py host <uds> <port> <pid>
      Host side, next to Firecracker. Sends the controlling terminal's size
      through Firecracker's vsock UDS (host-initiated "CONNECT <port>"
      protocol) at start and on every SIGWINCH, retrying while the guest agent
      isn't listening yet. Exits when <pid> (run.sh) is gone.

  winsize.py guest vsock:<port>|unix:<path> <tty>
      Guest side, started by vm-init. Applies each "rows cols" line to <tty>;
      the kernel then sends SIGWINCH to the tty's foreground process group.
"""
import fcntl
import os
import signal
import socket
import struct
import sys
import termios

MAX_DIM = 10000
LINE_LIMIT = 64
# Give up re-sending one size after this many 1s retries (e.g. a guest without
# the agent), so the VMM isn't poked forever; the next resize starts over.
MAX_ATTEMPTS = 30


def valid(size):
    return all(0 < dim < MAX_DIM for dim in size)


def parse_size(data):
    try:
        rows, cols = (int(part) for part in data.split())
    except ValueError:
        return None
    return (rows, cols) if valid((rows, cols)) else None


def read_line(sock):
    data = b""
    while b"\n" not in data and len(data) < LINE_LIMIT:
        chunk = sock.recv(LINE_LIMIT - len(data))
        if not chunk:
            break
        data += chunk
    return data.split(b"\n", 1)[0]


def terminal_size(fd):
    rows, cols, _, _ = struct.unpack(
        "HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8)
    )
    return rows, cols


def send_size(uds, port, size):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(uds)
            sock.sendall(f"CONNECT {port}\n".encode())
            if not read_line(sock).startswith(b"OK "):
                return False
            sock.sendall(f"{size[0]} {size[1]}\n".encode())
            return True
    except OSError:
        return False


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def host(uds, port, watch_pid):
    try:
        tty = os.open("/dev/tty", os.O_RDONLY | os.O_NOCTTY)
    except OSError:
        return 0
    # Blocked + sigtimedwait: no handler races, and a 1s tick for retries/liveness.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGWINCH})
    sent = None
    target = None
    attempts = 0
    while alive(watch_pid):
        try:
            size = terminal_size(tty)
        except OSError:
            return 0
        if size != target:
            target, attempts = size, 0
        if target != sent and valid(target) and attempts < MAX_ATTEMPTS:
            attempts += 1
            if send_size(uds, port, target):
                sent = target
        signal.sigtimedwait({signal.SIGWINCH}, 1.0)
    return 0


def listen(spec):
    kind, _, addr = spec.partition(":")
    if kind == "vsock":
        server = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
        server.bind((socket.VMADDR_CID_ANY, int(addr)))
    elif kind == "unix":
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(addr)
    else:
        raise ValueError(f"bad listen address: {spec}")
    server.listen(4)
    return server


def guest(spec, tty_path):
    try:
        server = listen(spec)
    except (OSError, AttributeError):
        return 0  # no vsock in this kernel: resizes just aren't forwarded
    while True:
        conn, _ = server.accept()
        with conn:
            conn.settimeout(2)
            try:
                size = parse_size(read_line(conn))
            except OSError:
                continue
        if size is None:
            continue
        try:
            fd = os.open(tty_path, os.O_RDWR | os.O_NOCTTY)
            try:
                fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", *size, 0, 0))
            finally:
                os.close(fd)
        except OSError:
            pass


def main(argv):
    if len(argv) == 5 and argv[1] == "host":
        return host(argv[2], int(argv[3]), int(argv[4]))
    if len(argv) == 4 and argv[1] == "guest":
        return guest(argv[2], argv[3])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
