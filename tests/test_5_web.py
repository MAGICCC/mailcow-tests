"""The web interface in a real browser: logins, two-factor and every page in every language"""
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import pyotp
import pytest
from selenium.webdriver.common.virtual_authenticator import VirtualAuthenticatorOptions

from browser import Account, Browser
from conftest import add_domain, new_password, remove_domain
from helpers import on_mailcow, step, wait_for, wait_for_webmail

ROLES = ["admin", "domain admin", "user"]
LOGIN_PAGES = ["/", "/admin", "/domainadmin", "/reset-password"]
BROWSERS = 2  # at the same time, more do not fit into the memory of the client VM


def remove_accounts(api, domain, partner):
    for kind, route, key, mine in (
            ("filters", "filter", "id", lambda x: x["username"].endswith(f"@{domain}")),
            ("recipient_map", "recipient_map", "id", lambda x: partner in str(x)),
            ("tls-policy-map", "tls-policy-map", "id", lambda x: x["dest"] == partner),
            ("bcc", "bcc", "id", lambda x: domain in str(x)),
            ("alias-domain", "alias-domain", "alias_domain", lambda x: x["alias_domain"] == partner),
            ("admin", "admin", "username", lambda x: x["username"] == "e2e-web"),
            ("domain-admin", "domain-admin", "username", lambda x: x["username"] == "e2e-web-domain")):
        items = [x[key] for x in api.get(f"get/{kind}/all") or [] if mine(x)]
        if items:
            api.post(f"delete/{route}", items, "of the web tests")
    remove_domain(api, domain)


@pytest.fixture(scope="module")
def accounts(api, lab, new_mailbox):
    """One account per role, and one entry for each table of the web interface, because empty tables hide mistakes"""
    domain, partner, password = "web.test", "partner.test", new_password()
    remove_accounts(api, domain, partner)  # left over from an interrupted run
    add_domain(api, domain, restart_sogo=1)  # the webmail only learns about a new domain when it starts
    user = new_mailbox("webuser", domain)
    api.post("add/admin", {"username": "e2e-web", "password": password, "password2": password, "active": 1}, "e2e-web")
    api.post("add/domain-admin", {"username": "e2e-web-domain", "password": password, "password2": password,
                                  "domains": [domain], "active": 1}, "e2e-web-domain")
    api.post("add/alias", {"address": f"info@{domain}", "goto": user.address, "active": 1}, f"info@{domain}")
    api.post("add/alias-domain", {"alias_domain": partner, "target_domain": domain, "active": 1}, partner)
    api.post("add/resource", {"domain": domain, "description": "Room", "kind": "location", "active": 1}, "Room")
    api.post("add/bcc", {"local_dest": user.address, "bcc_dest": f"info@{domain}", "type": "rcpt", "active": "1"},
             f"for {user.address}")
    api.post("add/tls-policy-map", {"dest": partner, "policy": "encrypt", "active": 1}, partner)
    api.post("add/recipient_map", {"recipient_map_old": f"old@{partner}", "recipient_map_new": f"new@{partner}",
                                   "active": 1}, partner)
    api.post("add/filter", {"username": user.address, "script_desc": "web", "script_data": "keep;",
                            "filter_type": "prefilter", "active": 1}, f"for {user.address}")
    api.post("add/time_limited_alias", {"username": user.address, "domain": domain, "description": "Shop",
                                        "validity": 1}, f"for {user.address}")
    wait_for_webmail(lab, user)
    alias = next(a["id"] for a in api.get("get/alias/all") if a["address"] == f"info@{domain}")
    edit = [f"/edit/domain/{domain}", f"/edit/mailbox/{user.address}", f"/edit/alias/{alias}"]
    yield {
        "admin": Account("e2e-web", password, "/admin", "/admin/dashboard", "/admin/system",
                         ["/admin/dashboard", "/admin/system", "/admin/mailbox", "/admin/queue", "/quarantine", *edit,
                          "/edit/domainadmin/e2e-web-domain", "/edit/admin/e2e-web"],
                         ["/domainadmin/mailbox", "/user"]),
        "domain admin": Account("e2e-web-domain", password, "/domainadmin", "/domainadmin/mailbox", "/domainadmin/user",
                                ["/domainadmin/mailbox", "/domainadmin/user", "/quarantine", *edit],
                                ["/admin/dashboard", "/admin/system", "/admin/mailbox", "/user"]),
        "user": Account(user.address, user.password, "/", f"/SOGo/so/{user.address}/Mail/view", "/user",
                        ["/user", "/quarantine"],
                        ["/admin/dashboard", "/admin/system", "/admin/mailbox", "/domainadmin/mailbox"]),
    }
    remove_accounts(api, domain, partner)


