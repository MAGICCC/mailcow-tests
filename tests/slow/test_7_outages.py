"""When a part of mailcow or of the server fails for a while: is every mail that was accepted still there in the end?"""
import imaplib
import secrets
import smtplib
import time
from contextlib import contextmanager
from email import policy
from threading import Thread

import pytest
import requests

from helpers import Mailbox, new_mail, on_mailcow, quiet, step, virus_mail, wait_for
from keep import DOMAIN, OUTSIDE, load

# what a mail comes across on its way. The others can fail without anybody noticing it in the mail
SERVICES = ["clamd", "nginx", "olefy", "php-fpm", "postfix-tlspol", "redis", "rspamd", "unbound", "mysql",
            pytest.param("dovecot", marks=pytest.mark.known_bug(
                "Every mail that comes in while Dovecot is stopped or restarts is sent back to the sender: Docker does not know "
                "the name \"dovecot\" then, and for Postfix an unknown name is a final error", patch="mail-while-dovecot-restarts"))]
READY = "bash /home/claude/e2e/setup/wait-ready.sh"


@pytest.fixture(scope="module")
def anna(lab):
    return Mailbox(lab.mail, f"anna@{DOMAIN}", load()["anna"])


@pytest.fixture(scope="module", autouse=True)
def no_watchdog(lab):
    """The watchdog would start the services again too early. If it was stopped, another container could get its address"""
    on_mailcow(lab, "docker compose pause watchdog-mailcow 2>/dev/null")
    yield
    on_mailcow(lab, f"docker compose unpause watchdog-mailcow 2>/dev/null; {READY}", timeout=600)


class Post:
    """Sends mail in both directions and remembers what mailcow has promised to deliver"""

    def __init__(self, api, anna, peer):
        self.api, self.anna, self.peer = api, anna, peer
        self.accepted, self.later = [], []  # (mail, True if it goes to the outside)
        self.old = len(peer.inbox)

    def send(self, outgoing, msg=None):
        """What is refused for the moment is sent again later, as every mail server does"""
        sender, to = (self.anna.address, OUTSIDE) if outgoing else (OUTSIDE, self.anna.address)
        msg = msg or new_mail(sender, to, subject="During an outage")
        try:
            reply = self.anna.send(msg, to) if outgoing else self.peer.send(msg, to)
            code = reply.code
        except (OSError, smtplib.SMTPException) as e:
            step(f"{'to' if outgoing else 'from'} the outside: no connection ({type(e).__name__})")
            code = 421
        (self.accepted if code == 250 else self.later).append((msg, outgoing))
        # 535 is the wrong answer too, see test_login_while_the_web_server_is_down
        assert code < 500 or code == 535, f"refused for good: {code}"
        return code

    def has(self, msg, outgoing):
        return self.peer.find(msg["Message-ID"]) if outgoing else self.anna.find(msg["Message-ID"])

    def arrived(self, mails):
        """Postfix waits a while before it tries again, so it is told to do it now"""
        bounces = [m for m in self.peer.inbox[self.old:] if not m.sender]
        assert not bounces, "a mail that was accepted has been sent back to the sender"
        with quiet():
            self.api.post("edit/mailq", {"items": ["none"], "attr": {"action": "flush"}})
        return all(self.has(*mail) for mail in mails)

    def check(self, lab):
        """Everything arrives: what was accepted during the outage, and what was refused for the moment"""
        on_mailcow(lab, READY, timeout=600)
        if self.accepted:
            wait_for(f"{len(self.accepted)} accepted mails have arrived", lambda: self.arrived(self.accepted), 180, pause=5)

        def works():
            """More than once: Postfix has several processes, and each of them has to notice that the outage is over"""
            with quiet():
                again = Post(self.api, self.anna, self.peer)
                for _ in range(3 if self.later else 1):
                    if not all(again.send(outgoing) == 250 for outgoing in (False, True, False)):
                        return False
                    time.sleep(2 if self.later else 0)
                return True
        wait_for("mail in both directions is accepted again", works, 300, pause=5)
        for msg, outgoing in self.later:
            assert (self.anna.send(msg, OUTSIDE) if outgoing else self.peer.send(msg, self.anna.address)).code == 250
        if self.later:
            wait_for(f"{len(self.later)} mails that were sent again have arrived", lambda: self.arrived(self.later), 120,
                     pause=5)


