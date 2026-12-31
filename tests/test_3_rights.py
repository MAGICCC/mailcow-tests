"""What an admin can allow or forbid users and domain admins. A button that is hidden is not enough, the server has to refuse"""
import json
import re
import secrets
from dataclasses import dataclass, field

import pytest

from api_objects import kinds, settings_of
from conftest import add_domain, new_password, remove_domain
from helpers import (WebLogin, in_quarantine, judge, keep_private, keep_refused_mail, messages, new_mail, on_mailcow, quiet, step)
from state import state

DOMAIN, OTHER = "rights.test", "rights-two.test"
BOX, ADMIN = f"uma@{DOMAIN}", "e2e-rights"
OUTSIDE = "paula@peer.test"
TABLES = {"user": "user_acl", "domain admin": "da_acl"}
# mailcow has this one in its list, but nothing that it would allow
WITHOUT_EFFECT = {"smtp_ip_access"}

# which right somebody needs to add, change and delete these, by the names in api_objects.py
OBJECTS = {
    "user": {"temporary address": "spam_alias", "app password": "app_passwds", "rule of a mailbox": "spam_policy",
             "sync source": "syncjobs", "sync job": "syncjobs"},
    "domain admin": {"app password": "app_passwds", "BCC rule": "bcc_maps", "rule of a domain": "spam_policy",
                     "sync source": "syncjobs", "sync job": "syncjobs", "group": "mailbox_groups", "filter": "filters",
                     "alias domain": "alias_domains"},
}
SETTINGS = {
    "user": {"delimiter_action": "delimiter_action", "quarantine_category": "quarantine_category", "spam-score": "spam_score",
             "quarantine_notification": "quarantine_notification", "tls_policy": "tls_policy", "pushover": "pushover"},
    "domain admin": {"rl-mbox": "ratelimit", "pushover": "pushover"},
}


@dataclass
class Request:
    """Something that is only possible with a certain right"""
    right: str
    route: str
    items: list | None
    attributes: dict | None
    stored: list = field(default_factory=list)  # for requests that mailcow answers with "ok" even if it ignores them


class Me:
    """A login that keeps its form token, so that many requests are quick"""

    def __init__(self, lab, api, role, name, password):
        self.api, self.role, self.name, self.password, self.lab = api, role, name, password, lab
        self.login()

    def login(self):
        self.page = {"user": "/user", "domain admin": "/domainadmin/mailbox"}[self.role]
        self.web = WebLogin(self.lab.web, self.name, self.password, page="/" if self.role == "user" else "/domainadmin/")
        self.token, self.past = self.web.token(self.page), []

    def may(self, *rights):
        """The admin allows this and nothing else. Has to count at once, without a new login"""
        kind = {"user": "user", "domain admin": "da"}[self.role]
        with quiet():
            self.api.post(f"edit/{kind}-acl", {"items": [self.name], "attr": {f"{kind}_acl": list(rights) or [""]}})

    def send(self, request):
        """True if mailcow says that it was done"""
        data = {"csrf_token": self.token}
        data |= {"items": json.dumps(request.items)} if request.items is not None else {}
        data |= {"attr": json.dumps(request.attributes)} if request.attributes is not None else {}
        r = self.web.http.post(f"{self.web.base}/api/v1/{request.route}", data=data, timeout=60)
        assert r.status_code in (200, 403) and "Cannot find attributes" not in r.text, f"{request.route}: HTTP {r.status_code}"
        everything = [(m.get("type"), m.get("msg")) for m in messages(r.json())] if r.text.strip() else []
        # until a page is opened, mailcow repeats all messages since then
        again = everything[:len(self.past)] == self.past
        self.answer, self.past = everything[len(self.past):] if again else everything, everything
        return bool(self.answer) and all(kind == "success" for kind, _ in self.answer)

    def get(self, path, **options):
        return self.web.http.get(self.web.base + path, timeout=60, **options)


def remove_made(api):
    for tag in ("try", "made"):  # a job of the first uses the source of the second
        for kind in reversed(kinds(tag, DOMAIN, OTHER, "uma")):
            if kind.name in {*OBJECTS["user"], *OBJECTS["domain admin"], "relay host"}:
                if kind.name == "alias domain" and tag == "try":
                    kind.mine = {"alias_domain": f"try.{DOMAIN}"}
                found = find(api, kind)
                if found:
                    api.post(f"delete/{kind.delete or kind.add}", [found[kind.key]], kind.name)
    aliases = [a["id"] for a in api.get(f"get/alias/all/{DOMAIN}") or [] if a["address"].startswith(("made-info", "try-out"))]
    if aliases:
        api.post("delete/alias", aliases, "aliases")


