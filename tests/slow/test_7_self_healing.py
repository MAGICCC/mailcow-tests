"""Does mailcow get back on its feet by itself when one of its services fails?"""
import time

import pytest
import requests

from helpers import Bans, Mailbox, new_mail, on_mailcow, port_open, spam_verdict, step, virus_mail, wait_for
from keep import DOMAIN, OUTSIDE, load


@pytest.fixture(scope="module")
def anna(lab):
    return Mailbox(lab.mail, f"anna@{DOMAIN}", load()["anna"])


def state(lab, service):
    """Main process and age in seconds of the container"""
    pid, started = on_mailcow(lab, f"docker inspect -f '{{{{.State.Pid}}}} {{{{.State.StartedAt}}}}' "
                                   f"mailcowdockerized-{service}-mailcow-1").split()
    age = on_mailcow(lab, f"echo $(( $(date +%s) - $(date -d {started} +%s) ))")
    return int(pid), int(age)


def everything_works(lab, api, peer, anna):
    """One mail from outside to the mailbox, plus the web interface and the API"""
    try:
        if requests.get(f"https://{lab.web}/", verify=False, timeout=10).status_code != 200:
            return False
        api.get(f"get/domain/{DOMAIN}")
        msg = new_mail(OUTSIDE, anna.address)
        if peer.send(msg, anna.address).code != 250:
            return False
        end = time.monotonic() + 15
        while time.monotonic() < end:
            if anna.find(msg["Message-ID"]):
                return True
            time.sleep(1)
    except Exception as e:  # connection refused, half-open connections, unfinished answers: not back yet
        step(f"not yet: {type(e).__name__}")
    return False


def test_frozen_service_is_restarted(lab, api, peer, anna):
    """A frozen service is noticed and restarted by the watchdog

    Dovecot is frozen: the container still runs but answers nothing. Docker does not see that, only mailcow's watchdog."""
    age = state(lab, "dovecot")[1]
    if age < 370:
        step(f"waiting {370 - age} s, the watchdog leaves containers alone that are younger than 6 minutes")
        time.sleep(370 - age)
    old = state(lab, "dovecot")[0]
    on_mailcow(lab, "docker pause mailcowdockerized-dovecot-mailcow-1")
    step("froze Dovecot")
    try:
        wait_for("the watchdog has restarted it", lambda: state(lab, "dovecot")[0] not in (0, old), 600, pause=5)
    finally:
        on_mailcow(lab, "docker unpause mailcowdockerized-dovecot-mailcow-1 2>/dev/null || true")
    wait_for("mail works again", lambda: everything_works(lab, api, peer, anna), 120)


# --- crashes: every container, and what it is there for ---

def sends(lab, api, peer, anna, since):
    """A mail to the outside is delivered. Needs DNS and the TLS policies"""
    msg = new_mail(anna.address, OUTSIDE)
    if anna.send(msg, OUTSIDE).code != 250:
        return False
    end = time.monotonic() + 20
    while time.monotonic() < end and not peer.find(msg["Message-ID"]):
        time.sleep(1)
    return peer.find(msg["Message-ID"])


def finds_viruses(lab, api, peer, anna, since):
    """A virus is refused, and because of the virus scanner"""
    msg = virus_mail(OUTSIDE, anna.address)
    peer.send(msg, anna.address)
    return "VIRUS_FOUND" in spam_verdict(api, msg)


def opens_calendar(lab, api, peer, anna, since):
    """Login to SOGo with the mailbox password"""
    return requests.request("PROPFIND", f"https://{lab.web}/SOGo/dav/{anna.address}/Calendar/", headers={"Depth": "0"},
                            auth=(anna.address, anna.password), verify=False, timeout=20).status_code == 207


def bans_attackers(lab, api, peer, anna, since):
    """An address on the denylist cannot connect, and can again when it is taken off"""
    bans = Bans(api)
    bans.set(blacklist=f"{lab.attacker}/32")
    try:
        wait_for("the address is blocked", lambda: not port_open(lab.mail, 993, lab.attacker, 2), 90)
    finally:
        bans.restore()
    wait_for("the address can connect again", lambda: port_open(lab.mail, 993, lab.attacker, 2), 90)
    return True


def controls_containers(lab, api, peer, anna, since):
    """The web interface knows the state of all containers"""
    return len(api.get("get/status/containers")) >= 15


def answers_ping(lab, api, peer, anna, since):
    """The scanner for Office macros answers"""
    # it answers after an empty line and when the sender has finished
    code = ("import socket; s = socket.create_connection(('127.0.0.1', 10055), 5); "
            "s.sendall(b'PING' + bytes([10, 10])); s.shutdown(socket.SHUT_WR); print(s.recv(9))")
    return "PONG" in on_mailcow(lab, f'docker exec mailcowdockerized-olefy-mailcow-1 python3 -c "{code}" 2>&1 || true')


def logs(service, pattern):
    """The service has written this to its log since the crash"""
    def check(lab, api, peer, anna, since):
        """The service writes new lines to its log"""
        found = on_mailcow(lab, f"docker logs --since {since} mailcowdockerized-{service}-mailcow-1 2>&1 | "
                                f"grep -E '{pattern}' | tail -1 || true")
        if found:
            step(f"log: {found[:150]}")
        return found
    return check


# None: what everything_works() checks is enough
CONTAINERS = {
    "acme": logs("acme", "SKIP_LETS_ENCRYPT|Certificate|acme"),
    "clamd": finds_viruses,
    "dockerapi": controls_containers,
    "dovecot": None,
    "memcached": opens_calendar,
    "mysql": None,
    "netfilter": bans_attackers,
    "nginx": None,
    "ofelia": logs("ofelia", "Job .* Finished"),
    "olefy": answers_ping,
    "php-fpm": None,
    "postfix": sends,
    "postfix-tlspol": sends,
    "redis": None,
    "rspamd": None,
    "sogo": opens_calendar,
    "unbound": sends,
    "watchdog": logs("watchdog", "health level"),
}


def test_all_containers_are_covered(lab):
    """The crash test knows every container of this mailcow version

    If this fails, mailcow has a new container: add it to CONTAINERS in test_7_self_healing.py."""
    services = {s.removesuffix("-mailcow") for s in on_mailcow(lab, "docker compose config --services").split()}
    step(f"{len(services)} containers: {', '.join(sorted(services))}")
    assert not services - set(CONTAINERS), "containers without a crash test"


@pytest.mark.parametrize("service", CONTAINERS)
def test_crashed_service_comes_back(lab, api, peer, anna, service):
    """A crashed service comes back by itself and does its job again"""
    old = state(lab, service)[0]
    since = on_mailcow(lab, f"date -u +%Y-%m-%dT%H:%M:%SZ; kill -9 {old}")
    step(f"killed the main process of {service}")
    wait_for("the container runs again", lambda: state(lab, service)[0] not in (0, old), 60)
    wait_for("mail works", lambda: everything_works(lab, api, peer, anna), 180, pause=2)
    check = CONTAINERS[service]
    if check:
        def does_its_job():
            try:
                return check(lab, api, peer, anna, since)
            except (requests.RequestException, OSError) as e:
                step(f"not yet: {type(e).__name__}")
        wait_for(check.__doc__.split(".")[0], does_its_job, 180, pause=3)
