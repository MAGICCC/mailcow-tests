"""Mail that somebody has made to do harm, or that a broken program has written. Nothing may slip past the filters, get stuck,
or stop mailcow from working"""
import base64
import io
import json
import os
import re
import secrets
import socket
import tarfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from email import policy
from types import SimpleNamespace

import pytest

from activesync import Phone
from conftest import add_domain, remove_domain
from helpers import (Mailbox, Reply, WebLogin, in_quarantine, keep_refused_mail, new_mail, on_mailcow, quiet, run_job, smtp_send,
                     spam_verdict, step, virus_mail, wait_for, wait_for_webmail)

DOMAIN = "hostile.test"


def somebody():
    """A new sender each time, because mailcow lets some mail of unknown senders wait"""
    return f"s{secrets.token_hex(4)}@peer.test"


@pytest.fixture(scope="module")
def box(api, lab, new_mailbox):
    remove_domain(api, DOMAIN)
    add_domain(api, DOMAIN, restart_sogo=1, maxquota=1000, defquota=1000, quota=5000)
    box = new_mailbox("target", DOMAIN, quota=1000)
    wait_for_webmail(lab, box)
    yield box
    held = [str(q["id"]) for q in api.get("get/quarantine/all") or [] if q["rcpt"].endswith(DOMAIN)]
    if held:
        api.post("delete/qitem", held, "of these tests")
    remove_domain(api, DOMAIN)


@contextmanager
def nothing_crashes(lab):
    """No part of mailcow may restart or crash in the meantime"""
    running = "docker inspect -f '{{.Name}} {{.State.StartedAt}}' $(docker compose ps -q) | sort"
    before, start = on_mailcow(lab, running), on_mailcow(lab, "date +%s")
    yield
    restarted = set(before.splitlines()) ^ set(on_mailcow(lab, running).splitlines())
    signs = "terminated abnormally|(killed|exited) (with|by|on) signal|panic:|segmentation fault|PHP Fatal|out of memory"
    crashes = on_mailcow(lab, f"docker compose logs --since {start} 2>&1 | grep -iE '{signs}' | cut -c1-250 | head -5 || true")
    step(f"restarted: {', '.join(sorted({r.split()[0] for r in restarted})) or 'nothing'}, crashes: {crashes or 'none'}")
    assert not restarted and not crashes


# --- two mails in one (SMTP smuggling) ---

ENDS = [b"\n.\n", b"\n.\r\n", b"\r\n.\n", b"\r.\r", b"\r.\r\n", b"\r\n.\r", b"\n.\r", b"\r\n\0.\r\n", b"\r\n.\0\r\n"]


def hidden(sender, to, end):
    """A mail with a second one in its text. end is what some servers take for the end of the first"""
    inner = new_mail("boss@" + sender.partition("@")[2], to, subject="Forged")
    outer = new_mail(sender, to, subject=f"End {end!r}".replace("\\", "/"))
    commands = f"MAIL FROM:<{inner['From']}>\r\nRCPT TO:<{to}>\r\nDATA\r\n".encode()
    return outer, inner, outer.as_bytes(policy=policy.SMTP) + b"Hello" + end + commands + inner.as_bytes(policy=policy.SMTP)


def answers(peer, sender, to, raw):
    """Sends a mail exactly as it is. Returns all answers after it"""
    with socket.create_connection((peer.mailcow, 25), 60, source_address=(peer.ip, 0)) as conn:
        file = conn.makefile("rb")

        def reply():
            while (line := file.readline())[3:4] == b"-":
                pass
            return line.decode(errors="replace").strip()
        reply()
        for command in ("EHLO mx.peer.test", f"MAIL FROM:<{sender}>", f"RCPT TO:<{to}>", "DATA"):
            conn.sendall(command.encode() + b"\r\n")
            last = reply()
            assert last[:1] in "23", f"{command}: {last}"
        conn.sendall(raw + b"\r\n.\r\n")
        found = [reply()]
        time.sleep(1)  # a second answer would be one for the hidden mail
        conn.sendall(b"QUIT\r\n")
        while line := reply():
            found.append(line)
        return found