# --- logins ---

@pytest.mark.parametrize("role", ROLES)
def test_login_and_logout(browser, accounts, role):
    """Login and logout in the browser

    A wrong password is refused, pages of other roles stay closed, and nothing is open any more after the logout."""
    me = accounts[role]
    assert browser.login(me, "wrong password") == me.login_page
    assert browser.message(), "no message about the wrong password"
    assert browser.login(me) == me.start
    step(f"HTTP {browser.status}, page title: {browser.driver.title}")
    assert browser.status == 200
    assert browser.open(me.settings) == me.settings
    for page in me.forbidden:
        end = browser.open(page)
        step(f"{role} opens {page}: ends at {end}")
        assert end != page
    browser.open(me.settings)
    browser.logout()
    for page in {me.settings, me.start}:
        end = browser.open(page)
        step(f"{page} after the logout: ends at {end}")
        assert end != page


def turn_on_totp(browser, account):
    """In the settings: choose the method, "scan" the code and enter the first number. Returns the secret"""
    browser.open(account.settings)
    browser.choose("selectTFA", "totp")
    secret = browser.shown("#TOTPModal code").text
    wait_for("the QR code is shown", lambda: browser.driver.execute_script(
        "return document.querySelector('#tfa-qr-img').naturalWidth > 50"), 15, pause=0.2)
    browser.fill("#TOTPModal [name=key_id]", "phone")
    browser.fill("#TOTPModal [name=confirm_password]", account.password)
    browser.fill("#TOTPModal [name=totp_confirm_token]", pyotp.TOTP(secret).now())
    browser.submit("#TOTPModal [name=set_tfa]")
    step(f"turn on two-factor: {browser.message()}")
    return secret


def turn_off_second_factor(browser, account):
    browser.open(account.settings)
    browser.choose("selectTFA", "none")
    browser.fill("#DisableTFAModal [name=confirm_password]", account.password)
    browser.submit("#DisableTFAModal [name=set_tfa]")
    step(f"turn off two-factor: {browser.message()}")


def enter_number(browser, what, number):
    browser.fill("#ConfirmTFAModal [name=token]", number)
    browser.submit("#ConfirmTFAModal [name=verify_tfa_login]")
    step(f"{what} number: now at {browser.path}, message: {browser.message()}")


@pytest.fixture
def role_with_second_factor(lab, accounts, role):
    """Takes the second factor away again if the test did not get that far, the next tests need the account"""
    yield role
    on_mailcow(lab, "docker compose exec -T mysql-mailcow sh -c 'mariadb -u$MYSQL_USER -p$MYSQL_PASSWORD $MYSQL_DATABASE "
                    f"-e \"DELETE FROM tfa WHERE username = \\\"{accounts[role].name}\\\"\"'")


