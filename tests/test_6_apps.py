"""How Outlook, Thunderbird, iPhones and Android phones set themselves up, and ActiveSync"""
import imaplib
import plistlib
import poplib
import secrets
import smtplib
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import dns.resolver
import pytest
import requests

from activesync import Phone
from conftest import add_domain, remove_domain
from helpers import WebLogin, dav, new_mail, step, tls, wait_for, wait_for_webmail

SERVER = "mail.cow.test"


@pytest.fixture(scope="module")
def carol(api, lab, new_mailbox):
    """A user of the webmail"""
    add_domain(api, "phone.test", restart_sogo=1)
    user = new_mailbox("carol", "phone.test")
    wait_for_webmail(lab, user)
    # what Thunderbird does. Without it a phone gets no mail, see test_phone_in_new_mailbox
    with user.imap() as conn:
        conn.xatom("ENABLE", "CONDSTORE")
        conn.select("INBOX")
    yield user
    remove_domain(api, "phone.test")


def ask(lab, host, path, **options):
    """A web request to mailcow under another name, like autodiscover.<domain>"""
    r = requests.request("POST" if "data" in options else "GET", f"https://{lab.mail}{path}", verify=False, timeout=60,
                         headers={"Host": host, "Content-Type": "text/xml", **options.pop("headers", {})}, **options)
    step(f"https://{host}{path}: HTTP {r.status_code}")
    assert r.ok, r.text[:300]
    return r


@dataclass
class Setting:
    """What an app gets to know about one service"""
    kind: str  # imap, pop3 or smtp
    server: str
    port: int
    starttls: bool
    login: str

    def works(self, lab, password):
        """Looks up the server name and logs in, exactly as announced"""
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = [lab.client]
        ip = resolver.resolve(self.server, "A")[0].address
        try:
            if self.kind == "imap":
                if self.starttls:
                    conn = imaplib.IMAP4(ip, self.port)
                    conn.starttls(tls())
                else:
                    conn = imaplib.IMAP4_SSL(ip, self.port, ssl_context=tls())
                conn.login(self.login, password)
                conn.logout()
            elif self.kind == "pop3":
                conn = poplib.POP3(ip, self.port) if self.starttls else poplib.POP3_SSL(ip, self.port, context=tls())
                if self.starttls:
                    conn.stls(tls())
                conn.user(self.login)
                conn.pass_(password)
                conn.quit()
            else:
                conn = smtplib.SMTP(ip, self.port) if self.starttls else smtplib.SMTP_SSL(ip, self.port, context=tls())
                if self.starttls:
                    conn.starttls(context=tls())
                conn.login(self.login, password)
                conn.quit()
            result = True
        except (imaplib.IMAP4.error, poplib.error_proto, smtplib.SMTPAuthenticationError):
            result = False
        step(f"{self.kind} {self.server}:{self.port} with {'STARTTLS' if self.starttls else 'TLS'} as {self.login}: "
             f"{'login ok' if result else 'login refused'}")
        return result


def autodiscover(lab, address, schema):
    """Asks like Outlook (schema "outlook") or like a phone (schema "mobilesync")"""
    answer = "outlook/responseschema/2006a" if schema == "outlook" else "mobilesync/responseschema/2006"
    request = (f'<?xml version="1.0"?><Autodiscover xmlns="http://schemas.microsoft.com/exchange/autodiscover/{schema}/'
               f'requestschema/2006"><Request><EMailAddress>{address}</EMailAddress><AcceptableResponseSchema>'
               f"http://schemas.microsoft.com/exchange/autodiscover/{answer}</AcceptableResponseSchema></Request></Autodiscover>")
    return ask(lab, f"autodiscover.{address.split('@')[1]}", "/autodiscover/autodiscover.xml", data=request).text


def plain(xml):
    """XML without namespaces, they are different for every program"""
    root = ET.fromstring(xml)
    for element in root.iter():
        element.tag = element.tag.split("}")[-1]
    return root


