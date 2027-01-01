"""Import from a server where people log in at their provider, like Microsoft or Google: mailcow never sees the password, it gets
a token that is good for a short time"""
import json
import re
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from selenium.webdriver.common.by import By

from browser import HOST, Account
from conftest import add_domain, new_password, remove_domain
from directory import LoginServer
from helpers import WebLogin, judge, new_mail, on_mailcow, quiet, run_job, sql, step, wait_for
from oldserver import OldServer, contents, store

DOMAIN, OTHER = "tokens.test", "strangers.test"
MIA, MEL = "mia@peer.test", "mel@peer.test"  # at the provider
PHP = "docker compose exec -T php-fpm-mailcow sh -c "
TRUSTED = "/etc/ssl/certs/ca-certificates.crt"


@pytest.fixture(scope="module")
def provider(lab):
    """The provider's login page. During these tests, mailcow's PHP trusts its certificate"""
    restore = PHP + f"'[ ! -f /tmp/e2e-trusted ] || {{ cat /tmp/e2e-trusted > {TRUSTED}; rm /tmp/e2e-trusted; }}'"
    on_mailcow(lab, restore)  # left over from an interrupted run
    with LoginServer(lab.client, lab.home / "peer", f"https://{HOST}/syncjob-oauth") as server:
        certificate = (lab.home / "peer/tls.crt").read_text()
        on_mailcow(lab, PHP + f"'cp {TRUSTED} /tmp/e2e-trusted; cat >> {TRUSTED}' <<'X'\n{certificate}X")
        try:
            server.person("mia", MIA)
            server.person("mel", MEL)
            yield server
        finally:
            on_mailcow(lab, restore)


def remove_all(api):
    for route, kind, mine in (("syncjobs/all/no_log", "syncjob", lambda x: x["user2"].endswith((DOMAIN, OTHER))),
                              ("syncjob_source/all", "syncjob_source", lambda x: x["name"].startswith("e2e token"))):
        items = [x["id"] for x in api.get(f"get/{route}") or [] if mine(x)]
        if items:
            api.post(f"delete/{kind}", items, "of these tests")
    remove_domain(api, DOMAIN)
    remove_domain(api, OTHER)


def add_source(api, lab, provider, name, **changes):
    """Tells mailcow about the other server and its provider. Returns the number of the entry"""
    api.post("add/syncjob_source", {
        "name": name, "host": lab.client, "port": OldServer.port, "enc": "SSL", "verify_cert": 0, "active": 1,
        "auth_type": "XOAUTH2",
        "oauth_token_endpoint": f"https://mx.peer.test:{provider.port}/token", "oauth_client_id": provider.client,
        "oauth_client_secret": provider.secret, "oauth_scope": "mail openid email offline_access", **changes}, name)
    return next(s["id"] for s in api.get("get/syncjob_source/all") if s["name"] == name)


def allow(api, box, *rights):
    """New mailboxes may not import mail by themselves"""
    api.post("edit/user-acl", {"items": [box.address], "attr": {"user_acl": list(rights)}}, f"{box.address} may: {', '.join(rights)}")


@pytest.fixture(scope="module")
def world(api, lab, provider, new_mailbox):
    """Two colleagues and somebody from another domain. The admin has set up the import for the colleagues"""
    remove_all(api)
    add_domain(api, DOMAIN)
    add_domain(api, OTHER)
    with OldServer(lab.client, lab.home / "peer", new_password(), provider) as old:
        for address, subject in ((MIA, "Contract"), (MEL, "Salary")):
            with old.login(address) as conn:
                store(conn, "INBOX", new_mail("a@peer.test", address, subject))
        world = SimpleNamespace(old=old, source=add_source(
            api, lab, provider, "e2e token of everybody", oauth_flow="authorization_code", scope="domain", domains=[DOMAIN],
            oauth_authorize_endpoint=f"{provider.url}/authorize",
            oauth_userinfo_endpoint=f"https://mx.peer.test:{provider.port}/userinfo"))
        for name, domain in (("anna", DOMAIN), ("ben", DOMAIN), ("otto", OTHER)):
            box = new_mailbox(name, domain)
            allow(api, box, "syncjobs")
            setattr(world, name, SimpleNamespace(box=box, web=WebLogin(lab.web, box.address, box.password, "/")))
        yield world
    remove_all(api)