@pytest.mark.parametrize("role", ROLES)
def test_two_factor_login(browser, accounts, role_with_second_factor, role):
    """Two-factor login with an authenticator app

    Turned on in the settings. Then the password alone is not enough, a wrong number is refused and the right one opens
    the account. After turning it off, the password is enough again."""
    me = accounts[role]
    browser.login(me)
    code = pyotp.TOTP(turn_on_totp(browser, me))
    browser.logout()
    assert browser.login(me) == me.login_page
    assert browser.open(me.settings) == me.login_page, "the settings open without the second factor"
    enter_number(browser, "wrong", f"{(int(code.now()) + 1) % 1000000:06}")
    assert browser.path == me.login_page
    assert browser.open(me.settings) == me.login_page, "the settings open after a wrong number"
    browser.login(me)
    enter_number(browser, "right", code.now())
    assert browser.path == me.start
    turn_off_second_factor(browser, me)
    browser.logout()
    assert browser.login(me) == me.start


@pytest.fixture
def security_key(browser):
    """Plugs a simulated security key into the browser that confirms everything"""
    options = VirtualAuthenticatorOptions()
    options.has_resident_key = options.has_user_verification = options.is_user_verified = True
    browser.driver.add_virtual_authenticator(options)


@pytest.mark.parametrize("role", ROLES)
def test_security_key(browser, security_key, accounts, role_with_second_factor, role):
    """Login with a security key: as second factor, and as passkey without a password"""
    me = accounts[role]
    browser.login(me)
    browser.open(me.settings)
    browser.choose("selectTFA", "webauthn")
    browser.fill("#WebAuthnModal [name=key_id]", "key")
    browser.fill("#WebAuthnModal [name=confirm_password]", me.password)
    browser.submit("#start_webauthn_register")
    step(f"add the key as second factor: {browser.message()}")
    browser.logout()
    assert browser.login(me) == me.login_page
    assert browser.open(me.settings) == me.login_page, "the settings open without the key"
    browser.submit("#ConfirmTFAModal .webauthn-authenticator-selection")
    step(f"use the key: now at {browser.path}, message: {browser.message()}")
    assert browser.path == me.start
    turn_off_second_factor(browser, me)
    browser.submit("#register-fido2")
    step("add the key as passkey")
    browser.logout()
    browser.submit("#fido2-login")
    step(f"log in with the passkey: now at {browser.path}")
    assert browser.open(me.settings) == me.settings
    assert me.name in browser.shown(".logged-in-as").text


@pytest.mark.known_bug("the cookie with the chosen language is deleted right away: prerequisites.inc.php only accepts "
                       "codes with two letters, but they look like \"de-de\"",
                       patch="remember-language")
def test_language_is_remembered(browser):
    """The language chosen on the login page is kept for the next visit"""
    browser.open("/")
    browser.click(".login-card [data-bs-toggle=dropdown]")
    browser.submit(".login-card a[href*='lang=de-de']")
    step(f"choose German: the page is in {browser.language}")
    assert browser.language == "de-de"
    browser.open("/")
    # like closing the browser: the session is gone, cookies with a date stay
    for cookie in browser.driver.get_cookies():
        if "expiry" not in cookie:
            browser.driver.delete_cookie(cookie["name"])
    browser.open("/")
    step(f"next visit: the page is in {browser.language}")
    assert browser.language == "de-de"
    browser.open("/admin?lang=fr-fr")
    browser.open("/")
    step(f"choose French on the admin page: the user page is in {browser.language}")
    assert browser.language == "fr-fr"


# --- every page in every language ---

@pytest.fixture(scope="module")
def languages(lab):
    """The languages of the menu, English first"""
    with Browser(lab.mail) as browser:
        browser.open("/")
        codes = browser.driver.execute_script("return [...document.querySelectorAll('.login-card a[href*=\"lang=\"]')]"
                                              ".map(a => new URL(a.href).searchParams.get('lang'))")
    assert "en-gb" in codes
    return sorted(codes, key=lambda code: (code != "en-gb", code))


