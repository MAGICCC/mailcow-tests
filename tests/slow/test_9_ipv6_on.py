"""IPv6 is turned on in mailcow. That is its default on a server with IPv6."""
import pytest

from helpers import MailServer, Mailbox, new_mail, smtp_send, step
from keep import DOMAIN, OUTSIDE, load


@pytest.fixture(scope="module")
def anna(lab):
    return Mailbox(lab.mail, f"anna@{DOMAIN}", load()["anna"])


@pytest.mark.parametrize("port", [25, 465, 587])
def test_no_relay_over_ipv6(lab, port):
    """With IPv6 on, strangers cannot send through the server either"""
    to = "someone@elsewhere.test"
    reply = smtp_send(lab.mail6, port, "paula@peer.test", to, new_mail("paula@peer.test", to).as_bytes(),
                      source=lab.stranger6, helo="stranger6.test")
    assert "Relay access denied" in reply.text or "Access denied" in reply.text, reply


def test_receive_over_ipv6(lab, peer, anna):
    """Mail arrives over IPv6, and mailcow sees the real address of the sender"""
    msg = new_mail(OUTSIDE, anna.address)
    reply = peer.send(msg, anna.address, host=lab.mail6, source=lab.client6)
    assert reply.code == 250, reply
    found = anna.wait(msg)
    received = " ".join(" ".join(found.msg.get_all("Received")).split())
    step(f"Received: {received[:200]}")
    assert f"IPv6:{lab.client6}" in received
    results = " ".join(found.msg.get_all("Authentication-Results"))
    assert "spf=pass" in results and "dkim=pass" in results


def test_send_over_ipv6(lab, anna):
    """mailcow delivers to a server that only has IPv6"""
    cert = (lab.home / "peer/tls.crt", lab.home / "peer/tls.key")
    with MailServer(lab.client6, name="mx.six.test", cert=cert) as six:
        msg = new_mail(anna.address, "sven@six.test")
        assert anna.send(msg, "sven@six.test").code == 250
        assert six.wait(msg).tls
