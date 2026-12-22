#!/usr/bin/env bash
# Sets up the nightly run on the client VM, started by schedule.sh. Needs REPO, TIME and TZ_NAME.
set -euo pipefail
KEY=~/.ssh/github_mailcow_tests
DIR=~/mailcow-tests
command -v git >/dev/null || sudo DEBIAN_FRONTEND=noninteractive apt-get -qq install -y git >/dev/null

# upload key for this one repository. GitHub's own host keys come from its API, over HTTPS
[ -f $KEY ] || ssh-keygen -q -t ed25519 -N '' -C 'mailcow-tests nightly run' -f $KEY
curl -fsS https://api.github.com/meta | python3 -c 'import json, sys
for key in json.load(sys.stdin)["ssh_keys"]: print("github.com", key)' > ~/.ssh/github_known_hosts

[ -d $DIR/.git ] || git clone -q "https://github.com/$REPO.git" $DIR
cd $DIR
git remote set-url origin "https://github.com/$REPO.git"
git remote set-url --push origin "git@github.com:$REPO.git"
git config core.sshCommand "ssh -i $KEY -o IdentitiesOnly=yes -o BatchMode=yes -o UserKnownHostsFile=$HOME/.ssh/github_known_hosts"
git config user.name 'mailcow-tests nightly run'
git config user.email 'nightly@mailcow-tests.invalid'
git pull -q --rebase --autostash
cp ~/e2e/lab.conf lab.conf
mkdir -p results

sudo tee /etc/systemd/system/e2e-nightly.service >/dev/null <<UNIT
[Unit]
Description=mailcow-tests: test staging and master if they have changed
Wants=network-online.target
After=network-online.target e2e-tunnel.service dnsmasq.service
[Service]
Type=exec
User=$(id -un)
WorkingDirectory=$DIR
ExecStart=/bin/bash $DIR/job/nightly.sh
StandardOutput=append:$DIR/results/nightly.log
StandardError=append:$DIR/results/nightly.log
UNIT
sudo tee /etc/systemd/system/e2e-nightly.timer >/dev/null <<UNIT
[Unit]
Description=mailcow-tests: every night
[Timer]
OnCalendar=*-*-* $TIME:00 $TZ_NAME
Persistent=true
[Install]
WantedBy=timers.target
UNIT
sudo systemctl daemon-reload
sudo systemctl enable -q --now e2e-nightly.timer
echo "Every night at $TIME ($TZ_NAME). Next: $(systemctl show e2e-nightly.timer -p NextElapseUSecRealtime --value)"

if git push -q --dry-run 2>/dev/null; then
  echo "Upload to GitHub: works"
else
  echo "Upload to GitHub: not allowed yet. Add this key at https://github.com/$REPO/settings/keys/new"
  echo "and tick 'Allow write access':"
  cat $KEY.pub
fi