@contextmanager
def outage(lab, what, begin, end):
    """Whatever happens, it ends after 5 minutes at the latest"""
    on_mailcow(lab, "systemctl stop e2e-end.timer 2>/dev/null; systemctl reset-failed 'e2e-end*' 2>/dev/null; "
                    f"systemd-run -q --unit=e2e-end --on-active=300 bash -c 'cd /opt/mailcow-dockerized; {end}'\n{begin}")
    step(f"{what}: begins")
    try:
        yield
    finally:
        on_mailcow(lab, f"systemctl stop e2e-end.timer 2>/dev/null; {end}")
        step(f"{what}: is over")


def mail_during(lab, api, peer, anna, what, begin, end):
    """Sends mail in both directions while something is down. Nothing may get lost or be refused for good"""
    post = Post(api, anna, peer)
    with outage(lab, what, begin, end):
        for outgoing in (False, True, False):
            post.send(outgoing)
        yield
    post.check(lab)


@pytest.mark.parametrize("service", SERVICES)
def test_service_is_down(lab, api, peer, anna, service):
    """While a service is down no mail gets lost or is refused for good"""
    for _ in mail_during(lab, api, peer, anna, f"{service} is down", f"docker compose stop {service}-mailcow 2>/dev/null",
                         f"docker compose start {service}-mailcow 2>/dev/null"):
        if service == "clamd":
            code = peer.send(virus_mail(OUTSIDE, anna.address), anna.address).code
            step(f"only for information: a virus is {'accepted' if code == 250 else 'refused'} while nobody looks for it")


@pytest.mark.known_bug("While nginx, PHP or the database is down, a login to send mail is answered with \"wrong password\" (535) "
                       "instead of \"try again later\" (454). Mail apps then ask for the password, and the address can be banned "
                       "for too many failed logins")
def test_login_while_the_web_server_is_down(lab, api, peer, anna):
    """While passwords cannot be checked, mail apps are told to try again later"""
    with outage(lab, "nginx is down", "docker compose stop nginx-mailcow 2>/dev/null; docker compose exec -T dovecot-mailcow "
                                      "doveadm auth cache flush >/dev/null", "docker compose start nginx-mailcow 2>/dev/null"):
        code = Post(api, anna, peer).send(True)
    Post(api, anna, peer).check(lab)
    assert code == 454


@pytest.mark.known_bug("nginx asks for the address of PHP only when it starts. If PHP gets another one later, the web interface, the "
                       "API and logins that Dovecot does not remember fail until somebody restarts nginx. The watchdog does not "
                       "notice it", patch="php-address")
