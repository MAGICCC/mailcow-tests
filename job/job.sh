#!/usr/bin/env bash
# One test run with all its stages. Runs on the client VM as a service, so it goes on if the connection to your PC breaks.
# Started by run.sh: job.sh ID PREPARE(yes/no/fresh) BRANCH SLOW(yes/no) VERBOSE(yes/no) [pytest arguments...]
# PREPARE=fresh deletes mailcow and installs it again. $E2E_BASE is the version the long tests start with (default: master)
# E2E_PATCHED=yes applies the fixes from patches/ first
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
. ./lab.conf
id=$1 prepare=$2 branch=$3 slow=$4 verbose=$5; shift 5
out=$PWD/results/$id
mkdir -p "$out"
started=$(date -u +%Y-%m-%dT%H:%M:%SZ) base=''
export E2E_RESULTS=$out/tests.jsonl E2E_CONSOLE=$out/console.log E2E_VERBOSE=$verbose E2E_STARTED=$started

say() { echo "$*" >> "$E2E_CONSOLE"; }
mailcow() { ssh -i ~/.ssh/e2e -o UserKnownHostsFile=~/.ssh/e2e_known_hosts -o BatchMode=yes -o ConnectTimeout=5 "claude@$MAILCOW_IP" sudo "$@"; }
version() { mailcow bash e2e/job/version.sh; }

# action GROUP TITLE COMMAND...: a step that is not a pytest test, but shows up in the report like one
action() {
  local group=$1 title=$2 start log code=0; shift 2
  start=$(date +%s.%N) log=$(mktemp)
  "$@" > "$log" 2>&1 || code=$?
  python3 job/record.py "$group" "$title" "$start" "$code" "$log"
  rm -f "$log"
  return $code
}
tests() {  # tests GROUP(empty: by file) FILES AND ARGUMENTS...
  local group=$1; shift
  E2E_STAGE=$group python3 -m pytest -q --tb=long -W ignore -p no:cacheprovider "$@" >> "$out/pytest.log" 2>&1
}
reboot_vm() {
  local before after
  before=$(mailcow cat /proc/sys/kernel/random/boot_id)
  mailcow systemctl reboot || true
  for _ in $(seq 1 90); do
    sleep 2
    after=$(mailcow cat /proc/sys/kernel/random/boot_id 2>/dev/null) && [ "$after" != "$before" ] && break
  done
  [ -n "$after" ] && [ "$after" != "$before" ] || { echo "the VM did not come back"; return 1; }
  echo "the server is back"
}
reboot_mailcow() { reboot_vm && mailcow bash e2e/setup/wait-ready.sh && echo "all containers started by themselves"; }
fresh() { mailcow bash e2e/job/data.sh remove && reboot_vm; }
copy_api_key() { (umask 077; mailcow grep ^API_KEY= /opt/mailcow-dockerized/mailcow.conf > ~/e2e.env); }

# tunnel, DNS and packages of this VM, in case they have changed with a new version of the tests
sudo bash setup/client-vm.sh >> "$out/client.log" 2>&1 || say "setting up the client VM failed, see client.log"

ok=yes
if [ "$prepare" != no ]; then
  first=$branch
  # the long tests begin with a release and update later. The patches are made for the branch, some do not fit a release
  if [ "$slow" = yes ] && [ "${E2E_PATCHED:-no}" = no ]; then first=${E2E_BASE:-}; fi
  say "Start mailcow${first:+ ($first)}"
  if [ "$prepare" = fresh ]; then
    action "Installation" "Delete mailcow with all its data and restart the server" fresh || ok=no
    title="Install mailcow ${first:-master} from scratch"
  else
    title="Start mailcow${first:+ and switch to $first}"
  fi
  if [ $ok = yes ]; then
    action "Installation" "$title" mailcow env E2E_PATCHED="${E2E_PATCHED:-no}" bash e2e/setup/mailcow-vm.sh $first || ok=no
  fi
fi
if [ $ok = yes ] && [ "${E2E_PATCHED:-no}" = yes ]; then
  action "Installation" "Apply the patches" mailcow bash e2e/job/patch.sh || ok=no
fi
[ $ok = no ] || copy_api_key
started_ok=$ok full=$slow; [ $ok = yes ] || slow=no

if [ "$slow" = yes ]; then
  base=$(version) target=${branch:-staging}
  say ""; say "Backup and restore"
  g="Backup and restore"
  tests "$g" tests/slow/test_1_fill.py \
    && action "$g" "Create a full backup" mailcow bash e2e/job/data.sh backup \
    && action "$g" "Delete all data and start an empty mailcow" mailcow bash e2e/job/data.sh wipe \
    && tests "$g" tests/slow/test_2_wiped.py \
    && action "$g" "Restore the backup" mailcow bash e2e/job/data.sh restore \
    && tests "$g" tests/slow/test_3_check.py
  restored=$?
  say ""; say "Reboot"
  g="Reboot"
  # without the restored data the next tests need new data
  if [ $restored = 0 ] || tests "$g" tests/slow/test_1_fill.py; then
    tests "$g" tests/slow/test_4_before_reboot.py
    action "$g" "Reboot the server" reboot_mailcow \
      && tests "$g" tests/slow/test_5_after_reboot.py tests/slow/test_3_check.py
    say ""; say "Update to $target"
    g="Update to $target"
    if action "$g" "Update ${first:+from $first }to $target" mailcow bash e2e/job/update.sh "$target"; then
      tests "$g" tests/slow/test_3_check.py tests/slow/test_6_after_update.py
    else
      ok=no
    fi
  fi
fi

say ""
if [ $ok = yes ]; then
  say "Tests"
  [ "$slow" = no ] || set -- --languages all "$@"
  tests "" tests --ignore=tests/slow "$@"
  if [ "$slow" = yes ]; then
    say ""; say "Self-healing"
    tests "Self-healing" tests/slow/test_7_self_healing.py
    say ""; say "Outages"
    tests "Outages" tests/slow/test_7_outages.py
    say ""; say "Certificates"
    tests "Certificates" tests/slow/test_7_certificates.py
    say ""; say "IPv6"
    g=IPv6
    tests "$g" tests/slow/test_8_ipv6_off.py
    if action "$g" "Turn on IPv6" mailcow bash e2e/job/ipv6.sh on; then tests "$g" tests/slow/test_9_ipv6_on.py; fi
    action "$g" "Turn off IPv6 again" mailcow bash e2e/job/ipv6.sh off
  fi
else
  say "mailcow is not running, so the other tests are left out"
fi

mailcow bash e2e/job/logs.sh "$started" > "$out/mailcow.log" 2>&1
# without an installation the report names what should have been tested, and the branch is tried again next night
if [ $started_ok = yes ]; then installed=$(version); else installed=${branch:-master}; fi
python3 job/report.py "$out" "$started" "$full" "$installed" "$base" >> "$out/pytest.log" 2>&1 || say "the report failed, see pytest.log"
say ""; cat "$out/summary.txt" >> "$E2E_CONSOLE"
# the images of the version before the update, they would fill the disk over time
[ "$prepare" != fresh ] || mailcow docker image prune -af >/dev/null 2>&1