def answer(response):
    """What the small window tells the page that has opened it"""
    found = re.search(r"postMessage\((\{.*?\}), window", response.text)
    assert found, f"HTTP {response.status_code}, no answer for the page"
    return json.loads(found[1])


def begin(web, source, **more):
    """A click on "sign in". Returns what the provider is asked for, or mailcow's answer if it refuses"""
    r = web.http.get(f"{web.base}/syncjob-oauth", params={"action": "start", "source_id": source, **more}, allow_redirects=False)
    if r.status_code != 302:
        return None, answer(r)
    url = urlsplit(r.headers["Location"])
    return {k: v[0] for k, v in parse_qs(url.query).items()}, None


def sign_in(web, provider, source, name, **more):
    """Signs in at the provider and comes back to mailcow"""
    asked, refused = begin(web, source, **more)
    if not refused:
        assert asked["redirect_uri"] == provider.back and asked["client_id"] == provider.client
        refused = answer(web.http.get(f"{web.base}/syncjob-oauth", params={"code": provider.code(name), "state": asked["state"]}))
    step(f"sign in as {name}: {refused.get('user1') or refused.get('error')}")
    return refused


def add_job(person, source, user1):
    """A user adds a sync job. Returns the error message, or nothing"""
    attr = {"source_id": source, "user1": user1, "active": 1, "mins_interval": 60, "automap": 1, "username": person.box.address}
    found = person.web.post("add/syncjob", "/user", attr=attr).json()
    found = (found if isinstance(found, list) else [found])[-1]
    step(f"sync job {user1} -> {person.box.address}: {found['type']}, {found['msg']}")
    return None if found["type"] == "success" else found["msg"]


def job_of(api, person):
    return next((j for j in api.get(f"get/syncjobs/{person.box.address}/no_log") or []), None)


def run(api, lab, person):
    """Lets the sync job run now. Returns how it ended"""
    job = job_of(api, person)
    sql(lab, f"UPDATE imapsync SET last_run = NULL, success = NULL, exit_status = NULL WHERE id = {int(job['id'])}")

    def finished():  # mailcow starts it every minute by itself, and only one at a time
        on_mailcow(lab, "docker compose exec -T dovecot-mailcow gosu nobody /usr/local/bin/imapsync_runner.py 2>&1 || true")
        found = job_of(api, person)
        return found if found["exit_status"] and not found["is_running"] else None
    with quiet():
        job = wait_for("the sync job has run", finished, 120, pause=2)
    step(f"sync job of {person.box.address}: {'success' if job['success'] else 'failed'}, {job['exit_status']}")
    return job


@pytest.fixture(scope="module")
def connected(api, lab, provider, world):
    """Anna has signed in as Mia, and the first import is done"""
    assert add_job(world.anna, world.source, MIA) == "imapsync_source_oauth_connect_required"
    asked, _ = begin(world.anna.web, world.source)
    step("the provider is asked for: " + ", ".join(f"{k}={v}" for k, v in sorted(asked.items()) if k not in ("state", "client_id")))
    assert asked["prompt"] == "select_account", "the provider could take the wrong person without asking"
    assert sign_in(world.anna.web, provider, world.source, "mia") == {"type": "syncjob_oauth", "ok": True, "source_id": world.source,
                                                                     "mailbox": world.anna.box.address, "user1": MIA}
    assert add_job(world.anna, world.source, MIA) is None
    return SimpleNamespace(first=run(api, lab, world.anna))


def test_provider_login(world, connected):
    """A user signs in at the old provider, and the mail is imported without a password"""
    assert connected.first["success"]
    assert set(contents(world.anna.box)) == {("INBOX", "Contract")}


