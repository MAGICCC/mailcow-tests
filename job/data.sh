#!/usr/bin/env bash
# Backup, wipe and restore for the long tests. Runs on the mailcow VM as root.
# "wipe" deletes all data of this mailcow, "remove" deletes mailcow itself as well.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
BACKUP=/var/backups/mailcow-e2e
DIR=/opt/mailcow-dockerized
# only on the VM that these tests installed (VMs from before this file existed have the other one)
[ ! -f /root/e2e-branch ] || touch /root/e2e-test-vm
if [ ! -f /root/e2e-test-vm ] || { [ -f $DIR/mailcow.conf ] && ! grep -qx 'MAILCOW_HOSTNAME=mail.cow.test' $DIR/mailcow.conf; }; then
  echo "not a test VM, nothing was changed" >&2; exit 1
fi
[ "${1:-}" = remove ] || cd $DIR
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
    before=$(docker volume ls -q | wc -l)
    docker compose down -v 2>&1 | tail -1
    echo "volumes: $before before, $(docker volume ls -q | wc -l) after"
    docker compose up -d --quiet-pull 2>&1 | tail -1
    bash "$HERE/../setup/wait-ready.sh"
    ;;
  remove)
    # by label and not with the compose file, so that it also cleans up after a run that broke halfway
    label=label=com.docker.compose.project=mailcowdockerized
    for kind in container volume network; do
      flags=-q; [ $kind = container ] && flags=-aq
      ids=$(docker $kind ls $flags --filter $label)
      echo "$kind: $(wc -w <<<"$ids") deleted"
      [ -n "$ids" ] || continue
      [ $kind != container ] || docker stop -t 20 $ids >/dev/null
      docker $kind rm $ids >/dev/null
    done
    rm -rf $DIR $DIR.part "$BACKUP" /root/e2e-branch /root/mailcow-admin.txt /root/generate_config.log
    echo "deleted $DIR with its configuration"
    ;;
  restore)
    if grep -qx 'DOCKER_COMPOSE_VERSION=' mailcow.conf; then
      echo "set the empty DOCKER_COMPOSE_VERSION, as update.sh does (before 2026-12c the restore script stops without it)"
      sed -i 's/^DOCKER_COMPOSE_VERSION=$/DOCKER_COMPOSE_VERSION=native/' mailcow.conf
    fi
    python3 "$HERE/restore.py" "$BACKUP"
    bash "$HERE/../setup/wait-ready.sh"
    ;;
  *) echo "usage: data.sh backup|wipe|restore|remove" >&2; exit 2 ;;
esac
