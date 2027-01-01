"""Working with the webmail SOGo: mail by clicking, contacts, invitations and rooms"""
import re
import secrets

import pytest
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from browser import Account
from conftest import add_domain, remove_domain
from helpers import dav, dkim_valid, new_mail, step, wait_for, wait_for_webmail

DOMAIN = "office.test"


@pytest.fixture(scope="module")
def office(api, lab, new_mailbox):
    """Two colleagues, Anna and Ben"""
    add_domain(api, DOMAIN, restart_sogo=1, gal=1)
    anna, ben = new_mailbox("anna", DOMAIN), new_mailbox("ben", DOMAIN)
    # SOGo only puts invitations into a calendar that has been opened before, until then they come by mail alone
    for user in (anna, ben):
        wait_for_webmail(lab, user)
        assert dav(lab, user, headers={"Depth": "1"}).ok
    yield anna, ben
    remove_domain(api, DOMAIN)


@pytest.fixture
def webmail(browser, office):
    """The webmail of Anna in the browser"""
    anna = office[0]
    browser.login(Account(anna.address, anna.password, "/", "", "", [], []))
    browser.open(f"/SOGo/so/{anna.address}/Mail/view")
    browser.shown("md-list-item.sg-mailbox-list-item")
    browser.errors()
    yield browser
    browser.driver.delete_all_cookies()


def write(webmail):
    """Opens the window for a new mail. The green button first shows a second one"""
    webmail.click("button.md-fab.md-accent[aria-label='Write a new message']")
    webmail.click("button[ng-click='mailbox.newMessage($event)']")
    field = webmail.shown("md-dialog md-chips input")
    # what is typed before the window has put the cursor there becomes a recipient of its own
    wait_for("the cursor is in the field for the recipient",
             lambda: webmail.shown("md-dialog .ck-editor__editable") and webmail.driver.switch_to.active_element == field, 15, 0.2)
    return field


def test_webmail(api, office, webmail, peer):
    """Mail can be read, written and deleted in the webmail by clicking"""
    anna = office[0]
    msg = new_mail("paula@peer.test", anna.address, subject="Lunch on Friday", text="Pizza or pasta? Grüße\n")
    assert peer.send(msg, anna.address).code == 250
    anna.wait(msg)
    webmail.click("button[aria-label='Get Mail']")
    webmail.click("md-list-item[aria-label='Lunch on Friday'] button")
    shown = webmail.shown("[ui-view=message] md-card").text
    step(f"opened: {', '.join(line for line in shown.splitlines() if 'Lunch' in line or 'Pizza' in line)}")
    assert "Pizza or pasta? Grüße" in shown
    wait_for("the mail is marked as read", lambda: "Seen" in anna.find(msg["Message-ID"]).flags, 30)

    write(webmail).send_keys("paula@peer.test", Keys.ENTER)
    webmail.fill("md-dialog input[name=subject]", "Pasta on Friday")
    webmail.click("md-dialog .ck-editor__editable")
    webmail.shown("md-dialog .ck-editor__editable").send_keys("Pasta, please. Grüße")
    webmail.click("md-dialog button[ng-click='editor.send()']")
    wait_for("the window has closed", lambda: not webmail.driver.find_elements(
        By.CSS_SELECTOR, "md-dialog, .md-dialog-container, md-backdrop, .md-scroll-mask"), 30, 0.2)
    got = peer.wait_for_mail("the mail from the webmail arrives", lambda m: m.msg["Subject"] == "Pasta on Friday")
    text = got.msg.get_body(("plain", "html")).get_content().strip()
    signed = dkim_valid(got.raw, record=api.get(f"get/dkim/{DOMAIN}")["dkim_txt"])
    step(f"from {got.msg['From']}, text: {text}, DKIM signature {'valid' if signed else 'missing or wrong'}")
    assert signed and anna.address in got.msg["From"] and "Pasta, please. Grüße" in text
    assert wait_for("copy in the sent folder", lambda: anna.search("SUBJECT", '"Pasta on Friday"')).folder == "Sent"

    webmail.click("[ui-view=message] button[ng-click='viewer.deleteMessage()']")
    wait_for("deleted in the webmail, on the server in the trash", lambda: anna.find(msg["Message-ID"]).folder == "Trash", 30)
    errors = webmail.errors()
    step(f"script errors: {errors or 'none'}")
    assert not errors