def test_provider_login_lasts(api, lab, provider, world, connected):
    """The import goes on after the token has expired. If the provider says no, the user sees that and can sign in again"""
    def new_mail_for_mia(subject):
        with world.old.login(MIA) as conn:
            store(conn, "INBOX", new_mail("a@peer.test", MIA, subject))

    def ask_for_new_token():
        run_job(lab, "php-fpm", "phpfpm_imapsync_oauth_refresh")
    new_mail_for_mia("One hour later")
    provider.expire("mia")
    ask_for_new_token()
    assert run(api, lab, world.anna)["success"]
    assert ("INBOX", "One hour later") in contents(world.anna.box)

    new_mail_for_mia("A week later")
    provider.refused.add("mia")
    provider.expire("mia")
    step("the provider does not let mailcow in any more")
    ask_for_new_token()
    assert not run(api, lab, world.anna)["success"]
    error = job_of(api, world.anna)["user_token_error"]
    step(f"the user sees: {error}")
    assert "invalid_grant" in error
    assert ("INBOX", "A week later") not in contents(world.anna.box)

    provider.refused.clear()
    assert sign_in(world.anna.web, provider, world.source, "mia")["ok"]
    assert run(api, lab, world.anna)["success"]
    assert ("INBOX", "A week later") in contents(world.anna.box)


def test_provider_login_of_others(api, lab, provider, world, connected):
    """Nobody gets at the mail of somebody else who has signed in, and nobody sees a secret of the provider"""
    anna, ben, otto, source = world.anna, world.ben, world.otto, world.source
    holes = set()

    def refused(what, error, expected):
        step(f"{what}: {error or 'done'}")
        if error != expected:
            holes.add(f"import with a provider: {what}: {error or 'done'}")
    refused("a colleague uses the login of Anna", add_job(ben, source, MIA), "imapsync_source_oauth_connect_required")
    refused("Anna takes the mail of another person at the provider", add_job(anna, source, MEL),
            "imapsync_source_oauth_connect_required")
    changed = anna.web.post("edit/syncjob", "/user", items=[str(job_of(api, anna)["id"])], attr={"user1": MEL}).json()
    refused("Anna changes her sync job to another person", changed[-1]["msg"], "imapsync_source_oauth_connect_required")
    refused("a colleague signs in for the mailbox of Anna",
            (begin(ben.web, source, mailbox=anna.box.address)[1] or {}).get("error"), "mailbox_denied")
    refused("somebody from another domain signs in", (begin(otto.web, source)[1] or {}).get("error"), "source_unavailable")
    refused("somebody from another domain adds a sync job", add_job(otto, source, MIA), "imapsync_source_unavailable")

    def comes_back(web, state, code):
        return answer(web.http.get(f"{web.base}/syncjob-oauth", params={"code": code, "state": state})).get("error")
    begin(ben.web, source)
    refused("a forged way back", comes_back(ben.web, "0" * 32, provider.code("mel")), "invalid_state")
    asked = begin(anna.web, source)[0]
    refused("the way back of somebody else", comes_back(ben.web, asked["state"], provider.code("mel")), "invalid_state")
    asked = begin(ben.web, source)[0]
    assert comes_back(ben.web, asked["state"], provider.code("mel")) is None
    refused("the same way back twice", comes_back(ben.web, asked["state"], provider.code("mel")), "invalid_state")

    allow(api, ben.box, "spam_alias")
    ben.web = WebLogin(lab.web, ben.box.address, ben.box.password, "/")
    refused("somebody who may not have sync jobs", (begin(ben.web, source)[1] or {}).get("error"), "access_denied")

    secrets = {"client secret": provider.secret, **{f"token {n}": t for n, t in enumerate(provider.tokens)}}
    for person in (anna, ben, otto):
        for route in ("syncjob_source/all", f"syncjob_source/{source}", "syncjobs/all", f"syncjobs/{anna.box.address}"):
            text = person.web.http.get(f"{person.web.base}/api/v1/get/{route}", timeout=60).text
            holes |= {f"import with a provider: {person.box.address} sees the {name} in {route}" for name, value in secrets.items()
                      if value in text}
    text = json.dumps([api.get("get/syncjob_source/all"), api.get("get/syncjobs/all")])
    holes |= {f"import with a provider: the API shows the {name}" for name, value in secrets.items() if value in text}
    judge(holes)


