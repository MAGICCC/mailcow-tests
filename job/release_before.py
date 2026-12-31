"""Prints the release that an update to this commit starts from. usage: release_before.py COMMIT

For a release that is the one before it, for everything else the newest one."""
import re
import subprocess
import sys

tags = {}
for line in subprocess.run(["git", "ls-remote", "--tags", "https://github.com/mailcow/mailcow-dockerized"],
                           capture_output=True, text=True, check=True, timeout=60).stdout.splitlines():
    commit, name = line.split()
    found = re.fullmatch(r"refs/tags/(20\d\d-\d\d[a-z]?)(\^\{\})?", name)
    if found and (found[2] or found[1] not in tags):  # ^{} is the commit of a tag with a message
        tags[found[1]] = commit
this = [name for name, commit in tags.items() if commit == sys.argv[1]]
print(max(name for name in tags if not this or name < min(this)))
