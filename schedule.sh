#!/usr/bin/env bash
# Lets the client VM test staging and master every night on its own and upload the reports. Run this on your PC.
#   ./schedule.sh [HH:MM]                  set it up or change the time (default: 03:10, in $TZ_NAME)
#   ./schedule.sh --only-changed [HH:MM]   the same, but skip branches that have not changed since their last test
#   ./schedule.sh --now                    start it right away, in the background
#   ./schedule.sh --status                 next start, and what happened last
#   ./schedule.sh --remove                 stop doing it
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
REPO=${REPO:-MAGICCC/mailcow-tests}
TZ_NAME=${TZ_NAME:-Europe/Berlin}
case ${1:-} in
  --now) on_client 'sudo systemctl start --no-block e2e-nightly.service'; echo "Started, see ./schedule.sh --status"; exit ;;
  --status) on_client 'systemctl list-timers e2e-nightly.timer --no-pager | head -2; echo; tail -n 15 mailcow-tests/results/nightly.log 2>/dev/null || echo "has not run yet"
    if systemctl is-active -q e2e-nightly; then
      echo; echo "Running right now:"; tail -n 8 "$(ls -td mailcow-tests/results/20*/ | head -1)console.log"
    fi'; exit ;;
  --remove) on_client 'sudo systemctl disable --now e2e-nightly.timer; sudo rm -f /etc/systemd/system/e2e-nightly.*; sudo systemctl daemon-reload'; exit ;;
esac
options=''
if [ "${1:-}" = --only-changed ]; then options=--only-changed; shift; fi
time=${1:-03:10}
[[ $time =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] || { echo "the time has to look like 03:10" >&2; exit 2; }

sync_vms
on_client "REPO='$REPO' TIME='$time' TZ_NAME='$TZ_NAME' OPTIONS='$options' bash e2e/setup/nightly-vm.sh"
