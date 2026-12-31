"""Searching in mail, and what an admin can set for the whole server: rules for the way of a mail, and filters for all mailboxes"""
import re
import secrets
from email import message_from_bytes, policy

import pytest

from helpers import MailServer, new_mail, on_mailcow, quiet, spam_verdict, step, wait_for

OUTSIDE = "paula@peer.test"
PLAIN = "someone@plain.test"  # its server has no TLS
# two header rules of mailcow, 14 points together: such mail is turned away at first (greylisting)
LIKE_SPAM = {"Thread_Topic": "Abc De !", "X_Mailing": "nur-1-click"}


def somebody():
    """A new sender. After greylisting, all mail between the same two addresses is turned away for five minutes and then let in"""
    return f"p-{secrets.token_hex(4)}@peer.test"
RUN = secrets.token_hex(3)  # part of names, because mailcow remembers senders, texts and results for a while


# --- search ---

def hits(box, folder, where, what):
    """The subjects of all mails in a folder that match the search"""
    with box.imap() as conn:
        assert conn.select(folder, readonly=True)[0] == "OK"
        conn.literal = what.encode()  # the way to send words with umlauts
        found = conn.uid("SEARCH", "CHARSET", "UTF-8", where)[1][0].split()
        return {message_from_bytes(conn.uid("FETCH", uid.decode(), "(BODY.PEEK[HEADER])")[1][0][1],
                                   policy=policy.default)["Subject"] for uid in found}


def test_search(peer, domain, new_mailbox):
    """The search finds words in the text, in the subject and in senders, also umlauts and mail that has just come in

    Every mail is searched for in a way that must find it and nothing else. Mail that was moved is only found in the new
    folder, and deleted mail not at all."""
    box = new_mailbox("searcher")
    sent = {"Offer": "We can deliver the bicycles in March.\n", "Greetings": "Schöne Grüße aus Köln, Dein Jürgen\n",
            "Lunch": "Shall we have pancakes tomorrow?\n", "Rechnung für Müller": "Total: 4711 Euro\n"}
    mails = {subject: new_mail(OUTSIDE, box.address, subject=subject, text=text) for subject, text in sent.items()}
    html = new_mail("quentin@peer.test", box.address, subject="Newsletter", text="Only in HTML\n")
    html.set_content("<html><body><p>Our <b>strawberries</b> are ripe</p></body></html>", subtype="html")
    mails["Newsletter"] = html
    with quiet():
        for msg in mails.values():
            assert peer.send(msg, box.address, sender=msg["From"]).code == 250
        for msg in mails.values():
            box.wait(msg)
    step(f"{len(mails)} mails have arrived")

    def search(where, what, *expected, folder="INBOX"):
        found = hits(box, folder, where, what)
        step(f"{folder}, {where} \"{what}\": {', '.join(sorted(found)) or 'nothing'}")
        assert found == set(expected), f"{where} {what}"
    search("BODY", "bicycles", "Offer")
    search("BODY", "BICYCLES", "Offer")
    search("TEXT", "pancakes", "Lunch")
    search("BODY", "Grüße", "Greetings")
    search("BODY", "jürgen", "Greetings")
    search("BODY", "strawberries", "Newsletter")
    search("BODY", "4711", "Rechnung für Müller")
    search("SUBJECT", "Müller", "Rechnung für Müller")
    search("FROM", "quentin", "Newsletter")
    search("BODY", "submarine")
    late = new_mail(OUTSIDE, box.address, subject="Late", text="The bicycles are blue\n")
    assert peer.send(late, box.address).code == 250
    with quiet():
        box.wait(late)
    search("BODY", "bicycles", "Offer", "Late")
    with box.imap() as conn:
        conn.create("Archive")
        conn.select("INBOX")
        for subject, action in (("Offer", "move"), ("Lunch", "delete")):
            uid = conn.uid("SEARCH", "SUBJECT", subject)[1][0].decode()
            if action == "move":
                assert conn.uid("MOVE", uid, "Archive")[0] == "OK"
            else:
                conn.uid("STORE", uid, "+FLAGS", "\\Deleted")
                conn.expunge()
    step("moved \"Offer\" to Archive, deleted \"Lunch\"")
    search("BODY", "bicycles", "Late")
    search("BODY", "bicycles", "Offer", folder="Archive")
    search("BODY", "pancakes")


