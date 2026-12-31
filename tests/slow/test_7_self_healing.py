"""Does mailcow get back on its feet by itself when one of its services fails, and does the admin hear about it?"""
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from helpers import Bans, Mailbox, new_mail, on_mailcow, port_open, quiet, smtp_send, spam_verdict, step, virus_mail, wait_for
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


# --- alerts of the watchdog ---

ADMINS = {"admin@peer.test", "boss@peer.test"}
EXAMPLE = "grep -m1 '^#WATCHDOG_NOTIFY_WEBHOOK_BODY=' mailcow.conf | cut -c2-"
CONF = "/root/e2e-mailcow.conf"  # as it was before these tests
RESTORE = f"""
if [ -f {CONF} ]; then
  cat {CONF} > mailcow.conf && rm {CONF}
  docker compose up -d --no-deps --quiet-pull watchdog-mailcow 2>&1
fi
"""


class Chat(ThreadingHTTPServer):
    """A web address that takes messages, like those of Discord or Slack"""

    def __init__(self, ip):
        chat = self
        self.got, self.broken = [], []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                try:
                    chat.got.append(json.loads(body)["content"])
                except (ValueError, KeyError):
                    chat.broken.append(body)
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_):
                pass
        super().__init__((ip, 8099), Handler)
        self.url = f"http://{ip}:8099/alerts"


@pytest.fixture(scope="module")
def alert(lab, peer):
    """Turns on the alerts by mail and to a web address. Returns a function that waits for one in both ways"""
    on_mailcow(lab, RESTORE)  # left over from an interrupted run
    # the example for the text in mailcow.conf has a bug, see test_example_for_alerts
    text = """'{"username": "mailcow Watchdog", "content": "**${SUBJECT}**\\n${BODY}"}'"""
    chat = Chat(lab.client)
    threading.Thread(target=chat.serve_forever, daemon=True).start()
    first = len(peer.inbox)

    def arrives(subject, words, timeout=150):
        def by_mail():
            return [m for m in peer.inbox[first:] if subject in m.msg["Subject"]]
        wait_for(f"mail \"{subject}\" to {len(ADMINS)} admins", lambda: {to for m in by_mail() for to in m.to} == ADMINS,
                 timeout, pause=2)
        message = wait_for("the same in the chat", lambda: next((c for c in chat.got if subject in c.split("\n")[0]), None), 20)
        mail = by_mail()[0]
        step(f"from {mail.msg['From']}: {' '.join(mail.msg.get_content().split())[:160]}")
        assert words in mail.msg.get_content(), "the mail does not say what has happened"
        assert words in message, "the message in the chat does not say what has happened"
        assert not chat.broken, f"not valid JSON: {chat.broken[0][:300]}"
    try:
        on_mailcow(lab, f"""cp -p mailcow.conf {CONF}
cat >> mailcow.conf <<'X'
WATCHDOG_NOTIFY_EMAIL={",".join(sorted(ADMINS))}
WATCHDOG_NOTIFY_WEBHOOK={chat.url}
WATCHDOG_NOTIFY_WEBHOOK_BODY={text}
WATCHDOG_NOTIFY_BAN=y
X
docker compose up -d --no-deps --quiet-pull watchdog-mailcow 2>&1""")
        step("turned on alerts by mail and webhook in mailcow.conf")
        yield arrives
    finally:
        on_mailcow(lab, RESTORE)
        chat.shutdown()
        chat.server_close()


@pytest.mark.known_bug("The example for WATCHDOG_NOTIFY_WEBHOOK_BODY in the mailcow.conf of a new installation has lost its "
                       "placeholders. If somebody uses it, every alert says only \"****\"", patch="webhook-example")
def test_example_for_alerts(lab):
    """The example in mailcow.conf for alerts to a chat has places for the subject and the text"""
    example = on_mailcow(lab, EXAMPLE)
    step(f"mailcow.conf: {example}")
    assert "SUBJECT" in example and "{BODY}" in example


def test_alerts(api, lab, domain, new_mailbox, alert):
    """The watchdog tells the admins that it has started, that somebody guesses passwords and that a mailbox sends too much

    By mail and to a web address, as for Discord or Slack."""
    alert("Watchdog ALERT: watchdog-mailcow", "Watchdog started monitoring mailcow.")
    box = new_mailbox(f"hacked-{secrets.token_hex(3)}")
    api.post("edit/rl-mbox", {"items": [box.address], "attr": {"rl_value": 1, "rl_frame": "h"}}, "1 per hour")
    assert [box.send(new_mail(box.address, OUTSIDE), OUTSIDE).code < 400 for _ in range(2)] == [True, False]
    bans, network = Bans(api), f"{lab.attacker}/32"
    bans.set(max_attempts=3)
    try:
        for number in range(8):
            if not port_open(lab.mail, 465, lab.attacker):
                break
            try:
                with quiet():
                    smtp_send(lab.mail, 465, box.address, OUTSIDE, b"", login=(box.address, f"guess-{number}"),
                              source=lab.attacker, timeout=15)
            except OSError:
                pass  # blocked in the middle of it
        step(f"{lab.attacker} has guessed passwords")
        alert(f"IP ban: {network}", f"Banned network: {network}")
        alert("Watchdog ALERT: ratelimit", box.address)
    finally:
        bans.restore()
        if not port_open(lab.mail, 465, lab.attacker):
            bans.unban(network)


def test_frozen_service_is_restarted(lab, api, peer, anna, alert):
    """A frozen service is noticed and restarted by the watchdog, and the admins are told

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
    alert("Watchdog ALERT: dovecot-mailcow", "CRITICAL", 60)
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
