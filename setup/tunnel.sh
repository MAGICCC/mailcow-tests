#!/usr/bin/env bash
# Sourced by both setup scripts: point-to-point tunnels between the VMs, started before Docker. One for IPv4 (e2e0) and
# one for IPv6 (e2e6), both inside the ordinary IPv4 connection of the VMs.
# usage: install_tunnel LOCAL_LAN_IP REMOTE_LAN_IP TUNNEL_IP [more tunnel IPs, v4 or v6...]
install_tunnel() {
  local lan=$1 peer=$2 before; shift 2
  before=$(cat /usr/local/sbin/e2e-tunnel 2>/dev/null)
  {
    echo '#!/bin/sh'
    echo 'ip link del e2e0 2>/dev/null; ip link del e2e6 2>/dev/null'
    echo 'set -e'
    echo "ip link add e2e0 type ipip local $lan remote $peer ttl 64"
    echo "ip link add e2e6 type sit local $lan remote $peer ttl 64"
    echo 'ip link set e2e0 up; ip link set e2e6 up'
    for ip in "$@"; do
      case $ip in
        *:*) echo "ip addr add $ip/64 dev e2e6 nodad" ;;
        *) echo "ip addr add $ip/24 dev e2e0" ;;
      esac
    done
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
  if [ "$before" != "$(cat /usr/local/sbin/e2e-tunnel)" ] || ! ip link show e2e6 >/dev/null 2>&1; then
    systemctl restart e2e-tunnel.service
  fi
}