def remove_all(api):
    if any(a["username"] == ADMIN for a in api.get("get/domain-admin/all") or []):
        api.post("delete/domain-admin", [ADMIN], ADMIN)
    remove_made(api)
    for name in (DOMAIN, OTHER):
        remove_domain(api, name)


def find(api, kind):
    return next((x for x in api.get(f"get/{kind.list}") or [] if all(x.get(k) == v for k, v in kind.mine.items())), None)


@pytest.fixture(scope="module")
def people(api, lab, new_mailbox):
    """A user, and the domain admin of the same domain"""
    remove_all(api)
    add_domain(api, DOMAIN)
    add_domain(api, OTHER)
    box, password = new_mailbox("uma", DOMAIN), new_password()
    api.post("add/domain-admin", {"username": ADMIN, "password": password, "password2": password, "domains": [DOMAIN, OTHER],
                                  "active": 1}, f"{ADMIN} for {DOMAIN}")
    yield {"user": Me(lab, api, "user", box.address, box.password), "domain admin": Me(lab, api, "domain admin", ADMIN, password),
           "box": box}
    remove_all(api)


def make(api, tag, names):
    """The admin adds these for the mailbox. Returns them with their IDs"""
    result = {}
    for name in [kind.name for kind in kinds(tag, DOMAIN, OTHER, "uma")]:
        if name not in names:
            continue
        source = result["sync source"].id if "sync source" in result else 0
        kind = next(k for k in kinds(tag, DOMAIN, OTHER, "uma", source) if k.name == name)
        api.post(f"add/{kind.add}", kind.data, name)
        kind.id = find(api, kind)[kind.key]
        result[name] = kind
    return result


def requests_of(api, role, password):
    """Everything that needs a right: add, change and delete all kinds of things, and change every setting"""
    # what is changed and deleted belongs to an admin's own work, so it is there no matter what the role may add
    remove_made(api)
    old = make(api, "made", {*OBJECTS[role], "sync source", "relay host"})
    if role == "domain admin":  # an alias that a domain admin could redirect
        api.post("add/alias", {"address": f"made-info@{DOMAIN}", "goto": BOX, "active": 1}, "an alias")
    new = {kind.name: kind for kind in kinds("try", DOMAIN, OTHER, "uma", old["sync source"].id)}
    if role == "domain admin":  # there is only one alias.<domain> in api_objects.py
        new["alias domain"].data["alias_domain"] = f"try.{DOMAIN}"
        new["BCC rule"].data["type"] = "sender"  # the other one is for the same mailbox
        new["sync source"].data |= {"scope": "domain", "domains": [DOMAIN]}  # only an admin can make one for everybody
    for name, right in OBJECTS[role].items():
        yield Request(right, f"add/{new[name].add}", None, new[name].data)
        if name in ("sync source", "alias domain"):
            continue  # a source can only be changed by who made it, and the right for alias domains is only for adding
        for route, attributes, _ in old[name].changes:
            yield Request(right, f"edit/{route}", [old[name].id], attributes)
    for name, right in reversed(OBJECTS[role].items()):
        if name not in ("sync source", "alias domain"):
            yield Request(right, f"delete/{old[name].delete or old[name].add}", [old[name].id], None)
    for route, attributes, _, _ in settings_of(BOX):
        if route in SETTINGS[role]:
            yield Request(SETTINGS[role][route], f"edit/{route}", [BOX], attributes)
    yield Request("pushover", "edit/pushover", [BOX], {"delete": "true"})
    if role == "user":
        yield Request("eas_reset", "delete/eas_cache", [BOX], None)
        yield Request("sogo_profile_reset", "delete/sogo_profile", [BOX], None)
        yield Request("pw_reset", "edit/self", None, {"user_old_pass": password, "pw_recovery_email": OUTSIDE})
        return
    relay, address = int(old["relay host"].id), f"made-info@{DOMAIN}"
    alias = next(a["id"] for a in api.get(f"get/alias/all/{DOMAIN}") if a["address"] == address)
    yield Request("ratelimit", "edit/rl-domain", [DOMAIN], {"rl_value": 7, "rl_frame": "h"})
    yield Request("alias_external_goto", "add/alias", None, {"address": f"try-out@{DOMAIN}", "goto": OUTSIDE, "active": 1})
    yield Request("alias_external_goto", "edit/alias", [alias], {"address": address, "goto": f"{BOX},{OUTSIDE}", "active": 1})
    yield Request("extend_sender_acl", "edit/mailbox", [BOX], {"extended_sender_acl": "boss@partner.test"})
    yield Request("unlimited_quota", "edit/mailbox", [BOX], {"quota": 0})
    yield Request("sogo_access", "edit/mailbox", [BOX], {"sogo_access": 0}, ['"sogo_access":"0"'])
    yield Request("protocol_access", "edit/mailbox", [BOX], {"protocol_access": ["imap"]},
                  ['"smtp_access":"0"', '"pop3_access":"0"', '"sieve_access":"0"', '"eas_access":"0"', '"dav_access":"0"'])
    yield Request("mailbox_relayhost", "edit/mailbox", [BOX], {"relayhost": relay}, [f'"relayhost":"{relay}"'])
    yield Request("domain_desc", "edit/domain", [DOMAIN], {"description": "Written by the domain admin"},
                  ["Written by the domain admin"])


