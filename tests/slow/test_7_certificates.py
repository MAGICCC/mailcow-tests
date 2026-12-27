"""mailcow gets its certificates from an authority like Let's Encrypt, renews them, and all services use them"""
import re
import time

import pytest
from cryptography import x509

from certificates import SERVICES, Authority, kind, names, shown, tlsa
from conftest import add_domain, remove_domain
from helpers import on_mailcow, step, wait_for

HOST = "mail.cow.test"
DOMAIN = "cert.test"  # every name in it leads to mailcow
OF_DOMAIN = {f"autodiscover.{DOMAIN}", f"autoconfig.{DOMAIN}"}
CONTAINER = "mailcowdockerized-acme-mailcow-1"
# the folder with the certificates, as it was before these tests
KEEP = "/root/e2e-ssl"
RESTORE = f"""
if [ -d {KEEP} ]; then
  rm -rf data/assets/ssl && cp -a {KEEP} data/assets/ssl && rm -rf {KEEP}
  sed -i 's/^SKIP_LETS_ENCRYPT=.*/SKIP_LETS_ENCRYPT=y/' mailcow.conf
  docker compose up -d --quiet-pull acme-mailcow
  docker compose restart nginx-mailcow dovecot-mailcow postfix-mailcow
fi 2>&1
"""


def save(api, **settings):
    api.post("edit/service_settings/acme", {"items": ["none"], "attr": settings},
             ", ".join(f"{k}={v}" for k, v in settings.items() if k != "ACME_CA_CERT"))


@pytest.fixture(scope="module")
def authority(api, lab):
    """Turns on certificates in mailcow, from the authority on the client VM"""
    used = ["DIRECTORY_URL", "ACME_CA_CERT", "SKIP_IP_CHECK", "ADDITIONAL_SAN", "ACME_KEY_TYPE", "ENABLE_SSL_SNI"]
    on_mailcow(lab, RESTORE)  # left over from an interrupted run
    on_mailcow(lab, f"cp -a data/assets/ssl {KEEP}")
    add_domain(api, DOMAIN)
    with Authority(lab.client) as authority:
        try:
            save(api, DIRECTORY_URL=authority.url, ACME_CA_CERT=authority.certificate, SKIP_IP_CHECK="y")
            on_mailcow(lab, "sed -i 's/^SKIP_LETS_ENCRYPT=.*/SKIP_LETS_ENCRYPT=n/' mailcow.conf\n"
                            "docker compose up -d --quiet-pull acme-mailcow 2>&1")
            step("SKIP_LETS_ENCRYPT=n in mailcow.conf")
            yield authority
        finally:
            api.post("delete/service_settings/acme", used, "back to mailcow.conf")
            on_mailcow(lab, RESTORE)
            remove_domain(api, DOMAIN)


def log(lab, since):
    return on_mailcow(lab, f"docker logs --since {since} {CONTAINER} 2>&1")


def now(lab):
    return on_mailcow(lab, "date +%s")


def finished(lab, since, timeout=180):
    """Waits until mailcow has checked its certificates. Returns the result: 0 done, 1 errors, 4 nothing to do"""
    found = wait_for("mailcow has checked its certificates",
                     lambda: re.findall(r"job acme exited with (\d+)", log(lab, since)), timeout, 2)
    step(f"result: {found[-1]}")
    return int(found[-1])


def everywhere(lab, authority, what, fits, name=HOST, services=SERVICES, timeout=120):
    """Waits until all services show the same valid certificate, and it is the right one"""
    def look():
        nonlocal found
        found = shown(lab.mail, authority.root, name, services)
        certs = list(found.values())
        return all(isinstance(c, x509.Certificate) for c in certs) and len({c.serial_number for c in certs}) == 1 \
            and fits(certs[0]) and certs[0]
    found = {}
    try:
        cert = wait_for(what, look, timeout, 2)
    except AssertionError:
        step(f"services: { {k: v if isinstance(v, str) else sorted(names(v)) for k, v in found.items()} }")
        raise
    step(f"on {', '.join(services)}: {kind(cert)}, {', '.join(sorted(names(cert)))}, "
         f"until {cert.not_valid_after_utc:%Y-%m-%d %H:%M:%S}")
    return cert


def test_first_certificate(lab, authority):
    """After turning it on, every service has a valid certificate with the names of the server and of all domains"""
    everywhere(lab, authority, "a valid certificate on every port", lambda c: names(c) == {HOST} | OF_DOMAIN, timeout=240)


def test_more_names(api, lab, authority):
    """Further names are added to the certificate, a name without a DNS entry does not get in the way of the others"""
    start = now(lab)
    save(api, ADDITIONAL_SAN=f"imap.*,shop.{DOMAIN},missing.cow.test")
    assert finished(lab, start) == 0
    everywhere(lab, authority, "a certificate with the new names",
               lambda c: names(c) == {HOST, f"imap.{DOMAIN}", f"shop.{DOMAIN}"} | OF_DOMAIN)


