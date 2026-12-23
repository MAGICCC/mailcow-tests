"""Everyday work in the web interface, done by clicking like an admin or a user"""
import re
import secrets
import smtplib
from types import SimpleNamespace

import pytest
import requests

from browser import Account, script_code
from conftest import add_domain, new_password, remove_domain
from helpers import (Mailbox, in_quarantine, keep_private, keep_refused_mail, new_mail, on_mailcow, step, tls, virus_mail,
                     wait_for_webmail)

DOMAIN = "clicks.test"
ROLES = ["admin", "domain admin"]


def remove_all(api):
    for kind, key, mine in (("mailbox-group", "id", lambda x: x["domain"] == DOMAIN),
                            ("syncjob_source", "id", lambda x: "xss(" in x["name"]),
                            ("filter", "id", lambda x: x["username"].endswith(DOMAIN)),
                            ("resource", "name", lambda x: x["domain"] == DOMAIN),
                            ("admin", "username", lambda x: x["username"] == "e2e-clicks"),
                            ("domain-admin", "username", lambda x: x["username"] == "e2e-clicks-domain")):
        items = [x[key] for x in api.get(f"get/{'filters' if kind == 'filter' else kind}/all") or [] if mine(x)]
        if items:
            api.post(f"delete/{kind}", items, "of these tests")
    remove_domain(api, "new.test")
    remove_domain(api, DOMAIN)


@pytest.fixture(scope="module")
def staff(api):
    """An admin and a domain admin"""
    password = new_password()
    remove_all(api)
    add_domain(api, DOMAIN)
    api.post("add/admin", {"username": "e2e-clicks", "password": password, "password2": password, "active": 1}, "e2e-clicks")
    api.post("add/domain-admin", {"username": "e2e-clicks-domain", "password": password, "password2": password,
                                  "domains": [DOMAIN], "active": 1}, "e2e-clicks-domain")
    yield {"admin": Account("e2e-clicks", password, "/admin", "/admin/dashboard", "/admin/system", ["/admin/mailbox"], []),
           "domain admin": Account("e2e-clicks-domain", password, "/domainadmin", "/domainadmin/mailbox",
                                   "/domainadmin/user", ["/domainadmin/mailbox"], [])}
    remove_all(api)


@pytest.fixture(scope="module")
def receiver(staff, new_mailbox):
    return new_mailbox("receiver", DOMAIN)


def save(browser, what, button):
    """Clicks a button that saves something, and expects a green message"""
    browser.submit(button)
    result = browser.driver.execute_script(
        "return [...document.querySelectorAll('[data-notify=container]')].map(e => e.className).join(' ')")
    step(f"{what}: {browser.message() or 'no message'}")
    assert "alert-success" in result and "alert-danger" not in result, f"{what}: {browser.message() or 'no message'}"


def delete(browser, table, text, route, item):
    """Searches the entry in its table, clicks on remove and confirms"""
    browser.click(browser.find_row(table, text, f'a[data-api-url="{route}"][data-item="{item}"]'))
    browser.shown("#ConfirmDeleteModal")
    save(browser, f"remove {text}", "#IsConfirmed")


def edit(browser, table, text, kind, item):
    """Searches the entry in its table and clicks on edit"""
    browser.submit(browser.find_row(table, text, f'a[href="/edit/{kind}/{item}"]'))
    assert browser.path == f"/edit/{kind}/{item}"


def test_domain(api, lab, browser, staff, new_mailbox):
    """An admin adds, changes and removes a domain by clicking"""
    page = "/admin/mailbox"
    browser.login(staff["admin"])
    browser.open(page)
    browser.click("#tab-domains button[data-bs-target='#addDomainModal']")
    browser.fill("#addDomainModal [name=domain]", "new.test")
    browser.fill("#addDomainModal [name=description]", "Our new domain")
    save(browser, "add the domain and restart the webmail", "#addDomainModal [data-api-attr*=restart_sogo]")
    found = api.get("get/domain/new.test")
    step(f"in mailcow: {found['domain_name']}, {found['description']}, active {found['active']}")
    assert found["description"] == "Our new domain" and str(found["active"]) == "1"
    assert api.get("get/dkim/new.test")["dkim_txt"], "the new domain has no DKIM key"
    wait_for_webmail(lab, new_mailbox("first", "new.test"))
    api.post("delete/mailbox", ["first@new.test"], "first@new.test")
    browser.open(page)
    edit(browser, "domain_table", "new.test", "domain", "new.test")
    browser.fill("form[data-id=editdomain] [name=description]", "Our second domain")
    save(browser, "change the description", "[data-id=editdomain][data-action=edit_selected]")
    assert api.get("get/domain/new.test")["description"] == "Our second domain"
    browser.open(page)
    delete(browser, "domain_table", "new.test", "delete/domain", "new.test")
    assert not api.get("get/domain/new.test")


