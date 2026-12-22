"""Writes the result of a job step in the same form as the pytest recorder in conftest.py."""
import json
import os
import re
import sys
import time

group, title, start, code, log = sys.argv[1:]
start, end = float(start), time.time()
lines = [re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip() for line in open(log, errors="replace")]
lines = [line for line in lines if line.strip() and not re.match(r"\s*(Image|Container|Volume|Network) ", line)][-14:]
ok = code == "0"
result = {"group": group, "id": title, "title": title, "details": "", "outcome": "passed" if ok else "failed",
          "start": start, "end": end, "error": "" if ok else f"exit code {code}: {lines[-1] if lines else ''}",
          "bug": "", "trace": "", "steps": [[round(end - start, 1), line] for line in lines]}
with open(os.environ["E2E_RESULTS"], "a") as f:
    f.write(json.dumps(result) + "\n")
with open(os.environ["E2E_CONSOLE"], "a") as f:
    f.write(f"  {'✓' if ok else '✗'} {title} ({end - start:.0f} s)\n")
    if not ok or os.environ.get("E2E_VERBOSE") == "yes":
        f.writelines(f"      {line}\n" for line in lines)