def test_authority_is_down(api, lab, authority):
    """If the authority cannot be reached, the old certificate stays. Later mailcow gets the new one"""
    old = everywhere(lab, authority, "before", lambda c: True)
    root = authority.root
    authority.stop()
    start = now(lab)
    save(api, ADDITIONAL_SAN=f"imap.*,shop.{DOMAIN},late.{DOMAIN}")
    try:
        assert finished(lab, start) == 1
        left = shown(lab.mail, root, HOST)
        step(f"services with the old certificate: {sum(getattr(c, 'serial_number', 0) == old.serial_number for c in left.values())}")
        assert {getattr(c, "serial_number", c) for c in left.values()} == {old.serial_number}
    finally:
        authority.start()
    start = now(lab)
    api.post("edit/service_job/acme", {"items": ["none"], "attr": {}}, "check again")
    assert finished(lab, start) == 0
    everywhere(lab, authority, "the new certificate", lambda c: f"late.{DOMAIN}" in names(c))


def test_renewal(api, lab, authority):
    """A certificate is renewed by itself in time, no service ever shows one that has expired"""
    authority.stop()
    authority.start(seconds=240)
    save(api, ADDITIONAL_SAN=f"imap.*,shop.{DOMAIN}")
    first = everywhere(lab, authority, "a certificate for four minutes", lambda c: f"late.{DOMAIN}" not in names(c))
    end, expired, second = time.monotonic() + 270, set(), None
    while time.monotonic() < end and not second:
        found = shown(lab.mail, authority.root, HOST, ["web", "SMTP", "IMAP with TLS"])
        expired |= {f"{service}: {c}" for service, c in found.items() if isinstance(c, str) and "no answer" not in c}
        new = [c for c in found.values() if isinstance(c, x509.Certificate) and c.serial_number != first.serial_number]
        second = new[0] if len(new) == len(found) else None
        time.sleep(3)
    assert second, "it was not renewed"
    step(f"renewed {(first.not_valid_after_utc - second.not_valid_before_utc).total_seconds():.0f} s before the end")
    step(f"errors in between: {expired or 'none'}")
    assert not expired
    everywhere(lab, authority, "every service has the new one", lambda c: c.serial_number == second.serial_number)


def test_other_kind_of_key(api, lab, authority):
    """After a change from ECDSA to RSA or back, the TLSA records that were announced before are still right"""
    authority.stop()
    authority.start()
    start = now(lab)
    save(api, ACME_KEY_TYPE="ecdsa", ADDITIONAL_SAN=f"imap.*,shop.{DOMAIN},key.{DOMAIN}")
    assert finished(lab, start) == 0
    announced = on_mailcow(lab, ". ./mailcow.conf; docker compose exec -T redis-mailcow redis-cli --no-auth-warning -a \"$REDISPASS\" "
                                "HVALS ACME_TLSA")
    right = {}
    for wanted in ("ECDSA", "RSA"):
        save(api, ACME_KEY_TYPE=wanted.lower())
        cert = everywhere(lab, authority, f"certificate with a key of the type {wanted}", lambda c, wanted=wanted: kind(c) == wanted)
        right[wanted] = tlsa(cert) in announced
    step(f"TLSA records from before the change are right: {right}")
    assert all(right.values())


def test_certificate_per_domain(api, lab, authority):
    """With a certificate for every domain, each name gets the right one, and the customers do not see each other"""
    save(api, ENABLE_SSL_SNI="y", ADDITIONAL_SAN=f"imap.*,shop.{DOMAIN}")
    services = ["web", "SMTP with TLS", "submission", "IMAP", "IMAP with TLS", "POP3 with TLS"]
    everywhere(lab, authority, f"certificate for {DOMAIN}", lambda c: names(c) == {f"imap.{DOMAIN}"} | OF_DOMAIN,
               name=f"imap.{DOMAIN}", services=services)
    everywhere(lab, authority, "certificate of the server", lambda c: names(c) == {HOST, f"shop.{DOMAIN}"},
               services=services)


def test_own_certificate(api, lab, authority):
    """mailcow never replaces a certificate that the admin has put there"""
    on_mailcow(lab, f"""
        cd data/assets/ssl
        openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj "/O=Bought/CN=Bought CA" -addext subjectAltName=DNS:{HOST} \
          -keyout key.pem -out cert.pem 2>/dev/null
        cd ../../..; docker compose restart nginx-mailcow dovecot-mailcow postfix-mailcow 2>&1""")
    authority.root = on_mailcow(lab, "cat data/assets/ssl/cert.pem") + "\n"
    own = everywhere(lab, authority, "the admin's certificate", lambda c: "Bought" in c.issuer.rfc4514_string())
    start = now(lab)
    api.post("edit/service_job/acme", {"items": ["none"], "attr": {}}, "check the certificates")
    assert finished(lab, start) == 4
    everywhere(lab, authority, "afterwards", lambda c: c.serial_number == own.serial_number)
