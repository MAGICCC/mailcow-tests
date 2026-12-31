"""What users and admins can set up: filters, quarantine, lists, aliases, copies, limits and routes."""
import re
import secrets
from urllib.parse import urlsplit

import pytest
import requests

from browser import HOST
from conftest import add_domain, new_password, remove_domain
from helpers import (Mailbox, MailServer, WebLogin, dkim_valid, in_quarantine, keep_refused_mail, new_mail, on_mailcow, quiet,
                     step, wait_for, wait_for_webmail)

OUTSIDE = "paula@peer.test"
UMLAUT, UMLAUT_ASCII = "müller.test", "xn--mller-kva.test"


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


def test_quarantine_mail(api, domain, lab, peer, browser, new_mailbox):
    """The user gets a mail about refused mail. Its links work without a login: one releases, the other one deletes

    Opening a link must not be enough, because virus scanners open every link in a mail. mailcow looks for new mail in the
    quarantine every 20 minutes, the test starts that job itself."""
    keep_refused_mail(api)
    # mailcow remembers for an hour that it has written to an address, even if the mailbox is deleted
    box = new_mailbox(f"notified-{secrets.token_hex(3)}")

    def notify(how_often):
        api.post("edit/quarantine_notification", {"items": [box.address], "attr": {"quarantine_notification": how_often}},
                 f"{how_often} for {box.address}")

    def held():
        return {q["subject"] for q in api.get("get/quarantine/all") or [] if q["rcpt"] == box.address}

    def look_for_new_mail():
        on_mailcow(lab, "docker compose exec -T dovecot-mailcow gosu vmail /usr/local/bin/quarantine_notify.py")
        step("started the job that tells users about their quarantine")

    notify("never")
    sent = {}
    for subject in ("Wanted", "Unwanted"):
        sent[subject] = new_mail("mallory@peer.test", box.address, subject=subject)
        assert peer.send(sent[subject], box.address, sign=False, source=lab.stranger, helo="stranger.test").code >= 500
    wait_for("both mails in quarantine", lambda: held() == set(sent), 30)
    look_for_new_mail()
    notify("hourly")
    look_for_new_mail()
    look_for_new_mail()  # must not tell the user again
    mail = wait_for("mail about the quarantine", lambda: box.search("SUBJECT", '"Quarantine"'))
    assert mail.folder == "INBOX"
    with box.imap() as conn:
        assert conn.select("INBOX", readonly=True)[1] == [b"1"], "more than one mail"
    text = mail.msg.get_body(("html",)).get_content()
    links = {}
    for row in text.split("<tr>"):
        for subject in sent:
            if f"<td>{subject}</td>" in row:
                links[subject] = dict(re.findall(rf'"https://{HOST}(?=/qhandler/(\w+)/)([^"]+)"', row))
    step(f"links: { {subject: sorted(found) for subject, found in links.items()} }")

    def follow(subject, action):
        browser.open(links[subject][action])
        wait_for("the page shows the mail", lambda: browser.shown("#qid_detail_subj").text == subject, 15)
        assert subject in held(), "opening the link was enough"
        browser.submit(f"button[name=quick_{action}]")
        step(f"{action} \"{subject}\": {browser.shown('.card-body p').text}")
        assert subject not in held()

    follow("Wanted", "release")
    assert box.wait(sent["Wanted"]).folder == "INBOX"
    follow("Unwanted", "delete")
    box.never_gets(sent["Unwanted"])


def test_junk_teaches_the_filter(domain, peer, alice, new_mailbox):
    """Moving mail to Junk teaches the spam filter, also for other mailboxes. Moving it back undoes that

    One report adds a few points and is not enough to get mail refused, so a single user cannot block it for all others. The
    spam filter saves what it has learned once a minute."""
    box, text = new_mailbox("teacher"), " ".join(secrets.token_hex(4) for _ in range(80)) + "\n"

    def send(to):
        msg = new_mail(OUTSIDE, to.address, subject=f"Offer {secrets.token_hex(3)}", text=text)
        assert peer.send(msg, to.address).code == 250
        return to.wait(msg)

    def score():
        """Sends the same advertisement to somebody else"""
        with quiet():
            return float(re.search(r"\[(-?[\d.]+) / ", send(alice).msg["X-Spamd-Result"])[1])

    def move(source, target):
        with box.imap() as conn:
            conn.select(source)
            assert conn.uid("MOVE", "1:*", target)[0] == "OK"
        assert box.search("SUBJECT", '"Offer"').folder == target
        step(f"{box.address}: moved the advertisement from {source} to {target}")

    assert send(box).folder == "INBOX"
    before = score()
    step(f"score for somebody else: {before}")
    move("INBOX", "Junk")
    wait_for("the score for somebody else is at least 2 points worse", lambda: score() >= before + 2, 150, pause=10)
    move("Junk", "INBOX")
    wait_for("the score is as good as before", lambda: score() <= before, 150, pause=10)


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


@pytest.fixture(scope="module")
def anna(api, lab, new_mailbox):
    """A mailbox in müller.test. Mail servers and mailcow's database use the ASCII form of such names"""
    remove_domain(api, UMLAUT_ASCII)
    add_domain(api, UMLAUT, restart_sogo=1)
    password = new_mailbox("anna", UMLAUT).password
    yield Mailbox(lab.mail, f"anna@{UMLAUT_ASCII}", password)
    remove_domain(api, UMLAUT_ASCII)


