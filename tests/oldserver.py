"""The mail server that mailboxes move away from: Dovecot on the client VM. Its folders are named and separated differently"""
import imaplib
import re
import shutil
import subprocess
import tempfile
import time
from email import policy
from pathlib import Path
from types import SimpleNamespace

from helpers import step, tls

CONF = """
dovecot_config_version = 2.4.0
dovecot_storage_version = 2.4.0
base_dir = {home}/run
state_dir = {home}/state
log_path = {home}/log
protocols = imap
listen = {ip}
default_internal_user = claude
default_internal_group = claude
default_login_user = claude
mail_uid = claude
mail_gid = claude
ssl_server_cert_file = {peer}/tls.crt
ssl_server_key_file = {peer}/tls.key
mail_driver = maildir
mail_home = {home}/mail/%{{user}}
mail_path = ~/Maildir
service anvil {{
  chroot =
}}
service imap-login {{
  chroot =
  inet_listener imap {{
    port = 0
  }}
  inet_listener imaps {{
    port = {port}
    ssl = yes
  }}
}}
namespace inbox {{
  inbox = yes
  separator = .
  mailbox "Gesendete Objekte" {{
    auto = subscribe
    special_use = \\Sent
  }}
}}
passdb static {{
  password = {password}
}}
"""
# with this, a token from the provider's login server counts too, and only for the mailbox of that person
PROVIDER = """
auth_mechanisms = plain xoauth2
ssl_client_require_valid_cert = no
oauth2 {{
  introspection_mode = auth
  introspection_url = {url}/userinfo
}}
passdb oauth2 {{
  mechanisms_filter = xoauth2
}}
"""


class OldServer:
    """Accepts every user name with one password. provider: a LoginServer whose tokens count too"""
    port = 10993

    def __init__(self, ip, peer, password, provider=None):
        self.ip, self.password = ip, password
        self.home = Path(tempfile.mkdtemp(prefix="oldserver"))
        conf = CONF.format(ip=ip, port=self.port, home=self.home, peer=peer, password=password)
        (self.home / "conf").write_text(conf + (PROVIDER.format(url=provider.url) if provider else ""))

    def __enter__(self):
        self.process = subprocess.Popen(["/usr/sbin/dovecot", "-F", "-c", self.home / "conf"])
        for _ in range(50):
            try:
                self.login("test").logout()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("the old mail server does not start: " + (self.home / "log").read_text()[-300:])
        step(f"another mail server is running on {self.ip}, port {self.port}")
        return self

    def __exit__(self, *_):
        self.process.terminate()
        self.process.wait(20)
        shutil.rmtree(self.home, ignore_errors=True)

    def login(self, user):
        conn = imaplib.IMAP4_SSL(self.ip, self.port, ssl_context=tls(), timeout=20)
        conn.login(user, self.password)
        return conn


def store(conn, folder, msg, flags="", date=None):
    """Puts a mail into a folder"""
    conn.create(f'"{folder}"')
    ok, answer = conn.append(f'"{folder}"', flags, date, msg.as_bytes(policy=policy.SMTP))
    assert ok == "OK", answer
    details = [folder, flags, f"{date:%d.%m.%Y}" if date else ""]
    step(f"put \"{msg['Subject']}\" into {', '.join(d for d in details if d)}")


def contents(box):
    """All mails of a mailbox: (folder, subject) -> flags and date of arrival"""
    found = {}
    with box.imap() as conn:
        for line in conn.list()[1]:
            folder = line.decode().rsplit(' "/" ', 1)[-1].strip('"')
            if conn.select(f'"{folder}"', readonly=True)[0] != "OK":
                continue
            for number in conn.search(None, "ALL")[1][0].split():
                head, raw = conn.fetch(number.decode(), "(FLAGS INTERNALDATE BODY.PEEK[HEADER.FIELDS (SUBJECT)])")[1][0]
                key = folder, raw.decode().partition(":")[2].strip()
                assert key not in found, f"{key} is there twice"
                found[key] = SimpleNamespace(flags=set(re.findall(r"\\(\w+)", head.decode())) - {"Recent"},
                                             year=int(re.search(r'INTERNALDATE "\s?\d+-\w+-(\d+)', head.decode())[1]))
    step(f"{box.address}: " + ("; ".join(f"{folder}: {subject}" for folder, subject in sorted(found)) or "empty"))
    return found
