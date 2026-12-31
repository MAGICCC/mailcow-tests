"""Small clients the tests are written with: mailcow API and web login, SMTP, IMAP and the outside mail servers.

Everything they do is noted with step(), so the report shows what a test did without extra code in the test.
Passwords and keys never go into a step.
"""
import imaplib
import json
import re
import shlex
import smtplib
import socket
import ssl
import subprocess
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import formatdate
from pathlib import Path

import dkim
import dns.resolver
import requests
import urllib3
from aiosmtpd.controller import Controller
from aiosmtpd.smtp import AuthResult

urllib3.disable_warnings()  # mailcow uses a self-signed certificate here

TIMEOUT = 90  # seconds, for one SMTP step or until a mail has arrived
STEPS = []  # of the running test: (time, text)


def step(text):
    STEPS.append((time.time(), text))


@contextmanager
def quiet():
    """For things that are done many times: their steps are left out"""
    first = len(STEPS)
    try:
        yield
        del STEPS[first:]
    except BaseException:
        del STEPS[first:-5]  # the last ones show what went wrong
        raise


def keep_private(text):
    """For security holes, because the reports are public. Notes the details only here, on the client VM"""
    with open(Path.home() / "e2e-private.txt", "a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {text}\n")


def known_holes():
    """Security holes that are known but not public yet, one per line, only on the client VM"""
    path = Path.home() / "e2e-known-holes.txt"
    return set(path.read_text().split("\n")) if path.exists() else set()


def judge(holes):
    """The reports are public, so a new hole is only written down on the client VM"""
    new = holes - known_holes()
    for hole in new:
        keep_private(hole)
    step("all of it was refused" if not holes else f"not refused: {len(holes)}, of these already known: {len(holes) - len(new)}")
    how_many = len(new)
    assert how_many == 0, "somebody can do too much. What, is only in ~/e2e-private.txt on the client VM"


def tls():
    """Client TLS settings: any certificate is accepted, but nothing older than TLS 1.2"""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def wait_for(what, func, timeout=TIMEOUT, pause=1):
    """Calls func until it returns something true. Fails with a readable message instead of hanging."""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        result = func()
        if result:
            step(f"{what}: after {time.monotonic() - start:.1f} s")
            return result
        time.sleep(pause)
    raise AssertionError(f"{what}: nothing after {timeout} s")


# --- the mailcow VM ---

def on_mailcow(lab, command, timeout=300):
    """Runs a command as root in mailcow's folder"""
    ssh = ["ssh", "-i", Path.home() / ".ssh/e2e", "-o", f"UserKnownHostsFile={Path.home() / '.ssh/e2e_known_hosts'}",
           "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"claude@{lab.web}",
           # not "bash -s": the first program that reads its input would swallow the rest of the commands
           'script=$(cat); sudo bash -c "$script" </dev/null']
    r = subprocess.run(ssh, input=f"cd /opt/mailcow-dockerized\n{command}\n", capture_output=True, text=True,
                       timeout=timeout)
    assert r.returncode == 0, f"{command}: {r.stderr.strip()[-300:]}"
    return r.stdout.strip()


def sql(lab, query):
    """Rows of mailcow's database, one per line"""
    return on_mailcow(lab, "docker compose exec -T mysql-mailcow sh -c "
                           "'mariadb -N -u$MYSQL_USER -p$MYSQL_PASSWORD $MYSQL_DATABASE -e \"$0\"' " + shlex.quote(query))


def run_job(lab, service, job):
    """Runs one of mailcow's regular jobs now, with the command that is in docker-compose.yml"""
    container = f"mailcowdockerized-{service}-mailcow-1"
    labels = json.loads(on_mailcow(lab, f"docker inspect -f '{{{{json .Config.Labels}}}}' {container}"))
    command, when = (labels[f"ofelia.job-exec.{job}.{what}"] for what in ("command", "schedule"))
    answer = on_mailcow(lab, f"docker exec {container} {shlex.join(shlex.split(command))} 2>&1")
    step(f"ran the job {job} ({when}){': ' + answer if answer else ''}")
    return answer


# --- mailcow API and web interface ---

def messages(answer):
    """API answers are one message or a list of them"""
    return answer if isinstance(answer, list) else [answer]