@pytest.fixture(scope="module")
def visits(lab, accounts, languages, pytestconfig):
    """Opens all pages of a role in the languages of --languages, once. Returns {(language, page): what was found}"""
    wanted, done = tuple(pytestconfig.getoption("languages").split(",")), {}
    # the others are compared with English
    languages = [code for code in languages if wanted == ("all",) or code.startswith(wanted) or code == "en-gb"]

    def look_around(me, pages, some_languages):
        found = {}
        with Browser(lab.mail) as browser:
            if me:
                assert browser.login(me) == me.start
                browser.errors()  # those of the webmail do not count
            for language in some_languages:
                start = time.monotonic()
                for page in pages:
                    # only the first page gets the language, the others have to keep it
                    end = browser.open(page + (f"?lang={language}" if page == pages[0] else ""))
                    look = browser.look()
                    if "net::ERR" in str(look["errors"]):
                        step(f"{language} {page}: {look['errors']}, trying again")  # a broken connection, no answer
                        end, look = browser.open(page), browser.look()
                    found[language, page] = {**look, "end": end}
                step(f"{language}: {len(pages)} pages with {sum(found[language, page]['tabs'] for page in pages)} tabs "
                     f"in {time.monotonic() - start:.1f} s")
        return found

    def visit(role):
        if role not in done:
            me = accounts.get(role)
            with ThreadPoolExecutor(BROWSERS) as pool:
                parts = [pool.submit(look_around, me, me.pages if me else LOGIN_PAGES, languages[i::BROWSERS])
                         for i in range(BROWSERS)]
                done[role] = {place: look for part in parts for place, look in part.result().items()}
        return done[role]
    return visit


def none_of(lines):
    """Fails if there are any, with one line for each"""
    for line in lines[:30]:
        step(line)
    if lines:
        raise AssertionError("\n".join(lines[:30] + [f"and {len(lines) - 30} more"] * (len(lines) > 30)))


def problems(found):
    """Everything that is wrong with the visited pages, as readable lines"""
    lines = []
    for (language, page), look in found.items():
        english = found["en-gb", page]
        wrong = []
        if look["end"] != page:
            wrong.append(f"ends at {look['end']}")
        if look["status"] != 200:
            wrong.append(f"HTTP {look['status']}")
        if look["language"] != language:
            wrong.append(f"is in {look['language']}" if look["language"] else "is only an error message")
        if not look["loaded"]:
            wrong.append("never finishes loading")
        missing = sorted(set(english["elements"]) - set(look["elements"]))
        if missing:
            wrong.append(f"{len(missing)} fields or areas of the English page are missing: {', '.join(missing[:5])}")
        wrong += [f"text: {text}" for text in look["leftovers"][:3]] + look["errors"][:3]
        lines += [f"{language} {page}: {text}" for text in wrong]
    return lines


@pytest.mark.parametrize("role", ["not logged in", *ROLES])
def test_every_page_in_every_language(visits, role):
    """Every page works in every language

    Opens all pages with all their tabs. Looks for script errors, failed downloads, fields that are missing compared to
    English, and placeholders in the text."""
    none_of(problems(visits(role)))


@pytest.mark.known_bug("in Lithuanian one button above the list of mailboxes is so long that the others are pushed out "
                       "of the page",
                       patch="mailbox-buttons-too-wide")
def test_pages_fit_into_the_window(visits):
    """Nothing sticks out of the window in any language, on a PC (1366 px wide) and on a phone (390 px wide)"""
    none_of([f"{language} {page}: {part} too wide" for role in ["not logged in", *ROLES]
             for (language, page), look in visits(role).items() for part in look["wide"]])


@pytest.mark.known_bug("empty lists come as {} instead of [], the script for the domain filter then stops with "
                       "\"json.forEach is not a function\" (js/site/mailbox.js)",
                       patch="empty-lists")