def test_umlaut_domain(api, peer, anna):
    """A domain with an umlaut (müller.test) gets mail, also for an alias, and sends mail with a valid DKIM signature"""
    shown = api.get(f"get/domain/{UMLAUT_ASCII}")["domain_h_name"]
    step(f"mailcow shows {shown}")
    assert shown == UMLAUT
    api.post("add/alias", {"address": f"info@{UMLAUT}", "goto": f"anna@{UMLAUT}", "active": 1}, f"info@{UMLAUT}")
    for to in (anna.address, f"info@{UMLAUT_ASCII}"):
        msg = new_mail(OUTSIDE, to)
        assert peer.send(msg, to).code == 250
        assert anna.wait(msg).folder == "INBOX"
    msg = new_mail(anna.address, OUTSIDE)
    assert anna.send(msg, OUTSIDE).code == 250
    assert dkim_valid(peer.wait(msg).raw, record=api.get(f"get/dkim/{UMLAUT_ASCII}")["dkim_txt"])


def test_umlaut_login(lab, anna):
    """Users can log in to the web interface and the calendar with the umlaut in their address"""
    wait_for_webmail(lab, anna)

    def web(address, password):
        return urlsplit(WebLogin(lab.web, address, password, page="/").end.url).path

    def calendar(address, password):
        # as bytes, or the umlaut would not be sent as UTF-8
        code = requests.request("PROPFIND", f"https://{lab.mail}/SOGo/dav/{anna.address}/Calendar/", headers={"Depth": "0"},
                                auth=(address.encode(), password.encode()), verify=False, timeout=60).status_code
        step(f"calendar login as {address}: HTTP {code}")
        return code
    typed, start = f"anna@{UMLAUT}", web(anna.address, anna.password)
    if start == "/" or calendar(anna.address, anna.password) != 207:
        pytest.fail("not even the login with the ASCII form works")  # this is not the known bug
    assert (web(typed, anna.password), calendar(typed, anna.password)) == (start, 207)
    assert web(typed, "not-the-password") == "/"
    assert calendar(typed, "not-the-password") == 401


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


@pytest.fixture
def tagged(api, domain, new_mailbox):
    """A mailbox, and how to choose what happens to its plus addresses"""
    box = new_mailbox(f"tagged-{secrets.token_hex(3)}")

    def choose(what):
        api.post("edit/delimiter_action", {"items": [box.address], "attr": {"tagged_mail_handler": what}},
                 f"{what} for {box.address}")
    return box, choose


def test_plus_address_subfolder(api, domain, peer, bob, tagged):
    """Mail to box+shop@ goes into the folder Shop, if the user has chosen that

    From outside, from a colleague and through an alias. A folder that is already there is used as it is written. Mail
    without a tag stays in the inbox, and nobody outside can choose for the user with a header."""
    box, choose = tagged
    alias = f"sales-{secrets.token_hex(3)}@{domain}"
    api.post("add/alias", {"address": alias, "goto": box.address, "active": 1}, f"{alias} -> {box.address}")
    with box.imap() as conn:
        assert conn.create("INBOX/NEWS")[0] == "OK"

    def folder_of(to, by=None, **headers):
        sender = by.address if by else f"p-{secrets.token_hex(4)}@peer.test"
        msg = new_mail(sender, to, **headers)
        assert (by or peer).send(msg, to).code == 250
        with quiet():
            folder = box.wait(msg).folder
        step(f"mail to {to}: {folder}")
        return folder

    def plus(tag, address=box.address):
        return address.replace("@", f"+{tag}@")
    assert folder_of(plus("shop")) == "INBOX"
    assert folder_of(plus("shop"), X_Moo_Tag="YES") == "INBOX", "somebody outside can choose the folder"
    choose("subfolder")
    assert folder_of(plus("shop")) == "INBOX/Shop"
    assert folder_of(plus("shop")) == "INBOX/Shop"
    assert folder_of(plus("shop"), by=bob) == "INBOX/Shop"
    assert folder_of(plus("NEWS")) == "INBOX/NEWS"
    assert folder_of(plus("party", alias)) == "INBOX/Party"
    assert folder_of(box.address) == "INBOX"
    choose("none")
    assert folder_of(plus("shop")) == "INBOX"


@pytest.mark.parametrize("subject", ["Your order", "Grüße aus Köln ✓", "A very long subject with many words, " * 5 + "at last"],
                         ids=["short", "umlauts", "long"])
def test_plus_address_subject(peer, tagged, subject):
    """Mail to box+shop@ gets [shop] in front of its subject, if the user has chosen that. The rest stays as it was"""
    box, choose = tagged
    choose("subject")
    for to, expected in ((box.address.replace("@", "+shop@"), f"[shop] {subject}"), (box.address, subject)):
        msg = new_mail(f"p-{secrets.token_hex(4)}@peer.test", to, subject=subject, text="Schöne Grüße\n")
        assert peer.send(msg, to).code == 250
        found = box.wait(msg)
        step(f"mail to {to}: \"{found.msg['Subject']}\"")
        assert found.folder == "INBOX"
        assert found.msg.get_all("Subject") == [expected]
        assert found.msg.get_content().strip() == "Schöne Grüße"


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