@pytest.mark.parametrize("role", ROLES)
def test_mailbox(api, lab, browser, staff, receiver, role):
    """An admin or domain admin adds, changes and removes a mailbox by clicking, and the new user can work with it"""
    page, name, password = staff[role].pages[0], "clicked", new_password()
    address = f"{name}@{DOMAIN}"
    browser.login(staff[role])
    browser.open(page)
    browser.tab("#tab-mailboxes")
    browser.click("#tab-mailboxes a[data-bs-target='#addMailboxModal']")
    browser.fill("#addMailboxModal [name=local_part]", name)
    browser.fill("#addMailboxModal [name=name]", "Clara Click")
    browser.choose("addSelectDomain", DOMAIN)
    browser.fill("#addInputQuota", "200")
    browser.fill("#addMailboxModal [name=password]", password)
    browser.fill("#addMailboxModal [name=password2]", password)
    save(browser, "add the mailbox", "#addMailboxModal .btn-success[data-action=add_item]")
    box = Mailbox(lab.mail, address, password)
    msg = new_mail(address, receiver.address, subject="My first mail")
    assert box.send(msg, receiver.address).code == 250
    receiver.wait(msg)
    browser.open(page)
    browser.tab("#tab-mailboxes")
    edit(browser, "mailbox_table", address, "mailbox", address.replace("@", "%40"))
    browser.fill("form[data-id=editmailbox] [name=name]", "Clara Clack")
    save(browser, "change the name", "[data-id=editmailbox][data-action=edit_selected]")
    assert api.get(f"get/mailbox/{address}")["name"] == "Clara Clack"
    assert box.can_log_in(), "after a change of the name the password is another one"
    browser.open(page)
    browser.tab("#tab-mailboxes")
    delete(browser, "mailbox_table", address, "delete/mailbox", address.replace("@", "%40"))
    assert not api.get(f"get/mailbox/{address}")


@pytest.mark.known_bug("The dialog for a new mailbox shows 0 MiB, which means unlimited, instead of the default of the domain. "
                       "Admins create unlimited mailboxes without noticing, and domain admins get an error unless they type in "
                       "a number", patch="default-quota")
def test_default_quota(api, browser, staff):
    """The dialog for a new mailbox suggests the default quota of the domain"""
    default = api.get(f"get/domain/{DOMAIN}")["def_quota_for_mbox"] // 1024 ** 2
    browser.login(staff["domain admin"])
    browser.open("/domainadmin/mailbox")
    browser.tab("#tab-mailboxes")
    browser.click("#tab-mailboxes a[data-bs-target='#addMailboxModal']")
    browser.shown("#addMailboxModal [name=local_part]")
    browser.wait_until_loaded()
    shown = browser.shown("#addInputQuota").get_property("value")
    step(f"default of the domain: {default} MiB, in the dialog: {shown} MiB")
    assert shown == str(default)


@pytest.mark.parametrize("role", ROLES)
def test_alias(api, browser, staff, receiver, new_mailbox, peer, role):
    """An admin or domain admin adds, changes and removes an alias by clicking, and mail follows each change"""
    page, address = staff[role].pages[0], f"hello-{role.split()[0]}@{DOMAIN}"
    second = new_mailbox(f"second-{role.split()[0]}", DOMAIN)

    def mail_to_alias():
        msg = new_mail("paul@peer.test", address, subject="To the alias")
        return msg, peer.send(msg, address).code

    browser.login(staff[role])
    browser.open(page)
    browser.tab("#tab-mbox-aliases")
    browser.click("#tab-mbox-aliases a[data-bs-target='#addAliasModal']")
    browser.fill("#addAliasModal [name=address]", address)
    browser.fill("#addAliasModal [name=goto]", receiver.address)
    save(browser, "add the alias", "#addAliasModal .btn-success[data-action=add_item]")
    msg, code = mail_to_alias()
    assert code == 250
    receiver.wait(msg)
    number = next(a["id"] for a in api.get("get/alias/all") if a["address"] == address)
    browser.open(page)
    browser.tab("#tab-mbox-aliases")
    edit(browser, "alias_table", address, "alias", number)
    browser.fill("form[data-id=editalias] [name=goto]", second.address)
    save(browser, "change the recipient", "[data-id=editalias][data-action=edit_selected]")
    msg, code = mail_to_alias()
    assert code == 250
    second.wait(msg)
    receiver.never_gets(msg, seconds=1)
    browser.open(page)
    browser.tab("#tab-mbox-aliases")
    delete(browser, "alias_table", address, "delete/alias", number)
    assert mail_to_alias()[1] == 550


# --- passwords ---

