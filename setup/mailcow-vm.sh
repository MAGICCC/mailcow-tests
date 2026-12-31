#!/usr/bin/env bash
# Installs mailcow without any prompts on the mailcow test VM. Runs there as root, started by setup.sh.
# usage: mailcow-vm.sh [branch]      branch, tag or pull/<number>/head (default: master, or keep what is installed)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
HERE=$PWD
. ../lab.conf
. ./tunnel.sh
BRANCH=${1:-}
DIR=/opt/mailcow-dockerized
export DEBIAN_FRONTEND=noninteractive
step() { echo "[mailcow-vm] $*"; }

if [ -f $DIR/mailcow.conf ] && ! grep -qx 'MAILCOW_HOSTNAME=mail.cow.test' $DIR/mailcow.conf; then
  echo "There is a mailcow on this server that these tests did not install. Stopped, nothing was changed." >&2
  exit 1
fi
touch /root/e2e-test-vm   # job/data.sh only deletes data on servers with this file

step "tunnel to the client VM"
install_tunnel "$MAILCOW_IP" "$CLIENT_IP" "$MAILCOW_TUN" "$MAILCOW_TUN6" "$MAILCOW_TUN2"   # the last one is for the way back to the attacker

if ! command -v docker >/dev/null; then
  step "packages and Docker"
  apt-get -qq update
  apt-get -qq install -y ca-certificates curl git jq gawk openssl iputils-ping >/dev/null
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get -qq update
  apt-get -qq install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
fi

if [ ! -f /etc/docker/daemon.json ]; then
  # mailcow runs without IPv6 here. Docker's proxy would still accept IPv6 connections if the VM has a public address
  # and pass them on with an internal one, which makes mailcow an open relay (see its docs on disabling IPv6).
  step "turn off Docker's proxy"
  echo '{ "userland-proxy": false }' > /etc/docker/daemon.json
  systemctl restart docker
fi

if [ ! -f /swapfile ]; then
  step "2 GB swap (mailcow asks for at least 1 GB)"
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap -q /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

umask 0022
if [ ! -d $DIR ]; then
  step "clone"
  rm -rf $DIR.part   # left over from an interrupted run
  git clone -q https://github.com/mailcow/mailcow-dockerized $DIR.part
  mv $DIR.part $DIR
fi
cd $DIR
if [ ! -f mailcow.conf ]; then
  step "generate_config.sh (${BRANCH:-master})"
  git fetch -q origin "${BRANCH:-master}"
  git checkout -q -B e2e FETCH_HEAD
  echo "${BRANCH:-master}" > /root/e2e-branch; rm -f /root/e2e-commit
  git branch -q --set-upstream-to=origin/master e2e   # generate_config.sh --dev wants one
  [ "${E2E_PATCHED:-no}" = no ] || bash "$HERE/../job/patch.sh" files
  MAILCOW_HOSTNAME=mail.cow.test MAILCOW_TZ=Etc/UTC SKIP_CLAMD=n ENABLE_IPV6=false \
    ./generate_config.sh --dev </dev/null >/root/generate_config.log 2>&1
  sed -i -e 's/^SKIP_LETS_ENCRYPT=.*/SKIP_LETS_ENCRYPT=y/' \
         -e "s/^#API_KEY=.*/API_KEY=$(openssl rand -hex 24)/" \
         -e "s/^#API_ALLOW_FROM=.*/API_ALLOW_FROM=172.22.1.1,127.0.0.1,$CLIENT_IP,$CLIENT_TUN/" mailcow.conf
fi
if [ -n "$BRANCH" ]; then
  git fetch -q origin "$BRANCH"
  if [ "$(git rev-parse 'FETCH_HEAD^{commit}')" != "$(git rev-parse HEAD)" ]; then
    step "switch to $BRANCH"
    docker compose down 2>&1 | tail -1   # with the old compose file, data stays in the volumes
    git checkout -q -f -B e2e FETCH_HEAD
    echo "$BRANCH" > /root/e2e-branch; rm -f /root/e2e-commit
  fi
fi
grep -q '^API_KEY=.' mailcow.conf || { echo "API_KEY is missing in mailcow.conf" >&2; exit 1; }

step "send the test zones to the client's DNS server"
sed -i '/^# mailcow-e2e:/,$d' data/conf/unbound/unbound.conf
cat >> data/conf/unbound/unbound.conf <<UNBOUND
# mailcow-e2e: private test zones, answered by the test client
server:
  local-zone: "test." nodefault
  local-zone: "113.0.203.in-addr.arpa." nodefault
  domain-insecure: "test."
  domain-insecure: "113.0.203.in-addr.arpa."
  # Spamhaus lists the documentation addresses, for the tests they are ordinary ones
  local-zone: "113.0.203.zen.spamhaus.org." static
  local-zone: "8.b.d.0.1.0.0.2.ip6.arpa." nodefault
  domain-insecure: "8.b.d.0.1.0.0.2.ip6.arpa."
  local-zone: "e.2.e.0.8.b.d.0.1.0.0.2.zen.spamhaus.org." static
forward-zone:
  name: "test."
  forward-addr: $CLIENT_TUN
forward-zone:
  name: "113.0.203.in-addr.arpa."
  forward-addr: $CLIENT_TUN
forward-zone:
  name: "e.2.e.0.8.b.d.0.1.0.0.2.ip6.arpa."
  forward-addr: $CLIENT_TUN
UNBOUND

step "accept the outside test server although its address is not routable"
cat > data/conf/rspamd/override.d/mx_check.conf <<'RSPAMD'
# mailcow-e2e: do not probe the MX of the test sender, its address only exists between the two test VMs
exclude_domains = ["peer.test"];
RSPAMD

step "pull images"
docker compose pull -q
step "start"
docker compose up -d --remove-orphans --quiet-pull 2>&1 | tail -1
docker compose restart unbound-mailcow rspamd-mailcow 2>&1 | tail -1   # read the two files from above

step "wait until mailcow is ready"
bash "$HERE/wait-ready.sh"

if [ ! -f /root/mailcow-admin.txt ]; then
  step "replace the default admin password (saved in /root/mailcow-admin.txt)"
  # it needs a terminal. The input has to stay open, or the end of it becomes part of the password in the database
  (umask 077; { script -qec 'helper-scripts/mailcow-reset-admin.sh -y' /dev/null 2>&1; kill $!; } < <(sleep 60) |
    tr -d '\r' | grep -E '^(Username|Password)' > /root/mailcow-admin.txt)
fi
echo "${BRANCH:-$(cat /root/e2e-branch 2>/dev/null || echo master)}" > /root/e2e-branch
step "done: $(cat /root/e2e-branch) at $(git log -1 --format='%h, %cs')"
