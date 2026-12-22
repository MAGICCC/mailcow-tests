#!/usr/bin/env bash
# Sets up the nightly run on the client VM, started by schedule.sh. Needs REPO, TIME, TZ_NAME and OPTIONS (may be empty).
set -euo pipefail
KEY=~/.ssh/github_mailcow_tests
SIGNING_KEY=~/.ssh/mailcow_tests_signing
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

# Signed commits. GitHub shows them as verified if the signing key belongs to the account of the committer, so that is
# the owner of the repository. The author says that nobody made them by hand.
[ -f $SIGNING_KEY ] || ssh-keygen -q -t ed25519 -N '' -C 'mailcow-tests commit signing' -f $SIGNING_KEY
read -r login id < <(curl -fsS "https://api.github.com/repos/$REPO" \
  | python3 -c 'import json, sys; owner = json.load(sys.stdin)["owner"]; print(owner["login"], owner["id"])')
git config author.name 'mailcow-tests nightly run'
git config author.email 'nightly@mailcow-tests.invalid'
git config committer.name "$login"
git config committer.email "$id+$login@users.noreply.github.com"
git config gpg.format ssh
git config user.signingkey $SIGNING_KEY.pub
git config commit.gpgsign true
git pull -q --rebase --autostash
cp ~/e2e/lab.conf lab.conf
mkdir -p results

sudo tee /etc/systemd/system/e2e-nightly.service >/dev/null <<UNIT
[Unit]
Description=mailcow-tests: test staging and master
Wants=network-online.target
After=network-online.target e2e-tunnel.service dnsmasq.service
[Service]
Type=exec
User=$(id -un)
WorkingDirectory=$DIR
ExecStart=/bin/bash $DIR/job/nightly.sh $OPTIONS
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
echo "Every night at $TIME ($TZ_NAME)${OPTIONS:+, $OPTIONS}. Next: $(systemctl show e2e-nightly.timer -p NextElapseUSecRealtime --value)"

if git push -q --dry-run 2>/dev/null; then
  echo "Upload to GitHub: works"
else
  echo "Upload to GitHub: not allowed yet. Add this key at https://github.com/$REPO/settings/keys/new"
  echo "and tick 'Allow write access':"
  cat $KEY.pub
fi
echo
echo "Commits are signed. For the 'Verified' badge add this key once at https://github.com/settings/ssh/new"
echo "with the key type 'Signing Key':"
cat $SIGNING_KEY.pub