class Api:
    def __init__(self, host, key):
        self.base = f"https://{host}/api/v1/"
        self.http = requests.Session()
        self.http.verify = False
        self.http.headers["X-API-Key"] = key

    def get(self, route):
        r = self.http.get(self.base + route, timeout=60)
        r.raise_for_status()
        return r.json()

    def post(self, route, data, about=""):
        """The API answers 200 for failures too, so every message is checked."""
        r = self.http.post(self.base + route, json=data, timeout=120)
        r.raise_for_status()
        result = messages(r.json())
        bad = [m.get("msg") for m in result if m.get("type") != "success"]
        step(f"API {route} {about}".rstrip() + (f": failed, {bad}" if bad else ": ok"))
        assert result and not bad, f"API {route} failed: {bad}"
        return result


class WebLogin:
    """Browser session of a domain admin, or with page="/" of a user. Same API routes, but with the rights of that account."""

    def __init__(self, host, user, password, page="/domainadmin/"):
        self.base = f"https://{host}"
        self.http = requests.Session()
        self.http.verify = False
        self.end = self.http.post(f"{self.base}{page}", timeout=60, data={
            "login_user": user, "pass_user": password, "csrf_token": self.token(page)})
        step(f"web login {'as domain admin ' if 'domain' in page else ''}{user}: "
             f"ends at {self.end.url.removeprefix(self.base)}, HTTP {self.end.status_code}")

    def token(self, path="/domainadmin/mailbox"):
        page = self.http.get(self.base + path, timeout=60).text
        found = re.search(r"""value="([0-9a-f]{64})">'\)\.attr\('name', 'csrf_token'\)""", page)
        assert found, f"no CSRF token on {path}"
        return found[1]

    def get(self, route):
        r = self.http.get(f"{self.base}/api/v1/{route}", timeout=60)
        step(f"as domain admin: get {route}: HTTP {r.status_code}")
        r.raise_for_status()
        return r.json()

    def post(self, route, page="/domainadmin/mailbox", items=None, attr=None):
        """What the buttons of the web interface send. page: any page this account can open"""
        return self.http.post(f"{self.base}/api/v1/{route}", timeout=60, data={
            "csrf_token": self.token(page), **({"items": json.dumps(items)} if items is not None else {}),
            **({"attr": json.dumps(attr)} if attr is not None else {})})

    def edit(self, route, items, attr):
        """Returns the messages, also when the edit was refused"""
        result = messages(self.post(f"edit/{route}", items=items, attr=attr).json())
        step(f"as domain admin: edit {route} {', '.join(items)}: {[(m.get('type'), m.get('msg')) for m in result]}")
        return result


def dav(lab, user, path="Calendar/", method="PROPFIND", password=None, **options):
    """A request of a calendar or contacts app"""
    headers = {"Depth": "0", **options.pop("headers", {})}
    return requests.request(method, f"https://{lab.mail}/SOGo/dav/{user.address}/{path}", headers=headers, verify=False,
                            auth=(user.address, password or user.password), timeout=60, **options)


def wait_for_webmail(lab, user):
    """The webmail only learns about a new domain when it starts: add_domain(..., restart_sogo=1), then this"""
    wait_for("the webmail has restarted", lambda: dav(lab, user).status_code == 207)


# --- mail ---

@dataclass
class Reply:
    """Outcome of a delivery attempt: 250 or the code and text mailcow refused it with"""
    code: int
    text: str = ""


def smtp_send(host, port, sender, to, raw, login=None, source=None, helo=None, starttls=True,
              timeout=TIMEOUT):
    """Sends raw bytes. Port 465 is TLS from the start, all others use STARTTLS."""
    options = {"local_hostname": helo, "source_address": (source, 0) if source else None, "timeout": timeout}
    to = [to] if isinstance(to, str) else to
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, context=tls(), **options)
        else:
            server = smtplib.SMTP(host, port, **options)
        with server:
            if port != 465 and starttls:
                server.starttls(context=tls())
            if login:
                server.login(*login)
            server.sendmail(sender, to, raw)
        reply = Reply(250, "accepted")
    except smtplib.SMTPRecipientsRefused as e:
        reply = Reply(*next(iter(e.recipients.values())))
    except smtplib.SMTPResponseException as e:
        reply = Reply(e.smtp_code, e.smtp_error)
    if isinstance(reply.text, bytes):
        reply.text = reply.text.decode(errors="replace")
    step(f"SMTP{' over IPv6' if ':' in host else ''} port {port}{f' as {login[0]}' if login else ''}{'' if starttls else ' without TLS'}: "
         f"{sender} -> {', '.join(to)} ({len(raw) / 1024:.0f} kB): {reply.code} {reply.text}")
    return reply


