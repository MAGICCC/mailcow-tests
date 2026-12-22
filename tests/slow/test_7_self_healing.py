"""Does mailcow get back on its feet by itself when one of its services fails?"""
import time

import pytest
import requests

from helpers import Mailbox, new_mail, on_mailcow, step, wait_for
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


@pytest.mark.parametrize("service", ["dovecot", "postfix", "rspamd", "nginx", "php-fpm", "mysql", "redis"])
def test_crashed_service_comes_back(lab, api, peer, anna, service):
    """A crashed service comes back by itself"""
    old = state(lab, service)[0]
    on_mailcow(lab, f"kill -9 {old}")
    step(f"killed the main process of {service}")
    wait_for("the container runs again", lambda: state(lab, service)[0] not in (0, old), 60)
    wait_for("mail works again", lambda: everything_works(lab, api, peer, anna), 180, pause=2)
