#!/usr/bin/env bash
# Prints: branch, full commit, date, release tag. Runs on the mailcow VM as root.
cd /opt/mailcow-dockerized || exit 1
commit=$(cat /root/e2e-commit 2>/dev/null || git rev-parse HEAD)
echo "$(cat /root/e2e-branch || echo unknown) $(git log -1 --format='%H %cs' "$commit") $(git describe --tags --abbrev=0 "$commit" 2>/dev/null)"
