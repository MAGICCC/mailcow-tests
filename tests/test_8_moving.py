"""Mailboxes that move, get a new name or are shared"""
import os
import re
import secrets
from datetime import datetime, timezone
from email import policy
from types import SimpleNamespace

import pytest

from conftest import add_domain, new_password, remove_domain
from helpers import (Mailbox, WebLogin, dav, in_quarantine, keep_refused_mail, new_mail, step, virus_mail, wait_for,
                     wait_for_webmail)
from oldserver import OldServer

DOMAIN = "moving.test"


@pytest.fixture(scope="module")
def moving(api, lab, new_mailbox):
    """A domain that the webmail knows, and somebody who works with the others"""
    remove_all(api)
    add_domain(api, DOMAIN, restart_sogo=1)
    colleague = new_mailbox("colleague", DOMAIN)
    wait_for_webmail(lab, colleague)
    yield SimpleNamespace(colleague=colleague)
    remove_all(api)


def remove_all(api):
    for kind, mine in (("syncjob", lambda x: x["user2"].endswith(DOMAIN)), ("syncjob_source", lambda x: "e2e" in x["name"])):
        items = [x["id"] for x in api.get(f"get/{'syncjobs/all/no_log' if kind == 'syncjob' else kind + '/all'}") or []
                 if mine(x)]
        if items:
            api.post(f"delete/{kind}", items, "of these tests")
    remove_domain(api, DOMAIN)


def store(conn, folder, msg, flags="", date=None):
    """Puts a mail into a folder"""
    conn.create(f'"{folder}"')
    ok, answer = conn.append(f'"{folder}"', flags, date, msg.as_bytes(policy=policy.SMTP))
    assert ok == "OK", answer
    details = [folder, flags, f"{date:%d.%m.%Y}" if date else ""]
    step(f"put \"{msg['Subject']}\" into {', '.join(d for d in details if d)}")


def contents(box):
    """All mails of a mailbox: (folder, subject) -> flags and date of arrival"""
    found = {}
    with box.imap() as conn:
        for line in conn.list()[1]:
            folder = line.decode().rsplit(' "/" ', 1)[-1].strip('"')
            if conn.select(f'"{folder}"', readonly=True)[0] != "OK":
                continue
            for number in conn.search(None, "ALL")[1][0].split():
                head, raw = conn.fetch(number.decode(), "(FLAGS INTERNALDATE BODY.PEEK[HEADER.FIELDS (SUBJECT)])")[1][0]
                key = folder, raw.decode().partition(":")[2].strip()
                assert key not in found, f"{key} is there twice"
                found[key] = SimpleNamespace(flags=set(re.findall(r"\\(\w+)", head.decode())) - {"Recent"},
                                             year=int(re.search(r'INTERNALDATE "\s?\d+-\w+-(\d+)', head.decode())[1]))
    step(f"{box.address}: " + ("; ".join(f"{folder}: {subject}" for folder, subject in sorted(found)) or "empty"))
    return found


# --- import from another server ---

