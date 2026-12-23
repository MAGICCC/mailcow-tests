"""Runs last: did mailcow stay healthy during all the other tests?"""
import json
import os
import re
from collections import Counter

from helpers import on_mailcow, step

SINCE = os.environ.get("E2E_STARTED", "15m")
# Lines that a program only writes when it has crashed or gives up
CRASH = re.compile(r"PHP Fatal|Uncaught |Traceback \(most recent|segfault|signal (6|11)\b|core dumped|[Pp]anic: |"
                   r"\b[Ff]atal: |\[emerg\]|killed by signal|Out of memory")


def test_no_container_crashed(lab):
    """No container has crashed, restarted or become unhealthy"""
    lines = on_mailcow(lab, "docker ps -aq --filter label=com.docker.compose.project=mailcowdockerized | xargs docker inspect "
                            "-f '{{json .State}}|{{.RestartCount}}|{{index .Config.Labels \"com.docker.compose.service\"}}'")
    bad = []
    for line in lines.split("\n"):
        state, restarts, name = line.rsplit("|", 2)
        state = json.loads(state)
        health = state.get("Health", {}).get("Status", "")
        if state["Status"] != "running" or restarts != "0" or state["OOMKilled"] or health == "unhealthy":
            bad.append(f"{name}: {state['Status']} {health}, {restarts} restarts, out of memory: {state['OOMKilled']}")
    # Restarts by the watchdog do not count as restarts for Docker. It reports bans in the same way, those are fine.
    log = on_mailcow(lab, f"docker compose logs --no-color --since {SINCE} watchdog-mailcow 2>/dev/null | "
                          "grep -oE '[A-Za-z/ -]+ hit error limit|Sending restart command' || true").split("\n")
    for before, line in zip(log, log[1:]):
        if line == "Sending restart command":
            bad.append(f"the watchdog restarted a service: {before.strip()}")
    step(f"{len(lines.split(chr(10)))} containers checked, problems: {'; '.join(bad) or 'none'}")
    assert not bad


def test_enough_memory(lab):
    """The server never ran out of memory"""
    kills = on_mailcow(lab, "journalctl -k -b --no-pager | grep -iE 'out of memory|oom-kill' | tail -3 || true")
    step(on_mailcow(lab, "free -m | awk 'NR==2{print \"memory: \" $3 \" of \" $2 \" MB in use\"} "
                         "NR==3{print \"swap: \" $3 \" of \" $2 \" MB in use\"}'").replace("\n", ", "))
    assert not kills, kills


def test_no_crash_in_the_logs(lab):
    """No program has crashed according to mailcow's logs"""
    # a long run restarts mailcow and the server on purpose, and programs complain about each other then
    boot = on_mailcow(lab, 'date -u -d "$(uptime -s)" +%Y-%m-%dT%H:%M:%SZ')
    since = max(SINCE, boot) if "T" in SINCE else SINCE
    log = on_mailcow(lab, f"docker compose logs --no-color --since {since} 2>/dev/null | "
                          "grep -iE 'error|fatal|panic|emerg|crit|uncaught|traceback|segfault|signal|core dumped|memory' || true")
    crashes, errors = [], Counter()
    for line in log.split("\n"):
        service, _, text = line.partition("|")
        service = service.strip().removesuffix("-1").removesuffix("-mailcow")
        if CRASH.search(text):
            crashes.append(f"{service}: {text.strip()[:250]}")
        elif re.search(r"\berror\b", text, re.I) and not re.search(r"rspamd_task_write_log|error: none|hit error limit", text):
            # the same message for different mails counts as one
            text = re.sub(r"\S+@\S+|/var/vmail/[^/]+/[^/]+|<[^>]*>|\[[^]]*]|\b[0-9a-f]{8,}\b|\d+", "*", text)
            word = re.search(r"[A-Za-z]{4}", text)  # skips the date
            errors[f"{service}: {text[word.start() if word else 0:].strip()[:140]}"] += 1
    step(f"crashes: {len(crashes)}, other kinds of errors: {len(errors)}")
    for text, count in errors.most_common(12):
        step(f"only for information, {count}x {text}")
    assert not crashes, "\n".join(crashes[:10])