def test_smuggled_mail(peer, box):
    """A second mail that is hidden in the text of the first stays text, in both directions"""
    mails = [hidden(somebody(), box.address, end) for end in ENDS]
    for outer, inner, raw in mails:
        found = answers(peer, outer["From"], box.address, raw)
        step(f"in, {outer['Subject']}: {' | '.join(found)}")
        assert len(found) == 2 and found[1].startswith("221"), "mailcow has seen more than one mail"
    with quiet():
        for outer, inner, _ in mails:
            assert not box.find(inner["Message-ID"]), f"{outer['Subject']}: the hidden mail has arrived"
    step("none of the hidden mails has arrived")

    mails = [hidden(box.address, "paula@peer.test", end) for end in ENDS]
    for outer, _, raw in mails:
        assert smtp_send(box.host, 587, box.address, "paula@peer.test", raw, login=(box.address, box.password)).code == 250
        got = peer.wait(outer)
        strange = re.search(rb"(?<!\r)\n|\r(?!\n)", got.raw)
        step(f"out, {outer['Subject']}: {'line ends are clean' if not strange else f'still has {strange[0]!r}'}")
        assert not strange, "another server could take it for two mails"
        assert not any(peer.find(inner["Message-ID"]) for _, inner, _ in mails)


# --- size ---

def test_too_big(peer, box):
    """A mail of 95 MB arrives unchanged. One that is over the limit is refused at once, and also if the sender hides its size"""
    def sized(megabytes):
        msg = new_mail(somebody(), box.address, subject=f"{megabytes} MB")
        msg.add_attachment(b"here", maintype="video", subtype="mp4", filename="film.mp4")
        before, _, after = msg.as_bytes(policy=policy.SMTP).partition(b"aGVyZQ==\r\n")
        line = base64.b64encode(os.urandom(57)) + b"\r\n"
        return msg, before + line * (megabytes * 1024 * 1024 // len(line)) + after

    def send(sender, raw):
        return smtp_send(peer.mailcow, 25, sender, box.address, raw, source=peer.ip, helo="mx.peer.test", timeout=300)
    msg, raw = sized(95)
    assert send(msg["From"], raw).code == 250
    found = box.wait(msg)
    assert found.raw.endswith(raw[-90 * 1024 * 1024:]), "it has changed"
    msg, raw = sized(101)
    start = time.monotonic()
    reply = send(msg["From"], raw)
    step(f"refused after {time.monotonic() - start:.1f} s")
    assert reply.code == 552
    found = answers(peer, msg["From"], box.address, raw)
    step(f"without telling the size: {found[0]}")
    assert found[0].startswith("552")


# --- viruses that hide ---

def packed(**files):
    """A zip file"""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name.replace("_", "."), data)
    return out.getvalue()


def test_hidden_virus(api, peer, box):
    """A virus is also found in archives, in a forwarded mail, under a wrong name and in a big mail"""
    virus = next(virus_mail("a@peer.test", "b@peer.test").iter_attachments()).get_content()
    tar = io.BytesIO()
    with tarfile.open(fileobj=tar, mode="w:gz") as archive:
        entry = tarfile.TarInfo("invoice.txt")
        entry.size = len(virus)
        archive.addfile(entry, io.BytesIO(virus))
    in_zip = packed(readme_txt="Hello", invoice_txt=virus)
    forms = {"zip": [(in_zip, "invoice.zip")], "zip in a zip": [(packed(inner_zip=packed(invoice_zip=in_zip)), "invoice.zip")],
             "tar.gz": [(tar.getvalue(), "invoice.tar.gz")], "zip with the name of a picture": [(in_zip, "photo.png")],
             "behind 15 MB": [(os.urandom(11 * 1024 * 1024), "film.bin"), (virus, "invoice.txt")], "forwarded": []}
    missed = []
    for form, files in forms.items():
        msg = new_mail(somebody(), box.address, subject=f"Virus, {form}", text=f"Invoice {secrets.token_hex(16)}\n")
        for data, name in files:
            msg.add_attachment(data, maintype="image" if name.endswith("png") else "application",
                               subtype="png" if name.endswith("png") else "octet-stream", filename=name)
        if form == "forwarded":
            msg.add_attachment(virus_mail("a@peer.test", "b@peer.test"))
        reply = peer.send(msg, box.address)
        if reply.code < 500 or "VIRUS_FOUND" not in spam_verdict(api, msg):
            missed.append(form)
    assert not missed


