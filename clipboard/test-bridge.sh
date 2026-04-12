#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
TMPDIR=$(mktemp -d)
trap 'if [ -f "$TMPDIR/bridge/bridge.pid" ]; then kill "$(cat "$TMPDIR/bridge/bridge.pid")" >/dev/null 2>&1 || true; fi; rm -rf "$TMPDIR"' EXIT

BRIDGE="$REPO_ROOT/clipboard/host-clipboard-bridge.sh"

mkdir -p "$TMPDIR/bin" "$TMPDIR/bridge"

cat > "$TMPDIR/bin/wl-copy" <<'EOF'
#!/usr/bin/env bash
cat > "${TEST_CLIPBOARD_OUTPUT}"
EOF
chmod +x "$TMPDIR/bin/wl-copy"

ln -sf "$REPO_ROOT/clipboard/container-clipboard-proxy.sh" "$TMPDIR/bin/xsel"

export PATH="$TMPDIR/bin:$PATH"
export XDG_SESSION_TYPE=wayland
export WAYLAND_DISPLAY=wayland-0
export TEST_CLIPBOARD_OUTPUT="$TMPDIR/copied.txt"
export COPILOT_BRIDGE_DIR="$TMPDIR/bridge"

# --- Test: ensure_running starts bridge and reuses it ---
"$BRIDGE" --ensure-running
[ -p "$TMPDIR/bridge/clipboard.fifo" ]
[ -f "$TMPDIR/bridge/bridge.pid" ]
first_pid=$(cat "$TMPDIR/bridge/bridge.pid")

"$BRIDGE" --ensure-running
second_pid=$(cat "$TMPDIR/bridge/bridge.pid")
[ "$first_pid" = "$second_pid" ]
echo "PASS: bridge reuse"

# --- Test: kill stale process when FIFO missing ---
rm -f "$TMPDIR/bridge/clipboard.fifo"
"$BRIDGE" --ensure-running
[ -p "$TMPDIR/bridge/clipboard.fifo" ]
restarted_pid=$(cat "$TMPDIR/bridge/bridge.pid")
kill -0 "$restarted_pid" 2>/dev/null
[ "$restarted_pid" != "$first_pid" ]
echo "PASS: stale process killed and new one started"

# --- Test: copy through FIFO ---
printf 'hello from bridge' > "$TMPDIR/bridge/clipboard.fifo"
sleep 1
grep -F 'hello from bridge' "$TMPDIR/copied.txt" >/dev/null
echo "PASS: copy through FIFO"

# --- Test: refcount inc/dec ---
COPILOT_BRIDGE_DIR="$TMPDIR/bridge" "$BRIDGE" --inc-ref
[ "$(cat "$TMPDIR/bridge/bridge.refcount")" = "1" ]
COPILOT_BRIDGE_DIR="$TMPDIR/bridge" "$BRIDGE" --inc-ref
[ "$(cat "$TMPDIR/bridge/bridge.refcount")" = "2" ]
COPILOT_BRIDGE_DIR="$TMPDIR/bridge" "$BRIDGE" --dec-ref
[ "$(cat "$TMPDIR/bridge/bridge.refcount")" = "1" ]
COPILOT_BRIDGE_DIR="$TMPDIR/bridge" "$BRIDGE" --dec-ref
[ "$(cat "$TMPDIR/bridge/bridge.refcount")" = "0" ]
echo "PASS: refcount inc/dec"

# --- Test: bridge exits when refcount reaches 0 after a copy ---
# Reset: kill current bridge, start fresh with refcount=1
kill "$(cat "$TMPDIR/bridge/bridge.pid")" 2>/dev/null || true
sleep 0.5
rm -f "$TMPDIR/bridge/clipboard.fifo" "$TMPDIR/bridge/bridge.pid"
echo "1" > "$TMPDIR/bridge/bridge.refcount"
"$BRIDGE" --ensure-running
bridge_pid=$(cat "$TMPDIR/bridge/bridge.pid")
kill -0 "$bridge_pid" 2>/dev/null

# Decrement refcount to 0
COPILOT_BRIDGE_DIR="$TMPDIR/bridge" "$BRIDGE" --dec-ref
[ "$(cat "$TMPDIR/bridge/bridge.refcount")" = "0" ]

