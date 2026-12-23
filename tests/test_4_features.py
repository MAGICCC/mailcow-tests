"""What users and admins can set up: filters, quarantine, lists, aliases, copies, limits and routes."""
import secrets

import pytest

from conftest import new_password
from helpers import MailServer, dkim_valid, in_quarantine, keep_refused_mail, new_mail, on_mailcow, step, wait_for

OUTSIDE = "paula@peer.test"


def add_filter(api, box, script):
    api.post("add/filter", {"username": box.address, "script_desc": "e2e", "script_data": script,
                            "filter_type": "prefilter", "active": 1}, f"for {box.address}")


# --- filters ---

def test_filter_sorts_into_folder(api, domain, peer, new_mailbox):
    """A filter sorts newsletters into their own folder"""
    box = new_mailbox("sorted")
    add_filter(api, box, 'require ["fileinto", "mailbox"];\n'
                         'if header :contains "List-Id" "newsletter" { fileinto :create "Newsletters"; }')
    news = new_mail(OUTSIDE, box.address, List_Id="<newsletter.peer.test>")
    normal = new_mail(OUTSIDE, box.address)
    assert peer.send(news, box.address).code == 250
    assert peer.send(normal, box.address).code == 250
    assert box.wait(news).folder == "Newsletters"
    assert box.wait(normal).folder == "INBOX"


def test_forwarding(api, domain, peer, new_mailbox):
    """Forwarding to an outside address, the copy stays in the mailbox

    The DKIM signature of the original sender has to survive, or the target server may refuse the mail."""
    box = new_mailbox("forward")
    add_filter(api, box, 'require ["copy"];\nredirect :copy "frank@peer.test";')
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)
    got = peer.wait(msg)
    assert got.to == ["frank@peer.test"]
    assert dkim_valid(got.raw, nameserver=peer.ip)


def test_out_of_office(api, domain, peer, new_mailbox):
    """An out-of-office reply goes back to the sender"""
    box = new_mailbox("holiday")
    add_filter(api, box, 'require ["vacation"];\nvacation :days 1 :subject "On holiday" "Back on Monday.";')
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    reply = peer.wait_for_mail("out-of-office reply", lambda m: m.msg["Subject"] == "On holiday").msg
    step(f"From: {reply['From']}, Auto-Submitted: {reply['Auto-Submitted']}")
    assert box.address in reply["From"]
    assert reply["Auto-Submitted"], "without this header two such replies can answer each other forever"
    assert "Back on Monday" in reply.get_body().get_content()


# --- spam filter settings per mailbox ---

@pytest.fixture(scope="module")
def spam_settings(api, lab, domain, peer, new_mailbox):
    """Mailboxes with their own spam settings.

    The spam filter fetches new settings only every 10 minutes (seen with mailcow 2026-12a) and keeps a copy on disk.
    Without that copy a restart makes it fetch them right away. So these tests check that the settings work, not how
    long they take on their own."""
    # new names in every run, so that rules left over from an earlier run cannot make these tests pass
    run = secrets.token_hex(3)
    blocks, allows, tolerant = (new_mailbox(f"{name}-{run}") for name in ("blocks", "allows", "tolerant"))
    for box, kind, sender in ((blocks, "bl", "salesman@peer.test"), (allows, "wl", "partner@peer.test")):
        api.post("add/mailbox-policy", {"username": box.address, "object_list": kind, "object_from": sender},
                 f"{kind} {sender} for {box.address}")
    api.post("edit/spam-score", {"items": [tolerant.address], "attr": {"spam_score": "50,60"}},
             f"50,60 for {tolerant.address}")

    on_mailcow(lab, "docker compose exec -T rspamd-mailcow sh -c 'rm -f /var/lib/rspamd/*.map'\n"
                    "docker compose restart rspamd-mailcow 2>&1")
    step("restarted the spam filter")

    def blocked():
        return peer.send(new_mail("salesman@peer.test", blocks.address), blocks.address).code >= 500
    wait_for("spam filter knows the new settings", blocked, 120, pause=3)
    return blocks, allows, tolerant


def forged(lab, peer, sender, box):
    msg = new_mail(sender, box.address)
    return msg, peer.send(msg, box.address, sign=False, source=lab.stranger, helo="stranger.test")


def test_blocked_sender(peer, spam_settings):
    """A blocked sender is refused, others still get through"""
    box = spam_settings[0]
    assert peer.send(new_mail("salesman@peer.test", box.address), box.address).code >= 500
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    assert box.wait(msg).folder == "INBOX"