def test_php_gets_another_address(lab, api):
    """The web interface works again if another container has started while PHP was stopped"""
    # Docker gives every new container the lowest free address
    begin = """
address() { docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' $1; }
php=$(docker compose ps -q php-fpm-mailcow) image=$(docker inspect -f '{{.Image}}' $(docker compose ps -q memcached-mailcow))
old=$(address $php)
docker stop $php >/dev/null
for i in 1 2 3 4 5; do
  docker run -d --rm --name e2e-guest$i --network mailcowdockerized_mailcow-network --entrypoint sleep $image 900 >/dev/null
  [ "$(address e2e-guest$i)" != "$old" ] || break
done
docker start $php >/dev/null
echo "$old, now $(address $php)" > /tmp/e2e-address"""
    end = "docker rm -f $(docker ps -aq --filter name=e2e-guest) >/dev/null; " + "; ".join(
        f"docker compose restart {name}-mailcow 2>/dev/null" for name in ("php-fpm", "nginx"))

    def answers():
        # without the cookies of the other requests, like describe()
        r = requests.get(f"{api.base}get/status/version", verify=False, timeout=20,
                         headers={"X-API-Key": api.http.headers["X-API-Key"]})
        codes.append(r.status_code)
        return r.status_code == 200
    codes = []
    with outage(lab, "PHP with another address", begin, end):
        step(f"address of PHP: {on_mailcow(lab, 'cat /tmp/e2e-address')}")
        try:
            wait_for("the API answers", answers, 60, pause=3)
        finally:
            step(f"last answer of the API: HTTP {codes[-1]}")
    on_mailcow(lab, READY, timeout=600)


def test_dns_is_down(lab, api, peer, anna):
    """While no DNS server on the internet answers, no mail gets lost or is refused for good"""
    rules = "for p in udp tcp; do iptables -{} FORWARD -s 172.22.1.254 -p $p --dport 53 -j DROP; done"
    for _ in mail_during(lab, api, peer, anna, "DNS does not answer", f"{rules.format('I')}; docker compose exec -T "
                         "unbound-mailcow unbound-control flush_zone . >/dev/null", rules.format("D")):
        pass


def test_disk_is_full(lab, api, peer, anna):
    """While the disk is full no mail gets lost, and afterwards everything works again by itself"""
    fill = ("fallocate -l $(( $(df --output=avail -k / | tail -1) - 2048 ))K /var/e2e-full; "
            "dd if=/dev/zero of=/var/e2e-full2 bs=64K 2>/dev/null || true")
    for _ in mail_during(lab, api, peer, anna, "the disk is full", fill, "rm -f /var/e2e-full /var/e2e-full2"):
        step(f"free: {on_mailcow(lab, 'df --output=avail -h / | tail -1').strip()}")
        for what, action in (("save a mail", lambda: save_mail(anna)), ("change a domain", lambda: describe(api, "full"))):
            try:
                step(f"only for information, {what}: {action()}")
            except (OSError, AssertionError) as e:  # an answer that takes too long is an OSError too
                step(f"only for information, {what}: {type(e).__name__}")
        time.sleep(20)  # the database and Redis write now and then
    assert save_mail(anna) == "OK"
    describe(api, "after the full disk")
    assert api.get(f"get/domain/{DOMAIN}")["description"] == "after the full disk"


def save_mail(anna):
    msg = new_mail(anna.address, anna.address, subject="Saved in a folder")
    with anna.imap() as conn:
        conn.create("Saved")
        answer = conn.append("Saved", None, None, msg.as_bytes(policy=policy.SMTP))[0]
    step(f"save a mail in a folder: {answer}")
    return answer


def describe(api, text):
    """Something that has to be stored in the database"""
    # without the cookies of the other requests: an error would show up in their next answer, see api-error-messages.patch
    r = requests.post(f"{api.base}edit/domain", json={"items": [DOMAIN], "attr": {"description": text}}, verify=False,
                      headers={"X-API-Key": api.http.headers["X-API-Key"]}, timeout=15)
    return r.json()[0]["type"] if r.text.startswith("[") else r.text[:80]