def test_empty_lists(browser, api, extra_domain):
    """The mail page of a new domain works while all its lists are still empty"""
    password = new_password()
    api.post("add/domain-admin", {"username": "e2e-web-empty", "password": password, "password2": password,
                                  "domains": [extra_domain("empty.test")], "active": 1}, "e2e-web-empty for empty.test")
    try:
        browser.login(Account("e2e-web-empty", password, "/domainadmin", "", "", [], []))
        found = browser.look()
        step(f"opened {found['tabs']} tabs")
        none_of(sorted(set(found["errors"])))
    finally:
        api.post("delete/domain-admin", ["e2e-web-empty"], "e2e-web-empty")


@pytest.mark.known_bug("the help about direct access to a mailbox ends in the middle of a sentence, at the first quotation "
                       "mark (templates/user/tab-user-auth.twig does not escape it)",
                       patch="quotation-marks")
def test_texts_with_quotation_marks(visits):
    """Texts with quotation marks are shown completely"""
    cut = {}
    for role in ROLES:
        for (language, page), look in visits(role).items():
            for text in look["cut"]:
                cut.setdefault(page, {}).setdefault(language, text)
    none_of([f"{page} in {len(texts)} language{'s' * (len(texts) > 1)}, {language} for example ends with: {text}"
             for page, texts in cut.items() for language, text in list(texts.items())[:1]])


@pytest.mark.known_bug("mailcow has no right-to-left layout, the order of mixed Arabic and Latin text is wrong",
                       patch="right-to-left")
def test_right_to_left(visits):
    """Arabic is shown from right to left"""
    directions = {language: look["direction"] for (language, page), look in visits("user").items()
                  if page == "/user" and language.split("-")[0] in ("ar", "fa", "he", "ur")}
    if not directions:
        pytest.skip("no such language in this version")
    step(f"direction of /user: {directions}")
    assert set(directions.values()) == {"rtl"}


# --- the translations themselves, also of messages that no test triggers ---

def flat(texts, path=""):
    """{"login": {"password": "Password"}} -> {"login.password": "Password"}"""
    for key, text in texts.items():
        yield from flat(text, f"{path}{key}.") if isinstance(text, dict) else [(path + key, str(text))]


@pytest.fixture(scope="module")
def translations(lab, languages):
    """The texts of all languages of the menu"""
    files = on_mailcow(lab, 'for f in data/web/lang/lang.*.json; do echo "=== $(basename $f)"; cat $f; done')
    result = {}
    for part in files.split("=== lang.")[1:]:
        name, content = part.split("\n", 1)
        if name.removesuffix(".json") in languages:
            result[name.removesuffix(".json")] = dict(flat(json.loads(content)))
    assert set(result) == set(languages), "a language of the menu has no texts"
    return result


FORMAT = r"""
$dir = '/web/lang/lang.';
$flat = function ($texts, $path = '') use (&$flat) {
  foreach ($texts as $key => $text) { if (is_array($text)) yield from $flat($text, "$path$key."); else yield $path . $key => $text; }
};
$english = iterator_to_array($flat(json_decode(file_get_contents($dir . 'en-gb.json'), true)));
foreach (explode(' ', $argv[1]) as $language) {
  foreach ($flat(json_decode(file_get_contents("$dir$language.json"), true)) as $key => $text) {
    $values = preg_match_all('/%(\d+\$)?[sd]/', $english[$key] ?? '');
    if (!$values) continue;
    try { vsprintf($text, array_fill(0, $values, '1')); }
    catch (Throwable $e) { echo "$language $key: ", mb_scrub($e->getMessage()), "\n"; }
  }
}
"""


def test_messages_can_be_filled_in(lab, translations):
    """Every translated message accepts the values that mailcow puts into it

    Names and numbers go into placeholders like %s. Done with mailcow's own PHP and the number of values from English."""
    english = translations["en-gb"]
    for language, texts in translations.items():
        step(f"{language}: {len(texts)} of {len(english)} texts, {100 * len(texts) / len(english):.0f} %")
    bad = on_mailcow(lab, "docker compose exec -T php-fpm-mailcow php -- "
                          f"'{' '.join(translations)}' <<'PHP'\n<?php{FORMAT}PHP")
    none_of(bad.splitlines())


