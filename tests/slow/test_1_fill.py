"""Stage 1: fills mailcow with data that has to survive everything that follows."""
import hashlib
import imaplib
import os
import time

import requests

from conftest import add_domain, new_password
from helpers import new_mail, step, wait_for
from keep import CALENDAR, DOMAIN, EVENT, OUTSIDE, save


def test_fill(api, lab, peer, new_mailbox):
    """Create a domain, mailboxes, mail in folders, a filter, an app password and a calendar entry"""
    add_domain(api, DOMAIN, restart_sogo=1)
    anna, ben = new_mailbox("anna", DOMAIN, quota=200), new_mailbox("ben", DOMAIN)
    api.post("add/alias", {"address": f"team@{DOMAIN}", "goto": f"{anna.address},{ben.address}", "active": 1},
             f"team@{DOMAIN}")
    api.post("add/filter", {"username": anna.address, "script_desc": "keep", "filter_type": "prefilter", "active": 1,
                            "script_data": 'require ["fileinto", "mailbox"];\nif header :contains "List-Id" "newsletter" '
                                           '{ fileinto :create "Newsletters"; }'}, f"for {anna.address}")
    app = new_password()
    api.post("add/app-passwd", {"username": anna.address, "app_name": "Phone", "app_passwd": app, "app_passwd2": app,
                                "protocols": ["imap_access"], "active": 1}, f"for {anna.address}")

    first = new_mail(OUTSIDE, anna.address, subject="Contract 2026")
    first.add_attachment(os.urandom(2 * 1024 * 1024), maintype="application", subtype="pdf", filename="Vertrag.pdf")
    assert peer.send(first, anna.address).code == 250
    anna.wait(first)
    with anna.imap() as imap:
        # one mail filed away by hand: subfolder, read and flagged
        imap.create("Projects/2026")
        filed = new_mail(OUTSIDE, anna.address, subject="Filed away").as_bytes()
        assert imap.append("Projects/2026", r"(\Seen \Flagged)", imaplib.Time2Internaldate(time.time()), filed)[0] == "OK"
    step("filed a mail in Projects/2026, read and flagged")
    for number in range(20):
        msg = new_mail(OUTSIDE, ben.address, subject=f"Mail {number}").as_bytes()
        with ben.imap() as imap:
            imap.append("INBOX", None, None, msg)
    step("20 more mails for ben")

    url = f"https://{lab.web}/SOGo/dav/{anna.address}/"

    def put():
        return requests.put(url + CALENDAR, data=EVENT, headers={"Content-Type": "text/calendar"},
                            auth=(anna.address, anna.password), verify=False, timeout=60).status_code in (201, 204)
    wait_for("calendar entry saved", put)

    save({"anna": anna.password, "ben": ben.password, "app": app, "dkim": api.get(f"get/dkim/{DOMAIN}")["pubkey"],
          "mails": {box.address: inventory(box) for box in (anna, ben)}})


def inventory(box):
    """Every mail as folder, flags and checksum"""
    result = []
    with box.imap() as imap:
        for line in imap.list()[1]:
            folder = line.decode().rsplit(' "/" ', 1)[-1].strip('"')
            if imap.select(f'"{folder}"', readonly=True)[0] != "OK":
                continue
            for number in imap.search(None, "ALL")[1][0].split():
                head, raw = imap.fetch(number.decode(), "(FLAGS BODY.PEEK[])")[1][0]
                flags = " ".join(f for f in ("Seen", "Flagged") if f.encode() in head)
                result.append([folder, flags, hashlib.sha256(raw).hexdigest()])
    step(f"{box.address}: {len(result)} mails in {len({r[0] for r in result})} folders")
    return sorted(result)