def test_zip_bomb(api, lab, peer, box):
    """Archives that become huge when they are opened do not stop the filters. Mail arrives and viruses are found afterwards"""
    flat = packed(zeros_bin=bytes(200 * 1024 * 1024))
    nested = flat
    for _ in range(3):
        nested = packed(**{f"part{n}_zip": nested for n in range(10)})
    laughs = '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a0 "ha">' + "".join(
        f'<!ENTITY a{n} "{f"&a{n - 1};" * 10}">' for n in range(1, 11)) + "]><x>&a10;</x>"
    types = '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"></Types>'
    bombs = {"200 MB in one file": (flat, "zeros.zip"), "200 GB, zip in zip in zip": (nested, "bomb.zip"),
             "20,000 files": (packed(**{f"{n}_txt": "x" for n in range(20000)}), "files.zip"),
             "Word file with an endless text": (packed(**{"[Content_Types]_xml": types, "word/document_xml": laughs}), "letter.docx")}
    with nothing_crashes(lab):
        def send(bomb):
            name, (data, file) = bomb
            msg = new_mail(somebody(), box.address, subject=name, text=f"{secrets.token_hex(16)}\n")
            msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=file)
            start = time.monotonic()
            reply = peer.send(msg, box.address)
            return f"{name} ({len(data) / 1024:.0f} kB): {reply.code} {reply.text}, after {time.monotonic() - start:.0f} s"
        with ThreadPoolExecutor() as pool:
            for line in pool.map(send, bombs.items()):
                step(line)
        msg = virus_mail(somebody(), box.address)
        assert peer.send(msg, box.address).code >= 500 and "VIRUS_FOUND" in spam_verdict(api, msg)
        msg = new_mail(somebody(), box.address, text=f"{secrets.token_hex(16)}\n")
        assert peer.send(msg, box.address).code == 250
        box.wait(msg)


# --- broken mail ---