def test_outlook_finds_its_settings(lab, carol):
    """Outlook finds the right servers from the mail address, and the logins work"""
    found = {p.findtext("Type"): p for p in plain(autodiscover(lab, carol.address, "outlook")).iter("Protocol")}
    assert {"IMAP", "SMTP", "CalDAV", "CardDAV"} <= set(found)
    for kind in ("IMAP", "SMTP"):
        p = found[kind]
        assert p.findtext("SSL") == "on"
        assert Setting(kind.lower(), p.findtext("Server"), int(p.findtext("Port")), False,
                       p.findtext("LoginName")).works(lab, carol.password)
    for kind in ("CalDAV", "CardDAV"):
        url = found[kind].findtext("Server")
        assert url.startswith(f"https://{SERVER}/")
        r = requests.request("PROPFIND", url.replace(SERVER, lab.mail, 1), headers={"Depth": "0"}, verify=False, timeout=60,
                             auth=(found[kind].findtext("LoginName"), carol.password))
        step(f"{kind} {url}: HTTP {r.status_code}")
        assert r.status_code == 207


@pytest.mark.parametrize("path", ["autoconfig.phone.test/mail/config-v1.1.xml",
                                  "phone.test/.well-known/autoconfig/mail/config-v1.1.xml"])
def test_thunderbird_finds_its_settings(lab, carol, path):
    """Thunderbird finds the right servers, and every login it offers works"""
    host, _, path = path.partition("/")
    # the second address is only asked if the domain itself points to mailcow. nginx then needs its name
    if not host.startswith("autoconfig."):
        host = SERVER
    root = plain(ask(lab, host, f"/{path}?emailaddress={carol.address}").text)
    servers = [*root.iter("incomingServer"), *root.iter("outgoingServer")]
    settings = [Setting(s.get("type"), s.findtext("hostname"), int(s.findtext("port")), s.findtext("socketType") == "STARTTLS",
                        s.findtext("username").replace("%EMAILADDRESS%", carol.address)) for s in servers]
    assert {s.kind for s in settings} == {"imap", "pop3", "smtp"}
    assert all([s.works(lab, carol.password) for s in settings])


def apple_profile(lab, user, options=""):
    """Loads the profile from the settings page, with the browser of an iPhone"""
    web = WebLogin(lab.web, user.address, user.password, page="/")
    r = web.http.get(f"{web.base}/mobileconfig.php{options}", timeout=60, headers={"User-Agent": "Mozilla/5.0 (iPhone)"})
    step(f"profile {options or 'for mail, calendars and contacts'}: HTTP {r.status_code}, {r.headers['Content-Type']}")
    assert r.headers["Content-Type"].startswith("application/x-apple-aspen-config")
    parts = {part["PayloadType"]: part for part in plistlib.loads(r.content)["PayloadContent"]}
    mail = parts["com.apple.mail.managed"]
    return parts, [
        Setting("imap", mail["IncomingMailServerHostName"], mail["IncomingMailServerPortNumber"], False,
                mail["IncomingMailServerUsername"]),
        Setting("smtp", mail["OutgoingMailServerHostName"], mail["OutgoingMailServerPortNumber"], False,
                mail["OutgoingMailServerUsername"])]


def test_apple_profile(lab, carol):
    """The profile for iPhone and Mac has the right servers and contains no password"""
    parts, settings = apple_profile(lab, carol)
    assert all([s.works(lab, carol.password) for s in settings])
    for kind in ("CalDAV", "CardDAV"):
        part = parts[f"com.apple.{kind.lower()}.account"]
        r = requests.request("PROPFIND", f"https://{lab.mail}:{part[f'{kind}Port']}{part[f'{kind}PrincipalURL']}",
                             headers={"Depth": "0"}, auth=(part[f"{kind}Username"], carol.password), verify=False, timeout=60)
        step(f"{kind} {part[f'{kind}HostName']}{part[f'{kind}PrincipalURL']}: HTTP {r.status_code}")
        assert part[f"{kind}HostName"] == SERVER and r.status_code == 207
    assert not [key for part in parts.values() for key in part if key.endswith("Password") and "SameAs" not in key]
    parts, _ = apple_profile(lab, carol, "?only_email")
    assert set(parts) == {"com.apple.mail.managed"}


