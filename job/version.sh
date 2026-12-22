#!/usr/bin/env bash
# Prints: branch, full commit, date, release tag. Runs on the mailcow VM as root.
cd /opt/mailcow-dockerized && echo "$(cat /root/e2e-branch || echo unknown) $(git log -1 --format='%H %cs') $(git describe --tags --abbrev=0 2>/dev/null)"
