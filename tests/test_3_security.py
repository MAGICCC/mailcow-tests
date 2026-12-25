"""Attacks and limits: viruses, password guessing, and accounts that must not do more than they are allowed to."""
import secrets

import pytest

from conftest import new_password
from office import MACRO, word_file
from helpers import Api, Bans, WebLogin, new_mail, port_open, smtp_send, spam_verdict, step, virus_mail, wait_for

OUTSIDE = "paula@peer.test"


def test_virus_is_refused(api, peer, alice):
    """A mail with the EICAR test virus is refused, and because of the virus"""
    msg = virus_mail(OUTSIDE, alice.address)
    reply = peer.send(msg, alice.address)
    assert 500 <= reply.code < 600, reply
    assert "VIRUS_FOUND" in spam_verdict(api, msg)
    alice.never_gets(msg, 2)


@pytest.mark.parametrize("name", ["Invoice.docm", "Invoice.docx"])
def test_macro_is_refused(api, peer, alice, name):
    """A Word file with a macro is refused, also if its name hides the macro. Without one it arrives

    The macro only says hello, so this is not about a known virus."""
    def invoice(macro=None):
        msg = new_mail(OUTSIDE, alice.address, subject="Invoice", text=f"See attachment, number {secrets.token_hex(8)}\n")
        msg.add_attachment(word_file(f"Invoice {secrets.token_hex(8)}", macro), maintype="application",
                           subtype="octet-stream", filename=name)
        return msg, peer.send(msg, alice.address)
    msg, reply = invoice(MACRO)
    assert "OLEFY_MACRO" in spam_verdict(api, msg)
    assert 500 <= reply.code < 600, reply
    alice.never_gets(msg, 2)
    msg, reply = invoice()
    assert reply.code == 250, reply
    assert alice.wait(msg).folder == "INBOX"


def test_own_domain_cannot_be_forged_from_outside(peer, alice, bob):
    """Mail from outside that pretends to come from a colleague is refused"""
    msg = new_mail(bob.address, alice.address, subject="Please pay this today")
    reply = peer.send(msg, alice.address, sign=False)
    assert 500 <= reply.code < 600, reply


def test_password_guessing_gets_banned(api, lab, alice):
    """Guessing passwords blocks the attacker, and only him. Unbanning works"""
    network = f"{lab.attacker}/32"
    bans = Bans(api)

    def reachable(ip):
        return port_open(lab.mail, 993, ip)

    assert reachable(lab.attacker), "the attacker's address is blocked before the test starts"
    bans.set(max_attempts=3)
    try:
        mail = new_mail(alice.address, OUTSIDE).as_bytes()
        for number in range(8):
            if not port_open(lab.mail, 465, lab.attacker):
                break
            try:
                smtp_send(lab.mail, 465, alice.address, OUTSIDE, mail, login=(alice.address, f"guess-{number}"),
                          source=lab.attacker, timeout=15)
            except OSError as e:
                step(f"connection lost: {e}")
        wait_for("attacker is blocked", lambda: not reachable(lab.attacker), 30)
        assert reachable(lab.client), "the ban also hit another address"
        step("another address can still connect")
        bans.unban(network)
        wait_for("attacker can connect again", lambda: reachable(lab.attacker), 60)
    finally:
        bans.restore()
        if not reachable(lab.attacker):
            bans.unban(network)


def test_app_password_is_limited_to_its_protocols(api, lab, alice):
    """An app password for IMAP can read mail but not send it"""
    password = new_password()
    api.post("add/app-passwd", {"username": alice.address, "app_name": "Reader", "app_passwd": password,
                                "app_passwd2": password, "protocols": ["imap_access"], "active": 1},
             f"for {alice.address}, IMAP only")
    app = type(alice)(alice.host, alice.address, password)
    wait_for("IMAP login with the app password", app.can_log_in, 30)
    assert app.send(new_mail(alice.address, OUTSIDE), OUTSIDE).code == 535


def test_read_only_api_key(api, lab, domain):
    """A read-only API key can read but not change anything"""
    name = "e2e read only"
    api.post("add/api-key", {"description": name, "access": "ro", "skip_ip_check": 1, "active": 1}, name)
    key = next(k for k in api.get("get/api-key/all") if k["description"] == name)
    try:
        reader = Api(lab.web, key["api_key"])
        assert domain in [d["domain_name"] for d in reader.get("get/domain/all")]
        step("reading domains: ok")
        r = reader.http.post(reader.base + "edit/domain", json={"items": [domain], "attr": {"description": "changed"}},
                             timeout=60)
        step(f"changing a domain: HTTP {r.status_code}, {r.text[:120]}")
        assert api.get(f"get/domain/{domain}")["description"] != "changed"
        assert r.status_code == 403 or "success" not in r.text
    finally:
        api.post("delete/api-key", [key["id"]], name)


def test_domain_admin_stays_in_his_domain(api, lab, extra_domain, new_mailbox):
    """A domain admin cannot see or change the domains of others"""
    mine, other = extra_domain("mine.test"), extra_domain("other.test")
    own = new_mailbox("own", mine)
    victim = new_mailbox("victim", other)
    password = new_password()
    api.post("add/domain-admin", {"username": "e2e-admin", "password": password, "password2": password,
                                  "domains": [mine], "active": 1}, f"e2e-admin for {mine}")
    try:
        web = WebLogin(lab.web, "e2e-admin", password)
        assert [d["domain_name"] for d in web.get("get/domain/all")] == [mine]
        # his own mailbox first: shows that the login works and the refusal below is a real one
        assert web.edit("mailbox", [own.address], {"name": "renamed"})[0]["type"] == "success"
        assert victim.address not in str(web.get(f"get/mailbox/{victim.address}"))
        assert "success" not in [m.get("type") for m in web.edit("mailbox", [victim.address], {"name": "hacked"})]
        assert api.get(f"get/mailbox/{victim.address}")["name"] == "victim"
    finally:
        api.post("delete/domain-admin", ["e2e-admin"], "e2e-admin")


@pytest.mark.known_bug("get/mailbox/all/<unknown domain> returns the mailboxes of all domains instead of none",
                       patch="mailboxes-of-unknown-domain")
def test_api_unknown_domain_has_no_mailboxes(api, alice):
    """The API lists no mailboxes for a domain that does not exist

    A cleanup script with a typo in the domain name could otherwise delete every mailbox on the server."""
    answer = api.get("get/mailbox/all/does-not-exist.test") or []
    found = [m["username"] for m in answer]
    step(f"get/mailbox/all/does-not-exist.test: {found or 'nothing'}")
    assert not found, f"mailboxes of other domains: {found}"
