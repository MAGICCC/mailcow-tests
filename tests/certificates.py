"""A certificate authority like Let's Encrypt on the client VM (Pebble), and the certificates on mailcow's ports"""
import hashlib
import imaplib
import json
import os
import poplib
import shutil
import smtplib
import socket
import ssl
import subprocess
import tempfile
import time
from datetime import timedelta
from pathlib import Path

import requests
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from helpers import step

NAME = "mx.peer.test"  # the client VM
SERVICES = {"web": 443, "SMTP": 25, "SMTP with TLS": 465, "submission": 587, "IMAP": 143, "IMAP with TLS": 993, "POP3": 110,
            "POP3 with TLS": 995, "Sieve": 4190}


class Authority:
    """Checks the names with a request to port 80 like Let's Encrypt. It forgets everything when it is started again"""
    url = f"https://{NAME}:14000/dir"

    def __init__(self, ip):
        self.ip, self.process = ip, None
        self.home = Path(tempfile.mkdtemp(prefix="authority"))
        # its own web address has a certificate that nobody knows, like at a company with an authority of its own
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", f"/CN={NAME}",
                        "-addext", f"subjectAltName=DNS:{NAME}", "-keyout", "key.pem", "-out", "cert.pem"],
                       cwd=self.home, check=True, capture_output=True)

    @property
    def certificate(self):
        return (self.home / "cert.pem").read_text()

    def __exit__(self, *_):
        self.stop()
        shutil.rmtree(self.home, ignore_errors=True)

    def __enter__(self):
        self.start()
        return self

    def start(self, seconds=90 * 86400):
        """seconds: how long the certificates are valid"""
        (self.home / "conf").write_text(json.dumps({"pebble": {
            "listenAddress": f"{self.ip}:14000", "managementListenAddress": "127.0.0.1:15000",
            "certificate": str(self.home / "cert.pem"), "privateKey": str(self.home / "key.pem"),
            "httpPort": 80, "tlsPort": 443, "certificateValidityPeriod": seconds}}))
        self.process = subprocess.Popen(
            ["pebble", "-config", self.home / "conf", "-dnsserver", f"{self.ip}:53"], env={**os.environ, "PEBBLE_VA_NOSLEEP": "1"},
            stdout=(self.home / "log").open("a"), stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                root = requests.get("https://127.0.0.1:15000/roots/0", verify=False, timeout=5).text
                break
            except requests.ConnectionError:
                time.sleep(0.1)
        else:
            raise RuntimeError("the certificate authority does not start: " + (self.home / "log").read_text()[-300:])
        self.root = root
        step(f"certificate authority is running, its certificates are valid for {timedelta(seconds=seconds)}")

    def stop(self):
        if self.process:
            self.process.terminate()
            self.process.wait(20)
            self.process = None
            step("certificate authority is stopped")


class Named:
    """Lets the Python clients connect to an address, but ask for the certificate of a name"""

    def __init__(self, context, name):
        self.context, self.name = context, name

    def wrap_socket(self, sock, server_hostname=None, **options):
        return self.context.wrap_socket(sock, server_hostname=self.name, **options)


def certificate(host, service, root, name):
    """Connects like an app that is strict: the certificate has to be valid, for this name, and from this authority"""
    port, context = SERVICES[service], ssl.create_default_context(cadata=root)
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    named = Named(context, name)
    if service in ("SMTP", "submission"):
        with smtplib.SMTP(host, port, timeout=20) as conn:
            conn.starttls(context=named)
            raw = conn.sock.getpeercert(True)
    elif service == "IMAP":
        conn = imaplib.IMAP4(host, port, 20)
        conn.starttls(named)
        raw = conn.sock.getpeercert(True)
        conn.shutdown()
    elif service == "POP3":
        conn = poplib.POP3(host, port, 20)
        conn.stls(named)
        raw = conn.sock.getpeercert(True)
        conn.close()
    else:
        with socket.create_connection((host, port), 20) as sock:
            if service == "Sieve":
                with sock.makefile("rb") as lines:
                    while not lines.readline().startswith(b"OK"):
                        pass
                    sock.sendall(b"STARTTLS\r\n")
                    assert lines.readline().startswith(b"OK")
            with named.wrap_socket(sock) as conn:
                raw = conn.getpeercert(True)
    return x509.load_der_x509_certificate(raw)


def names(cert):
    return set(cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName))


def kind(cert):
    return "ECDSA" if isinstance(cert.public_key(), ec.EllipticCurvePublicKey) else "RSA"


def tlsa(cert):
    """The DNS record that announces the key of this certificate to other mail servers"""
    key = cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return f"3 1 1 {hashlib.sha256(key).hexdigest()}"


def shown(host, root, name, services=SERVICES):
    """The certificate of every service, or what is wrong with it"""
    found = {}
    for service in services:
        try:
            found[service] = certificate(host, service, root, name)
        except ssl.SSLCertVerificationError as e:
            found[service] = e.verify_message
        except (OSError, EOFError, imaplib.IMAP4.error, smtplib.SMTPException, poplib.error_proto) as e:
            found[service] = f"no answer ({type(e).__name__})"
    return found
