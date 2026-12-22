"""Real mail between mailcow (cow.test) and an outside mail server (peer.test)."""
import hashlib
import os
import poplib

import pytest
import requests

from conftest import SOGO_DOMAIN
from helpers import Mailbox, dkim_valid, new_mail, smtp_send, step, tls, wait_for

OUTSIDE = "paula@peer.test"


def test_receive_from_outside(peer, alice):
    """Mail from outside arrives in the inbox and passes SPF, DKIM and DMARC"""
    msg = new_mail(OUTSIDE, alice.address)
    reply = peer.send(msg, alice.address)
    assert reply.code == 250, reply.text
    found = alice.wait(msg)
    assert found.folder == "INBOX"
    results = " ".join(found.msg.get_all("Authentication-Results"))
    step("Authentication-Results: " + " ".join(results.split()))
    for check in ("spf=pass", "dkim=pass", "dmarc=pass"):
        assert check in results


@pytest.mark.parametrize("port", [587, 465])
def test_send_to_outside(api, domain, peer, alice, port):
    """Mail to the outside is delivered with TLS and a valid DKIM signature"""
    msg = new_mail(alice.address, OUTSIDE)
    reply = alice.send(msg, OUTSIDE, port=port)
    assert reply.code == 250, reply.text
    got = peer.wait(msg)
    assert got.sender == alice.address and got.to == [OUTSIDE]
    assert got.tls, "mailcow delivered without TLS although the other side offers it"
    assert dkim_valid(got.raw, record=api.get(f"get/dkim/{domain}")["dkim_txt"]), "DKIM signature is missing or wrong"


def test_reply_keeps_the_thread(peer, alice):
    """A reply keeps its reference to the original mail"""
    question = new_mail(OUTSIDE, alice.address, subject="Question")
    assert peer.send(question, alice.address).code == 250
    alice.wait(question)
    answer = new_mail(alice.address, OUTSIDE, subject="Re: Question")
    answer["In-Reply-To"] = answer["References"] = question["Message-ID"]
    assert alice.send(answer, OUTSIDE).code == 250
    assert peer.wait(answer).msg["In-Reply-To"] == question["Message-ID"]


def test_local_mail(alice, bob):
    """Mail between two mailboxes on the same server"""
    msg = new_mail(alice.address, bob.address)
    assert alice.send(msg, bob.address).code == 250
    assert bob.wait(msg).folder == "INBOX"


def test_alias_reaches_all_members(api, domain, peer, alice, bob):
    """Mail to an alias reaches all its members"""
    alias = f"team@{domain}"
    api.post("add/alias", {"address": alias, "goto": f"{alice.address},{bob.address}", "active": 1}, alias)
    msg = new_mail(OUTSIDE, alias)
    reply = peer.send(msg, alias)
    assert reply.code == 250, reply.text
    alice.wait(msg)
    bob.wait(msg)


def test_plus_address(peer, alice):
    """Plus addresses (alice+shop@) arrive"""
    to = alice.address.replace("@", "+shop@")
    msg = new_mail(OUTSIDE, to)
    reply = peer.send(msg, to)
    assert reply.code == 250, reply.text
    alice.wait(msg)


@pytest.mark.parametrize("direction", ["in", "out"])
def test_attachment_and_umlauts_survive(peer, alice, direction):
    """A 3 MB attachment, umlauts and Chinese text arrive unchanged"""
    data = os.urandom(3 * 1024 * 1024)
    sender, to = (OUTSIDE, alice.address) if direction == "in" else (alice.address, OUTSIDE)
    msg = new_mail(sender, to, subject="Grüße aus Köln ✓", text="Schöne Grüße, 你好\n")
    msg.add_attachment(data, maintype="application", subtype="octet-stream", filename="Übersicht.bin")
    if direction == "in":
        assert peer.send(msg, to).code == 250
        got = alice.wait(msg).msg
    else:
        assert alice.send(msg, to).code == 250
        got = peer.wait(msg).msg
    assert got["Subject"] == "Grüße aus Köln ✓"
    assert got.get_body().get_content().strip() == "Schöne Grüße, 你好"
    (attachment,) = got.iter_attachments()
    assert attachment.get_filename() == "Übersicht.bin"
    assert hashlib.sha256(attachment.get_content()).digest() == hashlib.sha256(data).digest()


