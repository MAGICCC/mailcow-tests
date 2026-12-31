#!/usr/bin/env bash
# Runs the tests and shows every test as it finishes. The full report is saved as results/<run>/report.md
#
#   ./run.sh                          all quick tests against what is installed
#   ./run.sh --reset                  first put mailcow back to the clean snapshot
#   ./run.sh --branch staging         first delete mailcow and install a branch, tag or pull/<number>/head from scratch
#   ./run.sh --slow [--branch ...]    the same, and also backup, restore, reboot, outages and the update from the release
#                                     before (default: staging)
#   ./run.sh --patched                first apply the fixes from patches/, known bugs should then be reported as fixed
#   ./run.sh -v                       show every step of every test
#   ./run.sh --publish                upload the report to GitHub afterwards, see publish.sh
#   ./run.sh --attach                 show a run again that is still going, or get its results
#   ./run.sh -k quota                 other arguments go to pytest
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
reset=no prepare=no branch='' slow=no patched=no verbose=no publish=no attach=no
while [ $# -gt 0 ]; do
  case $1 in
    --reset) reset=yes ;;
    --branch) prepare=fresh; branch=${2:?--branch needs a name}; shift ;;
    --slow) prepare=fresh; slow=yes ;;
    --patched) patched=yes ;;
    -v|--verbose) verbose=yes ;;
    --publish) publish=yes ;;
    --attach) attach=yes ;;
    -h|--help) sed -n '2,/^set/p' run.sh | sed '$d' | cut -c3-; exit ;;
    *) break ;;
  esac
  shift
done
[ $slow = no ] || branch=${branch:-staging}
[ $reset = no ] || [ $prepare = fresh ] || prepare=yes
# goes into a command line on the VM
[[ $branch =~ ^[A-Za-z0-9._/-]*$ && $branch != -* ]] || { echo "unusable branch name: $branch" >&2; exit 2; }

if [ $attach = yes ]; then
  id=$(on_client 'cat e2e/results/current')
else
  if on_client 'systemctl is-active -q e2e-nightly'; then
    echo "The nightly run is still going, see ./schedule.sh --status" >&2; exit 1
  elif on_client 'systemctl is-active -q e2e-job'; then
    echo "A run is still going. Show it with ./run.sh --attach" >&2; exit 1
  fi
  label=$branch
  [ -n "$label" ] || [ $prepare = yes ] || label=$(on_mailcow 'sudo cat /root/e2e-branch')
  id=$(date -u +%Y-%m-%d-%H%M%S)-$(tr / - <<<"${label:-release}")
  if [ $reset = yes ]; then
    echo "Reset to snapshot '$SNAPSHOT'"
    lab rollback "$MAILCOW_VMID" "$SNAPSHOT"
    lab start "$MAILCOW_VMID"
    for _ in $(seq 1 60); do on_mailcow true 2>/dev/null && break; sleep 2; done
  fi
  sync_vms
  args=''; [ $# -eq 0 ] || args=$(printf '%q ' "$@")
  on_client "mkdir -p e2e/results/$id && echo $id > e2e/results/current && touch e2e/results/$id/console.log &&
    sudo systemd-run -q --unit=e2e-job --collect --uid=claude -E HOME=/home/claude -E E2E_PATCHED=$patched \
      bash /home/claude/e2e/job/job.sh $id $prepare '$branch' $slow $verbose $args"
fi
# shows the output until the job has ended
on_client "pid=\$(systemctl show -p MainPID --value e2e-job); f=e2e/results/$id/console.log
  if [ \"\${pid:-0}\" != 0 ]; then tail -n +1 -f --pid=\$pid \$f; else cat \$f; fi"
mkdir -p results
on_client "tar c -C e2e/results $id" | tar xm --overwrite -C results
echo "Report: results/$id/report.md"
[ $publish = no ] || ./publish.sh "$id"
grep -q '^OK' "results/$id/summary.txt"
