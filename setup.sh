#!/usr/bin/env bash
# Creates and installs both test VMs, then takes the snapshot that run.sh --reset goes back to.
# Safe to run again: existing VMs and the snapshot are kept.
# usage: ./setup.sh [mailcow branch]      (default: master)
# To start over: destroy both VMs, delete .snapshot-taken, run this again.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
branch=${1:-}
[[ $branch =~ ^[A-Za-z0-9._/-]*$ && $branch != -* ]] || { echo "unusable branch name: $branch" >&2; exit 2; }
pool=$(lab list | cut -f1)
grep -qx "$MAILCOW_VMID" <<<"$pool" || lab create "$MAILCOW_VMID" mailcow-e2e "$MAILCOW_IP" 4 8192 40
grep -qx "$CLIENT_VMID" <<<"$pool" || lab create "$CLIENT_VMID" mailcow-client "$CLIENT_IP" 2 2048 16
sync_vms
on_client 'sudo bash e2e/setup/client-vm.sh'
on_mailcow "sudo bash e2e/setup/mailcow-vm.sh $branch"
copy_api_key
if [ ! -f .snapshot-taken ]; then
  echo "Take snapshot '$SNAPSHOT'"
  # stopped containers, so that the databases on the snapshot are consistent; run.sh --reset starts them again
  on_mailcow 'cd /opt/mailcow-dockerized && sudo docker compose stop 2>&1 | tail -1 && sync'
  lab snapshot "$MAILCOW_VMID" "$SNAPSHOT"
  touch .snapshot-taken
  on_mailcow 'cd /opt/mailcow-dockerized && sudo docker compose up -d 2>&1 | tail -1'
fi
echo "Ready: ./run.sh"
