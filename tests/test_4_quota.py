"""How much space a mailbox and a domain may use"""
import os
import secrets
import time
from email import message_from_bytes, policy

import pytest

from conftest import add_domain, new_password, remove_domain
from helpers import WebLogin, messages, new_mail, step, wait_for

DOMAIN = "limits.test"
OUTSIDE = "paula@peer.test"
MB = 1024 ** 2


@pytest.fixture(scope="module", autouse=True)
def limits(api):
    """300 MB for the domain, at most 100 MB for one mailbox"""
    add_domain(api, DOMAIN, quota=300, maxquota=100, defquota=10)
    yield
    remove_domain(api, DOMAIN)


def big_mail(to, kb):
    """A mail that needs about this much space. The content is random, because mailcow compresses what it stores"""
    msg = new_mail(OUTSIDE, to, subject=f"{kb} kB")
    msg.add_attachment(os.urandom(int((kb - 1) * 1024 * 0.74)), maintype="application", subtype="octet-stream",
                       filename="photo.jpg")
    return msg


def save(box, kb, folder="INBOX"):
    """Saves a mail like a mail program does. Returns an empty text, or why it was refused"""
    with box.imap() as conn:
        ok, answer = conn.append(folder, None, None, big_mail(box.address, kb).as_bytes(policy=policy.SMTP))
    refused = "" if ok == "OK" else answer[0].decode()
    step(f"save {kb} kB in {folder} as {box.address}: {refused or 'ok'}")
    return refused


def usage(api, box):
    """What mailcow shows: (bytes, number of mails, percent)"""
    now = api.get(f"get/mailbox/{box.address}")
    step(f"{box.address}: {now['messages']} mails, {now['quota_used'] / 1024:.0f} kB, {now['percent_in_use']} %")
    return now["quota_used"], now["messages"], now["percent_in_use"]


def warnings(box, subject="Quota warning"):
    with box.imap() as conn:
        conn.select("INBOX", readonly=True)
        ids = conn.search(None, "SUBJECT", f'"{subject}"')[1][0].split()
        return [message_from_bytes(conn.fetch(i.decode(), "(BODY.PEEK[])")[1][0][1], policy=policy.default) for i in ids]


def percent(msg):
    """The number in mailcow's own text"""
    return next(word for word in msg.get_body(("plain",)).get_content().split() if word.rstrip("%.").isdigit()).rstrip("%.")


# --- counting ---

def test_space_is_counted(api, peer, new_mailbox):
    """After copying, moving, renaming and deleting, mailcow still knows how much space a mailbox uses

    Compared with the size of all mails that are really there."""
    box = new_mailbox("counted", DOMAIN, quota=10)
    with box.imap() as conn:
        for folder in ("One", "One/Two", "Three"):
            conn.create(folder)
        for folder in ("INBOX", "One", "One/Two", "Three", "Junk"):
            for kb in (20, 40, 60):
                assert conn.append(folder, None, None, big_mail(box.address, kb).as_bytes(policy=policy.SMTP))[0] == "OK"
        conn.select("One")
        conn.copy("1:2", "INBOX")
        conn._simple_command("MOVE", "1", "Trash")
        conn.store("1", "+FLAGS", r"(\Deleted)")
        conn.expunge()
        conn.select("INBOX")
        conn.delete("Three")
        conn.rename("One/Two", "Four")
        step("saved 15 mails, copied 2, moved 1 to the trash, deleted 1 and a folder with 3, renamed a folder")
    msg = new_mail(OUTSIDE, box.address)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)
    there = []
    with box.imap() as conn:
        for line in conn.list()[1]:
            folder = line.decode().rsplit(' "/" ', 1)[-1]
            if conn.select(folder, readonly=True)[1][0] != b"0":
                # mailcow stores line ends as one character
                there += [len(part[1].replace(b"\r\n", b"\n")) for part in conn.fetch("1:*", "(BODY.PEEK[])")[1]
                          if isinstance(part, tuple)]
        shown = conn.getquotaroot("INBOX")[1][1][0].decode()
    step(f"really there: {len(there)} mails, {sum(there) / 1024:.0f} kB")
    step(f"what mail programs see: {shown}")
    assert usage(api, box)[:2] == (sum(there), len(there))
    assert f"STORAGE {-(-sum(there) // 1024)} 10240" in shown  # rounded up


def test_new_mailbox_starts_empty(api, new_mailbox):
    """A new mailbox with the name of a deleted one starts empty, and the domain gets the space back"""
    def given():
        space = int(api.get(f"get/domain/{DOMAIN}")["quota_used_in_domain"]) // MB
        step(f"all mailboxes of the domain may use {space} MB")
        return space
    before = given()
    box = new_mailbox("again", DOMAIN, quota=100)
    assert not save(box, 900)
    assert usage(api, box)[1] == 1 and given() == before + 100
    api.post("delete/mailbox", [box.address], box.address)
    assert given() == before
    assert usage(api, new_mailbox("again", DOMAIN, quota=1))[:2] == (0, 0)


# --- warnings ---