def new_mail(sender, to, subject="Test", text="Hello from the mailcow test suite.\n", **headers):
    """Extra headers as keywords: List_Id="..." becomes List-Id"""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to if isinstance(to, str) else ", ".join(to)
    msg["Subject"] = subject
    msg["Date"] = formatdate()
    msg["Message-ID"] = f"<{uuid.uuid4()}@{sender.split('@')[1]}>"
    for name, value in headers.items():
        msg[name.replace("_", "-")] = value
    msg.set_content(text)
    return msg


def virus_mail(sender, to, subject="Invoice", filename="invoice.txt"):
    """A mail with the EICAR test virus, a harmless industry standard"""
    # In two parts, so that no virus scanner complains about this file
    eicar = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    # The random text is needed: the spam filter remembers the verdict for mail with the same content, and tests would
    # pass even with the virus scanner switched off
    msg = new_mail(sender, to, subject=subject, text=f"Invoice {uuid.uuid4()}\n")
    msg.add_attachment(eicar.encode(), maintype="application", subtype="octet-stream", filename=filename)
    return msg


def keep_refused_mail(api, **changes):
    """Turns on the quarantine"""
    api.post("edit/quarantine", {"items": ["none"], "attr": {
        "action": "settings", "retention_size": "20", "max_size": "15", "max_age": "365", "max_score": "",
        "release_format": "raw", "exclude_domains": [], "sender": "", "subject": "", "bcc": "", "redirect": "",
        "html_tmpl": "", **changes}}, ", ".join(f"{k} {v}" for k, v in changes.items()) or "keep 20 mails per mailbox")


def in_quarantine(api, box):
    return wait_for("mail in quarantine", lambda: next(
        (q for q in api.get("get/quarantine/all") or [] if q["rcpt"] == box.address), None), 30)


def spam_verdict(api, msg):
    """What the spam filter noted about a mail: the names of the rules that matched"""
    found = next((h for h in api.get("get/logs/rspamd-history/20") if h["message-id"] == msg["Message-ID"].strip("<>")), None)
    if not found:
        return []
    step(f"spam filter: {found['action']}, score {found['score']:.0f}, {', '.join(sorted(found['symbols']))}")
    return list(found["symbols"])


class Bans:
    """mailcow's ban settings. Changes only what is asked for, restore() puts everything back"""

    def __init__(self, api):
        self.api = api
        now = api.get("get/fail2ban")
        self.before = {k: now[k] for k in ("ban_time", "ban_time_increment", "max_ban_time", "netban_ipv4", "netban_ipv6",
                                           "max_attempts", "retry_window", "whitelist", "blacklist", "manage_external")}

    def set(self, **changes):
        attr = {k: str(int(v)) if isinstance(v, bool) else str(v or "") for k, v in {**self.before, **changes}.items()}
        about = ", ".join(f"{k} {v}" for k, v in changes.items()) or "as before"
        self.api.post("edit/fail2ban", {"items": ["none"], "attr": attr}, about)

    def restore(self):
        self.set()

    def unban(self, network):
        self.api.post("edit/fail2ban", {"items": [network], "attr": {"action": "unban"}}, f"unban {network}")


@dataclass
class Found:
    folder: str
    raw: bytes
    flags: str = ""

    @property
    def msg(self):
        return message_from_bytes(self.raw, policy=policy.default)


class Mailbox:
    def __init__(self, host, address, password):
        self.host, self.address, self.password = host, address, password

    def send(self, msg, to, port=587, sender=None):
        return smtp_send(self.host, port, sender or self.address, to, msg.as_bytes(policy=policy.SMTP),
                         login=(self.address, self.password))

    def imap(self):
        conn = imaplib.IMAP4_SSL(self.host, 993, ssl_context=tls(), timeout=60)
        conn.login(self.address, self.password)
        return conn

    def can_log_in(self):
        try:
            self.imap().logout()
            result = True
        except imaplib.IMAP4.error:
            result = False
        step(f"IMAP login as {self.address}: {'ok' if result else 'refused'}")
        return result

    def find(self, message_id):
        """The mail with this Message-ID from any folder, or None"""
        return self.search("HEADER", "Message-ID", f'"{message_id}"')

    def search(self, *criteria):
        """The first mail in any folder that matches the IMAP search, or None"""
        with self.imap() as conn:
            for line in conn.list()[1]:
                folder = line.decode().rsplit(' "/" ', 1)[-1].strip('"')
                if conn.select(f'"{folder}"', readonly=True)[0] != "OK":
                    continue
                ids = conn.search(None, *criteria)[1][0].split()
                if ids:
                    head, raw = conn.fetch(ids[0].decode(), "(FLAGS BODY.PEEK[])")[1][0]
                    flags = re.findall(rb"\\(Seen|Flagged|Answered)", head)
                    return Found(folder, raw, " ".join(sorted(f.decode() for f in flags)))
        return None

    def wait(self, msg, timeout=TIMEOUT):
        found = wait_for(f"mail in {self.address}", lambda: self.find(msg["Message-ID"]), timeout)
        spam = re.search(r"\[(-?[\d.]+) / [\d.]+]", found.msg.get("X-Spamd-Result", ""))
        step(f"folder {found.folder}" + (f", spam score {spam[1]}" if spam else ""))
        return found

    def never_gets(self, msg, seconds=5):
        time.sleep(seconds)
        found = self.find(msg["Message-ID"])
        step(f"mail in {self.address} after {seconds} s: {found.folder if found else 'no'}")
        assert found is None, f"mail is in {self.address}, folder {found.folder}"


