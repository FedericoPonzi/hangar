#!/usr/bin/env bash
# LAN isolation: close v2 VMs first. Helper update + firewall setup, no rebuild.
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1

python3 -m unittest discover -s v2-vmm/tests

# Actual packet tests in isolated namespaces; no real LAN traffic.
sudo env VMM_NETWORK_TEST=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s v2-vmm/tests -p test_host_network.py -v

./v2-vmm/doctor.sh --fix
VMM_HOST_SMOKE=1 python3 -m unittest discover -s v2-vmm/tests -p test_host_smoke.py -v