def smtp_login(lab, address, password):
    with smtplib.SMTP_SSL(lab.mail, 465, context=tls(), timeout=60) as server:
        try:
            server.login(address, password)
            result = True
        except smtplib.SMTPAuthenticationError:
            result = False
    step(f"SMTP login: {'ok' if result else 'refused'}")
    return result


def as_user(box, password=None):
    return Account(box.address, password or box.password, "/", "", "/user", [], [])


def test_change_password(lab, browser, staff, new_mailbox):
    """Users can change their password, but only with the old one"""
    box, new = new_mailbox("changer", DOMAIN), new_password()
    browser.login(as_user(box))
    for old, good in (("wrong password", False), (box.password, True)):
        browser.open("/user")
        browser.click("a[href='#pwChangeModal']")
        browser.fill("#pwChangeModal [name=user_new_pass]", new)
        browser.fill("#pwChangeModal [name=user_new_pass2]", new)
        browser.fill("#pwChangeModal [name=user_old_pass]", old)
        browser.submit("#pwChangeModal [data-action=edit_selected]")
        step(f"change the password with the {'right' if good else 'wrong'} old one: {browser.message()}")
        assert smtp_login(lab, box.address, new) == good
    browser.driver.delete_all_cookies()
    assert browser.login(as_user(box), box.password) == "/", "the old password still works in the web interface"
    assert browser.login(as_user(box, new)) != "/"


@pytest.fixture
def reset_mail(api, lab):
    """Turns on "forgot your password?", which needs a sender and a subject"""
    before = {key: on_mailcow(lab, f"docker compose exec -T redis-mailcow sh -c 'redis-cli -a $REDISPASS --no-auth-warning "
                                   f"get PW_RESET_{key}'") for key in ("FROM", "SUBJ", "TEXT", "HTML")}

    def configure(sender, subject):
        api.post("edit/reset-password-notification", {"items": ["none"], "attr": {
            "from": sender, "subject": subject, "text_tmpl": before["TEXT"], "html_tmpl": before["HTML"]}},
                 f"sender {sender}" if sender else "off")
    configure(f"noreply@{DOMAIN}", "Password reset")
    yield
    configure(before["FROM"], before["SUBJ"])


def test_forgotten_password(api, lab, browser, staff, new_mailbox, peer, reset_mail):
    """Users who forgot their password get a link by mail to an address they have set before, and it works once"""
    box, new = new_mailbox("forgetful", DOMAIN), new_password()
    elsewhere = f"private-{secrets.token_hex(3)}@peer.test"
    api.post("edit/user-acl", {"items": [box.address], "attr": {"user_acl": ["pw_reset"]}}, "may reset the password")
    browser.login(as_user(box))
    browser.open("/user")
    browser.click("a[href='#pwRecoveryEmailModal']")
    browser.fill("#pwRecoveryEmailModal [name=pw_recovery_email]", elsewhere)
    browser.fill("#pwRecoveryEmailModal [name=user_old_pass]", box.password)
    save(browser, f"set {elsewhere} as address for emergencies", "#pwRecoveryEmailModal [data-action=edit_selected]")
    browser.driver.delete_all_cookies()
    browser.open("/reset-password")
    browser.fill("[name=username]", box.address)
    browser.submit("[name=pw_reset_request]")
    step(f"ask for a new password: {browser.message()}")
    mail = peer.wait_for_mail("mail with the link", lambda m: elsewhere in m.to)
    text = mail.msg.get_body(("plain",)).get_content()
    link = re.search(r"https://mail\.cow\.test(/reset-password\?token=[\w-]+)", text)
    assert link, "no link to mailcow in the mail"
    step(f"the mail: \"{mail.msg['Subject']}\" from {mail.msg['From']}, with a link to mail.cow.test/reset-password")
    browser.open(link[1])
    browser.fill("[name=new_password]", new)
    browser.fill("[name=new_password2]", new)
    browser.submit("[name=pw_reset]")
    step(f"set the new password: {browser.message()}")
    assert smtp_login(lab, box.address, new) and not smtp_login(lab, box.address, box.password)
    browser.driver.delete_all_cookies()
    assert browser.login(as_user(box, new)) != "/"
    browser.driver.delete_all_cookies()
    browser.open(link[1])
    again = browser.driver.find_elements("css selector", "[name=new_password]")
    step(f"open the link a second time: {'the form is there again' if again else 'refused'}")
    assert not again


# --- script code in names and descriptions ---

