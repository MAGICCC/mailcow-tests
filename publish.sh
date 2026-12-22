#!/usr/bin/env bash
# Uploads the report of a run to GitHub, with your own git login.
# usage: ./publish.sh [run]      (default: the latest run)
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
REPO_URL=${REPO_URL:-https://github.com/MAGICCC/mailcow-tests.git}
id=${1:-$(find results -mindepth 2 -maxdepth 2 -name report.md | cut -d/ -f2 | sort | tail -1)}
[ -f "results/$id/report.md" ] || { echo "no report in results/$id" >&2; exit 1; }

if [ ! -d .git ]; then  # this folder was not cloned from GitHub: connect it, your files stay as they are
  git init -q -b master
  git remote add origin "$REPO_URL"
  git fetch -q origin master
  git reset -q origin/master
  git branch -q --set-upstream-to=origin/master
  git checkout -q origin/master -- reports README.md  # the reports that are already online
fi
git pull -q --rebase --autostash
mkdir -p reports
cp "results/$id/report.md" "reports/$id.md"
./update-index.sh
git add reports README.md
git diff --cached --quiet && { echo "This report is already published."; exit; }
git commit -q -m "Report $id: $(head -1 "results/$id/summary.txt")" -- reports README.md
git push -q
echo "Published: ${REPO_URL%.git}/blob/master/reports/$id.md"