def test_formatting_in_translations(translations):
    """Every translation closes the HTML tags it opens"""
    def wrong(text):
        open_tags = []
        for slash, tag in re.findall(r"<(/?)(a|b|i|em|small|strong|code|pre|kbd|span|p|ul|ol|li|div)\b[^>]*>", text):
            if not slash:
                open_tags.append(tag)
            elif not open_tags or open_tags.pop() != tag:
                return f"</{tag}> without <{tag}>"
        return f"<{open_tags[0]}> is never closed" if open_tags else ""

    english = {key: wrong(text) for key, text in translations["en-gb"].items()}
    # a mistake of the English text is only listed there
    bad = [f"{language} {key}: {wrong(text)}" for language, texts in translations.items() for key, text in texts.items()
           if wrong(text) and (language == "en-gb" or wrong(text) != english.get(key))]
    none_of(bad)


# --- the admin has lost the password ---

@pytest.fixture
def first_admin(lab):
    """The admin from the installation. Afterwards the account is as before"""
    where = "--where=\"username = 'admin'\""
    sql = "docker compose exec -T mysql-mailcow sh -c "
    on_mailcow(lab, sql + f"""'mariadb-dump -u$MYSQL_USER -p$MYSQL_PASSWORD --no-create-info --skip-triggers "$0" $MYSQL_DATABASE """
                          f"""admin' {where} > /root/e2e-admin.sql""")
    password = on_mailcow(lab, "sed -n 's/^Password: *//p' /root/mailcow-admin.txt | tr -d '\\r'")
    yield Account("admin", password, "/admin", "/admin/dashboard", "/admin/system", [], [])
    on_mailcow(lab, "{ for t in admin tfa; do echo \"DELETE FROM $t WHERE username = 'admin';\"; done; "
                    "cat /root/e2e-admin.sql; } | " + sql + "'mariadb -u$MYSQL_USER -p$MYSQL_PASSWORD $MYSQL_DATABASE' && rm /root/e2e-admin.sql")


@pytest.mark.parametrize("where", [
    "in a terminal",
    pytest.param("from another script", marks=pytest.mark.known_bug(
        "mailcow-reset-admin.sh -y skips the question, so that other scripts can use it, but it still needs a terminal (docker exec "
        "-it). Without one it changes nothing and prints a password that does not work", patch="reset-admin-without-terminal"))])
def test_reset_admin_password(browser, accounts, lab, first_admin, where):
    """An admin who has lost the password and the phone gets in again with mailcow-reset-admin.sh

    The script makes a new password and turns off the second factor. The old password is worth nothing any more, and other
    admins keep theirs."""
    if browser.login(first_admin) != "/admin/dashboard":
        pytest.fail("the password from the installation does not work")  # this is not the known bug
    turn_on_totp(browser, first_admin)
    browser.logout()
    if browser.login(first_admin) != "/admin":
        pytest.fail("the second factor is not on")
    command = "helper-scripts/mailcow-reset-admin.sh -y"
    # the input of the terminal has to stay open, or the end of it becomes part of the password in the database
    said = on_mailcow(lab, f"{{ script -qec '{command}' /dev/null; kill $!; }} < <(sleep 60)" if where == "in a terminal"
                      else f"{command} 2>&1")
    new = re.search(r"Password: (\S+)", said)
    step(f"{command}: {'prints a new password' if new else said[-200:]}")
    assert new
    browser.driver.delete_all_cookies()
    assert browser.login(Account("admin", new[1], "/admin", "", "", [], [])) == "/admin/dashboard"
    browser.logout()
    assert browser.login(first_admin) == "/admin", "the old password still works"
    assert browser.login(accounts["admin"]) == "/admin/dashboard", "another admin has lost the password"