def test_pop3(domain, peer, new_mailbox):
    """Mail can be fetched with POP3"""
    box = new_mailbox("pop")
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)
    pop = poplib.POP3_SSL(box.host, 995, context=tls(), timeout=60)
    pop.user(box.address)
    pop.pass_(box.password)
    text = b"\n".join(pop.retr(1)[1]).decode()
    pop.quit()
    assert msg["Message-ID"] in text


def test_sogo_calendar_login(lab, extra_domain, new_mailbox):
    """A calendar app can log in to SOGo with the mailbox password"""
    # A domain of its own, so that a broken SOGo does not take the mail tests down with it.
    # SOGo only learns about new domains when it starts.
    box = new_mailbox("cal", extra_domain(SOGO_DOMAIN, restart_sogo=1))
    url = f"https://{lab.web}/SOGo/dav/{box.address}/Calendar/"

    def login(password):
        return requests.request("PROPFIND", url, headers={"Depth": "0"}, auth=(box.address, password),
                                verify=False, timeout=60).status_code
    wait_for("SOGo login", lambda: login(box.password) == 207)
    assert login("not-the-password") == 401


def test_mail_over_quota_bounces(domain, peer, new_mailbox):
    """Mail to a full mailbox goes back to the sender

    Otherwise it would be lost without anybody noticing."""
    box = new_mailbox("small", quota=1)  # MB
    msg = new_mail(OUTSIDE, box.address)
    msg.add_attachment(os.urandom(2 * 1024 * 1024), maintype="application", subtype="octet-stream", filename="big.bin")
    assert peer.send(msg, box.address).code == 250
    bounce = peer.wait_for_mail("bounce to the sender", lambda m: not m.sender and msg["Message-ID"].encode() in m.raw)
    assert b"Quota exceeded" in bounce.raw
    assert box.find(msg["Message-ID"]) is None


# --- mail that mailcow has to refuse ---

def test_unknown_recipient(peer, domain):
    """Mail to an unknown address is refused"""
    to = f"nobody@{domain}"
    reply = peer.send(new_mail(OUTSIDE, to), to)
    assert reply.code == 550 and "User unknown" in reply.text, reply


def test_no_open_relay(lab, peer):
    """Strangers cannot send mail to other domains through the server (open relay)"""
    to = "someone@elsewhere.test"
    reply = peer.send(new_mail(OUTSIDE, to), to, source=lab.stranger, helo="stranger.test")
    assert "Relay access denied" in reply.text, reply


def test_submission_needs_login(lab, alice):
    """Sending on port 587 needs a login"""
    msg = new_mail(alice.address, OUTSIDE)
    assert smtp_send(lab.mail, 587, alice.address, OUTSIDE, msg.as_bytes()).code in (530, 554)


def test_wrong_password(alice):
    """A wrong password is refused"""
    thief = Mailbox(alice.host, alice.address, "not-the-password")
    assert thief.send(new_mail(alice.address, OUTSIDE), OUTSIDE).code == 535


def test_user_cannot_send_as_someone_else(alice, bob):
    """A user cannot send with the address of another user"""
    msg = new_mail(bob.address, OUTSIDE)
    assert alice.send(msg, OUTSIDE, sender=bob.address).code == 553


def test_forged_sender(lab, peer, alice):
    """Mail with a forged sender is refused

    peer.test says in SPF and DMARC that no other server may use its name."""
    forged = "mallory@peer.test"
    msg = new_mail(forged, alice.address)
    reply = peer.send(msg, alice.address, sign=False, source=lab.stranger, helo="stranger.test")
    # 5.7.1 is the verdict of the spam filter, but also what a blocklist hit would look like
    assert reply.text.startswith("5.7.1") and "blocked using" not in reply.text, reply
    assert alice.find(msg["Message-ID"]) is None


def test_spam_test_mail(peer, alice):
    """The standard spam test mail (GTUBE) is refused"""
    gtube = "XJS*C4JDBQADN1.NSBN3*2IDNEN*GTUBE-STANDARD-ANTI-UBE-TEST-EMAIL*C.34X"
    msg = new_mail(OUTSIDE, alice.address, text=gtube + "\n")
    reply = peer.send(msg, alice.address)
    assert 500 <= reply.code < 600 and "Gtube" in reply.text, reply