def test_warnings(api, new_mailbox):
    """The user gets one warning at 80 % and one at 95 %, and no more"""
    box = new_mailbox("warned", DOMAIN, quota=1)
    for kb, expected in ((750, []), (90, ["80"]), (60, ["80"]), (80, ["80", "95"]), (10, ["80", "95"])):
        assert not save(box, kb)
        time.sleep(3)  # it takes less than a second
        usage(api, box)
        got = [percent(msg) for msg in warnings(box)]
        step(f"warnings so far: {', '.join(got) or 'none'}")
        assert got == expected


def test_own_warning_text(api, peer, new_mailbox):
    """The admin can write the warning, and the boss of the domain gets a copy"""
    def settings(sender="", subject="", text="", boss="", active=0):
        api.post("edit/quota_notification", {"items": ["none"], "attr": {"sender": sender, "subject": subject,
                                                                         "html_tmpl": text}}, "own text" if text else "as before")
        api.post("edit/quota_notification_bcc", {"items": ["none"], "attr": {"domain": DOMAIN, "bcc_rcpt": boss,
                                                                             "active": active}}, boss or "nobody")
    box = new_mailbox("informed", DOMAIN, quota=1)
    settings(f"it@{DOMAIN}", "Please tidy up", "<p>{{username}} is at {{percent}} percent</p>", "boss@peer.test", 1)
    try:
        assert not save(box, 850)
        msg = wait_for("the warning", lambda: warnings(box, "Please tidy up"), 20)[0]
        copy = peer.wait_for_mail("the copy for the boss",
                                  lambda m: m.to == ["boss@peer.test"] and box.address in m.msg["Subject"])
        for name, mail in (("user", msg), ("boss", copy.msg)):
            text = mail.get_body(("plain",)).get_content().strip()
            step(f"{name}: from {mail['From']}, \"{mail['Subject']}\", {text}")
            assert f"{box.address} is at 80 percent" in text
        assert msg["From"] == f"it@{DOMAIN}"
    finally:
        settings()


@pytest.mark.known_bug("If one mail takes a mailbox over its limit, the warning does not fit any more and is refused itself. The "
                       "user does not learn that the mailbox is full, and the next mails are sent back. mailcow wants to turn off "
                       "the limit for the warning, but quotation marks in the option (quota_notify.py) prevent that",
                       patch="warning-when-full")
def test_warning_when_full(api, peer, new_mailbox):
    """The user is also told when one mail fills the mailbox completely"""
    box = new_mailbox("filled", DOMAIN, quota=1)
    assert not save(box, 700)
    msg = big_mail(box.address, 370)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)  # the last mail may be a bit too large
    assert usage(api, box)[2] > 100
    assert percent(wait_for("a warning in the mailbox", lambda: warnings(box), 20)[0]) == "95"
    assert usage(api, box)[1] == 3, "the warning needs space too"


# --- full ---

def test_full_mailbox(api, peer, new_mailbox):
    """The owner of a full mailbox can still read, send and delete, and gets mail again after deleting something"""
    box = new_mailbox("full", DOMAIN, quota=1)
    assert not save(box, 500) and not save(box, 510)
    assert "OVERQUOTA" in save(box, 100)
    sent = new_mail(box.address, OUTSIDE)
    assert box.send(sent, OUTSIDE).code == 250
    peer.wait(sent)
    with box.imap() as conn:
        conn.select("INBOX")
        assert conn.fetch("1", "(BODY.PEEK[])")[0] == "OK"
        # mail programs move to the trash, or copy and then delete. That needs space, although the mailbox is full
        for how, answer in (("move", conn._simple_command("MOVE", "1", "Trash")), ("copy", conn.copy("1", "Trash"))):
            step(f"{how} a mail to the trash: {answer[0]}")
            assert answer[0] == "OK", answer[1]
        conn.store("1", "+FLAGS", r"(\Deleted)")
        conn.expunge()
        conn.select("Trash")
        conn.store("1:*", "+FLAGS", r"(\Deleted)")
        conn.expunge()
        step("empty the trash")
    assert usage(api, box)[2] < 10  # only the warning is left
    msg = big_mail(box.address, 300)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)


@pytest.mark.known_bug("A higher limit has no effect for up to five minutes, mail is sent back until then. Dovecot remembers "
                       "the old limit, and mailcow does not make it forget that", patch="mailbox-changes-at-once")
def test_higher_limit(api, peer, new_mailbox):
    """A full mailbox gets mail again as soon as the admin gives it more space"""
    box = new_mailbox("grown", DOMAIN, quota=1)
    assert not save(box, 990)
    assert "OVERQUOTA" in save(box, 300)
    api.post("edit/mailbox", {"items": [box.address], "attr": {"quota": 5}}, f"{box.address}: 5 MB")
    assert not save(box, 300)
    msg = big_mail(box.address, 300)
    assert peer.send(msg, box.address).code == 250
    box.wait(msg)