# --- the way of a mail ---

@pytest.fixture
def rule(api):
    """Adds a rule of the admin for one test: rule(kind, values). Gives a function that changes it"""
    made = []

    def remove(kind, key, value):
        old = [str(x["id"]) for x in api.get(f"get/{kind}/all") or [] if x[key] == value]
        if old:
            api.post(f"delete/{kind}", old, value)

    def add(kind, key, **values):
        value = values[key]
        remove(kind, key, value)  # left over from an interrupted run
        api.post(f"add/{kind}", values, f"{value} -> {next(v for k, v in values.items() if k not in (key, 'active'))}")
        number = next(str(x["id"]) for x in api.get(f"get/{kind}/all") if x[key] == value)
        made.append((kind, key, value))
        return lambda **changes: api.post(f"edit/{kind}", {"items": [number], "attr": changes},
                                          f"{value}: {', '.join(f'{k} {v}' for k, v in changes.items())}")
    yield add
    for each in made:
        remove(*each)


def test_recipient_map(domain, peer, alice, bob, rule):
    """A recipient map sends mail to another address than the one it was written to

    For a colleague who has left, for somebody outside with a new address, and for a whole domain outside. After it was
    turned off, everything goes the normal way again."""
    left, moved = f"left-{RUN}@{domain}", f"moved-{RUN}@peer.test"
    assert peer.send(new_mail(OUTSIDE, left), left).code == 550
    colleague = rule("recipient_map", "recipient_map_old", recipient_map_old=left, recipient_map_new=bob.address, active="1")
    msg = new_mail(OUTSIDE, left)
    assert peer.send(msg, left).code == 250
    bob.wait(msg)

    def arrives_for(to):
        msg = new_mail(alice.address, to)
        assert alice.send(msg, to).code == 250
        return peer.wait(msg).to
    assert arrives_for(moved) == [moved]
    partner = rule("recipient_map", "recipient_map_old", recipient_map_old=moved, recipient_map_new="new@peer.test", active="1")
    assert arrives_for(moved) == ["new@peer.test"]
    rule("recipient_map", "recipient_map_old", recipient_map_old="@plain.test", recipient_map_new="@peer.test", active="1")
    assert arrives_for(PLAIN) == ["someone@peer.test"]
    colleague(active="0")
    partner(active="0")
    assert peer.send(new_mail(OUTSIDE, left), left).code == 550
    assert arrives_for(moved) == [moved]


def waiting(api, to):
    return [m for m in api.get("get/mailq/all") if to in str(m["recipients"])]


@pytest.fixture
def empty_queue(api):
    """Nothing waits for the test recipients, before and after"""
    def clean():
        old = [m["queue_id"] for to in (PLAIN, "strict@peer.test") for m in waiting(api, to)]
        if old:
            api.post("delete/mailq", old, "left over")
    clean()
    yield
    clean()


def test_tls_rule(api, lab, peer, alice, rule, empty_queue):
    """A TLS rule for one destination counts for everybody who sends there

    With "encrypt" nothing goes to a server without TLS, with "secure" nothing to a server whose certificate cannot be checked.
    The mail waits until the admin has changed the rule. With "none" a server that offers TLS gets the mail without it."""
    def held_back(to):
        entry = wait_for("the mail waits", lambda: next((m for m in waiting(api, to) if m["queue_name"] == "deferred"), None), 60)
        step(f"reason: {' '.join(entry['recipients'])[:200]}")

    def send_again():
        api.post("edit/mailq", {"items": ["mailqitems-all"], "attr": {"action": "flush"}}, "try again")
    with MailServer(lab.stranger, name="mx.plain.test") as plain:
        change = rule("tls-policy-map", "dest", dest="plain.test", policy="encrypt", active="1")
        msg = new_mail(alice.address, PLAIN)
        assert alice.send(msg, PLAIN).code == 250
        held_back(PLAIN)
        assert not plain.find(msg["Message-ID"])
        change(active="0")
        send_again()
        assert not plain.wait(msg).tls
    to = "strict@peer.test"
    change = rule("tls-policy-map", "dest", dest="peer.test", policy="secure", active="1")
    msg = new_mail(alice.address, to)
    assert alice.send(msg, to).code == 250
    held_back(to)
    assert not peer.find(msg["Message-ID"])
    change(policy="encrypt")
    send_again()
    assert peer.wait(msg).tls
    change(policy="none")
    msg = new_mail(alice.address, to)
    assert alice.send(msg, to).code == 250
    assert not peer.wait(msg).tls


