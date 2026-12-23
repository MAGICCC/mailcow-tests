# shellcheck shell=bash
# Sourced by setup.sh and run.sh, on your PC.
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 1
[ -f lab.conf ] || { echo "lab.conf is missing: copy lab.conf.example and enter the addresses of your VMs" >&2; exit 1; }
. ./lab.conf
lab() { bash "$LAB" "$@"; }
on_mailcow() { lab ssh "$MAILCOW_IP" "$@"; }
on_client() { lab ssh "$CLIENT_IP" "$@"; }

# Copies the suite to both VMs and lets the client log in to the mailcow VM. The client needs that for the backup, update
# and reboot tests. Its key is created on the client and never leaves it.
sync_vms() {
  local files="lab.conf setup job tests patches" pub host
  tar c --exclude=__pycache__ $files | on_mailcow 'mkdir -p e2e && tar x -C e2e'
  tar c --exclude=__pycache__ $files | on_client 'mkdir -p e2e && tar x -C e2e'
  pub=$(on_client 'mkdir -p -m 700 .ssh; [ -f .ssh/e2e ] || ssh-keygen -q -t ed25519 -N "" -C mailcow-e2e -f .ssh/e2e; cat .ssh/e2e.pub')
  on_mailcow "grep -qxF '$pub' .ssh/authorized_keys || echo '$pub' >> .ssh/authorized_keys"
  host=$(on_mailcow 'cut -d" " -f1,2 /etc/ssh/ssh_host_ed25519_key.pub')
  on_client "echo '$MAILCOW_IP $host' > .ssh/e2e_known_hosts"
}

# Hands the API key to the client without showing it
copy_api_key() {
  on_mailcow 'sudo grep ^API_KEY= /opt/mailcow-dockerized/mailcow.conf' | on_client 'umask 077; cat > e2e.env'
}