@pytest.fixture(scope="module")
def imports(api, lab, moving, new_mailbox):
    """Five sync jobs: a good one, one with a wrong password, one that insists on a valid certificate, one that wants to
    connect to mailcow's own containers, and one with more mail than its new mailbox can take"""
    with OldServer(lab.client, lab.home / "peer", new_password()) as old:
        with old.login("mia") as conn:
            store(conn, "INBOX", new_mail("a@peer.test", "mia@peer.test", "Contract"), "\\Seen \\Flagged",
                  datetime(2019, 5, 17, tzinfo=timezone.utc))
            store(conn, "INBOX", new_mail("a@peer.test", "mia@peer.test", "Newsletter"))
            store(conn, "Gesendete Objekte", new_mail("mia@peer.test", "a@peer.test", "Re: Contract"), "\\Seen")
            store(conn, "Projects.2024", new_mail("a@peer.test", "mia@peer.test", "Plan"), "\\Answered")
        with old.login("mel") as conn:
            for number in range(3):
                msg = new_mail("a@peer.test", "mel@peer.test", f"Photo {number + 1}")
                msg.add_attachment(os.urandom(400 * 1024), maintype="image", subtype="jpeg", filename="photo.jpg")
                store(conn, "INBOX", msg)
        found = SimpleNamespace(old=old, jobs={}, boxes={})
        for name, password, host, port, strict in (("mia", old.password, lab.client, old.port, 0),
                                                   ("max", "wrong password", lab.client, old.port, 0),
                                                   ("moe", old.password, lab.client, old.port, 1),
                                                   ("mob", old.password, "dovecot-mailcow", 993, 0),
                                                   ("mel", old.password, lab.client, old.port, 0)):
            api.post("add/syncjob_source", {"name": f"e2e {name}", "host": host, "port": port, "enc": "SSL",
                                            "verify_cert": strict, "auth_type": "PLAIN", "scope": "all", "active": 1},
                     f"{host}:{port}" + (", only with a valid certificate" if strict else ""))
            source = next(s["id"] for s in api.get("get/syncjob_source/all") if s["name"] == f"e2e {name}")
            found.boxes[name] = new_mailbox(name, DOMAIN, quota=1 if name == "mel" else 100)
            api.post("add/syncjob", {"username": found.boxes[name].address, "source_id": source, "user1": name, "active": 1,
                                     "password1": password, "mins_interval": 60, "automap": 1, "subscribeall": 1},
                     f"{name} -> {found.boxes[name].address}")
        found.jobs = wait_for_jobs(api, lambda job: job["last_run"])
        yield found


def wait_for_jobs(api, done):
    """mailcow looks for work every minute. Returns the jobs by the name of the old mailbox"""
    def finished():
        jobs = {job["user1"]: job for job in api.get("get/syncjobs/all/no_log") if job["user2"].endswith(DOMAIN)}
        return jobs if jobs and all(done(job) and not job["is_running"] for job in jobs.values()) else None
    jobs = wait_for("all sync jobs have run", finished, 200, pause=2)
    for name, job in jobs.items():
        step(f"sync job of {name}: {'success' if job['success'] else 'failed'}, {job['exit_status']}")
    return jobs


def test_import(api, imports):
    """A sync job brings all folders, flags and dates from another server"""
    assert imports.jobs["mia"]["success"]
    found = contents(imports.boxes["mia"])
    # the other server separates folders with a dot and calls its sent folder "Gesendete Objekte"
    assert set(found) == {("INBOX", "Contract"), ("INBOX", "Newsletter"), ("Sent", "Re: Contract"),
                          ("Projects/2024", "Plan")}
    contract = found["INBOX", "Contract"]
    assert contract.flags == {"Seen", "Flagged"} and contract.year == 2019
    assert found["INBOX", "Newsletter"].flags == set() and found["Projects/2024", "Plan"].flags == {"Answered"}


def test_import_again(api, imports):
    """The next run of a sync job brings only what is new"""
    with imports.old.login("mia") as conn:
        store(conn, "INBOX", new_mail("a@peer.test", "mia@peer.test", "One more"))
    before = imports.jobs["mia"]["last_run"]
    api.post("edit/syncjob/run_next", {"items": [str(imports.jobs["mia"]["id"])], "attr": {}}, "as soon as possible")
    wait_for_jobs(api, lambda job: job["last_run"] and (job["user1"] != "mia" or job["last_run"] != before))
    # contents() complains about a mail that is there twice
    assert len(contents(imports.boxes["mia"])) == 5


def test_import_refused(api, imports):
    """A sync job fails and says why: wrong password, invalid certificate or an address inside of mailcow"""
    logs = {job["user1"]: job["log"] for job in api.get("get/syncjobs/all") if job["user2"].endswith(DOMAIN)}
    for name, reason in (("max", "authentication fail"), ("moe", "certificate verify failed"),
                         ("mob", "address of mailcow itself")):
        found = next((line.strip() for line in str(logs[name]).split("\n") if reason in line.lower()), None)
        step(f"log of {name}: {found}")
        assert not imports.jobs[name]["success"] and found
        assert not contents(imports.boxes[name])