def snapshot(lab):
    """Without times, because mailcow notes a change even if everything stays the same"""
    return {re.sub(r"'20\d\d-\d\d-\d\d \d\d:\d\d:\d\d'", "'time'", line) for line in state(lab)}


def rights_in_mailcow(lab, role):
    return set(on_mailcow(lab, "docker compose exec -T mysql-mailcow sh -c 'mariadb -u$MYSQL_USER -p$MYSQL_PASSWORD "
                               f"$MYSQL_DATABASE -Ne \"SHOW COLUMNS FROM {TABLES[role]}\"' | cut -f1").split()) - {"username"}


# these need more than a request and have a test of their own below
ELSEWHERE = {"user": {"quarantine", "quarantine_attachments"}, "domain admin": {"quarantine", "login_as", "domain_relayhost"}}


@pytest.mark.parametrize("role", ["domain admin", "user"])
def test_forbidden_is_refused(api, lab, people, role):
    """What an admin has forbidden is refused by the server, and what is allowed works

    First everything is forbidden and every request has to fail. Then each right is given alone and has to be enough for
    its own requests. This also counts for somebody who is already logged in."""
    me, holes = people[role], set()
    todo = list(requests_of(api, role, people["box"].password))
    known, covered = rights_in_mailcow(lab, role), {request.right for request in todo} | ELSEWHERE[role] | WITHOUT_EFFECT
    assert not known - covered, f"new rights without a test: {known - covered}"
    me.may()
    before = snapshot(lab)
    done = []
    for request in todo:
        if me.send(request) and not request.stored:
            done.append(request)
            holes.add(f"{role} without {request.right}: {request.route}")
            keep_private(f"{role} without {request.right}: {request.route} {request.attributes}: {me.answer}")
    changes = before ^ snapshot(lab)
    step(f"everything forbidden: {len(todo)} requests for {len({r.right for r in todo})} rights, {len(holes)} not refused")
    if changes:
        keep_private(f"{role} without any right has changed:\n    " + "\n    ".join(sorted(c[:300] for c in changes)))
        holes.add(f"{role} without any right changes something")
    broken = []
    for request in todo:
        me.may(request.right)
        if not me.send(request) and request not in done:  # what was not refused above cannot be done twice
            broken.append(f"{request.right}: {request.route}: {me.answer}")
    now = "\n".join(snapshot(lab) - before).replace('\\"', '"').replace('": ', '":')
    broken += [f"{request.right}: {request.route} was ignored" for request in todo
               if any(text not in now for text in request.stored)]
    step(f"one right at a time: {len(todo)} requests, {len(broken)} do not work")
    for line in broken:
        step(line)
    assert not broken, "an allowed request does not work"
    judge(holes)


@pytest.fixture
def refused(api, lab, peer, people):
    """A mail with an attachment in the quarantine of the user"""
    keep_refused_mail(api)
    msg = new_mail("mallory@peer.test", BOX, subject=f"Wrongly refused {secrets.token_hex(3)}")
    msg.add_attachment(b"The secret plan", maintype="application", subtype="pdf", filename="plan.pdf")
    assert peer.send(msg, BOX, sign=False, source=lab.stranger, helo="stranger.test").code >= 500
    msg.number = str(in_quarantine(api, people["box"])["id"])
    yield msg
    left = [str(q["id"]) for q in api.get("get/quarantine/all") or [] if q["rcpt"] == BOX]
    if left:
        api.post("delete/qitem", left, "of the user")


