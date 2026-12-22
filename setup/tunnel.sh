#!/usr/bin/env bash
# Sourced by both setup scripts: point-to-point IPIP tunnel between the VMs, started before Docker.
# usage: install_tunnel LOCAL_LAN_IP REMOTE_LAN_IP TUNNEL_IP [more tunnel IPs...]
install_tunnel() {
  local lan=$1 peer=$2; shift 2
  {
    echo '#!/bin/sh'
    echo 'ip link del e2e0 2>/dev/null || true'
    echo 'set -e'
    echo "ip link add e2e0 type ipip local $lan remote $peer ttl 64"
    for ip in "$@"; do echo "ip addr add $ip/24 dev e2e0"; done
    echo 'ip link set e2e0 up'
  } > /usr/local/sbin/e2e-tunnel
  chmod 755 /usr/local/sbin/e2e-tunnel
  cat > /etc/systemd/system/e2e-tunnel.service <<'UNIT'
[Unit]
Description=Tunnel between the mailcow test VMs
Wants=network-online.target
After=network-online.target
Before=docker.service dnsmasq.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/e2e-tunnel
[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable -q e2e-tunnel.service
  systemctl restart e2e-tunnel.service
}