def test_apple_profile_with_app_password(api, lab, carol):
    """The profile with its own app password works, and that password opens nothing else"""
    parts, settings = apple_profile(lab, carol, "?only_email&app_password")
    password = parts["com.apple.mail.managed"]["IncomingPassword"]
    try:
        assert password != carol.password
        # an app password works a moment after it was made
        wait_for("the app password works", lambda: settings[0].works(lab, password), 30)
        assert settings[1].works(lab, password)
        code = dav(lab, carol, password=password).status_code
        step(f"calendar with the app password: HTTP {code}")
        assert code == 401
        web = WebLogin(lab.web, carol.address, password, page="/")
        assert web.end.url.rstrip("/") == web.base, "the app password opens the web interface"
        names = [p["name"] for p in api.get(f"get/app-passwd/all/{carol.address}")]
        step(f"app passwords of {carol.address}: {names}")
        assert names == ["iPhone"]
    finally:
        ids = [str(p["id"]) for p in api.get(f"get/app-passwd/all/{carol.address}") or []]
        if ids:
            api.post("delete/app-passwd", ids, "iPhone")


def test_autodiscover_reveals_no_addresses(lab, carol):
    """Autodiscover does not tell strangers which addresses exist"""
    for schema in ("outlook", "mobilesync"):
        real, unknown = carol.address, f"nobody@{carol.address.split('@')[1]}"
        assert autodiscover(lab, real, schema).replace(real, "X") == autodiscover(lab, unknown, schema).replace(unknown, "X")


@pytest.fixture(scope="module")
def phone(lab, carol):
    """A phone that has found the ActiveSync address by itself"""
    host = f"autodiscover.{carol.address.split('@')[1]}"
    old = plain(autodiscover(lab, carol.address, "mobilesync")).findtext(".//Url")
    new = ask(lab, host, f"/autodiscover/autodiscover.json?Email={carol.address}&Protocol=ActiveSync").json()["Url"]
    step(f"ActiveSync address: {old}")
    assert old == new == f"https://{SERVER}/Microsoft-Server-ActiveSync"
    return Phone(old.replace(SERVER, lab.mail, 1), carol.address, carol.password)


def on_phone(phone, folder, what, match, timeout=60):
    """Syncs until an item arrives"""
    return wait_for(f"phone gets {what}", lambda: next((c for c in phone.sync(folder) if match(c)), None), timeout)


def test_phone_mail(lab, carol, phone, peer):
    """A phone gets, reads, sends and deletes mail with ActiveSync"""
    folders = phone.folders()
    assert {"inbox", "sent", "trash", "calendar", "contacts"} <= set(folders)
    phone.sync(folders["inbox"])
    msg = new_mail("paul@peer.test", carol.address, subject="Holiday photos", text="See you on Sunday, Grüße\n")
    assert peer.send(msg, carol.address).code == 250
    item = on_phone(phone, folders["inbox"], "the mail", lambda c: c.findtext(".//mail.Subject") == "Holiday photos")
    assert "Grüße" in item.findtext(".//base.Data")
    number = item.findtext("ServerId")
    phone.sync(folders["inbox"], f"<Change><ServerId>{number}</ServerId><ApplicationData><mail.Read>1</mail.Read>"
                                 "</ApplicationData></Change>")
    found = carol.find(msg["Message-ID"])
    step(f"read on the phone, on the server: folder {found.folder}, {found.flags or 'no flags'}")
    assert "Seen" in found.flags
    reply = new_mail(carol.address, "paul@peer.test", subject="Re: Holiday photos", text="Thank you!\n")
    phone.send(reply)
    got = peer.wait_for_mail("the answer from the phone arrives", lambda m: m.msg["Subject"] == "Re: Holiday photos")
    assert got.msg.get_content().strip() == "Thank you!"
    assert wait_for("copy in the sent folder", lambda: carol.search("SUBJECT", '"Re: Holiday photos"')).folder == "Sent"
    phone.sync(folders["inbox"], f"<Delete><ServerId>{number}</ServerId></Delete>")
    wait_for("deleted on the phone, on the server in the trash",
             lambda: (carol.find(msg["Message-ID"]) or found).folder == "Trash", 30)


