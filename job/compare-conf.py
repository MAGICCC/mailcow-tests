"""Compares mailcow.conf before and after update.sh. Prints names only, never values. Runs on the mailcow VM as root."""
import json
import re
from collections import Counter

DIR = "/opt/mailcow-dockerized/"


def read(path):
    found = re.findall(r"^(#?)([A-Z][A-Z0-9_]+)=(.*)$", open(path).read(), re.M)
    return {name: value for off, name, value in found if not off}, {name for _, name, _ in found}, \
        Counter(name for off, name, _ in found if not off)


before, _, _ = read("/root/mailcow.conf.before")
after, mentioned, times = read(DIR + "mailcow.conf")
options = re.findall(r'^\s*"([A-Z][A-Z0-9_]+)"\s*$', open(DIR + "_modules/scripts/new_options.sh").read(), re.M)
print(json.dumps({
    "options": len(after),
    "changed": sorted(n for n in before if n in after and before[n] != after[n]),
    "removed": sorted(set(before) - set(after)),
    "added": sorted(set(after) - set(before)),
    "missing": sorted(set(options) - mentioned),
    "twice": sorted(n for n, count in times.items() if count > 1),
}))