def test_import_too_large(imports):
    """A sync job brings what fits, and says that the mailbox is full"""
    job = imports.jobs["mel"]
    assert len(contents(imports.boxes["mel"])) >= 1
    assert not job["success"] and "OVERQUOTA" in job["exit_status"]


# --- a new name ---

@pytest.fixture(scope="module")
def renamed(api, lab, moving, new_mailbox, peer):
    """A mailbox with everything that belongs to it, after it got a new name"""
    # another one each time, because mailcow keeps blocked senders of the old name, see test_rename_keeps_blocked_senders
    maiden = f"maiden-{secrets.token_hex(2)}"
    box, colleague = new_mailbox(maiden, DOMAIN), moving.colleague
    with box.imap() as conn:
        store(conn, "INBOX", new_mail("a@peer.test", box.address, "Wedding"), "\\Seen \\Flagged")
        store(conn, "Family/Photos", new_mail("a@peer.test", box.address, "Beach"))
        store(conn, "Together", new_mail("a@peer.test", box.address, "Shared notes"))
        assert conn.setacl("Together", colleague.address, "lrs")[0] == "OK"
    api.post("add/alias", {"address": f"maria@{DOMAIN}", "goto": box.address, "active": 1}, "for one mailbox")
    api.post("add/alias", {"address": f"team@{DOMAIN}", "goto": f"{box.address},{colleague.address}", "active": 1},
             "for two mailboxes")
    api.post("add/filter", {"username": box.address, "script_desc": "photos", "filter_type": "prefilter", "active": 1,
                            "script_data": 'require "fileinto"; if header :contains "Subject" "photo" '
                                           '{ fileinto "Family/Photos"; stop; }'}, "photos into their folder")
    app = new_password()
    api.post("add/app-passwd", {"username": box.address, "app_name": "Phone", "app_passwd": app, "app_passwd2": app,
                                "protocols": ["imap_access"], "active": 1}, "Phone")
    api.post("add/mailbox-policy", {"username": box.address, "object_list": "bl", "object_from": "pest@peer.test"},
             "block pest@peer.test")
    api.post("add/time_limited_alias", {"username": box.address, "domain": DOMAIN, "description": "Shop", "validity": 1},
             "temporary address")
    api.post("edit/rl-mbox", {"items": [box.address], "attr": {"rl_value": 50, "rl_frame": "h"}}, "50 mails per hour")
    keep_refused_mail(api)
    assert peer.send(virus_mail("a@peer.test", box.address), box.address).code >= 500
    in_quarantine(api, box)
    r = dav(lab, box, "Calendar/personal/e2e.ics", "PUT", headers={"Content-Type": "text/calendar"}, data="\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//mailcow-tests//EN", "BEGIN:VEVENT", "UID:e2e", "DTSTAMP:20270101T080000Z",
        "DTSTART:20270104T090000Z", "DTEND:20270104T100000Z", "SUMMARY:Honeymoon", "END:VEVENT", "END:VCALENDAR", ""]))
    assert r.status_code == 201
    before = contents(box)
    api.post("edit/rename-mbox", {"items": [box.address], "attr": {
        "domain": DOMAIN, "old_local_part": maiden, "new_local_part": "married", "create_alias": 1}}, f"{maiden} -> married")
    return SimpleNamespace(box=Mailbox(lab.mail, f"married@{DOMAIN}", box.password), old=box.address, before=before,
                           phone=Mailbox(lab.mail, f"married@{DOMAIN}", app))


def test_rename_keeps_mail(api, renamed):
    """After a mailbox got a new name, its password, folders, mails and flags are the same"""
    now = contents(renamed.box)
    assert set(now) == set(renamed.before)
    assert now["INBOX", "Wedding"].flags == {"Seen", "Flagged"}
    assert not api.get(f"get/mailbox/{renamed.old}")


