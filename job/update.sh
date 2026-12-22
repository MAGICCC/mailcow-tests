#!/usr/bin/env bash
# Updates mailcow with its own update.sh, as an admin would. Runs on the mailcow VM as root.
# usage: update.sh BRANCH      a tag or pull/<number>/head cannot be updated to that way, they are checked out instead
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
target=$1
cd /opt/mailcow-dockerized
rm -f /root/mailcow.conf.before
if ! git ls-remote --exit-code --heads origin "refs/heads/$target" >/dev/null; then
  echo "$target is not a branch, so update.sh cannot be used"
  exec bash "$HERE/../setup/mailcow-vm.sh" "$target"
fi
umask 077
cp mailcow.conf /root/mailcow.conf.before
umask 0022
# update.sh follows the branch it finds. Same commit as before, so changed files stay as they are
git fetch -q origin "$target"
git checkout -q -B "$target"
git branch -q --set-upstream-to="origin/$target"
code=0
./update.sh --force </dev/null >/root/update.log 2>&1 || code=$?
sed -E 's/\x1b\[[0-9;]*m//g' /root/update.log | grep -E '^(Checking|Validating|Prefetching|Stopping|Committing|Merging|Merge|Already|Fetching|Starting|Oh no|Potential|error|fatal|Error)' | cut -c1-150 || true
echo "$target" > /root/e2e-branch
git rev-parse "origin/$target" > /root/e2e-commit   # HEAD is a local merge now
echo "update.sh ended with exit code $code"
[ $code = 0 ] || exit $code
bash "$HERE/../setup/wait-ready.sh"
