"""The other side of secure sending: a DNS server with a signed zone (DNSSEC), and the web server for MTA-STS policies"""
import hashlib
import secrets
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import dns.dnssec
import dns.exception
import dns.flags
import dns.message
import dns.name
import dns.rcode
import dns.rdataset
import dns.rrset
import dns.zone
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from helpers import step


def key_of(path):
    """What a TLSA record says about a certificate: the hash of its key"""
    cert = x509.load_pem_x509_certificate(Path(path).read_bytes())
    return "3 1 1 " + hashlib.sha256(cert.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).hexdigest()


class SignedZone:
    """Has a new name each time, because mailcow remembers what it has found out about a domain"""
    port = 5300

    def __init__(self, ip):
        self.ip, self.name = ip, f"s{secrets.token_hex(4)}.test"
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = dns.dnssec.make_dnskey(self.key.public_key(), dns.dnssec.Algorithm.ECDSAP256SHA256, flags=257)
        self.records, self.forged = {"@": [f"SOA ns.{self.name}. admin.{self.name}. 1 60 60 600 5", f"NS ns.{self.name}."],
                                     "ns": [f"A {ip}"]}, {}
        handler = type("Handler", (Question,), {"zone": self})
        self.servers = [socketserver.ThreadingUDPServer((ip, self.port), handler, False),
                        socketserver.ThreadingTCPServer((ip, self.port), handler, False)]

    @property
    def anchor(self):
        """What a DNS resolver needs to trust this zone"""
        return f"{self.name}. IN DS {dns.dnssec.make_ds(dns.name.from_text(self.name), self.public, 'SHA256')}"

    def sign(self):
        """Has to be called after a change. Records in self.forged replace the signed ones, and their signature is wrong then"""
        text = "\n".join(f"{name} 5 IN {record}" for name, records in self.records.items() for record in records)
        zone = dns.zone.from_text(text, self.name, relativize=False)
        dns.dnssec.sign_zone(zone, keys=[(self.key, self.public)], lifetime=86400)
        for (name, kind), record in self.forged.items():
            zone.replace_rdataset(f"{name}.{self.name}.", dns.rdataset.from_text("IN", kind, 5, record))
        self.signed = zone

    def __enter__(self):
        self.sign()
        for server in self.servers:
            server.allow_reuse_address = True
            server.server_bind()
            server.server_activate()
            threading.Thread(target=server.serve_forever, daemon=True).start()
        step(f"DNS server with the signed zone {self.name} is running")
        return self

    def __exit__(self, *_):
        for server in self.servers:
            server.shutdown()
            server.server_close()

    def answer(self, query):
        """Also proves with a signature that something does not exist"""
        response, (question,) = dns.message.make_response(query, recursion_available=True), query.question
        response.want_dnssec(True)
        zone, name = self.signed, question.name

        def add(section, owner, kind):
            for found in (zone.get_rdataset(owner, kind), zone.get_rdataset(owner, "RRSIG", kind)):
                if found:
                    section.append(dns.rrset.from_rdata_list(owner, found.ttl, found))
            return bool(zone.get_rdataset(owner, kind))
        if not add(response.answer, name, question.rdtype):
            add(response.authority, zone.origin, "SOA")
            names = sorted(zone.nodes)
            if not any(n.is_subdomain(name) for n in names):
                response.set_rcode(dns.rcode.NXDOMAIN)
            for owner in {max(n for n in names if n <= name) if name >= zone.origin else zone.origin, zone.origin}:
                add(response.authority, owner, "NSEC")
        return response


class Question(socketserver.BaseRequestHandler):
    def handle(self):
        if isinstance(self.request, tuple):  # UDP
            raw, conn = self.request
            query = dns.message.from_wire(raw)
            try:
                wire = self.zone.answer(query).to_wire(max_size=min(max(query.payload, 512), 1232))
            except dns.exception.TooBig:  # asks again with TCP
                short = dns.message.make_response(query)
                short.flags |= dns.flags.TC
                wire = short.to_wire()
            conn.sendto(wire, self.client_address)
            return
        file = self.request.makefile("rb")
        while len(size := file.read(2)) == 2:
            wire = self.zone.answer(dns.message.from_wire(file.read(struct.unpack("!H", size)[0]))).to_wire()
            self.request.sendall(struct.pack("!H", len(wire)) + wire)


class Policies:
    """https://mta-sts.<domain>/.well-known/mta-sts.txt for some domains. policies: domain -> text"""

    def __init__(self, ip, policies):
        self.home = tempfile.TemporaryDirectory(prefix="policies")
        names = ",".join(f"DNS:mta-sts.{domain}" for domain in policies)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=policies",
                        "-addext", f"subjectAltName={names}", "-keyout", "key.pem", "-out", "cert.pem"],
                       cwd=self.home.name, check=True, capture_output=True)
        self.certificate = (Path(self.home.name) / "cert.pem").read_text()
        self.server = ThreadingHTTPServer((ip, 443), type("Handler", (PolicyRequest,), {"policies": policies}))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(Path(self.home.name) / "cert.pem", Path(self.home.name) / "key.pem")
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.home.cleanup()


class PolicyRequest(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        policy = self.policies.get(self.headers.get("Host", "").removeprefix("mta-sts."))
        found = policy if self.path == "/.well-known/mta-sts.txt" else None
        self.send_response(200 if found else 404)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(found or "")))
        self.end_headers()
        self.wfile.write((found or "").encode())