def test_rename_keeps_settings(renamed, peer, moving):
    """After a mailbox got a new name, its filter, app password and shared folder still work"""
    msg = new_mail("paul@peer.test", renamed.box.address, "A photo for you")
    assert peer.send(msg, renamed.box.address).code == 250
    assert renamed.box.wait(msg).folder == "Family/Photos"
    assert renamed.phone.can_log_in()
    assert moving.colleague.search("SUBJECT", '"Shared notes"').folder == f"Shared/{renamed.box.address}/Together"


def test_rename_keeps_addresses(renamed, peer):
    """After a mailbox got a new name, mail to its old address and to its alias still arrives"""
    for address in (renamed.old, f"maria@{DOMAIN}"):
        msg = new_mail("paul@peer.test", address, "To an old address")
        assert peer.send(msg, address).code == 250
        renamed.box.wait(msg)


@pytest.mark.known_bug("If an alias has several recipients, it keeps the old address. Mail to the alias no longer reaches the "
                       "mailbox, unless the old address was kept as an alias", patch="rename-mailbox")
def test_rename_keeps_alias_for_several(api, renamed, moving):
    """After a mailbox got a new name, it is still in an alias with several recipients"""
    goto = next(a["goto"] for a in api.get("get/alias/all") if a["address"] == f"team@{DOMAIN}")
    step(f"recipients of the alias team: {goto}")
    assert set(goto.split(",")) == {renamed.box.address, moving.colleague.address}


@pytest.mark.known_bug("Some settings stay with the old address: spam settings with the block and allow lists, temporary "
                       "addresses, mail in quarantine and the limit for sending", patch="rename-mailbox")
def test_rename_keeps_everything_else(api, renamed):
    """After a mailbox got a new name, blocked senders, temporary addresses, quarantine and sending limit are the same"""
    address = renamed.box.address
    found = {"blocked senders": [p["value"] for p in api.get(f"get/policy_bl_mailbox/{address}") or []],
             "temporary addresses": [a["description"] for a in api.get(f"get/time_limited_aliases/{address}") or []],
             "quarantine": [q["subject"] for q in api.get("get/quarantine/all") or [] if q["rcpt"] == address],
             "sending limit": api.get(f"get/rl-mbox/{address}")}
    for what, items in found.items():
        step(f"{what}: {items or 'lost'}")
    assert all(found.values())


@pytest.mark.known_bug("SOGo writes the text (null) into the settings of users who have never saved any (sogo-tool rename-user). "
                       "It cannot read that later and answers every request with an error", patch="rename-mailbox")
def test_rename_keeps_calendar(lab, renamed):
    """After a mailbox got a new name, its calendar and the webmail still work"""
    r = dav(lab, renamed.box, "Calendar/personal/e2e.ics", "GET")
    step(f"event in the calendar: HTTP {r.status_code}, {'found' if 'Honeymoon' in r.text else 'not found'}")
    web = WebLogin(lab.web, renamed.box.address, renamed.box.password, page="/")
    assert "Honeymoon" in r.text
    assert web.end.ok


# --- shared ---

def folders(box):
    with box.imap() as conn:
        return {line.decode().rsplit(' "/" ', 1)[-1].strip('"') for line in conn.list()[1]}