def test_provider_token_for_everybody(api, lab, provider, world):
    """An admin imports with one token that opens all mailboxes of the old server. Users cannot use it for themselves"""
    provider.app = "mel"
    source = add_source(api, lab, provider, "e2e token of the company", oauth_flow="client_credentials")
    try:
        found = api.get(f"get/syncjob_source/{source}")
        assert found["has_access_token"] and not found["oauth_last_refresh_error"]
        seen = [s["name"] for s in world.otto.web.get("get/syncjob_source/all") or []]
        step(f"a user sees: {', '.join(seen) or 'no source'}")
        refused = add_job(world.otto, source, MEL)
        judge({"import with a provider: a user can use the token of the company"} if seen or refused is None else set())
        api.post("add/syncjob", {"username": world.otto.box.address, "source_id": source, "user1": MEL, "active": 1,
                                 "mins_interval": 60}, f"{MEL} -> {world.otto.box.address}, by the admin")
        assert run(api, lab, world.otto)["success"]
        assert set(contents(world.otto.box)) == {("INBOX", "Salary")}
    finally:
        provider.app = None


def test_provider_login_by_clicking(api, lab, browser, provider, world, new_mailbox):
    """A user sets up the import on the settings page, and signs in at the provider in a small window"""
    box = new_mailbox("carla", DOMAIN)
    allow(api, box, "syncjobs")
    browser.login(Account(box.address, box.password, "/", "/user", "/user", ["/user"], []))
    browser.open("/user")
    browser.tab("#Syncjobs")
    browser.click("#Syncjobs a[data-bs-target='#addSyncJobModal']")
    browser.shown("#addSyncJobModal")
    browser.wait_until_loaded()
    wait_for("the other server can be chosen", lambda: browser.driver.find_elements(
        By.CSS_SELECTOR, f"#addsju_source_id option[value='{world.source}']"), 15)
    browser.choose("addsju_source_id", str(world.source))
    page = browser.driver.current_window_handle
    browser.click("#addSyncJobModal .imapsync-oauth-connect-btn")
    window = wait_for("a small window opens", lambda: next(
        (w for w in browser.driver.window_handles if w != page), None), 15)
    browser.driver.switch_to.window(window)
    browser.click("#mel")
    wait_for("it closes again", lambda: window not in browser.driver.window_handles, 15)
    browser.driver.switch_to.window(page)
    step(f"the page says: {browser.shown('#addSyncJobModal .imapsync-oauth-connect-status').text}")
    assert browser.driver.execute_script("return $('#addsju_user1').val()") == MEL
    browser.click("#addSyncJobModal [name=dry]")  # only a test run is the default
    browser.submit("#addSyncJobModal [data-api-url='add/syncjob']")
    step(f"message: {browser.message()}")
    job = wait_for("the sync job is there", lambda: next(iter(api.get(f"get/syncjobs/{box.address}/no_log") or []), None), 10)
    assert (job["user1"], str(job["dry"]), str(job["active"])) == (MEL, "0", "1")
    assert run(api, lab, SimpleNamespace(box=box))["success"]
    assert set(contents(box)) == {("INBOX", "Salary")}


def test_provider_token_is_deleted(api, lab, world, connected):
    """If a user deletes the sync job, mailcow forgets the login at the provider"""
    def tokens():
        return sql(lab, f"SELECT username FROM imapsync_source_oauth_token WHERE owner = '{world.anna.box.address}'").split()
    assert tokens() == [MIA]
    found = world.anna.web.post("delete/syncjob", "/user", items=[str(job_of(api, world.anna)["id"])]).json()
    step(f"delete the sync job: {found[-1]['msg']}")
    step(f"logins that are left: {', '.join(tokens()) or 'none'}")
    assert not tokens()
