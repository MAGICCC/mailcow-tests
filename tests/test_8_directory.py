"""Logging in with the accounts of a company: an LDAP server like Active Directory, or a login page with OpenID Connect"""
import re
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from browser import HOST
from conftest import add_domain, new_password, remove_domain
from directory import Directory, LoginServer
from helpers import Bans, Mailbox, WebLogin, dav, new_mail, on_mailcow, step, wait_for, wait_for_webmail

DOMAIN = "firm.test"
TEMPLATE = "Staff of the firm"


@pytest.fixture(scope="module")
def firm(api, lab, new_mailbox):
    """The domain of the firm, with one mailbox that has its own password in mailcow, and a template for new mailboxes"""
    def remove_template():
        old = [str(t["id"]) for t in api.get("get/mailbox/template/all") if t["template"] == TEMPLATE]
        if old:
            api.post("delete/mailbox/template", old, TEMPLATE)

    def clean():
        disconnect(api)
        remove_domain(api, DOMAIN)
        remove_template()
    clean()
    # there are many wrong passwords in these tests
    bans = Bans(api)
    bans.set(max_attempts=200)
    add_domain(api, DOMAIN, restart_sogo=1)
    api.post("add/mailbox/template", {
        "template": TEMPLATE, "quota": 321, "active": 1, "quarantine_notification": "daily", "quarantine_category": "reject",
        "tagged_mail_handler": "none", "tags": ["firm"]}, TEMPLATE)
    local = new_mailbox("local", DOMAIN)
    wait_for_webmail(lab, local)
    yield local
    clean()
    bans.restore()


def connect(api, settings):
    """Saves the settings of the login server, after mailcow's own test of them"""
    api.post("edit/identity-provider-test", {"items": ["none"], "attr": settings}, "")
    attr = {**settings, "mappers": ["staff"], "templates": [TEMPLATE], "default_template": ""}
    api.post("edit/identity-provider", {"items": ["none"], "attr": attr}, settings["authsource"])


def disconnect(api):
    """Removes the login server and everybody who came from there, only then mailcow accepts another one"""
    users = [m["username"] for m in api.get(f"get/mailbox/all/{DOMAIN}") or []
             if m["domain"] == DOMAIN and m["authsource"] != "mailcow"]
    if users:
        api.post("delete/mailbox", users, ", ".join(users))
    if api.get("get/identity-provider"):
        api.post("delete/identity-provider", {}, "login server")


def mailbox(api, address):
    """What mailcow knows about a mailbox, None if there is none"""
    return api.get(f"get/mailbox/{address}") or None


def enters(lab, address, password):
    """Whether the login page of the web interface lets somebody in"""
    web = WebLogin(lab.web, address, password, page="/")
    return web.end.url.rstrip("/") != web.base


# --- LDAP ---

@pytest.fixture(scope="module")
def ldap(api, lab, firm):
    with Directory(lab.client, lab.home / "peer") as directory:
        connect(api, directory.settings())
        yield directory
        disconnect(api)


@pytest.fixture
def employee(lab, ldap):
    """Creates people in LDAP"""
    def create(uid, **options):
        user = Mailbox(lab.mail, f"{uid}@{DOMAIN}", new_password())
        ldap.person(uid, user.address, user.password, **options)
        return user
    return create


def sync(api, lab, mode="run"):
    """mailcow does this by itself every few minutes, here it is asked to do it now"""
    api.post("edit/identity-provider-sync", {"items": ["none"], "attr": {"mode": mode}}, mode)
    on_mailcow(lab, "docker compose exec -T php-fpm-mailcow php /crons/identity-sync.php")


def test_ldap_login(api, lab, employee):
    """Somebody from the company directory gets a mailbox with the first login, and only the right password opens it"""
    user = employee("erika", name="Erika Müller")
    assert not enters(lab, user.address, "wrong password")
    assert mailbox(api, user.address) is None, "a wrong password has created the mailbox"
    assert enters(lab, user.address, user.password)
    box = mailbox(api, user.address)
    step(f"new mailbox: {box['name']}, {box['quota'] // 1024 ** 2} MiB, tags {box['tags']}")
    assert (box["name"], box["quota"], box["tags"]) == ("Erika Müller", 321 * 1024 ** 2, ["firm"])
    assert user.can_log_in()
    msg = new_mail(user.address, user.address)
    assert user.send(msg, user.address).code == 250
    user.wait(msg)
    calendar = dav(lab, user).status_code
    step(f"calendar: HTTP {calendar}")
    assert calendar == 207
    wrong = Mailbox(lab.mail, user.address, "wrong password")
    refused = wrong.send(msg, user.address).code, dav(lab, wrong).status_code
    step(f"wrong password: sending {refused[0]}, calendar HTTP {refused[1]}")
    assert not wrong.can_log_in() and refused == (535, 401)