def test_shared_folder(moving, new_mailbox):
    """A user shares one folder with a colleague, who can read it but not change it"""
    owner, colleague, stranger = new_mailbox("owner", DOMAIN), moving.colleague, new_mailbox("stranger", DOMAIN)
    shared = f"Shared/{owner.address}/Recipes"
    msg = new_mail("a@peer.test", owner.address, "Pancakes")
    with owner.imap() as conn:
        store(conn, "Recipes", msg)
        store(conn, "Secrets", new_mail("a@peer.test", owner.address, "Diary"))
        assert conn.setacl("Recipes", colleague.address, "lrs")[0] == "OK"
        step(f"folder Recipes is shared with {colleague.address}")
        assert {f for f in folders(colleague) if owner.address in f and not f.endswith(owner.address)} == {shared}
        assert not {f for f in folders(stranger) if owner.address in f}
        assert colleague.find(msg["Message-ID"]).folder == shared
        with colleague.imap() as guest:
            guest.select(f'"{shared}"')
            guest.store("1", "+FLAGS", r"(\Deleted)")
            guest.expunge()
            guest.append(f'"{shared}"', None, None, msg.as_bytes(policy=policy.SMTP))
        with owner.imap() as again:
            mails = int(again.select("Recipes")[1][0])
            step(f"the colleague has tried to delete the mail and to add another one, mails in the folder: {mails}")
            assert mails == 1 and again.search(None, "UNDELETED")[1][0]
        assert conn.deleteacl("Recipes", colleague.address)[0] == "OK"
        step("no longer shared")
    assert colleague.find(msg["Message-ID"]) is None


def refused(box, sender, peer):
    """Tries to send as somebody else"""
    msg = new_mail(sender, "paula@peer.test", "On behalf")
    reply = box.send(msg, "paula@peer.test", sender=sender)
    if reply.code == 250:
        assert peer.wait(msg).msg["From"] == sender
    return reply.code != 250


def test_send_as(api, moving, new_mailbox, peer):
    """A user can send as another address only after an admin has allowed it"""
    boss, assistant = new_mailbox("boss", DOMAIN), new_mailbox("assistant", DOMAIN)
    assert refused(assistant, boss.address, peer)
    api.post("edit/mailbox", {"items": [assistant.address], "attr": {"sender_acl": [boss.address]}},
             f"{assistant.address} may send as {boss.address}")
    assert not refused(assistant, boss.address, peer)
    assert refused(boss, assistant.address, peer), "the permission works in both directions"


def test_mailbox_group(api, moving, new_mailbox, peer):
    """The members of a group get its mail, send with its address and work in its shared mailbox, others do not"""
    ann, ben, archive = (new_mailbox(name, DOMAIN) for name in ("ann", "ben", "archive"))
    address, shared = f"sales@{DOMAIN}", f"Shared/{archive.address}/Offers"
    with archive.imap() as conn:
        store(conn, "Offers", new_mail("a@peer.test", archive.address, "Old offer"))
    api.post("add/mailbox-group", {"domain": DOMAIN, "name": "Sales", "local_part": "sales", "sender_allowed": 1, "active": 1,
                                   "members": [ann.address, ben.address],
                                   "imap_grants": [{"owner": archive.address, "rights": "write", "subscribe": 1}]},
             "Sales with ann and ben, for the mailbox archive")
    group = next(g["id"] for g in api.get("get/mailbox-group/all") if g["domain"] == DOMAIN)

    def mail_to_group():
        msg = new_mail("paul@peer.test", address, "A question")
        assert peer.send(msg, address).code == 250
        return msg

    msg = mail_to_group()
    ann.wait(msg), ben.wait(msg)
    assert not refused(ann, address, peer) and refused(moving.colleague, address, peer)
    wait_for("ann sees the shared mailbox", lambda: shared in folders(ann), 60)
    assert not {f for f in folders(moving.colleague) if archive.address in f}
    with ann.imap() as conn:
        store(conn, shared, new_mail(ann.address, address, "New offer"))
    assert archive.search("SUBJECT", '"New offer"').folder == "Offers"
    api.post("edit/mailbox-group", {"items": [str(group)], "attr": {"remove_members": [ben.address]}}, "ben leaves the group")
    msg = mail_to_group()
    ann.wait(msg)
    ben.never_gets(msg, seconds=1)
    assert refused(ben, address, peer)
    wait_for("ben no longer sees the shared mailbox", lambda: shared not in folders(ben), 60)