# Trigger one copy so the bridge checks refcount and exits
printf 'trigger-exit' > "$TMPDIR/bridge/clipboard.fifo" || true
sleep 1
# Bridge should have exited: PID file removed or process no longer functional
if [ ! -f "$TMPDIR/bridge/bridge.pid" ]; then
  echo "PASS: bridge exits on refcount 0"
else
  local_pid=$(cat "$TMPDIR/bridge/bridge.pid" 2>/dev/null || true)
  if [ -z "$local_pid" ]; then
    echo "PASS: bridge exits on refcount 0"
  else
    # Check /proc state: zombie (Z) counts as exited
    state=$(cat /proc/"$local_pid"/status 2>/dev/null | grep '^State:' | awk '{print $2}' || echo "gone")
    if [ "$state" = "Z" ] || [ "$state" = "gone" ]; then
      echo "PASS: bridge exits on refcount 0"
    else
      echo "FAIL: bridge should have exited on refcount 0 (state=$state)"
      exit 1
    fi
  fi
fi

# --- Test: log cap ---
rm -f "$TMPDIR/bridge/bridge.pid" "$TMPDIR/bridge/clipboard.fifo"
dd if=/dev/urandom of="$TMPDIR/bridge/bridge.log" bs=1024 count=2048 2>/dev/null
echo "1" > "$TMPDIR/bridge/bridge.refcount"
"$BRIDGE" --ensure-running
sleep 0.5
log_size=$(wc -c < "$TMPDIR/bridge/bridge.log")
[ "$log_size" -le 1100000 ] || { echo "FAIL: log not capped (size: $log_size)"; exit 1; }
echo "PASS: log capped"

# --- Test: xsel default mode blocked ---
if COPILOT_CLIPBOARD_FIFO="$TMPDIR/bridge/clipboard.fifo" "$TMPDIR/bin/xsel" 2>/dev/null; then
  echo "FAIL: bare xsel should be blocked"
  exit 1
fi
echo "PASS: xsel default (output) blocked"

# xsel -i should succeed (write to FIFO)
kill "$(cat "$TMPDIR/bridge/bridge.pid")" 2>/dev/null || true
sleep 0.5
rm -f "$TMPDIR/bridge/clipboard.fifo"
mkfifo "$TMPDIR/bridge/clipboard.fifo"
( dd if="$TMPDIR/bridge/clipboard.fifo" of=/dev/null bs=1 count=100 status=none & )
printf 'input-test' | COPILOT_CLIPBOARD_FIFO="$TMPDIR/bridge/clipboard.fifo" "$TMPDIR/bin/xsel" -i
echo "PASS: xsel -i allowed"

# --- Test: run.sh passes bridge args ---
kill "$(cat "$TMPDIR/bridge/bridge.pid" 2>/dev/null)" 2>/dev/null || true
rm -f "$TMPDIR/bridge/clipboard.fifo" "$TMPDIR/bridge/bridge.pid" "$TMPDIR/bridge/bridge.refcount"
"$BRIDGE" --ensure-running
echo "0" > "$TMPDIR/bridge/bridge.refcount"

run_out=$(bash -lc 'docker(){ printf "%s\n" "$@"; }; export -f docker; PATH="'"$TMPDIR"'/bin:$PATH" XDG_SESSION_TYPE=wayland WAYLAND_DISPLAY=wayland-0 COPILOT_BRIDGE_DIR="'"$TMPDIR"'/bridge" ./run.sh /work/copilot-wrapper copilot --banner')
printf '%s\n' "$run_out" | grep -F 'COPILOT_CLIPBOARD_FIFO=/tmp/copilot-clipboard-bridge.fifo' >/dev/null
printf '%s\n' "$run_out" | grep -F "$TMPDIR/bridge/clipboard.fifo:/tmp/copilot-clipboard-bridge.fifo" >/dev/null
echo "PASS: run.sh passes bridge args"

# After docker exits, run.sh should have decremented refcount
ref_after=$(cat "$TMPDIR/bridge/bridge.refcount")
[ "$ref_after" = "0" ] || { echo "FAIL: refcount should be 0 after run.sh exits (got: $ref_after)"; exit 1; }
echo "PASS: run.sh decrements refcount on exit"

echo ""
echo "All clipboard bridge tests passed"