def broken(to):
    """Mail that breaks the rules, each in another way"""
    text = b"Hello"

    def mail(name, *headers, body=text):
        return b"\r\n".join([b"From: a@peer.test", b"To: " + to.encode(), b"Subject: " + name.encode(),
                             b"Date: Fri, 1 Jan 2027 08:00:00 +0000", b"Message-ID: <" + secrets.token_hex(8).encode() + b"@peer.test>",
                             *headers, b"", body, b""])

    def part(kind, data, *headers):
        return b"\r\n".join([b"--x", b"Content-Type: " + kind, *headers, b"", data, b""])

    def multi(name, *parts, kind=b"mixed", end=b"--x--"):
        return mail(name, b"MIME-Version: 1.0", b'Content-Type: multipart/' + kind + b'; boundary="x"',
                    body=part(b"text/plain", text) + b"".join(parts) + end)

    def file(name, kind, data, filename=b"file"):
        return multi(name, part(kind, base64.encodebytes(data).replace(b"\n", b"\r\n"), b"Content-Transfer-Encoding: base64",
                                b'Content-Disposition: attachment; filename="' + filename + b'"'))
    noise, mime = os.urandom(3000), b"MIME-Version: 1.0"
    nested = b""
    for n in range(300):
        nested += f'Content-Type: multipart/mixed; boundary="b{n}"\r\n\r\n--b{n}\r\n'.encode()
    forwarded = b"".join(b"Content-Type: message/rfc822\r\n\r\nFrom: a@peer.test\r\nSubject: again\r\n" for _ in range(200))
    event = b"\r\n".join([b"BEGIN:VCALENDAR", b"VERSION:2.0", b"METHOD:REQUEST", b"BEGIN:VEVENT", b"UID:x", b"DTSTART:99999999T999999Z",
                         b"RRULE:FREQ=SECONDLY"])
    return {
        "nothing at all": b"\r\n",
        "only text": text + b"\r\n",
        "no sender, no date": b"Subject: no sender\r\n\r\n" + text + b"\r\n",
        "two senders": b"From: b@peer.test\r\n" + mail("two senders"),
        "a header of 2 MB": mail("long header", b"X-Long: " + b"\r\n ".join([b"a" * 900] * 2200)),
        "10,000 recipients": mail("many recipients", b"Cc: " + b",\r\n ".join(b"p%d@peer.test" % n for n in range(10000))),
        "300 servers on the way": b"Received: from a by b; Fri, 1 Jan 2027 08:00:00 +0000\r\n" * 300 + mail("long way"),
        "zero bytes": mail("zero \0 bytes", body=text + b"\0\0\0" + noise.replace(b"\n", b"").replace(b"\r", b"")),
        "an alphabet that does not exist": mail("alphabet", mime, b"Content-Type: text/plain; charset=klingon-8",
                                                body=text + b"\xe4\xf6\xfc"),
        "raw letters in the header": mail("raw", b"X-Raw: \xff\xfe\xe4", b"Reply-To: \xff\xfe <\xe4@peer.test>"),
        "a subject that is cut off": mail("=?utf-8?B?4pyT4py=?= =?utf-8?Q?=E2=9C?= =?klingon?Q?x?= =?utf-8?B?"),
        "parts that never end": multi("no end", part(b"text/html", b"<b>Hello"), end=b""),
        "parts without a border": mail("no border", mime, b"Content-Type: multipart/mixed", body=b"--x\r\n\r\n" + text),
        "300 parts in each other": mail("nested", mime, nested.rstrip(b"\r\n").partition(b"\r\n\r\n")[0],
                                        body=nested.partition(b"\r\n\r\n")[2] + b"\r\n" + text),
        "10,000 parts": multi("many parts", part(b"text/plain", b"x") * 10000),
        "a line of 5 MB": mail("long line", body=text + b"a" * 5 * 1024 * 1024),
        "a day that does not exist": mail("day").replace(b"Fri, 1 Jan 2027 08:00:00 +0000", b"Xyz, 99 Foo 99999 77:88:99 +9999"),
        "a damaged attachment": multi("damaged", part(b"application/pdf", b"!!!=" * 500, b"Content-Transfer-Encoding: base64")),
        "a damaged zip": file("damaged zip", b"application/zip", packed(a_txt="Hello" * 1000)[:60] + noise, b"a.zip"),
        "a mail in a mail, 200 times": mail("forwarded", mime, b"Content-Type: message/rfc822", body=forwarded + b"\r\n" + text),
        "a file name that leads elsewhere": file("name", b"text/plain", b"Hello", b"../../../../etc/passwd"),
        "a file name of 50,000 letters": file("long name", b"text/plain", b"Hello", b"\r\n ".join([b"a" * 500] * 100)),
        "a damaged Outlook file": file("winmail.dat", b"application/ms-tnef", b"\x78\x9f\x3e\x22" + noise, b"winmail.dat"),
        "a damaged invitation": multi("invitation", part(b"text/calendar; method=REQUEST", event), kind=b"alternative"),
        "a damaged contact": file("contact", b"text/vcard", b"BEGIN:VCARD\r\nN:;;;;;;;;\r\nPHOTO;ENCODING=b:!!!" + noise, b"a.vcf"),
        "a damaged signature": multi("signature", part(b"application/pkcs7-signature", b"AAAA" * 20), kind=b"signed"),
        "a damaged encrypted mail": mail("encrypted", mime, b"Content-Type: application/pkcs7-mime; smime-type=enveloped-data",
                                         b"Content-Transfer-Encoding: base64", body=base64.encodebytes(noise).replace(b"\n", b"\r\n")),
        "100,000 tags in each other": mail("tags", mime, b"Content-Type: text/html", body=b"<div>\r\n" * 100000 + text),
    }