def test_allowed_sender(lab, peer, spam_settings):
    """Mail from an allowed sender arrives although it looks like spam

    The allow list must not help somebody who forges that sender."""
    def looks_like_spam(box):
        # Two header rules of mailcow, 14 points together: turned away at first (greylisting). mailcow lets mail with
        # the same text or the same sender and recipient pass later, so both have to be new in every run.
        msg = new_mail("partner@peer.test", box.address, text=f"Offer {secrets.token_hex(8)}\n",
                       Thread_Topic="Abc De !", X_Mailing="nur-1-click")
        return msg, peer.send(msg, box.address)
    other, box = spam_settings[0], spam_settings[1]
    assert looks_like_spam(other)[1].code >= 400
    msg, reply = looks_like_spam(box)
    assert reply.code == 250, reply
    assert box.wait(msg).folder == "INBOX"
    assert forged(lab, peer, "partner@peer.test", box)[1].code >= 500


def test_spam_score_per_mailbox(lab, peer, alice, spam_settings):
    """A mailbox with a higher spam limit accepts what others refuse"""
    assert forged(lab, peer, "mallory@peer.test", alice)[1].code >= 500
    msg, reply = forged(lab, peer, "mallory@peer.test", spam_settings[2])
    assert reply.code == 250, reply
    spam_settings[2].wait(msg)


def test_quarantine_and_release(api, domain, lab, peer, new_mailbox):
    """Refused mail is kept in quarantine and can be released"""
    keep_refused_mail(api)
    box = new_mailbox("quarantine")
    msg = new_mail("mallory@peer.test", box.address, subject="Wrongly refused")
    assert peer.send(msg, box.address, sign=False, source=lab.stranger, helo="stranger.test").code >= 500
    item = in_quarantine(api, box)
    step(f"quarantine: \"{item['subject']}\", score {item['score']}")
    assert box.find(msg["Message-ID"]) is None
    api.post("edit/qitem", {"items": [str(item["id"])], "attr": {"action": "release"}}, "release")
    box.wait(msg)


# --- addresses ---

def test_catch_all(api, extra_domain, peer, alice):
    """A catch-all alias receives mail to any address of the domain"""
    name = extra_domain("catchall.test")
    api.post("add/alias", {"address": f"@{name}", "goto": alice.address, "active": 1}, f"@{name}")
    to = f"whatever-{secrets.token_hex(3)}@{name}"
    msg = new_mail(OUTSIDE, to)
    assert peer.send(msg, to).code == 250
    alice.wait(msg)


def test_alias_domain(api, domain, peer, alice):
    """Mail to an alias domain arrives in the mailbox of the main domain"""
    name = "alias.test"
    api.post("add/alias-domain", {"alias_domain": name, "target_domain": domain, "active": 1}, f"{name} -> {domain}")
    try:
        msg = new_mail(OUTSIDE, f"alice@{name}")
        assert peer.send(msg, f"alice@{name}").code == 250
        alice.wait(msg)
    finally:
        api.post("delete/alias-domain", [name], name)


def test_temporary_alias(api, domain, peer, alice):
    """A temporary alias works until it is deleted"""
    api.post("add/time_limited_alias", {"username": alice.address, "domain": domain, "description": "Shop",
                                        "validity": 1}, f"for {alice.address}, 1 hour")
    address = api.get(f"get/time_limited_aliases/{alice.address}")[0]["address"]
    msg = new_mail(OUTSIDE, address)
    assert peer.send(msg, address).code == 250
    alice.wait(msg)
    api.post("delete/time_limited_alias", [address], address)
    assert peer.send(new_mail(OUTSIDE, address), address).code == 550


def test_bcc_copy(api, domain, peer, bob, new_mailbox):
    """A BCC rule sends a copy of incoming mail to a second mailbox"""
    boss = new_mailbox("boss")
    api.post("add/bcc", {"local_dest": boss.address, "bcc_dest": bob.address, "type": "rcpt", "active": "1"},
             f"{boss.address} -> {bob.address}")
    msg = new_mail(OUTSIDE, boss.address)
    assert peer.send(msg, boss.address).code == 250
    boss.wait(msg)
    bob.wait(msg)


def test_disabled_mailbox(api, domain, peer, new_mailbox):
    """A disabled mailbox refuses mail and logins, and works again when enabled

    Checked with a mailbox nobody has logged in to yet."""
    box = new_mailbox("away")

    def set_active(value):
        api.post("edit/mailbox", {"items": [box.address], "attr": {"active": value}}, f"{box.address} active={value}")
    set_active(0)
    assert not box.can_log_in()
    assert peer.send(new_mail(OUTSIDE, box.address), box.address).code == 550
    set_active(1)
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    wait_for("login works again", box.can_log_in, 90, pause=5)
    box.wait(msg)


@pytest.mark.known_bug("A mailbox that was just disabled, or whose password was just changed, still logs in over IMAP for "
                       "up to five minutes when someone logged in shortly before. Dovecot caches the login "
                       "(auth_cache_ttl = 300 s) and mailcow does not flush that cache for these changes, although it "
                       "already does so for group membership changes", patch="mailbox-changes-at-once")
