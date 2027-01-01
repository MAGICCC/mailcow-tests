"""The user directory of a company, on the client VM: an LDAP server, and a login server for OpenID Connect"""
import json
import secrets
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import ldap3

from helpers import step

BASE = "dc=firm,dc=test"
CONF = """
include /etc/ldap/schema/core.schema
include /etc/ldap/schema/cosine.schema
include /etc/ldap/schema/inetorgperson.schema
pidfile {home}/pid
argsfile {home}/args
modulepath /usr/lib/ldap
moduleload back_mdb
TLSCertificateFile {peer}/tls.crt
TLSCertificateKeyFile {peer}/tls.key
database mdb
suffix "{base}"
rootdn "cn=admin,{base}"
rootpw {password}
directory {home}/data
index mail eq
access to attrs=userPassword by anonymous auth by * none
access to * by dn.exact="cn=mailcow,{base}" read by * none
"""


class Directory:
    """An LDAP server with people. Only "cn=mailcow" may read it, passwords can only be checked by logging in with them"""
    port = 3890

    def __init__(self, ip, peer):
        self.ip, self.peer = ip, peer
        self.home = Path(tempfile.mkdtemp(prefix="directory"))
        (self.home / "data").mkdir()
        self.password, self.admin = secrets.token_urlsafe(18), secrets.token_urlsafe(18)
        (self.home / "conf").write_text(CONF.format(home=self.home, peer=peer, base=BASE, password=self.admin))
        self.process = None

    def __enter__(self):
        self.start()
        self.add("dc=firm,dc=test", ["dcObject", "organization"], {"o": "Firm"})
        self.add(f"ou=people,{BASE}", ["organizationalUnit"], {})
        self.add(f"cn=mailcow,{BASE}", ["applicationProcess", "simpleSecurityObject"], {"userPassword": self.password})
        return self

    def __exit__(self, *_):
        self.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def start(self):
        self.process = subprocess.Popen(["/usr/sbin/slapd", "-d", "0", "-h", f"ldap://{self.ip}:{self.port}/",
                                         "-f", self.home / "conf"], stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                self.connection().unbind()
                break
            except ldap3.core.exceptions.LDAPException:
                time.sleep(0.1)
        else:
            raise RuntimeError("the LDAP server does not start")
        step(f"LDAP server is running on {self.ip}, port {self.port}")

    def stop(self):
        self.process.terminate()
        self.process.wait(20)
        step("LDAP server is stopped")

    def connection(self):
        return ldap3.Connection(ldap3.Server(self.ip, self.port), f"cn=admin,{BASE}", self.admin, auto_bind=True,
                                raise_exceptions=True)

    def add(self, dn, classes, values):
        self.connection().add(dn, classes, values)

    def person(self, uid, mail, password, name="", kind="staff"):
        self.add(f"uid={uid},ou=people,{BASE}", ["inetOrgPerson"], {
            "cn": name or uid, "sn": uid, "displayName": name or uid, "mail": mail, "userPassword": password, "employeeType": kind})
        step(f"LDAP: new person {uid}, {mail}, {kind}")

    def change(self, uid, **values):
        self.connection().modify(f"uid={uid},ou=people,{BASE}", {k: [(ldap3.MODIFY_REPLACE, [v])] for k, v in values.items()})
        step(f"LDAP: {uid} gets " + ", ".join(k if k == "userPassword" else f"{k} {v}" for k, v in values.items()))

    def remove(self, uid):
        self.connection().delete(f"uid={uid},ou=people,{BASE}")
        step(f"LDAP: {uid} is deleted")

    def settings(self, **changes):
        """What an admin types into mailcow"""
        return {"authsource": "ldap", "host": self.ip, "port": self.port, "basedn": BASE, "binddn": f"cn=mailcow,{BASE}",
                "bindpass": self.password, "username_field": "mail", "attribute_field": "employeeType",
                "filter": "(objectClass=inetOrgPerson)", "disabled_filter": "(employeeType=left)", "use_tls": 1, "ignore_ssl_error": 1,
                "login_provisioning": 1, "sync_interval": 1440, **changes}


class LoginServer:
    """OpenID Connect like at a company's login page: who clicks on a name there is logged in. people: name -> claims"""
    port = 8443

    def __init__(self, ip, peer, back):
        self.ip, self.back = ip, back
        self.url = f"https://{ip}:{self.port}"
        self.client, self.secret = "mailcow", secrets.token_urlsafe(18)
        self.people, self.codes, self.tokens, self.refused = {}, {}, {}, set()
        self.access = {}  # those of the tokens that open something, the others are only good for new ones
        self.app = None  # the person whose mail the token of an application opens
        self.server = ThreadingHTTPServer((ip, self.port), type("Handler", (Handler,), {"login": self}))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(peer / "tls.crt", peer / "tls.key")
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        step(f"login server is running at {self.url}")
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()

    def person(self, uid, email, **claims):
        self.people[uid] = {"sub": secrets.token_hex(8), "email": email, "name": uid.title(), "mailcow_template": "staff", **claims}
        step(f"login server: new person {uid}, {email or 'without address'}")

    def code(self, name):
        """What the browser takes back to mailcow after the login"""
        code = secrets.token_urlsafe(16)
        self.codes[code] = name
        return code

    def new_tokens(self, name):
        access, refresh = secrets.token_urlsafe(16), secrets.token_urlsafe(16)
        self.tokens |= {access: name, refresh: name}
        self.access[access] = name
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": 300}

    def expire(self, name):
        """The tokens of this person are too old now. New ones can be asked for"""
        for token in [t for t, owner in self.access.items() if owner == name]:
            del self.access[token]
            self.tokens.pop(token, None)
        step(f"login server: the access of {name} has expired")

    def settings(self, **changes):
        """What an admin types into mailcow"""
        return {"authsource": "generic-oidc", "authorize_url": f"{self.url}/authorize", "token_url": f"{self.url}/token",
                "userinfo_url": f"{self.url}/userinfo", "client_id": self.client, "client_secret": self.secret,
                "redirect_url": self.back, "client_scopes": "openid profile email mailcow_template", "ignore_ssl_error": 1,
                "login_provisioning": 1, **changes}


class Handler(BaseHTTPRequestHandler):
    login = None

    def log_message(self, *_):
        pass

    def answer(self, status, body=b"", kind="application/json", **headers):
        body = json.dumps(body).encode() if isinstance(body, dict) else body
        self.send_response(status)
        for name, value in {"Content-Type": kind, "Content-Length": len(body), **headers}.items():
            self.send_header(name, str(value))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.answer(200)

    def do_GET(self):
        url = urlsplit(self.path)
        asked = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/authorize":
            links = "".join(f'<p><a id="{name}" href="/as/{name}?{url.query}">{name}</a></p>'.replace("&", "&amp;")
                            for name in self.login.people)
            self.answer(200, f"<!DOCTYPE html><title>Firm</title><h1>Who are you?</h1>{links}".encode(), "text/html; charset=utf-8")
        elif url.path.startswith("/as/") and asked.get("redirect_uri") == self.login.back:
            back = urlencode({"code": self.login.code(url.path.removeprefix("/as/")), "state": asked.get("state", "")})
            self.answer(302, Location=f"{self.login.back}?{back}")
        elif url.path == "/userinfo":
            name = self.login.access.get(self.headers.get("Authorization", "").removeprefix("Bearer "))
            self.answer(*((200, self.login.people[name]) if name else (401, {"error": "invalid_token"})))
        else:
            self.answer(404)

    def do_POST(self):
        sent = {k: v[0] for k, v in parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode()).items()}
        kind = sent.get("grant_type")
        if (sent.get("client_id"), sent.get("client_secret")) != (self.login.client, self.login.secret):
            return self.answer(401, {"error": "invalid_client"})
        if kind == "client_credentials" and self.login.app:
            return self.answer(200, self.login.new_tokens(self.login.app))
        # a code counts once
        name = (self.login.codes.pop(sent.get("code"), None) if kind == "authorization_code" and
                sent.get("redirect_uri") == self.login.back else self.login.tokens.pop(sent.get("refresh_token"), None))
        if not name or name in self.login.refused:
            return self.answer(400, {"error": "invalid_grant"})
        return self.answer(200, self.login.new_tokens(name))