def send_all(peer, box, mails, **options):
    """Returns the names of those that were accepted. Every mail has to get a clear answer"""
    def send(item):
        try:
            return smtp_send(peer.mailcow, 25, somebody(), box.address, item[1],
                             **{"source": peer.ip, "helo": "mx.peer.test", **options})
        except OSError as e:  # also a closed connection
            return Reply(0, f"no answer, {e!r}")
    with quiet(), ThreadPoolExecutor(6) as pool:
        replies = dict(zip(mails, pool.map(send, mails.items())))
    for name, reply in replies.items():
        step(f"{name}: {reply.code} {reply.text[:100]}")
    unclear = [name for name, reply in replies.items() if reply.code != 250 and reply.code < 500]
    assert not unclear, "the sender would try these again and again"
    return [name for name, reply in replies.items() if reply.code == 250]


def numbers(box):
    """The IMAP numbers (UID) of all mails in the inbox"""
    with box.imap() as conn:
        conn.select("INBOX", readonly=True)
        return [n.decode() for n in conn.uid("search", None, "ALL")[1][0].split()]


def test_broken_mail(api, lab, peer, new_mailbox, box):
    """Mail that breaks the rules gets a clear answer. IMAP, the webmail and phones can open it, and the mail after it"""
    box = new_mailbox("broken", DOMAIN, quota=1000)
    with box.imap() as conn:
        conn.enable("CONDSTORE")  # without this, phones get nothing in a new mailbox. That has its own test
        conn.select("INBOX")
    api.post("add/fwdhost", {"hostname": peer.ip, "filter_spam": 0}, "no spam filter for this sender, so that all of it arrives")
    try:
        with nothing_crashes(lab):
            accepted = send_all(peer, box, broken(box.address))
            last = new_mail(somebody(), box.address, subject="An ordinary mail")
            assert peer.send(last, box.address).code == 250
            box.wait(last)
            uids = wait_for(f"all {len(accepted)} accepted mails are in the inbox",
                            lambda: (n := numbers(box)) and len(n) == len(accepted) + 1 and n)
            with box.imap() as conn:
                conn.select("INBOX")
                for uid in uids:
                    ok, data = conn.uid("fetch", uid, "(ENVELOPE BODYSTRUCTURE RFC822.SIZE BODY.PEEK[])")
                    assert ok == "OK" and data[0], f"IMAP cannot open mail {uid}"
                assert conn.search(None, "TEXT", "Hello")[0] == "OK"
            step(f"IMAP opens and searches all {len(uids)}")

            web = WebLogin(lab.web, box.address, box.password, "/")
            mail, took, bad = f"{web.base}/SOGo/so/{box.address}/Mail/0/folderINBOX", {}, []
            for uid in uids:
                start = time.monotonic()
                r = web.http.get(f"{mail}/{uid}/view", timeout=120, headers={"Accept": "application/json"})
                if r.status_code != 200 or "json" not in r.headers.get("Content-Type", ""):
                    bad.append(f"{uid}: HTTP {r.status_code} {r.text[:80]}")
                took[uid] = time.monotonic() - start
            slow = max(took, key=took.get)
            step(f"the webmail opens {len(uids) - len(bad)}, the slowest is number {slow} with {took[slow]:.1f} s"
                 + "".join(f"; {b}" for b in bad))
            assert not bad

            phone = Phone(f"https://{lab.web}/Microsoft-Server-ActiveSync", box.address, box.password)
            inbox, subjects = phone.folders()["inbox"], []
            while new := phone.sync(inbox):
                subjects += [item.findtext(".//mail.Subject") for item in new]
            step(f"the phone gets {len(subjects)}: {', '.join(str(s)[:30] for s in subjects)}")
            assert len(subjects) >= len(uids) and last["Subject"] in subjects  # SOGo may have added a mail about a new calendar
    finally:
        api.post("delete/fwdhost", [peer.ip], peer.ip)


