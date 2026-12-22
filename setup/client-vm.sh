#!/usr/bin/env bash
# Sets up the test client VM: private DNS for the test zones and Python with pytest. Runs there as root, started by setup.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
. ../lab.conf
. ./tunnel.sh
export DEBIAN_FRONTEND=noninteractive
step() { echo "[client-vm] $*"; }

step "tunnel to the mailcow VM"
install_tunnel "$CLIENT_IP" "$MAILCOW_IP" "$CLIENT_TUN" "$STRANGER_TUN" "$ATTACKER_TUN"

step "packages"
apt-get -qq update
apt-get -qq install -y dnsmasq python3-pytest python3-aiosmtpd python3-dkim python3-dnspython python3-requests openssl swaks >/dev/null

step "DKIM key and certificate of the outside mail server (peer.test)"
install -d -o claude -g claude -m 700 /home/claude/peer
if [ ! -f /home/claude/peer/dkim.key ]; then
  openssl genrsa -traditional -out /home/claude/peer/dkim.key 2048 2>/dev/null
  openssl req -x509 -newkey rsa:2048 -nodes -days 3650 -subj /CN=mx.peer.test \
    -keyout /home/claude/peer/tls.key -out /home/claude/peer/tls.crt 2>/dev/null
  chown claude: /home/claude/peer/*
fi
PUB=$(openssl rsa -in /home/claude/peer/dkim.key -pubout -outform DER 2>/dev/null | base64 -w0)

step "DNS"
rev() { echo "$1" | awk -F. '{print $4"."$3"."$2"."$1".in-addr.arpa"}'; }
cat > /etc/dnsmasq.d/e2e.conf <<DNS
# Only on the tunnel, only the test zones. Written by client-vm.sh
listen-address=$CLIENT_TUN
bind-interfaces
no-resolv
no-hosts
local=/test/
local=/113.0.203.in-addr.arpa/
local-ttl=5
# mailcow: server mail.cow.test, mail domain cow.test
host-record=mail.cow.test,$MAILCOW_TUN
mx-host=cow.test,mail.cow.test,10
txt-record=cow.test,"v=spf1 mx -all"
txt-record=_dmarc.cow.test,"v=DMARC1; p=reject"
# outside mail server, everything set up correctly
host-record=mx.peer.test,$CLIENT_TUN
mx-host=peer.test,mx.peer.test,10
txt-record=peer.test,"v=spf1 ip4:$CLIENT_TUN -all"
txt-record=_dmarc.peer.test,"v=DMARC1; p=reject"
txt-record=e2e._domainkey.peer.test,"v=DKIM1; k=rsa; p=${PUB:0:200}","${PUB:200}"
# host that may not send for anybody; also a mail server without TLS, and relay host on port 2525
host-record=stranger.test,mx.plain.test,$STRANGER_TUN
mx-host=plain.test,mx.plain.test,10
DNS
systemctl restart dnsmasq

# lets the tests run a mail server on port 25 without being root
echo 'net.ipv4.ip_unprivileged_port_start=25' > /etc/sysctl.d/90-e2e.conf
sysctl -q -p /etc/sysctl.d/90-e2e.conf
step "done"