def test_ldap_first_login_of_a_mail_app(api, lab, employee):
    """The first login can also come from a mail app"""
    user = employee("frank")
    assert user.can_log_in() and mailbox(api, user.address)["authsource"] == "ldap"


def test_ldap_tricks(api, lab, firm, ldap, employee):
    """Nobody gets in with an empty password, a wildcard or somebody else's address"""
    user = employee("greta")
    ldap.person("nosy", firm.address, "the password of nosy")
    ldap.person("stranger", "stranger@elsewhere.test", "the password of the stranger")
    tries = [(user.address, ""), (f"*@{DOMAIN}", user.password), (f"gret*@{DOMAIN}", user.password),
             # this address already belongs to a mailbox with its own password
             (firm.address, "the password of nosy"),
             ("stranger@elsewhere.test", "the password of the stranger")]
    open_to = [address for address, password in tries if enters(lab, address, password)]
    step(f"let in: {open_to or 'nobody'}")
    assert not open_to
    assert [m["username"] for m in api.get(f"get/mailbox/all/{DOMAIN}") if "*" in m["username"]] == []
    assert enters(lab, firm.address, firm.password), "the mailbox with its own password does not open any more"


def test_ldap_new_password(lab, ldap, employee):
    """After a new password in the directory the old one does not work any more"""
    user = employee("heidi")
    assert enters(lab, user.address, user.password)
    old, user.password = user.password, new_password()
    ldap.change("heidi", userPassword=user.password)
    assert user.can_log_in() and enters(lab, user.address, user.password)
    assert not enters(lab, user.address, old)


def test_ldap_successor(lab, ldap, employee):
    """Somebody new with the address of a former colleague does not get into the old mailbox"""
    user = employee("ida")
    assert enters(lab, user.address, user.password)
    ldap.remove("ida")
    assert not enters(lab, user.address, user.password)
    successor = employee("ida")
    assert not enters(lab, successor.address, successor.password) and not successor.can_log_in()


def test_ldap_leaver(api, lab, ldap, employee, peer):
    """Who leaves the company cannot log in any more, but the mail is kept. After coming back everything works again"""
    user, colleague = employee("jonas"), employee("karla")
    assert enters(lab, user.address, user.password)
    connect(api, ldap.settings(offboarding=1, import_users=1))
    ldap.change("jonas", employeeType="left")
    sync(api, lab)
    states = {a: mailbox(api, a)["active"] for a in (user.address, colleague.address)}
    step(f"after the comparison with LDAP: {states} (1: active, 2: gets mail, but no login)")
    assert states == {user.address: 2, colleague.address: 1}, "or the colleague did not get a mailbox without a login"
    assert not enters(lab, user.address, user.password) and not user.can_log_in()
    msg = new_mail("paula@peer.test", user.address, subject="For a former colleague")
    assert peer.send(msg, user.address).code == 250
    ldap.change("jonas", employeeType="staff")
    sync(api, lab)
    assert enters(lab, user.address, user.password)
    wait_for("mail apps are let in again", user.can_log_in, 30)
    user.wait(msg)


@pytest.mark.known_bug("Who leaves the company can still use mail apps for up to five minutes, if one of them has logged in shortly "
                       "before. Dovecot remembers the login (auth_cache_ttl = 300 s), and mailcow does not make it forget that",
                       patch="mailbox-changes-at-once")
def test_ldap_leaver_with_open_mail_app(api, lab, ldap, employee):
    """Who leaves the company is locked out of the mail app at once too"""
    user = employee("nora")
    assert user.can_log_in()
    connect(api, ldap.settings(offboarding=1))
    ldap.change("nora", employeeType="left")
    sync(api, lab)
    assert not enters(lab, user.address, user.password), "the comparison with LDAP did not lock the mailbox"
    assert not user.can_log_in()


def test_ldap_changes(api, lab, ldap, employee):
    """mailcow takes over a new name and another kind of employment from the directory by itself"""
    user = employee("mona", name="Mona Before")
    assert enters(lab, user.address, user.password)
    connect(api, ldap.settings(periodic_sync=1))
    ldap.change("mona", displayName="Mona After")
    sync(api, lab)
    name = mailbox(api, user.address)["name"]
    step(f"name in mailcow: {name}")
    assert name == "Mona After" and enters(lab, user.address, user.password)


def test_ldap_down(lab, firm, ldap, employee):
    """While the directory cannot be reached, nobody gets in without a password check, and other mailboxes still work"""
    user = employee("lena")
    assert enters(lab, user.address, user.password)
    ldap.stop()
    try:
        assert not enters(lab, user.address, user.password) and not enters(lab, user.address, "wrong password")
        assert not user.can_log_in()
        assert enters(lab, firm.address, firm.password) and firm.can_log_in()
    finally:
        ldap.start()
    assert enters(lab, user.address, user.password) and user.can_log_in()


# --- OpenID Connect ---