def test_contacts(lab, office, webmail):
    """A contact from the phone and a colleague are suggested when writing a mail in the webmail"""
    anna, ben = office
    name = secrets.token_hex(4)
    card = "\r\n".join(["BEGIN:VCARD", "VERSION:3.0", f"UID:{name}", "FN:Zoë Dentist", "N:Dentist;Zoë;;;",
                        "EMAIL;TYPE=work:zoe@peer.test", "TEL;TYPE=cell:+49 30 1234", "END:VCARD", ""])
    r = dav(lab, anna, f"Contacts/personal/{name}.vcf", "PUT", data=card.encode(), headers={"Content-Type": "text/vcard"})
    step(f"new contact over CardDAV: HTTP {r.status_code}")
    assert r.status_code == 201
    r = dav(lab, anna, f"Contacts/personal/{name}.vcf", "GET")
    assert r.ok and "Zoë" in r.content.decode() and "+49 30 1234" in r.text

    def recipients():
        return [e.text.split("\n")[0] for e in webmail.driver.find_elements(By.CSS_SELECTOR, "md-dialog md-chip")]
    field = write(webmail)
    for number, (typed, address) in enumerate((("Dentist", "zoe@peer.test"), ("ben", ben.address)), 1):
        field.send_keys(typed)
        found = webmail.shown(".md-autocomplete-suggestions li").text
        step(f"typed {typed}, suggested: {' '.join(found.split())}")
        assert address in found
        webmail.click(".md-autocomplete-suggestions li")
        # what is typed before the field is empty again gets lost
        chosen = wait_for("it is a recipient", lambda: len(recipients()) == number and not field.get_property("value")
                          and recipients(), 15, 0.2)
    step(f"recipients: {', '.join(chosen)}")
    assert len(chosen) == 2 and "zoe@peer.test" in chosen[0] and ben.address in chosen[1]


def event(uid, organizer, guests, start, summary):
    """An appointment as a calendar app writes it. guests: address -> status like NEEDS-ACTION or ACCEPTED"""
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//mailcow-tests//EN", "BEGIN:VEVENT", f"UID:{uid}",
             "DTSTAMP:20270101T080000Z", f"DTSTART:{start}00Z", f"DTEND:{start[:9]}{int(start[9:11]) + 1:02}{start[11:]}00Z",
             f"SUMMARY:{summary}", "SEQUENCE:0", f"ORGANIZER:mailto:{organizer.address}"]
    lines += [f"ATTENDEE;PARTSTAT={status};ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:{guest}" for guest, status in guests.items()]
    return "\r\n".join([*lines, "END:VEVENT", "END:VCALENDAR", ""])


def save(lab, user, uid, data):
    r = dav(lab, user, f"Calendar/personal/{uid}.ics", "PUT", data=data.encode(), headers={"Content-Type": "text/calendar"})
    step(f"{user.address} saves the appointment: HTTP {r.status_code}")
    return r.status_code


def answer(lab, user, uid, guest):
    """What the guest has answered, as the calendar of the user shows it. None without the appointment"""
    r = dav(lab, user, f"Calendar/personal/{uid}.ics", "GET")
    text = re.sub(r"\r?\n[ \t]", "", r.text) if r.ok else ""
    line = next((x for x in text.splitlines() if x.startswith("ATTENDEE") and guest.lower() in x.lower()), None)
    return line and re.search(r"PARTSTAT=([\w-]+)", line)[1]


def test_invitation(lab, office, peer):
    """An invitation reaches a colleague and a guest outside, and the answer of the colleague comes back"""
    anna, ben = office
    uid, guest = f"meeting-{secrets.token_hex(4)}", "paula@peer.test"
    guests = {ben.address: "NEEDS-ACTION", guest: "NEEDS-ACTION"}
    assert save(lab, anna, uid, event(uid, anna, guests, "20270112T1000", "Budget")) == 201
    got = peer.wait_for_mail("invitation of the guest outside", lambda m: uid.encode() in m.raw or any(
        uid in str(p.get_content()) for p in m.msg.walk() if p.get_content_type() == "text/calendar"))
    part = next(p for p in got.msg.walk() if p.get_content_type() == "text/calendar")
    step(f"invitation: {got.msg['Subject']}, method {part.get_param('method')}")
    assert part.get_param("method").upper() == "REQUEST"
    wait_for("the appointment is in the calendar of the colleague", lambda: answer(lab, ben, uid, ben.address), 30)
    assert wait_for("mail about it to the colleague", lambda: ben.search("FROM", anna.address))
    guests[ben.address] = "ACCEPTED"
    assert save(lab, ben, uid, event(uid, anna, guests, "20270112T1000", "Budget")) in (200, 201, 204)
    assert wait_for("the answer is in the calendar of the organizer",
                    lambda: answer(lab, anna, uid, ben.address) == "ACCEPTED", 30)


def test_room(api, lab, office):
    """A room accepts an appointment by itself and refuses a second one at the same time"""
    anna, ben = office
    api.post("add/resource", {"domain": DOMAIN, "description": "Meeting room", "kind": "location", "multiple_bookings": 1,
                              "active": 1}, "room for one appointment at a time")
    room = next(r["name"] for r in api.get("get/resource/all") if r["name"].endswith(f"@{DOMAIN}"))
    try:
        booked = {}
        for user, start in ((anna, "20270113T1000"), (ben, "20270113T1030"), (ben, "20270113T1100")):
            uid = f"room-{secrets.token_hex(4)}"
            code = save(lab, user, uid, event(uid, user, {room: "NEEDS-ACTION"}, start, f"Meeting {start[9:]}"))
            booked[start[9:]] = answer(lab, user, uid, room) if code < 300 else f"refused, HTTP {code}"
        step(f"{room}: {booked}")
        assert booked["1000"] == booked["1100"] == "ACCEPTED"
        assert booked["1030"].startswith("refused")
    finally:
        api.post("delete/resource", [room], room)