def test_forwarding_host(api, lab, peer, domain, alice):
    """Mail that another server forwards is accepted, although that server may not send for the original sender

    Spam is still sorted out if the admin wants that, and other servers cannot use the exception."""
    host = lab.attacker  # the other address of the client has a bad reputation, because so many tests send forged mail from it

    def forward(source=host, **headers):
        """Where the mail ends up"""
        msg = new_mail(somebody(), alice.address, subject="Forwarded", text=f"Number {secrets.token_hex(8)}\n", **headers)
        if peer.send(msg, alice.address, sign=False, source=source, helo="stranger.test").code != 250:
            return "refused"
        with quiet():
            found = alice.wait(msg).folder
        spam_verdict(api, msg)
        step(f"folder {found}")
        return found

    def set_host(spam_filter):
        api.post("add/fwdhost", {"hostname": host, "filter_spam": spam_filter},
                 f"{host}, {'with' if spam_filter else 'without'} spam filter")

    def remove():
        if any(h["host"] == host for h in api.get("get/fwdhost/all") or []):
            api.post("delete/fwdhost", [host], host)
    remove()
    assert forward() == "refused", "the mail would not even need the exception"
    try:
        set_host(1)
        assert forward() == "INBOX"
        assert forward(**LIKE_SPAM) != "INBOX"
        assert forward(source=lab.stranger) == "refused"
        set_host(0)
        assert forward(**LIKE_SPAM) == "INBOX"
    finally:
        remove()
    assert forward() == "refused"


# --- filters for all mailboxes ---

def test_filters_for_everybody(api, domain, extra_domain, peer, new_mailbox):
    """The admin's filters work for every mailbox, one before and one after the users' own filters

    A filter with a mistake is refused, and the old one stays."""
    before = api.get("get/global_filters/all")
    boxes = [new_mailbox("filtered"), new_mailbox("filtered", extra_domain("second.test"))]
    api.post("add/filter", {"username": boxes[0].address, "script_desc": "own", "filter_type": "prefilter", "active": 1,
                            "script_data": 'require ["fileinto", "mailbox"];\nif header :contains "Subject" "Own" '
                                           '{ fileinto :create "Own"; stop; }'}, f"for {boxes[0].address}")

    def dovecot_is_back():
        try:
            return all(box.can_log_in() for box in boxes)
        except OSError:
            return False

    def save(kind, script):
        """This restarts Dovecot"""
        api.post("add/global-filter", {"filter_type": kind, "script_data": script}, kind)
        with quiet():
            wait_for("mail programs can log in again", dovecot_is_back, 60)

    def folder(box, subject, **headers):
        msg = new_mail(OUTSIDE, box.address, subject=subject, **headers)
        with quiet():
            assert peer.send(msg, box.address).code == 250
            found = box.wait(msg).folder
        step(f"\"{subject}\"{' to everybody' if headers else ''} for {box.address}: folder {found}")
        return found
    try:
        save("prefilter", 'require ["fileinto", "mailbox"];\n'
                          'if header :contains "X-E2E" "everybody" { fileinto :create "Everybody"; stop; }\n')
        assert [folder(box, "Own news", X_E2E="everybody") for box in boxes] == ["Everybody", "Everybody"]
        assert [folder(box, "Own things") for box in boxes] == ["Own", "INBOX"]
        answer = api.http.post(f"{api.base}add/global-filter", timeout=60,
                               json={"filter_type": "prefilter", "script_data": 'if header :contains "X" { nonsense'}).json()
        step(f"a filter with a mistake: {[(m['type'], m['msg']) for m in (answer if isinstance(answer, list) else [answer])]}")
        assert "success" not in str(answer)
        assert folder(boxes[1], "Own news", X_E2E="everybody") == "Everybody"
        save("postfilter", before["postfilter"].rstrip() + '\nif header :contains "Subject" "Own" '
                                                           '{ fileinto :create "Late"; stop; }\n')
        assert [folder(box, "Own things") for box in boxes] == ["Own", "Late"]
    finally:
        for kind in ("prefilter", "postfilter"):
            save(kind, before[kind])