def test_phone_calendar(lab, carol, phone):
    """An event from the phone is in the calendar on the PC, and the other way round"""
    calendar = phone.folders()["calendar"]
    name = secrets.token_hex(4)
    phone.sync(calendar, f"<Add><ClientId>{name}</ClientId><ApplicationData><cal.UID>{name}</cal.UID>"
                         "<cal.DtStamp>20270101T100000Z</cal.DtStamp><cal.StartTime>20270105T100000Z</cal.StartTime>"
                         "<cal.EndTime>20270105T110000Z</cal.EndTime><cal.Subject>Dentist</cal.Subject>"
                         "<cal.AllDayEvent>0</cal.AllDayEvent><cal.BusyStatus>2</cal.BusyStatus></ApplicationData></Add>")
    r = dav(lab, carol, f"Calendar/personal/{name}.ics", "GET")
    step(f"event of the phone on the server: HTTP {r.status_code}, {'Dentist' if 'Dentist' in r.text else 'without its name'}")
    assert r.ok and "SUMMARY:Dentist" in r.text and "20270105T1" in r.text
    event = "\r\n".join(["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//mailcow-tests//EN", "BEGIN:VEVENT", f"UID:pc-{name}",
                         "DTSTAMP:20270101T080000Z", "DTSTART:20270106T140000Z", "DTEND:20270106T150000Z", "SUMMARY:Choir",
                         "END:VEVENT", "END:VCALENDAR", ""])
    r = dav(lab, carol, f"Calendar/personal/pc-{name}.ics", "PUT", data=event, headers={"Content-Type": "text/calendar"})
    step(f"new event on the PC: HTTP {r.status_code}")
    assert r.status_code == 201
    item = on_phone(phone, calendar, "the event", lambda c: c.findtext(".//cal.Subject") == "Choir")
    assert item.findtext(".//cal.StartTime") == "20270106T140000Z"


def test_phone_needs_the_password(lab, carol, phone):
    """ActiveSync refuses a wrong password and a request without login"""
    stranger = Phone(phone.url, carol.address, "wrong password")
    stranger.command("FolderSync", "<folder.FolderSync><folder.SyncKey>0</folder.SyncKey></folder.FolderSync>")
    without = requests.options(phone.url, verify=False, timeout=60)
    step(f"wrong password: HTTP {stranger.status}, no login: HTTP {without.status_code}")
    assert stranger.status in (401, 403) and without.status_code == 401


@pytest.mark.known_bug("Dovecot reports the change counter of a mailbox (HIGHESTMODSEQ) only after some app has asked for it. "
                       "Until then SOGo tells the phone that there is nothing new. Opening the webmail once helps")
def test_phone_in_new_mailbox(lab, carol, phone, new_mailbox):
    """A phone gets mail in a new mailbox that nothing else has opened yet"""
    dave = new_mailbox("dave", carol.address.split("@")[1])
    fresh = Phone(phone.url, dave.address, dave.password)
    inbox = fresh.folders()["inbox"]
    fresh.sync(inbox)
    msg = new_mail(carol.address, dave.address, subject="Welcome")
    assert carol.send(msg, dave.address).code == 250
    on_phone(fresh, inbox, "the mail", lambda c: c.findtext(".//mail.Subject") == "Welcome", timeout=20)
