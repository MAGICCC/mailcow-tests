"""IPv6 is turned off in mailcow, but the server has an IPv6 address."""
import pytest

from helpers import new_mail, port_open, smtp_send, step

TO = "someone@elsewhere.test"


@pytest.mark.parametrize("port", [25, 465, 587])
def test_no_relay_with_ipv6_off(lab, port):
    """With IPv6 off, nobody can send through the server over IPv6

    Docker's proxy can accept such connections and pass them on with an internal address. mailcow trusts that address."""
    assert port_open(lab.mail6, 22, lab.stranger6), "the server does not answer over IPv6 at all, so this proves nothing"
    if not port_open(lab.mail6, port, lab.stranger6):
        step(f"IPv6 port {port} is closed")
        return
    step(f"IPv6 port {port} is open")
    reply = smtp_send(lab.mail6, port, "paula@peer.test", TO, new_mail("paula@peer.test", TO).as_bytes(),
                      source=lab.stranger6, helo="stranger6.test")
    assert reply.code >= 400, "open relay over IPv6"
