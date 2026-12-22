"""Attacks and limits: viruses, password guessing, and accounts that must not do more than they are allowed to."""
import secrets

import pytest

from conftest import new_password
from helpers import Api, WebLogin, new_mail, port_open, smtp_send, step, wait_for

OUTSIDE = "paula@peer.test"


def test_virus_is_refused(api, peer, alice):
    """A mail with the EICAR test virus is refused, and because of the virus"""
    # In two parts, so that no virus scanner complains about this file. The "virus" is a harmless industry standard.
    eicar = "X5O!P%@AP[4\\PZX54(P^)7CC)7}$" + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    # The random text is needed: the spam filter remembers the verdict for mail with the same content, and the test
    # would pass even with the virus scanner switched off.
    msg = new_mail(OUTSIDE, alice.address, subject="Invoice", text=f"Invoice {secrets.token_hex(8)}\n")
    msg.add_attachment(eicar.encode(), maintype="application", subtype="octet-stream", filename="invoice.txt")
    reply = peer.send(msg, alice.address)
    assert 500 <= reply.code < 600, reply
    verdict = next(h for h in api.get("get/logs/rspamd-history/20") if h["message-id"] == msg["Message-ID"].strip("<>"))
    step(f"spam filter: {verdict['action']}, score {verdict['score']:.0f}, {', '.join(sorted(verdict['symbols']))}")
    assert "VIRUS_FOUND" in verdict["symbols"]
    alice.never_gets(msg, 2)


def test_own_domain_cannot_be_forged_from_outside(peer, alice, bob):
    """Mail from outside that pretends to come from a colleague is refused"""
    msg = new_mail(bob.address, alice.address, subject="Please pay this today")
    reply = peer.send(msg, alice.address, sign=False)
    assert 500 <= reply.code < 600, reply


def test_password_guessing_gets_banned(api, lab, alice):
    """Guessing passwords blocks the attacker, and only him. Unbanning works"""
    network = f"{lab.attacker}/32"
    before = api.get("get/fail2ban")
    settings = {k: before[k] for k in ("ban_time", "ban_time_increment", "max_ban_time", "netban_ipv4", "netban_ipv6",
                                       "max_attempts", "retry_window", "whitelist", "blacklist", "manage_external")}

    def configure(**changes):
        attr = {k: str(int(v)) if isinstance(v, bool) else str(v or "") for k, v in {**settings, **changes}.items()}
        api.post("edit/fail2ban", {"items": ["none"], "attr": attr}, f"max_attempts {attr['max_attempts']}")

    def unban():
        api.post("edit/fail2ban", {"items": [network], "attr": {"action": "unban"}}, f"unban {network}")

    def reachable(ip):
        return port_open(lab.mail, 993, ip)

    assert reachable(lab.attacker), "the attacker's address is blocked before the test starts"
    configure(max_attempts=3)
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
        unban()
        wait_for("attacker can connect again", lambda: reachable(lab.attacker), 60)
    finally:
        configure()
        if not reachable(lab.attacker):
            unban()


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


@pytest.mark.known_bug("get/mailbox/all/<unknown domain> returns the mailboxes of all domains instead of none")
def test_api_unknown_domain_has_no_mailboxes(api, alice):
    """The API lists no mailboxes for a domain that does not exist

    A cleanup script with a typo in the domain name could otherwise delete every mailbox on the server."""
    answer = api.get("get/mailbox/all/does-not-exist.test") or []
    found = [m["username"] for m in answer]
    step(f"get/mailbox/all/does-not-exist.test: {found or 'nothing'}")
    assert not found, f"mailboxes of other domains: {found}"
