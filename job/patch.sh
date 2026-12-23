#!/usr/bin/env bash
# Applies the fixes from patches/ to the installed mailcow, for ./run.sh --patched. Runs on the mailcow VM as root.
# usage: patch.sh [files]      (files: only change the files, mailcow is not running yet)
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd /opt/mailcow-dockerized
for patch in "$HERE"/patches/*.patch; do
  name=$(basename "$patch" .patch)
  if git apply --check "$patch" 2>/dev/null; then git apply "$patch"; echo "$name: applied"
  elif git apply --check --reverse "$patch" 2>/dev/null; then echo "$name: already in this mailcow"
  else echo "$name: does not fit this version of mailcow"; fi
done
# This script is part of the Dovecot image, which is not built again here
script=quota_notify.py
if ! git diff --quiet HEAD -- data/Dockerfiles/dovecot/$script; then
  chmod +x data/Dockerfiles/dovecot/$script
  printf 'services:\n  dovecot-mailcow:\n    volumes:\n      - ./data/Dockerfiles/dovecot/%s:/usr/local/bin/%s\n' $script $script \
    > docker-compose.override.yml
fi
[ "${1:-}" != files ] || exit 0
# PHP and the templates do not notice changed files by themselves
find data/web/templates/cache -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
docker compose up -d 2>&1 | tail -1   # if docker-compose.yml has changed
docker compose restart php-fpm-mailcow postfix-mailcow 2>&1 | tail -1
docker compose restart nginx-mailcow 2>&1 | tail -1   # it only asks for the address of PHP when it starts
bash "$HERE/setup/wait-ready.sh"