@pytest.fixture(scope="module")
def poisoned(api, lab, staff, peer, new_mailbox):
    """Puts script code into every text that users, domain admins or strangers can set. Returns the names of the texts"""
    names = set()

    def code(name):
        names.add(name.replace(" ", "-"))
        return script_code(name.replace(" ", "-"))

    def add(route, **data):
        api.post(f"add/{route}", data, f"with script code ({', '.join(k for k, v in data.items() if 'xss' in str(v))})")

    box = new_mailbox("poisoned", DOMAIN)
    api.post("edit/domain", {"items": [DOMAIN], "attr": {"description": code("domain description")}}, DOMAIN)
    api.post("edit/mailbox", {"items": [box.address], "attr": {"name": code("mailbox name")}}, box.address)
    api.post("edit/mailbox/custom-attribute", {"items": [box.address], "attr": {
        "attribute": ["note"], "value": [code("custom attribute")]}}, box.address)
    add("alias", address=f"poisoned-alias@{DOMAIN}", goto=box.address, active=1, private_comment=code("private comment"),
        public_comment=code("public comment"))
    add("resource", domain=DOMAIN, description=code("resource"), kind="location", active=1)
    add("filter", username=box.address, script_desc=code("filter"), script_data=f"# {code('filter script')}\nkeep;",
        filter_type="prefilter", active=1)
    add("time_limited_alias", username=box.address, domain=DOMAIN, description=code("temporary alias"), validity=1)
    add("mailbox-group", domain=DOMAIN, name=code("group"), description=code("group description"), members=[box.address])
    add("syncjob_source", name=code("sync source"), description=code("sync source description"), host=lab.client, port=993,
        enc="SSL", auth_type="PLAIN", scope="all", active=1)
    password = new_password()
    add("app-passwd", username=box.address, app_name=code("app password"), app_passwd=password, app_passwd2=password,
        protocols=["imap_access"], active=1)
    # and what strangers can send
    keep_refused_mail(api)
    msg = virus_mail(f'"{code("sender").replace(chr(34), "")}" <paul@peer.test>', box.address, subject=code("subject"),
                     filename=code("attachment"))
    msg.get_body().set_content(code("mail text"))
    assert peer.send(msg, box.address, sender="paul@peer.test").code >= 500
    in_quarantine(api, box)
    # nobody accepts mail for this domain now, so it stays in the queue
    msg = new_mail(box.address, "someone@plain.test")
    assert box.send(msg, f'"{code("recipient").split(chr(34))[1]}"@plain.test').code == 250
    web = f"https://{lab.mail}"
    http = requests.Session()
    http.verify = False
    http.post(f"{web}/", data={"login_user": code("login name"), "pass_user": "wrong"}, timeout=60)
    http.post(f"{web}/reset-password", data={"username": code("forgotten name"), "pw_reset_request": ""}, timeout=60)
    http.post(f"{web}/autodiscover/autodiscover.xml", timeout=60, headers={"User-Agent": code("mail app")},
              data=f"<Autodiscover><Request><EMailAddress>{box.address}</EMailAddress></Request></Autodiscover>")
    step(f"script code in {len(names)} texts")
    return SimpleNamespace(names=names, box=box)


def test_script_code(api, browser, staff, poisoned):
    """Script code in names, descriptions, mail and logins is only shown and never runs

    Users, domain admins and strangers could otherwise take over the browser of an admin."""
    box, seen, ran = poisoned.box, set(), set()
    alias = next(a["id"] for a in api.get("get/alias/all") if a["address"].startswith("poisoned-alias@"))
    edit_pages = [f"/edit/domain/{DOMAIN}", f"/edit/mailbox/{box.address}", f"/edit/alias/{alias}"]
    for account, pages in ((staff["admin"], ["/admin/mailbox", "/admin/system", "/admin/dashboard", "/admin/queue",
                                             "/quarantine", *edit_pages]),
                           (staff["domain admin"], ["/domainadmin/mailbox", "/domainadmin/user", "/quarantine", *edit_pages]),
                           (as_user(box), ["/user", "/quarantine"])):
        browser.driver.delete_all_cookies()
        browser.login(account)
        for page in pages:
            browser.open(page)
            assert browser.path == page
            now_seen, now_ran = browser.show_all()
            if page == "/quarantine":
                browser.click(".show_qid_info")
                browser.wait_until_loaded()
                more = browser.show_all()
                now_seen, now_ran = now_seen | more[0], now_ran | more[1]
            step(f"{page}: {len(now_seen)} texts with script code")
            for name in now_ran:
                keep_private(f"{account.name}, {page}: the script code from \"{name}\" runs")
            seen, ran = seen | now_seen, ran | now_ran
    # reports are public, so this one does not say where the hole is
    how_many = len(ran)
    assert how_many == 0, "script code ran in the browser. Where, is only in ~/e2e-private.txt on the client VM"
    # otherwise the test would look at the wrong places
    missing = poisoned.names - seen
    assert not missing, f"on no page: {', '.join(sorted(missing))}"