def test_a_disabled_mailbox_is_locked_out_at_once(api, domain, new_mailbox):
    """A mailbox that is in use is locked out as soon as it is disabled

    The test above uses a mailbox nobody has opened. Here the login is cached first, which is the case that matters:
    an account disabled after it was leaked should stop working right away, not five minutes later."""
    box = new_mailbox("in-use")
    assert box.can_log_in(), "the new mailbox cannot log in at all"  # this seeds Dovecot's auth cache
    api.post("edit/mailbox", {"items": [box.address], "attr": {"active": 0}}, "disable the mailbox")
    wait_for("the disabled mailbox stops logging in over IMAP", lambda: not box.can_log_in(), 30, pause=5)


# --- outgoing mail ---

def test_domain_footer(api, extra_domain, peer, new_mailbox):
    """A domain-wide footer is added to outgoing mail and the DKIM signature still fits"""
    name = extra_domain("footer.test")
    box = new_mailbox("sender", name)
    api.post("edit/domain/footer", {"items": [name], "attr": {
        "html": "<p>Footer Ltd, Cologne</p>", "plain": "Footer Ltd, Cologne", "skip_replies": 0}}, name)
    msg = new_mail(box.address, OUTSIDE)
    assert box.send(msg, OUTSIDE).code == 250
    got = peer.wait(msg)
    text = got.msg.get_body(("plain",)).get_content()
    step(f"text of the mail: {text!r}")
    assert "Hello from the mailcow test suite." in text and "Footer Ltd, Cologne" in text
    assert dkim_valid(got.raw, record=api.get(f"get/dkim/{name}")["dkim_txt"])


def test_sending_limit(api, domain, peer, new_mailbox):
    """A mailbox with a limit of 2 mails per hour cannot send a third one"""
    box = new_mailbox(f"limited-{secrets.token_hex(3)}")  # mailcow remembers how much an address has sent
    api.post("edit/rl-mbox", {"items": [box.address], "attr": {"rl_value": 2, "rl_frame": "h"}}, "2 per hour")
    codes = [box.send(new_mail(box.address, OUTSIDE), OUTSIDE).code for _ in range(3)]
    assert codes[:2] == [250, 250] and codes[2] >= 400, codes


def test_incoming_mail_needs_tls(api, domain, peer, new_mailbox):
    """A mailbox that insists on TLS refuses mail over an unencrypted connection"""
    box = new_mailbox("tls-in")
    api.post("edit/tls_policy", {"items": [box.address], "attr": {"tls_enforce_in": 1, "tls_enforce_out": 0}},
             f"incoming TLS for {box.address}")
    assert peer.send(new_mail(OUTSIDE, box.address), box.address, starttls=False).code >= 400
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)


def test_outgoing_mail_needs_tls(api, lab, domain, bob, new_mailbox):
    """A mailbox that insists on TLS does not deliver to a server without it

    The sender is told right away instead of waiting for days."""
    box, to = new_mailbox("tls-out"), "old@plain.test"
    api.post("edit/tls_policy", {"items": [box.address], "attr": {"tls_enforce_in": 0, "tls_enforce_out": 1}},
             f"outgoing TLS for {box.address}")
    with MailServer(lab.stranger, name="mx.plain.test") as plain:
        normal = new_mail(bob.address, to)
        assert bob.send(normal, to).code == 250
        assert not plain.wait(normal).tls
        strict = new_mail(box.address, to)
        assert box.send(strict, to).code == 250
        bounce = wait_for("message to the sender", lambda: box.search("FROM", "MAILER-DAEMON"))
        reason = next(line.strip() for line in bounce.raw.decode(errors="replace").split("\n") if "TLS" in line)
        step(f"reason: {reason}")
        assert plain.find(strict["Message-ID"]) is None


def test_relay_host(api, lab, extra_domain, peer, new_mailbox):
    """A domain with a relay host sends everything through it, with login"""
    name = extra_domain("viarelay.test")
    box = new_mailbox("sender", name)
    login = ("relay-user", new_password())
    api.post("add/relayhost", {"hostname": f"[{lab.stranger}]:2525", "username": login[0], "password": login[1]},
             f"[{lab.stranger}]:2525")
    relay_id = max(int(r["id"]) for r in api.get("get/relayhost/all"))
    try:
        api.post("edit/domain", {"items": [name], "attr": {"relayhost": relay_id}}, f"{name} uses the relay host")
        cert = (lab.home / "peer/tls.crt", lab.home / "peer/tls.key")
        with MailServer(lab.stranger, port=2525, name="relay.test", cert=cert, login=login) as relay:
            msg = new_mail(box.address, OUTSIDE)
            assert box.send(msg, OUTSIDE).code == 250
            got = relay.wait(msg)
        assert got.login == login[0]
        assert peer.find(msg["Message-ID"]) is None, "mail was also delivered directly"
    finally:
        api.post("edit/domain", {"items": [name], "attr": {"relayhost": 0}}, f"{name} without relay host")
        api.post("delete/relayhost", [str(relay_id)], "")
