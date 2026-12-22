#!/usr/bin/env bash
# Rebuilds reports/README.md and the list of latest results in README.md
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
python3 job/report.py --index reports > reports/README.md
python3 - <<'PY'
import re, subprocess, sys
latest = subprocess.run([sys.executable, "job/report.py", "--latest", "reports"], capture_output=True, text=True, check=True).stdout
text = open("README.md").read()
new = re.sub(r"(<!-- latest -->\n).*?(<!-- /latest -->)", lambda m: m[1] + latest + m[2], text, flags=re.S)
open("README.md", "w").write(new)
PY