@dataclass
class Received:
    raw: bytes
    sender: str
    to: list
    tls: bool
    login: str = ""

    @property
    def msg(self):
        return message_from_bytes(self.raw, policy=policy.default)


class MailServer:
    """A mail server on the client VM that keeps what it receives"""

    def __init__(self, ip, port=25, name="mx.peer.test", cert=None, login=None):
        self.ip, self.port, self.name, self.login = ip, port, name, login
        self.inbox = []
        options = {"server_hostname": name, "data_size_limit": 100 * 1024 * 1024}
        if cert:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(*cert)
            options["tls_context"] = ctx
        if login:
            options.update(authenticator=self._check_login, auth_required=True)
        self.server = Controller(self, hostname=ip, port=port, **options)

    def __enter__(self):
        self.server.start()
        return self

    def __exit__(self, *_):
        self.server.stop()

    def _check_login(self, server, session, envelope, mechanism, data):
        ok = (data.login.decode(), data.password.decode()) == self.login
        return AuthResult(success=ok, auth_data=data.login.decode())

    async def handle_DATA(self, server, session, envelope):  # called by aiosmtpd
        # bounces come from "<>", noted as an empty sender
        self.inbox.append(Received(envelope.content, (envelope.mail_from or "").strip("<>"), envelope.rcpt_tos,
                                   session.ssl is not None, session.auth_data or ""))
        return "250 OK"

    def find(self, message_id):
        return next((m for m in self.inbox if m.msg["Message-ID"] == message_id), None)

    def wait(self, msg, timeout=TIMEOUT):
        got = wait_for(f"mail at {self.name}", lambda: self.find(msg["Message-ID"]), timeout)
        step(f"delivered {'with' if got.tls else 'without'} TLS, envelope {got.sender or '<>'} -> {', '.join(got.to)}")
        return got

    def wait_for_mail(self, what, match):
        return wait_for(what, lambda: next((m for m in self.inbox if match(m)), None))


class Peer(MailServer):
    """The outside mail server mx.peer.test. Also sends DKIM signed mail to mailcow."""

    def __init__(self, ip, mailcow, home):
        super().__init__(ip, cert=(home / "tls.crt", home / "tls.key"))
        self.mailcow = mailcow
        self.key = (home / "dkim.key").read_bytes()

    def send(self, msg, to, sender=None, sign=True, source=None, helo="mx.peer.test", starttls=True, host=None):
        raw = msg.as_bytes(policy=policy.SMTP)
        if sign:
            raw = dkim.sign(raw, b"e2e", b"peer.test", self.key,
                            include_headers=[b"From", b"To", b"Subject", b"Date", b"Message-ID"]) + raw
        return smtp_send(host or self.mailcow, 25, sender or msg["From"], to, raw, source=source or self.ip, helo=helo,
                         starttls=starttls)


def dkim_valid(raw, record=None, nameserver=None):
    """Checks the DKIM signature with the given key record or with the one in the test DNS"""
    def lookup(name, timeout=5):
        if record:
            return record.encode()
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = [nameserver]
        return b"".join(resolver.resolve(name.decode() if isinstance(name, bytes) else name, "TXT")[0].strings)
    result = dkim.verify(raw, dnsfunc=lookup)
    step(f"DKIM signature: {'valid' if result else 'missing or wrong'}")
    return result


def port_open(host, port, source, timeout=4):
    try:
        socket.create_connection((host, port), timeout, source_address=(source, 0)).close()
        return True
    except OSError:
        return False