@pytest.mark.parametrize("role", ["domain admin", "user"])
def test_forbidden_quarantine(api, people, refused, role):
    """Without the right for the quarantine nobody can release or delete a mail in it, also not with the link from the mail"""
    me, box, holes = people[role], people["box"], set()
    todo = [Request("quarantine", "edit/qitem", [refused.number], {"action": "release"}),
            Request("quarantine", "edit/qitem", [refused.number], {"action": "learnspam"}),
            Request("quarantine", "delete/qitem", [refused.number], None)]

    def held():
        return any(str(q["id"]) == refused.number for q in api.get("get/quarantine/all") or [])

    people["user"].may()  # the link counts for the owner of the mailbox, no matter who has opened it
    me.may()
    for request in todo:
        if me.send(request) or not held():
            holes.add(f"{role} without quarantine: {request.route}")
    link = me.get(f"/inc/ajax/qitem_details.php?id={refused.number}&quick_release",
                  allow_redirects=False).headers.get("Location", "")
    if "/qhandler/release/" in link:
        me.web.http.post(me.web.base + link, data={"quick_release": link.rpartition("/")[2], "csrf_token": me.token}, timeout=60)
    with quiet():
        box.never_gets(refused)
    step(f"forbidden: {len(todo)} requests and the link for the release, {len(holes)} not refused, the mail is still held")
    assert held()
    me.may("quarantine")
    assert me.send(todo[0]), me.answer
    step("allowed: released")
    box.wait(refused)
    judge(holes)


def test_forbidden_attachments(people, refused):
    """Without the right for attachments a user cannot open them in the quarantine"""
    me = people["user"]

    def readable():
        found = "The secret plan" in me.get(f"/inc/ajax/qitem_details.php?id={refused.number}&att=0").text
        step(f"open the attachment: {'ok' if found else 'refused'}")
        return found
    me.may("quarantine_attachments")
    assert readable(), "not even with the right"
    me.may()
    judge({"user without quarantine_attachments"} if readable() else set())


@pytest.mark.known_bug("A domain admin who may choose the relay host of a domain can choose one in the web interface, and mailcow "
                       "answers that the domain was changed, but the choice is not stored", patch="relay-host-of-a-domain")
def test_relay_host_of_a_domain(api, people):
    """A domain admin can choose the relay host of a domain if the admin allows it"""
    me = people["domain admin"]
    api.post("add/relayhost", {"hostname": "[made.peer.test]:587", "username": "", "password": ""}, "")
    relay = str(max(int(r["id"]) for r in api.get("get/relayhost/all")))
    change = Request("domain_relayhost", "edit/domain", [DOMAIN], {"relayhost": relay})

    def chosen():
        now = str(api.get(f"get/domain/{DOMAIN}")["relayhost"])
        step(f"mailcow answers {me.answer}, the relay host {'is stored' if now == relay else 'is not stored'}")
        return now == relay
    try:
        me.may()
        me.send(change)
        if chosen():
            pytest.fail("also without the right")  # this is not the known bug
        me.may("domain_relayhost")
        me.send(change)
        assert chosen()
    finally:
        api.post("edit/domain", {"items": [DOMAIN], "attr": {"relayhost": 0}}, f"{DOMAIN} without relay host")
        api.post("delete/relayhost", [relay], "")


def test_forbidden_login_as_a_user(people):
    """A domain admin may only open the account of a user if the admin allows it

    The webmail of others stays closed anyway, as long as ALLOW_ADMIN_EMAIL_LOGIN is off in mailcow.conf."""
    me, holes = people["domain admin"], set()

    def opens(what, address):
        me.login()
        end = me.get(address, allow_redirects=False).headers.get("Location", "")
        page = me.get("/user")
        result = "/SOGo/" in end or page.url.endswith("/user") and BOX in page.text
        step(f"open {what} of a user: {'open' if result else 'refused'}")
        return result
    account, webmail = ("the account", f"/index.php?duallogin={BOX}"), ("the webmail", f"/sogo-auth.php?login={BOX}")
    me.may()
    step("forbidden")
    holes |= {f"domain admin without login_as: {way[0]}" for way in (account, webmail) if opens(*way)}
    me.may("login_as")
    step("allowed")
    assert opens(*account)
    holes |= {"domain admin opens the webmail although it is turned off"} if opens(*webmail) else set()
    me.login()
    judge(holes)