def test_power_cut(lab, api, peer, anna):
    """The power fails while mail comes in: every mail that was accepted is there after the restart

    The server is reset without any warning, like by pulling the plug. What was only in its memory is gone."""
    accepted, stored, saved, ends, end = [], [], [], [], time.monotonic() + 60

    def deliver():
        """Mail from outside, one after the other"""
        while time.monotonic() < end:
            msg = new_mail(OUTSIDE, anna.address, subject="Before the power cut")
            try:
                reply = peer.send(msg, anna.address)
            except (OSError, smtplib.SMTPException) as e:
                return ends.append(f"mail from outside: {e!r}")
            if reply.code != 250:
                return ends.append(f"mail from outside: {reply}")
            accepted.append(msg)

    def store():
        """A mail program that saves mail in a folder"""
        try:
            with anna.imap() as conn:
                conn.create("Saved")
                while time.monotonic() < end:
                    msg = new_mail(anna.address, anna.address, subject="Saved before the power cut")
                    answer = conn.append("Saved", None, None, msg.as_bytes(policy=policy.SMTP))
                    if answer[0] != "OK":
                        return ends.append(f"mail program: {answer}")
                    stored.append(msg)
                    time.sleep(0.05)
        except (OSError, imaplib.IMAP4.error) as e:
            ends.append(f"mail program: {e!r}")

    before = on_mailcow(lab, "cat /proc/sys/kernel/random/boot_id")
    old = [a["id"] for a in api.get("get/alias/all") if a["address"].startswith("cut-")]
    if old:
        api.post("delete/alias", old, "aliases of an earlier run")
    threads = [Thread(target=deliver, daemon=True), Thread(target=store, daemon=True)]
    with quiet():
        for thread in threads:
            thread.start()
        time.sleep(6)
        for _ in range(3):
            address = f"cut-{secrets.token_hex(3)}@{DOMAIN}"
            api.post("add/alias", {"address": address, "goto": anna.address, "active": 1})
            saved.append(address)
        on_mailcow(lab, "nohup sh -c 'sleep 0.2; echo b > /proc/sysrq-trigger' >/dev/null 2>&1 &")
        for thread in threads:
            thread.join(10)  # a connection to a server without power can hang longer than that
    for line in ends:
        step(line)
    step(f"power cut after {len(accepted)} accepted mails, {len(stored)} saved mails and {len(saved)} new aliases")

    def is_back():
        try:
            return on_mailcow(lab, "cat /proc/sys/kernel/random/boot_id", timeout=20) != before
        except Exception:  # the server is starting
            return False
    wait_for("the server is back", is_back, 180, pause=3)
    on_mailcow(lab, READY, timeout=600)
    assert len(accepted) > 3 and len(stored) > 3

    def missing(mails):
        found = set()
        with anna.imap() as conn:
            for folder in ("INBOX", "Saved", "Junk"):
                ok, count = conn.select(folder, readonly=True)
                if ok == "OK" and count[0] != b"0":
                    for part in conn.fetch("1:*", "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")[1] or []:
                        if isinstance(part, tuple):
                            found.add(part[1].decode().partition(":")[2].strip())
        return [m["Message-ID"] for m in mails if m["Message-ID"] not in found]

    def complete():
        try:
            with quiet():
                api.post("edit/mailq", {"items": ["none"], "attr": {"action": "flush"}})
            return not missing(accepted)
        except (OSError, imaplib.IMAP4.error):  # still starting
            return False
    try:
        wait_for(f"all {len(accepted)} accepted mails are there", complete, 180, pause=5)
    except AssertionError:
        pass  # the numbers say more
    try:
        lost, unsaved = missing(accepted), missing(stored)
    except imaplib.IMAP4.error as e:  # a mail without content, for example
        pytest.fail(f"the mails cannot be read any more: {e}")
    aliases = {a["address"]: a["id"] for a in api.get("get/alias/all")}
    gone = set(saved) - set(aliases)
    step(f"lost: {len(lost)} of {len(accepted)} accepted mails, {len(unsaved)} of {len(stored)} saved mails, "
         f"{len(gone)} of {len(saved)} aliases")
    order = [m["Message-ID"] for m in accepted]
    if lost:
        step(f"lost mails, counted from the power cut backwards: {[len(order) - order.index(m) for m in lost]}")
    api.post("delete/alias", [aliases[a] for a in aliases if a.startswith("cut-")], "the new aliases")
    assert not lost and not unsaved and not gone
