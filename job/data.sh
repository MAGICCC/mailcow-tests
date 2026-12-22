#!/usr/bin/env bash
# Backup, wipe and restore for the long tests. Runs on the mailcow VM as root. "wipe" deletes ALL data of this mailcow.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BACKUP=/var/backups/mailcow-e2e
cd /opt/mailcow-dockerized
case ${1:-} in
  backup)
    rm -rf "$BACKUP"; mkdir -p "$BACKUP"; chmod 755 "$BACKUP"
    MAILCOW_BACKUP_LOCATION=$BACKUP helper-scripts/backup_and_restore.sh backup all 2>&1 | tail -3
    cd "$BACKUP"/mailcow-*/
    for part in vmail crypt redis rspamd postfix mariadb; do
      ls backup_$part.* >/dev/null 2>&1 || { echo "backup of $part is missing"; exit 1; }
    done
    echo "size: $(du -sh . | cut -f1)"; ls -1sh | tail -n +2
    ;;
  wipe)
    # only on the VM that setup.sh installed: it has this file and the test hostname
    [ -f /root/e2e-branch ] && grep -qx 'MAILCOW_HOSTNAME=mail.cow.test' mailcow.conf || { echo "not a test VM"; exit 1; }
    before=$(docker volume ls -q | wc -l)
    docker compose down -v 2>&1 | tail -1
    echo "volumes: $before before, $(docker volume ls -q | wc -l) after"
    docker compose up -d --quiet-pull 2>&1 | tail -1
    bash "$HERE/../setup/wait-ready.sh"
    ;;
  restore)
    if grep -qx 'DOCKER_COMPOSE_VERSION=' mailcow.conf; then
      echo "set the empty DOCKER_COMPOSE_VERSION, as update.sh does (known bug, the restore script stops without it)"
      sed -i 's/^DOCKER_COMPOSE_VERSION=$/DOCKER_COMPOSE_VERSION=native/' mailcow.conf
    fi
    python3 "$HERE/restore.py" "$BACKUP"
    bash "$HERE/../setup/wait-ready.sh"
    ;;
  *) echo "usage: data.sh backup|wipe|restore" >&2; exit 2 ;;
esac
