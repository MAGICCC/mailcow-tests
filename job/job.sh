#!/usr/bin/env bash
# One test run with all its stages. Runs on the client VM as a service, so it goes on if the connection to your PC breaks.
# Started by run.sh: job.sh ID PREPARE(yes/no/fresh) BRANCH SLOW(yes/no) VERBOSE(yes/no) [pytest arguments...]
# PREPARE=fresh deletes mailcow and installs BRANCH from scratch. SLOW=yes needs a BRANCH.
# $E2E_BASE is the version that the update test at the end starts from (default: the release before)
# E2E_PATCHED=yes applies the fixes from patches/ first
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
. ./lab.conf
id=$1 prepare=$2 branch=$3 slow=$4 verbose=$5; shift 5
out=$PWD/results/$id
mkdir -p "$out"
started=$(date -u +%Y-%m-%dT%H:%M:%SZ) base='' updated=''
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
# mailcow's logs are gone when its containers are made again, so this comes before every such step and at the end
save_logs() { mailcow bash e2e/job/logs.sh "$started" >> "$out/mailcow.log" 2>&1; }
copy_api_key() { (umask 077; mailcow grep ^API_KEY= /opt/mailcow-dockerized/mailcow.conf > ~/e2e.env); }

# tunnel, DNS and packages of this VM, in case they have changed with a new version of the tests
sudo bash setup/client-vm.sh >> "$out/client.log" 2>&1 || say "setting up the client VM failed, see client.log"

ok=yes
if [ "$prepare" != no ]; then
  say "Start mailcow${branch:+ ($branch)}"
  title="Start mailcow${branch:+ and switch to $branch}"
  if [ "$prepare" = fresh ]; then
    action "Installation" "Delete mailcow with all its data and restart the server" fresh || ok=no
    title="Install mailcow ${branch:-master} from scratch"
  fi
  [ $ok = no ] || action "Installation" "$title" \
    mailcow env E2E_PATCHED="${E2E_PATCHED:-no}" bash e2e/setup/mailcow-vm.sh $branch || ok=no
fi
if [ $ok = yes ] && [ "${E2E_PATCHED:-no}" = yes ]; then
  action "Installation" "Apply the patches" mailcow bash e2e/job/patch.sh || ok=no
fi
full=$slow
if [ $ok = yes ]; then
  copy_api_key
  installed=$(version)
else
  # the report then names what should have been tested, and the branch is tried again next night
  slow=no installed=${branch:-master}
fi

if [ "$slow" = yes ]; then
  say ""; say "Backup and restore"
  g="Backup and restore"
  tests "$g" tests/slow/test_1_fill.py \
    && action "$g" "Create a full backup" mailcow bash e2e/job/data.sh backup \
    && save_logs \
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
    save_logs
    if action "$g" "Turn on IPv6" mailcow bash e2e/job/ipv6.sh on; then tests "$g" tests/slow/test_9_ipv6_on.py; fi
    save_logs
    action "$g" "Turn off IPv6 again" mailcow bash e2e/job/ipv6.sh off
  fi
else
  say "mailcow is not running, so the other tests are left out"
fi
save_logs

# The last stage, because it needs an older mailcow: installs the release before and updates that
update() {
  local g="Update to $branch" from=''
  say ""; say "$g"
  # the patches are made for the branch, some do not fit a release. With them, the patched mailcow is updated
  if [ "${E2E_PATCHED:-no}" = no ]; then
    from=${E2E_BASE:-$(python3 job/release_before.py "$(cut -d' ' -f2 <<<"$installed")")}
    [ -n "$from" ] || { action "$g" "Find out the release before" false; return 1; }
    action "$g" "Delete mailcow again and restart the server" fresh || return 1
    action "$g" "Install mailcow $from from scratch" mailcow bash e2e/setup/mailcow-vm.sh "$from" || return 1
    copy_api_key
  fi
  base=$(version)
  local filled=0
  tests "$g" tests/slow/test_1_fill.py || filled=1
  save_logs
  [ $filled = 0 ] || return 1
  if action "$g" "Update ${from:+from $from }to $branch" mailcow bash e2e/job/update.sh "$branch"; then
    updated=$(version)
    tests "$g" tests/slow/test_3_check.py tests/slow/test_6_after_update.py
  fi
  save_logs
}
[ "$slow" = no ] || update

python3 job/report.py "$out" "$started" "$full" "$installed" "$base" "$updated" >> "$out/pytest.log" 2>&1 \
  || say "the report failed, see pytest.log"
say ""; cat "$out/summary.txt" >> "$E2E_CONSOLE"
# the images of the version before the update, they would fill the disk over time
[ "$prepare" != fresh ] || mailcow docker image prune -af >/dev/null 2>&1
