"""Answers the questions of mailcow's interactive restore script, as an admin would at the keyboard."""
import os
import pty
import re
import select
import sys
import time

ANSWERS = [  # question, answer
    (r"Select a restore point:", "1"),
    (r"Select a dataset to restore:", "0"),  # all
    (r"Force a resync now\?", "n"),
    (r"mailcow will be stopped and the currently active mailcow\.conf will be modified", "y"),
]
pid, terminal = pty.fork()
if pid == 0:
    os.environ["MAILCOW_BACKUP_LOCATION"] = sys.argv[1]
    os.execvp("helper-scripts/backup_and_restore.sh", ["backup_and_restore.sh", "restore"])

seen, end = "", time.time() + 900
while time.time() < end:
    ready, _, _ = select.select([terminal], [], [], 5)
    if not ready:
        continue
    try:
        data = os.read(terminal, 65536)
    except OSError:  # the script has ended
        break
    if not data:
        break
    seen += data.decode(errors="replace")
    for question, answer in ANSWERS:
        found = re.search(question + r"[^\n]*$", seen)
        if found:
            print(f"{found[0].strip()[:90]} -> {answer}")
            os.write(terminal, (answer + "\n").encode())
            seen = ""
else:
    sys.exit("restore did not finish in 15 minutes")
code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
errors = [line for line in seen.split("\n") if "Error" in line]
print("\n".join(errors) or f"restore script finished, exit code {code}")
sys.exit(code or bool(errors))
