"""The mail server that mailboxes move away from: Dovecot on the client VM. Its folders are named and separated differently"""
import imaplib
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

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


class OldServer:
    """Accepts every user name with one password"""
    port = 10993

    def __init__(self, ip, peer, password):
        self.ip, self.password = ip, password
        self.home = Path(tempfile.mkdtemp(prefix="oldserver"))
        (self.home / "conf").write_text(CONF.format(ip=ip, port=self.port, home=self.home, peer=peer, password=password))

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