# one more line for each list of the spam filter
LINES = {"global_smtp_from_blacklist.map": f"/^banned-{RUN}@peer\\.test$/i",
         "global_mime_from_blacklist.map": f"/^nasty-{RUN}@peer\\.test$/i",
         "global_rcpt_blacklist.map": f"/^closed-{RUN}@cow\\.test$/i",
         "global_smtp_from_whitelist.map": f"/^friend-{RUN}@peer\\.test$/i",
         "bad_words.map": f"/zebracoin{RUN}/i", "fishy_tlds.map": "/^peer\\.test$/i"}


@pytest.fixture(scope="module")
def lists(api, lab, peer, alice):
    """The lists of the spam filter for the whole server, with one more line in each"""
    where, names = "data/conf/rspamd/custom", " ".join(LINES)
    on_mailcow(lab, f"cd {where}; [ -e /root/e2e-maps ] || {{ mkdir /root/e2e-maps; cp -p {names} /root/e2e-maps; }}")
    try:
        for name, line in LINES.items():
            api.post("edit/rspamd-map", {"items": [name], "attr": {
                "rspamd_map_data": on_mailcow(lab, f"cat /root/e2e-maps/{name}") + "\n" + line}}, name)

        yield
    finally:
        on_mailcow(lab, f"cd {where}; for f in {names}; do cat /root/e2e-maps/$f > $f; done; rm -r /root/e2e-maps")
        step("the lists are as before")


def soon(what, func):
    """The spam filter looks for changes every 30 seconds, for each list on its own"""
    return wait_for(what, func, 120, pause=5)


def test_blocked_for_everybody(domain, peer, alice, bob, new_mailbox, lists):
    """Senders and recipients that the admin has blocked for the whole server are refused, all others are not

    A sender is recognized in the envelope as well as in the line "From" that people see."""
    closed = new_mailbox(f"closed-{RUN}")

    def refused(sender, box, envelope=None):
        return peer.send(new_mail(sender, box.address), box.address, sender=envelope).code >= 500
    for box in (alice, bob):
        soon("the blocked envelope is refused", lambda: refused(f"banned-{RUN}@peer.test", box))
        soon("the blocked \"From\" is refused", lambda: refused(f"nasty-{RUN}@peer.test", box, somebody()))
    soon("the blocked recipient is refused", lambda: refused(somebody(), closed))
    msg = new_mail(somebody(), bob.address)
    assert peer.send(msg, bob.address).code == 250
    assert bob.wait(msg).folder == "INBOX"


def test_allowed_for_everybody(peer, alice, lists):
    """Mail from a sender that the admin has allowed for the whole server arrives although it looks like spam"""
    def send(sender):
        msg = new_mail(sender, alice.address, text=f"Offer {secrets.token_hex(8)}\n", **LIKE_SPAM)
        return peer.send(msg, alice.address).code == 250 and msg
    msg = soon("mail from the allowed sender is accepted", lambda: send(f"friend-{RUN}@peer.test"))
    assert alice.wait(msg).folder == "INBOX"
    assert not send(f"stranger-{RUN}@peer.test")


def test_bad_words(api, peer, alice, lists):
    """A bad word in a mail from a suspicious domain is enough to turn it away at first, both from the admin's lists"""
    def send(text):
        msg = new_mail(somebody(), alice.address, subject="Zebra", text=f"{text} {secrets.token_hex(8)}\n")
        return msg, peer.send(msg, alice.address).code
    soon("the bad word is noticed", lambda: "BAD_WORD_BAD_TLD" in spam_verdict(api, send(f"Buy Zebracoin{RUN} now")[0]))
    assert send(f"Buy Zebracoin{RUN} now")[1] >= 400
    msg, code = send("Buy a zebra now")
    assert code == 250
    assert alice.wait(msg).folder == "INBOX"