def test_broken_mail_in_quarantine(api, lab, peer, new_mailbox, box):
    """Broken spam is kept in the quarantine. The user is told about it, can look at it and release it"""
    # mailcow remembers for an hour that it has written to an address, even if the mailbox is deleted
    box = new_mailbox(f"held-{secrets.token_hex(3)}", DOMAIN, quota=1000)
    keep_refused_mail(api, retention_size="50")
    with nothing_crashes(lab):
        mails = broken(box.address)
        del mails["nothing at all"]  # there is nothing to look at
        del mails["a file name of 50,000 letters"]  # has its own test
        accepted = send_all(peer, box, mails, source=lab.stranger, helo="stranger.test")
        step(f"not refused: {', '.join(accepted) or 'none'}")
        in_quarantine(api, box)
        held = [q for q in api.get("get/quarantine/all") if q["rcpt"] == box.address]
        run_job(lab, "dovecot", "dovecot_quarantine")
        digest = wait_for("the list of held mail arrives", lambda: box.search("SUBJECT", '"Quarantine"'), 30)
        listed = digest.msg.get_body(("html",)).get_content().count("/qhandler/release/")
        web = WebLogin(lab.web, box.address, box.password, "/")
        bad = []
        for item in held:
            r = web.http.get(f"{web.base}/inc/ajax/qitem_details.php", params={"id": item["id"]}, timeout=60)
            if not r.ok or not r.text.startswith("{") or "error" in r.json():
                bad.append(f"{item['subject']}: HTTP {r.status_code} {r.text[:80]}")
        step(f"in the quarantine: {len(held)}, in the list: {listed}, can be opened: {len(held) - len(bad)}"
             + "".join(f"; {b}" for b in bad))
        before = len(numbers(box))
        api.post("edit/qitem", {"items": [str(q["id"]) for q in held], "attr": {"action": "release"}}, "release all")
        wait_for("all of them are in the mailbox", lambda: len(numbers(box)) >= before + len(held), 30)
        assert not bad and listed == len(held) > 20


@pytest.mark.known_bug("The quarantine saves attachments as files under the name from the mail. If that is too long for a file (255 "
                       "bytes, for example 130 Cyrillic letters), the mail cannot be opened in the quarantine at all. If two "
                       "attachments have the same name, the first one is shown for both, and one with an apostrophe in its name "
                       "cannot be opened", patch="quarantine-attachments")
def test_attachments_in_quarantine(api, lab, peer, new_mailbox, box):
    """Every attachment of a held mail can be opened in the quarantine, whatever its name is"""
    box = new_mailbox("names", DOMAIN, quota=1000)
    api.post("edit/user-acl", {"items": [box.address], "attr": {"user_acl": ["quarantine", "quarantine_attachments"]}},
             "the user may open attachments")
    keep_refused_mail(api)
    web = WebLogin(lab.web, box.address, box.password, "/")
    wrong = []
    for names in (["plan.pdf"], ["plan.pdf", "plan.pdf"], ["Tom's plan.pdf"], ["Договор " * 20 + ".pdf"]):
        msg = new_mail("mallory@peer.test", box.address, subject=f"Names {secrets.token_hex(3)}")
        for number, name in enumerate(names):
            msg.add_attachment(f"This is number {number}".encode(), maintype="application", subtype="pdf", filename=name)
        assert peer.send(msg, box.address, sign=False, source=lab.stranger, helo="stranger.test").code >= 500
        item = wait_for("mail in quarantine", lambda: next(
            (q for q in api.get("get/quarantine/all") or [] if q["subject"] == msg["Subject"]), None), 30)

        def ask(**more):
            return web.http.get(f"{web.base}/inc/ajax/qitem_details.php", params={"id": item["id"], **more}, timeout=60).text
        shown = ask()
        listed = [a[0] for a in json.loads(shown)["attachments"]] if shown else []
        opened = [ask(att=number) == f"This is number {number}" for number in range(len(names))]
        step(f"{', '.join(n[:20] for n in names)}: {'shown' if shown else 'an empty answer'}, "
             f"can be opened: {sum(opened)} of {len(names)}")
        if listed != names or not all(opened):
            wrong.append(names)
    assert not wrong