@pytest.fixture(scope="module")
def login_server(api, lab, firm):
    with LoginServer(lab.client, lab.home / "peer", f"https://{HOST}") as server:
        server.mailcow = f"https://{lab.web}"
        disconnect(api)  # LDAP from the tests before
        connect(api, server.settings())
        yield server
        disconnect(api)


def answers(server, code=None, **changes):
    """Like a browser that comes back from the login page to mailcow. changes: what a forger puts into the address.
    Returns the browser session, and where it ends"""
    http = requests.Session()
    http.verify = False
    start = http.get(f"{server.mailcow}/?iam_sso=1", allow_redirects=False, timeout=60).headers["Location"]
    sent = {k: v[0] for k, v in parse_qs(urlsplit(start).query).items()}
    assert start.startswith(server.url) and sent["redirect_uri"] == server.back and sent["response_type"] == "code"
    return http, http.get(server.mailcow, params={"code": code, "state": sent["state"], **changes}, timeout=60)


def signed_in(server, http):
    """Who the browser session belongs to, None if to nobody"""
    page = http.get(f"{server.mailcow}/user", timeout=60)
    found = re.search(r'class="username-lia">([^<\s]+)', page.text)
    return found and found[1]


def test_oidc_login(api, login_server, browser):
    """By clicking: from mailcow to the login page of the company and back, with a new mailbox"""
    login_server.person("erika", f"erika@{DOMAIN}", name="Erika Müller")
    browser.open("/")
    browser.submit("a[href='/?iam_sso=1']")
    step(f"at the login page: {browser.driver.current_url.split('?')[0]}")
    browser.submit("#erika")
    step(f"after the login: {browser.driver.current_url.split('?')[0]}, {browser.message() or 'no message'}")
    assert browser.driver.current_url.startswith(f"https://{HOST}/")
    box = mailbox(api, f"erika@{DOMAIN}")
    step(f"new mailbox: {box['name']}, {box['quota'] // 1024 ** 2} MiB, tags {box['tags']}")
    assert (box["name"], box["quota"], box["tags"]) == ("Erika Müller", 321 * 1024 ** 2, ["firm"])
    browser.open("/user")
    assert "Erika Müller" in browser.driver.page_source or f"erika@{DOMAIN}" in browser.driver.page_source
    assert browser.path == "/user"


def test_oidc_forged(api, login_server):
    """A forged or used answer of the login page lets nobody in"""
    login_server.person("frank", f"frank@{DOMAIN}")
    http, _ = answers(login_server, login_server.code("frank"))
    assert signed_in(login_server, http) == f"frank@{DOMAIN}"
    used = login_server.code("frank")
    answers(login_server, used)
    results = {}
    for what, code, changes in (("a used code", used, {}), ("an invented code", "invented", {}), ("no code", "", {}),
                                ("a state that mailcow did not hand out", login_server.code("frank"), {"state": "invented"}),
                                ("no state", login_server.code("frank"), {"state": ""})):
        http, _ = answers(login_server, code, **changes)
        results[what] = signed_in(login_server, http)
    step(f"let in: {results}")
    assert not any(results.values())


def test_oidc_other_people(api, firm, login_server):
    """Nobody gets into the mailbox of somebody else with the same address"""
    login_server.person("greta", f"greta@{DOMAIN}")
    http, _ = answers(login_server, login_server.code("greta"))
    assert signed_in(login_server, http) == f"greta@{DOMAIN}"
    # her successor with the same address, somebody with the address of a mailbox that has its own password, and others
    login_server.person("successor", f"greta@{DOMAIN}")
    login_server.person("nosy", firm.address)
    login_server.person("nameless", "")
    login_server.person("stranger", "stranger@elsewhere.test")
    login_server.person("visitor", f"visitor@{DOMAIN}", mailcow_template="visitors")
    results = {}
    for name in ("successor", "nosy", "nameless", "stranger", "visitor"):
        http, _ = answers(login_server, login_server.code(name))
        results[name] = signed_in(login_server, http)
    step(f"let in: {results}")
    assert not any(results.values()) and mailbox(api, f"visitor@{DOMAIN}") is None


def test_oidc_leaver(login_server):
    """Who is locked at the company loses the open session in mailcow too"""
    login_server.person("jonas", f"jonas@{DOMAIN}")
    http, _ = answers(login_server, login_server.code("jonas"))
    assert signed_in(login_server, http) == f"jonas@{DOMAIN}"
    assert signed_in(login_server, http) == f"jonas@{DOMAIN}", "the session is lost without a reason"
    login_server.refused.add("jonas")
    step("login server: jonas is locked")
    r = http.get(f"{login_server.mailcow}/user", timeout=60, allow_redirects=False)
    step(f"next page in mailcow: HTTP {r.status_code}, {r.headers.get('Location', '').split('?')[0]}")
    login_server.refused.clear()
    assert r.status_code == 302 and signed_in(login_server, http) is None
