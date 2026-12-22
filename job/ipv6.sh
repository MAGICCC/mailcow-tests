#!/usr/bin/env bash
# Turns IPv6 in mailcow on or off. Runs on the mailcow VM as root.
# While it is on, new IPv6 connections only get in through the tunnel. The VM can have a public address, and nobody
# outside should be able to reach this mailcow.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd /opt/mailcow-dockerized
lan=$(ip route show default | awk '{print $5; exit}')
rule=(DOCKER-USER -i "$lan" -m conntrack --ctstate NEW -j DROP)
case ${1:-} in
  on) value=true ;;
  off) value=false ;;
  *) echo "usage: ipv6.sh on|off" >&2; exit 2 ;;
esac
docker compose down 2>&1 | tail -1
sed -i "s/^ENABLE_IPV6=.*/ENABLE_IPV6=$value/" mailcow.conf
if [ $value = true ]; then
  ip6tables -C "${rule[@]}" 2>/dev/null || ip6tables -I "${rule[@]}"
fi
docker compose up -d 2>&1 | tail -1
if [ $value = false ]; then
  while ip6tables -D "${rule[@]}" 2>/dev/null; do :; done
fi
echo "ENABLE_IPV6=$value, networks: $(docker network inspect mailcowdockerized_mailcow-network -f '{{range .IPAM.Config}}{{.Subnet}} {{end}}')"
bash "$HERE/../setup/wait-ready.sh"
