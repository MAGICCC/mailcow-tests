#!/usr/bin/env bash
# Tests staging and master if they have changed, and uploads the reports. Runs on the client VM every night,
# see schedule.sh. Every branch gets a full run, starting with a deleted and newly installed mailcow.
# usage: nightly.sh [--force] [branch...]      (default: staging master; --force also tests what has not changed)
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
MAILCOW_REPO=https://github.com/mailcow/mailcow-dockerized
log() { echo "$(date -u '+%F %T') $*"; }

main() {
  local force=no branch commit missing base id failed=0
  if [ "${1:-}" = --force ]; then force=yes; shift; fi
  [ $# -gt 0 ] || set -- staging master
  update_suite
  for branch in "$@"; do
    commit=$(git ls-remote "$MAILCOW_REPO" "refs/heads/$branch" | cut -f1)
    if [ -z "$commit" ]; then log "$branch: cannot read it from GitHub"; failed=1; continue; fi
    if [ $force = no ] && python3 job/report.py --tested reports "$branch" "$commit"; then
      log "$branch: no change since the last test (${commit:0:8}), skipped"
      continue
    fi
    missing=$(python3 job/images.py "$commit")
    if [ -n "$missing" ]; then
      log "$branch: ${commit:0:8} cannot be installed yet, mailcow has not published $missing. Trying again next night"
      continue
    fi
    base=master; [ "$branch" = staging ] || base=$(release_before "$commit")
    id=$(date -u +%Y-%m-%d-%H%M%S)-${branch//\//-}
    wait_for_other_run
    log "$branch: testing ${commit:0:8}, update from $base"
    wait_for_mailcow && copy_to_mailcow || { log "$branch: the mailcow VM does not answer"; failed=1; continue; }
    if ! sudo systemd-run -q --wait --unit=e2e-job --collect --uid="$(id -un)" -E HOME="$HOME" -E E2E_BASE="$base" \
        bash "$PWD/job/job.sh" "$id" fresh "$branch" yes no; then
      log "$branch: the run was stopped"
    fi
    if [ ! -f "results/$id/report.md" ]; then log "$branch: no report, see results/$id"; failed=1; continue; fi
    log "$branch: $(head -1 "results/$id/summary.txt")"
    if ./publish.sh "$id"; then check_upload; else log "$branch: upload failed, trying again next time"; failed=1; fi
  done
  find results -mindepth 1 -maxdepth 1 -name '20*' -mtime +30 -exec rm -rf {} +
  exit $failed
}

# Gets the newest version of these tests, and uploads reports that are still waiting
update_suite() {
  if ! git fetch -q; then
    log "cannot update the tests from GitHub, going on with what is here"
  elif ! git rebase -q --autostash '@{upstream}' >/dev/null 2>&1; then
    # Both sides have new reports, which only differ in the generated lists: take GitHub's version, add ours, new lists
    git rebase --abort
    local keep; keep=$(mktemp -d)
    cp reports/*.md "$keep"
    git reset -q --hard '@{upstream}'
    cp -n "$keep"/*.md reports/ 2>/dev/null
    rm -rf "$keep"
    ./update-index.sh
    git add reports README.md
    git commit -q -m "Reports that were waiting for their upload"
  fi
  if [ -n "$(git log --oneline '@{upstream}..' 2>/dev/null)" ]; then
    if git push -q; then log "uploaded waiting reports"; check_upload; else log "cannot upload to GitHub"; fi
  fi
}

# Asks GitHub whether the commit has arrived and whether its signature is accepted
check_upload() {
  local repo commit answer
  repo=$(git remote get-url origin | sed -E 's#^https://github.com/##; s#\.git$##')
  commit=$(git rev-parse HEAD)
  for _ in 1 2 3 4 5; do
    answer=$(curl -fsS -m 20 "https://api.github.com/repos/$repo/commits/$commit" 2>/dev/null) && break
    sleep 3
  done
  if [ -z "$answer" ]; then log "GitHub does not confirm commit ${commit:0:8}"; return; fi
  log "GitHub confirms commit ${commit:0:8}, signature: $(python3 -c '
import json, sys
check = json.load(sys.stdin)["commit"]["verification"]
print("verified" if check["verified"] else "not verified (%s), see ./schedule.sh" % check["reason"])' <<<"$answer")"
}

# A run started by hand has the VMs to itself, for up to 3 hours
wait_for_other_run() {
  for _ in $(seq 1 180); do
    systemctl is-active -q e2e-job || return 0
    sleep 60
  done
}

# The newest release that is not this commit
release_before() {
  git ls-remote --tags "$MAILCOW_REPO" | python3 -c '
import re, sys
tags = {}
for line in sys.stdin:
    commit, name = line.split()
    found = re.fullmatch(r"refs/tags/(20\d\d-\d\d[a-z]?)(\^\{\})?", name)
    if found and (found[2] or found[1] not in tags):  # ^{} is the commit of a tag with a message
        tags[found[1]] = commit
print(max(name for name, commit in tags.items() if commit != sys.argv[1]))' "$1"
}

on_mailcow() {
  . ./lab.conf
  ssh -i ~/.ssh/e2e -o UserKnownHostsFile=~/.ssh/e2e_known_hosts -o BatchMode=yes -o ConnectTimeout=20 \
    "claude@$MAILCOW_IP" "$@"
}
# After a restart of the whole host both VMs start at the same time, so the other one gets 10 minutes
wait_for_mailcow() {
  local end=$((SECONDS + 600))
  until on_mailcow true 2>/dev/null; do
    [ $SECONDS -lt $end ] || return 1
    sleep 10
  done
}
copy_to_mailcow() {
  tar c --exclude=__pycache__ lab.conf setup job patches | on_mailcow 'mkdir -p e2e && tar x -C e2e'
}

# all of it is read before it starts, because update_suite can replace this file
main "$@"; exit