def test_unlimited_mailbox(api, new_mailbox):
    """A mailbox without a limit takes more than others may have, and gives no warnings"""
    box = new_mailbox("endless", DOMAIN, quota=0)
    for _ in range(3):
        assert not save(box, 4000)
    with box.imap() as conn:
        shown = conn.getquotaroot("INBOX")[1][1]
    step(f"what mail programs see: {shown[0].decode() if shown[0] else 'no limit'}")
    assert usage(api, box)[2] == "- "
    assert not warnings(box)


@pytest.mark.known_bug("In a shared folder the limit of the person who writes counts instead of the limit of its owner. With "
                       "a small mailbox of your own you cannot save anything in a large shared one, and colleagues with a "
                       "large mailbox can fill a small one beyond its limit. Dovecot takes the limit from the user who is "
                       "logged in")
def test_limit_of_a_shared_folder(api, new_mailbox):
    """In a shared folder the space of its owner counts, not that of the colleague who saves something there"""
    archive, helper = new_mailbox("archive", DOMAIN, quota=10), new_mailbox("helper", DOMAIN, quota=1)
    with archive.imap() as conn:
        conn.create("Shop")
        assert conn.setacl("Shop", helper.address, "lrwstipekxa")[0] == "OK"
        step(f"{archive.address} (10 MB) shares a folder with {helper.address} (1 MB)")
    refused = [save(helper, 700, f'"Shared/{archive.address}/Shop"') for _ in range(2)]
    assert usage(api, helper)[1] == 0, "it does not count for the colleague"
    assert usage(api, archive)[1] == refused.count("")
    assert refused == ["", ""]


# --- limits of a domain ---

def new_box(name, domain, quota):
    """What mailcow needs for a new mailbox"""
    password = new_password()
    return {"local_part": name, "domain": domain, "name": name, "password": password, "password2": password, "quota": quota,
            "active": 1}


def result(what, answer):
    """The name of mailcow's message. It can be a refusal, which is what these tests want to see"""
    msg = messages(answer.json())[-1]["msg"]
    step(f"{what}: {msg if isinstance(msg, str) else ', '.join(map(str, msg))}")
    return msg if isinstance(msg, str) else msg[0]


def test_limits_of_a_domain(api, extra_domain):
    """All mailboxes together cannot get more than the domain has, and its limits cannot go below what is in use"""
    name = extra_domain(f"small.{DOMAIN}", quota=100, maxquota=60, defquota=10)

    def add(who, quota):
        return result(f"add mailbox {who} with {quota} MB",
                      api.http.post(f"{api.base}add/mailbox", json=new_box(who, name, quota), timeout=60))

    def edit(kind, item, **changes):
        return result(f"{kind} {item}: {' '.join(changes)} {' '.join(map(str, changes.values()))} MB",
                      api.http.post(f"{api.base}edit/{kind}", json={"items": [item], "attr": changes}, timeout=60))
    assert add("a", 61) == "mailbox_quota_exceeded"
    assert add("a", 60) == "mailbox_added"
    assert add("b", 41) == "mailbox_quota_left_exceeded"
    assert add("b", 40) == "mailbox_added"
    assert add("c", 1) == "mailbox_quota_left_exceeded"
    assert edit("mailbox", f"b@{name}", quota=41) == "mailbox_quota_left_exceeded"
    assert edit("domain", name, quota=99) == "domain_quota_m_in_use"
    assert edit("domain", name, maxquota=59) == "max_quota_in_use"
    assert edit("domain", name, maxquota=101) == "mailbox_quota_exceeds_domain_quota"
    assert edit("mailbox", f"a@{name}", quota=50) == "mailbox_modified"
    assert add("c", 10) == "mailbox_added"


def test_limits_for_domain_admins(api, lab):
    """A domain admin cannot raise the limits of the domain, and may give unlimited space only if the admin allows it"""
    password, user = new_password(), "e2e-limits"
    api.post("add/domain-admin", {"username": user, "password": password, "password2": password, "domains": [DOMAIN],
                                  "active": 1}, f"{user} for {DOMAIN}")
    try:
        web = WebLogin(lab.web, user, password)

        def add(quota):
            return result(f"as domain admin: add a mailbox with {quota or 'unlimited'} MB",
                          web.post("add/mailbox", attr=new_box(f"try-{secrets.token_hex(3)}", DOMAIN, quota)))
        assert add(0) == "unlimited_quota_acl"
        assert add(101) == "mailbox_quota_exceeded"
        web.edit("domain", [DOMAIN], {"quota": 5000, "maxquota": 4000})
        now = api.get(f"get/domain/{DOMAIN}")
        step(f"limits of the domain: {now['max_quota_for_domain'] // MB} MB, {now['max_quota_for_mbox'] // MB} MB per mailbox")
        assert (now["max_quota_for_domain"], now["max_quota_for_mbox"]) == (300 * MB, 100 * MB)
        api.post("edit/da-acl", {"items": [user], "attr": {"da_acl": ["unlimited_quota"]}}, "may give unlimited space")
        web = WebLogin(lab.web, user, password)
        assert add(0) == "mailbox_added"
    finally:
        api.post("delete/domain-admin", [user], user)
