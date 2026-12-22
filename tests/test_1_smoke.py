"""Is the installation up? No mail is sent here."""
import imaplib
import poplib
import smtplib
import socket

import pytest
import requests

from helpers import step, tls


def test_all_containers_run(api):
    """All containers are running"""
    containers = api.get("get/status/containers")
    assert len(containers) >= 15
    step(f"{len(containers)} containers: {', '.join(sorted(containers))}")
    down = {name: c["state"] for name, c in containers.items() if c["state"] != "running"}
    assert not down


def imap_starttls(host):
    with imaplib.IMAP4(host, 143, timeout=30) as c:
        c.starttls(tls())
        return c.sock.version()


def pop3_starttls(host):
    c = poplib.POP3(host, 110, timeout=30)
    c.stls(tls())
    version = c.sock.version()
    c.quit()
    return version


def smtp_starttls(port):
    def connect(host):
        with smtplib.SMTP(host, port, timeout=30) as c:
            c.starttls(context=tls())
            return c.sock.version()
    return connect


def direct_tls(port):
    def connect(host):
        with socket.create_connection((host, port), 30) as s, tls().wrap_socket(s) as t:
            return t.version()
    return connect


@pytest.mark.parametrize("connect", [
    pytest.param(smtp_starttls(25), id="25-smtp"),
    pytest.param(smtp_starttls(587), id="587-submission"),
    pytest.param(direct_tls(465), id="465-smtps"),
    pytest.param(imap_starttls, id="143-imap"),
    pytest.param(direct_tls(993), id="993-imaps"),
    pytest.param(pop3_starttls, id="110-pop3"),
    pytest.param(direct_tls(995), id="995-pop3s"),
    pytest.param(direct_tls(443), id="443-https"),
])
def test_port_speaks_tls(lab, connect):
    """Port offers a current TLS version"""
    version = connect(lab.mail)
    step(f"connected with {version}")
    assert version in ("TLSv1.2", "TLSv1.3")


def test_managesieve_answers(lab):
    """The filter service (ManageSieve, port 4190) answers"""
    with socket.create_connection((lab.mail, 4190), 30) as s:
        assert b"SIEVE" in s.recv(1024)


def test_web_interface_loads(lab):
    """The web interface loads"""
    r = requests.get(f"https://{lab.web}/", verify=False, timeout=60)
    assert r.status_code == 200
    assert "mailcow" in r.text


def test_api_refuses_a_wrong_key(lab):
    """The API refuses a wrong key"""
    r = requests.get(f"https://{lab.web}/api/v1/get/domain/all", headers={"X-API-Key": "wrong-key"},
                     verify=False, timeout=60)
    assert r.status_code == 401
