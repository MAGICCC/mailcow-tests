"""The whole API: manage everything, compare the answers with the documentation, and who may do what"""
import copy
import json
import re
from types import SimpleNamespace

import jsonschema
import pytest
import requests
import yaml

from api_objects import dkim_key, kinds, server_settings, settings_of
from conftest import add_domain, new_password, remove_domain
from helpers import (Api, MailServer, WebLogin, in_quarantine, keep_private, keep_refused_mail, messages, new_mail, on_mailcow,
                     known_holes, step, virus_mail, wait_for)
from state import records, restore_settings, save_settings, state

DOMAIN, OTHER, MINE = "api.test", "second.test", "mine.test"
BOX = f"vera@{DOMAIN}"
TAG = "zulu"  # part of the name of everything that is made here
KINDS = [kind.name for kind in kinds(TAG, DOMAIN, OTHER, "vera")]
DOMAIN_ADMIN = "zulu-other-da"


# --- preparation ---

def find(api, kind):
    """The object in its list, or None"""
    return next((x for x in api.get(f"get/{kind.list}") or [] if all(x.get(k) == v for k, v in kind.mine.items())), None)


def remove_all(api):
    """In the opposite order, because a sync job needs its source"""
    for kind in reversed(kinds(TAG, DOMAIN, OTHER, "vera")):
        found = find(api, kind)
        if found:
            api.post(f"delete/{kind.delete or kind.add}", [found[kind.key]], kind.name)
    if any(a["username"] == DOMAIN_ADMIN for a in api.get("get/domain-admin/all") or []):
        api.post("delete/domain-admin", [DOMAIN_ADMIN], DOMAIN_ADMIN)
    for name in (f"new.{DOMAIN}", DOMAIN, OTHER, MINE):
        remove_domain(api, name)


@pytest.fixture(scope="module")
def base(api, lab, new_mailbox):
    """Two domains, one with a mailbox"""
    remove_all(api)
    add_domain(api, DOMAIN)
    add_domain(api, OTHER)
    vera = new_mailbox("vera", DOMAIN)
    yield SimpleNamespace(vera=vera)
    remove_all(api)


@pytest.fixture(scope="module")
def world(api, base):
    """One of everything. Gives the kinds by name, each with the ID of its object"""
    result = {}
    for name in KINDS:
        source = result["sync source"].id if "sync source" in result else 0
        kind = next(k for k in kinds(TAG, DOMAIN, OTHER, "vera", source) if k.name == name)
        if not find(api, kind):
            api.post(f"add/{kind.add}", kind.data, name)
        kind.id = find(api, kind)[kind.key]
        result[name] = kind
    return result


@pytest.fixture(scope="module")
def description(lab):
    """mailcow's own documentation of its API"""
    spec = yaml.safe_load(requests.get(f"https://{lab.web}/api/openapi.yaml", verify=False, timeout=60).text)
    routes = SimpleNamespace(spec=spec, read=[], write=[])
    for path, methods in spec["paths"].items():
        path = path.removeprefix("/api/v1/")
        routes.read += [path] if "get" in methods else []
        routes.write += [path] if "post" in methods else []
    step(f"documented routes: {len(routes.read)} for reading, {len(routes.write)} for changes")
    return routes


# --- manage everything ---

@pytest.mark.parametrize("name", KINDS)
def test_manage(api, base, name):
    """Everything can be added, read, changed and deleted through the API"""
    source = 0
    if name == "sync job":
        old = next(k for k in kinds(TAG, DOMAIN, OTHER, "vera") if k.name == "sync source")
        if not find(api, old):
            api.post("add/syncjob_source", old.data, "its source")
        source = find(api, old)["id"]
    kind = next(k for k in kinds(TAG, DOMAIN, OTHER, "vera", source) if k.name == name)
    api.post(f"add/{kind.add}", kind.data)
    made = find(api, kind)
    assert made, f"not in get/{kind.list}"
    number = made[kind.key]
    if kind.one and name != "app password":  # that one is broken, see test_read_one_app_password
        one = api.get(f"get/{kind.one.format(number)}")
        step(f"get/{kind.one.format(number)}: {len(one)} values")
        # some have a field "0" without a value, which means nothing
        assert {k: v for k, v in made.items() if k in one} == {k: v for k, v in one.items() if k != "0"}
    for route, attributes, expected in kind.changes:
        before = made
        api.post(f"edit/{route}", {"items": [number], "attr": attributes})
        made = find(api, kind)
        changed = {k: v for k, v in made.items() if before.get(k) != v and k != "modified" and "secret" not in k}
        step(f"changed: {changed or 'nothing that the list shows'}")
        assert {k: made[k] for k in expected} == expected
    api.post(f"delete/{kind.delete or kind.add}", [number])
    assert not find(api, kind), "still there"


def test_settings_of_a_mailbox(api, base):
    """Every setting of a mailbox can be changed through the API"""
    for route, attributes, read, expected in settings_of(BOX):
        api.post(f"edit/{route}", {"items": [BOX], "attr": attributes})
        if read:
            now = api.get(f"get/{read}")
            step(f"get/{read}: {', '.join(f'{k} {now[k]}' for k in expected)}")
            assert {k: now[k] for k in expected} == expected


def test_settings_of_the_server(api, lab, base):
    """Every setting of the server can be changed through the API, and is stored"""
    save_settings(lab)
    sync = api.get("get/imapsync_settings")
    try:
        before = state(lab)
        for route, items, attributes in server_settings(TAG, DOMAIN):
            if route == "imapsync_settings":  # certainly another number than now
                attributes["max_parallel"] = sync["max_parallel"] + 1
            api.post(f"edit/{route}", {"items": items, "attr": attributes} if items else {"attr": attributes})
            now = state(lab)
            stored = sorted({re.split(" = |: ", line)[0] for line in now - before})
            if route != "rspamd-map":  # that is a file
                step(f"stored: {', '.join(stored) or 'nothing'}")
                assert stored
            before = now
        page = requests.get(f"https://{lab.web}/", verify=False, timeout=60)
        step(f"login page: {'has' if f'<title>{TAG}</title>' in page.text else 'does not have'} the new title")
        assert f"<title>{TAG}</title>" in page.text
        assert str(api.get("get/passwordpolicy")["length"]) == "9"
        assert api.get("get/identity-provider")["client_id"] == TAG
    finally:
        restore_settings(lab)  # what is in Redis. The others are in the database
        api.post("edit/imapsync_settings", {"attr": sync}, "as before")
        api.post("delete/identity-provider", {}, "identity provider")
        api.post("delete/service_settings/acme", ["ADDITIONAL_SAN"], "back to mailcow.conf")


def test_password_policy(api, base):
    """A password that is too short for the policy is refused"""
    before = api.get("get/passwordpolicy")
    api.post("edit/passwordpolicy", {"attr": {"length": 30}}, "at least 30 characters")
    try:
        answer = api.http.post(f"{api.base}add/mailbox", timeout=60, json={
            "local_part": f"{TAG}-short", "domain": DOMAIN, "password": "Short-1234567", "password2": "Short-1234567", "quota": 10,
            "active": 1})
        step(f"new mailbox with 13 characters: {messages(answer.json())[0]['msg']}")
        assert not api.get(f"get/mailbox/{TAG}-short@{DOMAIN}")
    finally:
        api.post("edit/passwordpolicy", {"attr": {"length": before["length"]}}, f"at least {before['length']} again")


def test_dkim_keys(api, base):
    """DKIM keys can be made, copied and deleted"""
    api.post("delete/dkim", [OTHER], OTHER)
    assert not api.get(f"get/dkim/{OTHER}")
    api.post("add/dkim", {"domains": OTHER, "dkim_selector": "fresh", "key_size": 2048}, OTHER)
    fresh = api.get(f"get/dkim/{OTHER}")
    step(f"{OTHER}: selector {fresh['dkim_selector']}, {fresh['length']} bits")
    assert fresh["dkim_selector"] == "fresh" and str(fresh["length"]) == "2048"
    api.post("delete/dkim", [OTHER], OTHER)
    api.post("add/dkim_duplicate", {"from_domain": DOMAIN, "to_domain": [OTHER]}, f"{DOMAIN} -> {OTHER}")
    assert api.get(f"get/dkim/{OTHER}")["pubkey"] == api.get(f"get/dkim/{DOMAIN}")["pubkey"]


@pytest.mark.known_bug("A valid DKIM key is refused now and then. Making another key before leaves an error behind in the PHP "
                       "process, and the import takes that for an error of its own", patch="dkim-import")
def test_import_dkim_keys(api, base):
    """A DKIM key that was made elsewhere can be imported"""
    refused = 0
    for number in range(15):
        api.http.post(f"{api.base}delete/dkim", json=[OTHER], timeout=60)
        api.http.post(f"{api.base}add/dkim", json={"domains": OTHER, "dkim_selector": "fresh", "key_size": 2048}, timeout=60)
        answer = messages(api.http.post(f"{api.base}add/dkim_import", timeout=60, json={
            "domain": OTHER, "dkim_selector": f"own{number}", "private_key_file": dkim_key(), "overwrite_existing": 1}).json())
        if answer[0]["type"] == "success":
            assert api.get(f"get/dkim/{OTHER}")["dkim_selector"] == f"own{number}"
        elif not refused:
            step(f"import {number + 1}: {answer[0]['msg']}")
        refused += answer[0]["type"] != "success"
    step(f"15 valid keys, {refused} refused")
    assert refused == 0


def test_mta_sts(api, base, lab):
    """The MTA-STS policy that is set through the API is published for other mail servers"""
    def policy():
        r = requests.get(f"https://{lab.mail}/.well-known/mta-sts.txt", headers={"Host": f"mta-sts.{OTHER}"}, verify=False,
                         timeout=60)
        step(f"https://mta-sts.{OTHER}/.well-known/mta-sts.txt: HTTP {r.status_code}, {', '.join(r.text.split(chr(10)))}")
        return r.text
    api.post("add/mta-sts", {"domain": OTHER, "version": "stsv1", "mode": "testing", "mx": "mail.cow.test", "max_age": 86400,
                             "active": 1}, OTHER)
    assert "mode: testing" in policy()
    api.post("edit/mta-sts", {"items": [OTHER], "attr": {"version": "stsv1", "mode": "enforce", "mx": "mail.cow.test",
                                                         "max_age": 604800, "active": 1}}, OTHER)
    text = policy()
    assert "mode: enforce" in text and "mx: mail.cow.test" in text and "max_age: 604800" in text


def test_tags(api, base):
    """Domains and mailboxes can be found by their tags, and tags can be removed"""
    api.post("edit/domain", {"items": [OTHER], "attr": {"tags": [TAG, "blue"]}}, f"tags {TAG}, blue")
    api.post("edit/mailbox", {"items": [BOX], "attr": {"tags": [TAG]}}, f"tag {TAG}")
    assert [d["domain_name"] for d in api.get(f"get/domain/all?tags={TAG}")] == [OTHER]
    assert [m["username"] for m in api.get(f"get/mailbox/all?tags={TAG}")] == [BOX]
    api.post(f"delete/domain/tag/{OTHER}", [TAG], TAG)
    api.post(f"delete/mailbox/tag/{BOX}", [TAG], TAG)
    left = api.get(f"get/domain/{OTHER}")["tags"]
    step(f"tags of {OTHER}: {left}, domains with the tag {TAG}: {api.get(f'get/domain/all?tags={TAG}') or 'none'}")
    assert left == ["blue"] and not api.get(f"get/mailbox/all?tags={TAG}")


@pytest.mark.known_bug("A deleted domain leaves its footer, the recipient for copies of quota warnings, the permission of others to send "
                       "as this domain, and the settings for tagged mail. A new domain with this name gets them again. Up to "
                       "2026-12a also alias domains, BCC rules and the DKIM key", patch="deleted-domain-leftovers")
def test_deleted_domain_leaves_nothing(api, base, lab, new_mailbox):
    """After a domain was deleted nothing of it is left, so that a new domain with this name starts empty

    One of everything that belongs to a domain is made before. Only the log may still mention it."""
    name = "gone.test"
    save_settings(lab)

    def leftovers():
        """What mentions the domain in the database, in Redis and in the mail folder, without secrets"""
        found = {line for line in state(lab) if name in line}
        for folder in on_mailcow(lab, "docker compose exec -T dovecot-mailcow ls /var/vmail").split():
            if name in folder and not folder.startswith("_"):
                found.add(f"mail folder: {folder}")
        return sorted({re.split(r"[:=]", line)[0].strip() for line in found})
    try:
        add_domain(api, name, tags=["customer"])
        # left over from an earlier run. mailcow only shows them again when the domain exists
        rules = [rule["id"] for rule in api.get("get/bcc/all") or [] if name in rule["local_dest"]]
        if rules:
            api.post("delete/bcc", rules, f"of an earlier {name}")
        box = new_mailbox("vera", name)
        of_domain = ("domain admin", "alias", "alias domain", "temporary address", "app password", "BCC rule", "rule of a domain",
                     "rule of a mailbox", "group", "filter")
        for kind in kinds("gone", name, OTHER, "vera"):
            if kind.name in of_domain:
                api.post(f"add/{kind.add}", kind.data, kind.name)
        for route, attributes, _, _ in settings_of(box.address):
            api.post(f"edit/{route}", {"items": [box.address], "attr": attributes})
        api.post("add/bcc", {"local_dest": name, "bcc_dest": "boss@peer.test", "type": "sender", "active": "1"},
                 f"for all of {name}")
        api.post("add/mta-sts", {"domain": name, "version": "stsv1", "mode": "testing", "mx": "mail.cow.test", "max_age": 86400,
                                 "active": 1}, name)
        api.post("edit/rl-domain", {"items": [name], "attr": {"rl_value": 7, "rl_frame": "h"}}, name)
        api.post("edit/domain/footer", {"items": [name], "attr": {"html": "<p>Old company</p>", "plain": "Old company"}}, name)
        api.post("edit/quota_notification_bcc", {"items": ["quota_bcc"], "attr": {
            "domain": name, "bcc_rcpt": "boss@peer.test", "active": "1"}}, name)
        api.post("edit/mailbox", {"items": [BOX], "attr": {"sender_acl": [f"@{name}"]}}, f"{BOX} may send as everybody of {name}")
        step(f"stored in: {', '.join(leftovers())}")
        api.post("delete/mailbox", [box.address], box.address)
        api.post("delete/domain", [name], name)
        left = leftovers()
        step(f"left: {', '.join(left) or 'nothing'}")
        assert not left
    finally:
        remove_domain(api, name)
        api.post("edit/mailbox", {"items": [BOX], "attr": {"sender_acl": ["default"]}}, BOX)
        restore_settings(lab)


def test_search(api, base):
    """The search for the tables of the web interface finds and sorts"""
    def search(what, column, text, start=0, length=10):
        r = api.http.post(f"{api.base}search/{what}", timeout=60, json={
            "draw": 1, "start": start, "length": length, "search": {"value": text}, "order": [{"column": 0, "dir": "desc"}],
            "columns": [{"data": column, "searchable": True, "orderable": True, "search": {"value": ""}}]}).json()
        found = [row.get("domain_name") or row.get("username") for row in r["data"]]
        step(f"search/{what} \"{text}\" from {start}: {r['recordsFiltered']} of {r['recordsTotal']}, {found}")
        return found
    assert search("domain", "domain_h_name", OTHER) == [OTHER]
    assert set(search("domain", "domain_h_name", ".test")) >= {OTHER, DOMAIN}
    assert search("mailbox", "username", BOX) == [BOX]
    assert search("mailbox", "username", "nobody-has-this-name") == []


def send_through(api, base, lab, name, password):
    """Sends a mail to a domain that has a transport. Returns the login that the other server got"""
    msg = new_mail(BOX, f"someone@{name}")
    with MailServer(lab.stranger, 2526, "hub.test", cert=(lab.home / "peer/tls.crt", lab.home / "peer/tls.key"),
                    login=("me", password)) as hub:
        api.post("add/transport", {"destination": name, "nexthop": f"[{lab.stranger}]:2526", "username": "me",
                                   "password": password, "is_mx_based": "0", "active": "1"}, name)
        number = next(t["id"] for t in api.get("get/transport/all") if t["destination"] == name)
        try:
            assert base.vera.send(msg, f"someone@{name}").code == 250
            return hub.wait(msg, timeout=20).login
        finally:
            api.post("delete/transport", [number], name)


def test_transport(api, base, lab):
    """A transport sends the mail for one domain through another server, with login"""
    assert send_through(api, base, lab, "viatransport.test", new_password()) == "me"


@pytest.mark.known_bug("A colon in the password of a relay host or transport is stored as \"\\:\". Postfix sends the backslash too, "
                       "the other server refuses the login and the mail is not delivered", patch="relay-hosts")
def test_transport_password_with_colon(api, base, lab):
    """The login to another server also works if the password has a colon"""
    assert send_through(api, base, lab, "viacolon.test", "with:colon") == "me"


@pytest.mark.known_bug("After adding a relay host or a transport, the message does not say which one", patch="relay-hosts")
def test_messages_have_the_name(api, base):
    """The message after adding something has its name"""
    without = []
    for kind in kinds(TAG, DOMAIN, OTHER, "vera"):
        if kind.name in ("relay host", "transport", "alias", "recipient map", "TLS rule", "resource"):
            answer = api.post(f"add/{kind.add}", kind.data, kind.name)
            api.post(f"delete/{kind.delete or kind.add}", [find(api, kind)[kind.key]], kind.name)
            if any("" in m["msg"] for m in answer if isinstance(m["msg"], list)):
                without.append(kind.name)
    step(f"messages without a name: {', '.join(without) or 'none'}")
    assert not without


def test_mail_queue(api, base):
    """Waiting mail can be read, held back, sent on and deleted through the API"""
    def queue(state=None):
        found = [m for m in api.get("get/mailq/all") if "someone@plain.test" in str(m["recipients"])]
        return [m for m in found if not state or m["queue_name"] == state]
    old = [m["queue_id"] for m in queue()]
    if old:
        api.post("delete/mailq", old, "left over from another test")
    subject = f"Waiting {TAG}"
    assert base.vera.send(new_mail(BOX, "someone@plain.test", subject=subject), "someone@plain.test").code == 250
    number = wait_for("the mail waits, because nobody answers at plain.test", lambda: queue("deferred"), 60)[0]["queue_id"]
    content = api.http.get(f"{api.base}get/postcat/{number}", timeout=60).text
    step(f"get/postcat: {len(content)} characters, {'with' if subject in content else 'without'} the subject")
    assert subject in content
    api.post("edit/mailq", {"items": [number], "attr": {"action": "hold"}}, "hold")
    wait_for("the mail is held back", lambda: queue("hold"), 20)
    api.post("edit/mailq", {"items": [number], "attr": {"action": "unhold"}}, "unhold")
    wait_for("the mail waits again", lambda: queue() and not queue("hold"), 20)
    api.post("delete/mailq", [queue()[0]["queue_id"]], "delete")
    wait_for("the mail is gone", lambda: not queue(), 20)


def test_login_for_domain_admins(api, base, lab):
    """The API can give a domain admin a login without password, which works once"""
    password = new_password()
    api.post("add/domain-admin", {"username": f"{TAG}-sso", "password": password, "password2": password, "domains": [OTHER],
                                  "active": 1}, f"{TAG}-sso")
    try:
        answer = api.http.post(f"{api.base}add/sso/domain-admin", json={"username": f"{TAG}-sso"}, timeout=60).json()
        for attempt, good in ((1, True), (2, False)):
            http = requests.Session()
            http.verify = False
            r = http.get(f"https://{lab.web}/domainadmin/mailbox", params={"sso_token": answer["token"]}, timeout=60)
            inside = f"{TAG}-sso" in r.text and "pass_user" not in r.text
            step(f"open the link, time {attempt}: {'logged in' if inside else 'login page'}")
            assert inside == good
    finally:
        api.post("delete/domain-admin", [f"{TAG}-sso"], f"{TAG}-sso")


def test_ban_list(api, base, lab):
    """The public list of banned addresses has a secret link that can be changed"""
    def get(number):
        r = requests.get(f"https://{lab.web}/f2b-banlist", params={"id": number}, verify=False, timeout=60)
        step(f"open the list: HTTP {r.status_code}")
        return r.status_code
    old = api.get("get/fail2ban")["banlist_id"]
    assert get(old) == 200
    api.post("edit/fail2ban/banlist", {"items": [old]}, "new link")
    assert get(old) == 404 and get(api.get("get/fail2ban")["banlist_id"]) == 200


# --- the documentation ---

@pytest.fixture(scope="module")
def visits(api, lab, base, world, description, peer):
    """An address for every documented read route, with something to show"""
    vera = base.vera
    keep_refused_mail(api)
    assert peer.send(virus_mail("paul@peer.test", BOX, subject=f"{TAG} virus"), BOX).code >= 500
    refused = in_quarantine(api, vera)["id"]
    assert vera.send(new_mail(BOX, "someone@plain.test"), "someone@plain.test").code == 250
    waiting = wait_for("a mail in the queue", lambda: api.get("get/mailq/all"), 30)[0]
    vera.can_log_in()
    container = on_mailcow(lab, "docker ps -q --no-trunc | head -1")
    ids = {kind.one.partition("/{")[0]: kind.id for kind in world.values() if kind.one}
    ids |= {"mailbox": BOX, "domain": DOMAIN, "quarantine": refused, "status/container": container, "service_settings": "acme",
            "presets": "rspamd", "global_filters": "prefilter"}
    general = {"mailbox": BOX, "username": BOX, "domain": DOMAIN, "domains": DOMAIN, "count": 20, "days": 7,
               "qid": waiting["queue_id"]}
    result = {}
    for route in description.read:
        route = route.removeprefix("get/")
        start = route.partition("/{")[0]
        first = re.sub(r"\{\w+}", str(ids[start]), route, count=1) if start in ids else route
        result[route] = [re.sub(r"\{(\w+)}", lambda m: str(general[m[1]]), first)]
        if route.endswith("{id}") and start != "status/container" and f"get/{start}/all" not in description.read:
            result[route].append(f"{start}/all")
    return result


NOT_JSON = {"postcat/{qid}"}  # documented as text
BROKEN = {"app-passwd/{id}"}  # test_read_one_app_password


def test_answers_are_as_documented(api, visits, description):
    """Every read route answers what mailcow's documentation promises"""
    wrong, empty = [], []
    for route, addresses in visits.items():
        if route in NOT_JSON | BROKEN:
            continue
        answer = description.spec["paths"][f"/api/v1/get/{route}"]["get"]["responses"]["200"]
        if "$ref" in answer:
            answer = description.spec["components"]["responses"][answer["$ref"].rpartition("/")[2]]
        documented = answer.get("content", {}).get("application/json", {}).get("schema", {})
        schema = {"components": description.spec["components"], **documented}
        for address in addresses:
            r = api.http.get(f"{api.base}get/{address}", timeout=120)
            if r.elapsed.total_seconds() > 5:
                step(f"get/{route} took {r.elapsed.total_seconds():.0f} s")
            try:  # a mailbox from before 2026-12-22 can have no value here, and it keeps that after an update
                data = json.loads(re.sub(r'("recovery_email":\s*)null', r'\1""', r.text))
            except ValueError:
                wrong.append(f"{address}: HTTP {r.status_code}, no JSON")
                continue
            if data in ({}, []):  # allowed if there is nothing
                empty.append(address)
                continue
            for error in jsonschema.Draft202012Validator(schema).iter_errors(data):
                # not the value itself, it can be private and the report is public
                wrong.append(f"{route}: {'/'.join(map(str, error.absolute_path))} should be {error.validator} "
                             f"{str(error.validator_value)[:100]}")
    step(f"asked {sum(map(len, visits.values()))} addresses of {len(visits)} routes, {len(empty)} had nothing to show")
    step(f"nothing to show: {', '.join(sorted(empty))}")
    for line in wrong[:30]:
        step(line)
    assert not wrong


@pytest.mark.known_bug("get/app-passwd/<id> always ends with an error and an empty answer. mailcow's documentation already says "
                       "that it is broken", patch="api-app-password")
def test_read_one_app_password(api, world):
    """A single app password can be read"""
    number = world["app password"].id
    r = api.http.get(f"{api.base}get/app-passwd/{number}", timeout=60)
    step(f"get/app-passwd/{number}: HTTP {r.status_code}, {len(r.content)} bytes")
    assert r.content
    assert r.json()["name"] == f"{TAG} phone"


@pytest.mark.known_bug("get/status/container/<id> waits for a minute if the container does not exist any more. An open dashboard "
                       "does that after an update, because the containers have new IDs then", patch="unknown-container")
def test_statistics_of_an_unknown_container(api):
    """Asking for the statistics of a container that does not exist is answered right away"""
    try:
        took = api.http.get(f"{api.base}get/status/container/{'0' * 64}", timeout=20).elapsed.total_seconds()
    except requests.exceptions.ReadTimeout:
        took = None
    step(f"answer: {f'after {took:.1f} s' if took else 'none after 20 s'}")
    assert took


def test_unknown_names(api, visits):
    """Asking for something that does not exist gives an empty answer, and never something else"""
    wrong = []
    for route in visits:
        # test_api_unknown_domain_has_no_mailboxes is about the first one, and the others always have an answer
        if "{" not in route or route.startswith(("mailbox/all", "mailbox/reduced", "logs/", "presets", "service_settings",
                                                 "global_filters", "postcat", "status", "spam-score", "app-passwd/{id}",
                                                 "reset-last-login")):
            continue
        address = route.replace("{days}", "7")
        for unknown in ("987654", "nobody@nowhere.test", "nowhere.test"):
            text = api.http.get(f"{api.base}get/{re.sub(r'{[^}]+}', unknown, address)}", timeout=60).text
            data = json.loads(text) if text else None
            if isinstance(data, dict):
                data = {k: v for k, v in data.items() if v not in (None, "", [], {}, 0, False, unknown)}
            if data:
                wrong.append(f"{route} with {unknown}: {', '.join(data) if isinstance(data, dict) else f'{len(data)} entries'}")
    step(f"asked for unknown things on {len([r for r in visits if '{' in r])} routes")
    for line in wrong:
        step(line)
    assert not wrong


# --- wrong requests ---

def wrong_requests(kind):
    """The request to add something, each time with one mistake"""
    yield "nothing at all", {}
    for name in kind.data:
        without = {k: v for k, v in kind.data.items() if k != name}
        yield f"without {name}", without
        for what, value in (("a list", [["x"]]), ("nothing", None), ("a very long text", "x" * 6000)):
            yield f"{name} is {what}", {**copy.deepcopy(without), name: value}


@pytest.mark.known_bug("If a value is missing, too long or of the wrong type, many routes answer with an empty page and HTTP 200, so "
                       "a script takes it for a success. The error shows up in the answer to the next request",
                       patch="api-error-messages")
def test_mistakes_get_an_error_message(api, base):
    """Every wrong request is answered with an error message"""
    silent = {}
    try:
        for kind in kinds("oops", DOMAIN, OTHER, "vera", 0):
            for mistake, data in wrong_requests(kind):
                r = api.http.post(f"{api.base}add/{kind.add}", json=data, timeout=60)
                if not r.text.strip().startswith(("{", "[")):
                    silent.setdefault(kind.name, []).append(mistake)
                elif "success" in r.text:
                    remove_oops(api)
        for name, mistakes in silent.items():
            step(f"no answer when adding a {name}: {', '.join(mistakes[:6])}" + (" ..." if len(mistakes) > 6 else ""))
        step(f"{sum(map(len, silent.values()))} wrong requests without an answer")
    finally:
        remove_oops(api)
    assert not silent


def remove_oops(api):
    """What was made in spite of the mistake"""
    for kind in reversed(kinds("oops", DOMAIN, OTHER, "vera")):
        ids = [x[kind.key] for x in api.get(f"get/{kind.list}") or [] if "oops" in str(x)]
        if ids:
            api.http.post(f"{api.base}delete/{kind.delete or kind.add}", json=ids, timeout=60)


@pytest.mark.known_bug("An empty request creates a temporary address without domain, and an OAuth2 app without address",
                       patch="api-empty-requests")
def test_empty_requests_create_nothing(api, lab, base):
    """Nothing is created if a request has no data"""
    before = state(lab)
    for route in dict.fromkeys(kind.add for kind in kinds(TAG, DOMAIN, OTHER, "vera")):
        api.http.post(f"{api.base}add/{route}", json={}, timeout=60)
    new = sorted(line.partition(":")[0] for line in state(lab) - before)
    step(f"new in the database: {', '.join(new) or 'nothing'}")
    on_mailcow(lab, ". ./mailcow.conf; docker compose exec -T mysql-mailcow mysql -u$DBUSER -p$DBPASS $DBNAME -e "
                    "\"DELETE FROM spamalias WHERE address LIKE '%@'; DELETE FROM oauth_clients WHERE redirect_uri = '' OR "
                    "redirect_uri IS NULL\" 2>/dev/null")
    assert not new


# --- who may do what ---

def all_changes(description, world, mail):
    """A request for every kind of change to the objects of others: (route, items, attributes)"""
    source = world["sync source"].id
    for kind in kinds("yankee", DOMAIN, OTHER, "vera", source):
        yield f"add/{kind.add}", None, kind.data
    for kind in world.values():
        for route, attributes, _ in kind.changes:
            yield f"edit/{route}", [kind.id], attributes
    for route, attributes, _, _ in settings_of(BOX):
        yield f"edit/{route}", [BOX], attributes
    for route, items, attributes in server_settings("yankee", DOMAIN):
        yield f"edit/{route}", items or ["none"], attributes
    account = {"password": (password := new_password()), "password2": password}
    sts = {"version": "stsv1", "mode": "testing", "mx": "mail.yankee.test", "max_age": 86400, "active": 1}
    yield "add/sso/domain-admin", None, {"username": f"{TAG}-da"}
    yield "add/dkim", None, {"domains": OTHER, "dkim_selector": "yankee", "key_size": 2048}
    yield "add/dkim_duplicate", None, {"from_domain": DOMAIN, "to_domain": [OTHER, MINE]}
    yield "add/dkim_import", None, {"domain": DOMAIN, "dkim_selector": "yankee", "private_key_file": dkim_key(),
                                    "overwrite_existing": 1}
    yield "add/mta-sts", None, {"domain": DOMAIN, **sts}
    yield "add/global-filter", None, {"filter_type": "prefilter", "script_data": "# yankee\nkeep;"}
    yield "edit/mta-sts", [DOMAIN], sts
    yield "edit/admin", ["admin"], {"active": 1, **account}
    yield "edit/rename-mbox", [BOX], {"domain": DOMAIN, "old_local_part": "vera", "new_local_part": "yankee"}
    yield "edit/domain/footer", [DOMAIN], {"html": "yankee", "plain": "yankee", "skip_replies": 0, "exclude": []}
    yield "edit/qitem", [str(mail.refused)], {"action": "release"}
    yield "edit/mailq", [mail.waiting], {"action": "hold"}
    yield "edit/fail2ban/banlist", [mail.banlist], {}
    yield "edit/syncjob/run_next", [world["sync job"].id], {}
    yield "edit/syncjob_source/refresh_token", [source], {}
    yield "edit/pushover-test", [BOX], {}
    yield "edit/service_job/acme", ["none"], {}
    yield "edit/identity-provider-sync", ["none"], {"mode": "full"}
    yield "edit/identity-provider-test", ["none"], {"authsource": "keycloak", "server_url": "https://yankee.test", "realm": "x",
                                                    "client_id": "x", "client_secret": "x"}
    for route, item in (("mailq", mail.waiting), ("rlhash", "RLyankee"), ("eas_cache", BOX), ("sogo_profile", BOX),
                        ("dkim", DOMAIN), (f"domain/tag/new.{DOMAIN}", "customer"), (f"mailbox/tag/{TAG}-new@{DOMAIN}", "sales"),
                        ("identity-link", BOX), ("identity-provider", "x"), ("service_settings/acme", "ADDITIONAL_SAN"),
                        ("qitem", str(mail.refused))):
        yield f"delete/{route}", [item], None
    for kind in reversed(world.values()):
        yield f"delete/{kind.delete or kind.add}", [kind.id], None


@pytest.fixture(scope="module")
def others(api, lab, base, world, visits, new_mailbox):
    """A domain admin and a user of another domain, both with every right that an admin can give them"""
    add_domain(api, MINE)
    max_ = new_mailbox("max", MINE)
    password = new_password()
    api.post("add/domain-admin", {"username": DOMAIN_ADMIN, "password": password, "password2": password, "domains": [MINE],
                                  "active": 1}, f"{DOMAIN_ADMIN} for {MINE}")
    columns = on_mailcow(lab, ". ./mailcow.conf; for t in da_acl user_acl; do docker compose exec -T mysql-mailcow mysql "
                              "-u$DBUSER -p$DBPASS $DBNAME -Ne \"SHOW COLUMNS FROM $t\" 2>/dev/null | cut -f1 | grep -v "
                              "username | paste -sd,; done").split("\n")
    api.post("edit/da-acl", {"items": [DOMAIN_ADMIN], "attr": {"da_acl": columns[0].split(",")}}, "all rights")
    api.post("edit/user-acl", {"items": [max_.address], "attr": {"user_acl": columns[1].split(",")}}, "all rights")
    mail = SimpleNamespace(refused=visits["quarantine/{id}"][0].rpartition("/")[2],
                           waiting=visits["postcat/{qid}"][0].rpartition("/")[2], banlist=api.get("get/fail2ban")["banlist_id"])
    return {"domain admin": SimpleNamespace(name=DOMAIN_ADMIN, web=WebLogin(lab.web, DOMAIN_ADMIN, password), mail=mail,
                                            page="/domainadmin/mailbox"),
            "user": SimpleNamespace(name=max_.address, web=WebLogin(lab.web, max_.address, max_.password, page="/"), mail=mail,
                                    page="/user")}


# what everybody with the right for sync jobs may use, and the templates for new domains and mailboxes
FOR_ALL = {"user": ("syncjob_source/",), "domain admin": ("syncjob_source/", "domain/template/", "mailbox/template/")}


@pytest.mark.parametrize("role", ["domain admin", "user"])
def test_reading_what_belongs_to_others(others, visits, role):
    """Nobody can read the data of other domains or of the server through the API"""
    me, leaks = others[role], set()
    foreign = re.compile(rf"{DOMAIN}|{OTHER}|{TAG}(?!-other)|192\.0\.2\.\d+")
    for route, addresses in visits.items():
        for address in addresses:
            r = me.web.http.get(f"{me.web.base}/api/v1/get/{address}", timeout=60)
            if foreign.search(r.text) and not address.startswith(FOR_ALL[role]):
                leaks.add(f"{role} reads get/{route}")
    step(f"asked for {sum(map(len, visits.values()))} things that belong to others")
    judge(leaks)


@pytest.mark.parametrize("role", ["domain admin", "user"])
def test_changing_what_belongs_to_others(api, lab, others, world, description, role):
    """Nobody can change other domains or the server through the API"""
    me, used = others[role], set()
    before = state(lab)
    for route, items, attributes in all_changes(description, world, me.mail):
        r = me.web.post(route, me.page, items=items, attr=attributes)
        used.add(route)
        # otherwise the request was not understood, and that would prove nothing
        assert r.status_code in (200, 403, 500) and "Cannot find attributes" not in r.text, f"{route}: HTTP {r.status_code}"
    after = state(lab)
    # users may make things of their own, like a sync source
    changes = [line for line in before ^ after if line in before or me.name not in line or DOMAIN in line]
    step(f"tried {len(used)} routes with {'the right of the own domain' if role == 'domain admin' else 'the rights of a user'}")
    if changes:
        keep_private(f"{role} has changed something that belongs to others:\n    " + "\n    ".join(c[:300] for c in changes))
    judge({f"{role} changes something that belongs to others"} if changes else set())


def judge(holes):
    """The reports are public, so a new hole is only written down on the client VM"""
    new = holes - known_holes()
    for hole in new:
        keep_private(hole)
    step("all of it was refused" if not holes else f"not refused: {len(holes)}, of these already known: {len(holes) - len(new)}")
    how_many = len(new)
    assert how_many == 0, "somebody can do too much. What, is only in ~/e2e-private.txt on the client VM"


def test_without_key(api, lab, description):
    """Without a login the API gives nothing and changes nothing"""
    before, answers = state(lab), {}
    http = requests.Session()
    http.verify = False
    for routes, method in ((description.read, "GET"), (description.write, "POST")):
        for route in routes:
            r = http.request(method, f"{api.base}{re.sub(r'{[^}]+}', 'all', route)}", timeout=60,
                             json={"items": ["all"], "attr": {"active": 0}} if method == "POST" else None)
            harmless = r.status_code in (401, 403) or r.text in ("", "{}", "[]")
            answers.setdefault("refused or empty" if harmless else "answered", []).append(route)
    step(", ".join(f"{len(routes)} routes {what}" for what, routes in answers.items()))
    assert "answered" not in answers, answers["answered"]
    assert state(lab) == before


def test_read_only_key_everywhere(api, lab, base, description, visits):
    """With a read-only key every change is refused, and no other key can be read"""
    api.post("add/api-key", {"description": f"{TAG} reader", "access": "ro", "skip_ip_check": 1, "active": 1}, f"{TAG} reader")
    key = next(k for k in api.get("get/api-key/all") if k["description"] == f"{TAG} reader")
    try:
        reader, before = Api(lab.web, key["api_key"]), state(lab)
        codes = {route: reader.http.post(f"{reader.base}{re.sub(r'{[^}]+}', 'all', route)}", timeout=60,
                                         json={"items": ["all"], "attr": {"active": 0}}).status_code
                 for route in description.write if not route.startswith("search/")}
        step(f"changes: {sum(code == 403 for code in codes.values())} of {len(codes)} refused")
        assert set(codes.values()) == {403}, {route: code for route, code in codes.items() if code != 403}
        assert state(lab) == before
        # Dovecot remembers passwords for a while, and only a new check is written down
        on_mailcow(lab, "docker compose exec -T dovecot-mailcow doveadm auth cache flush")
        assert base.vera.can_log_in()
        wait_for("mailcow has written down this login", lambda: any(BOX in line for line in records(lab)), 20)
        past = records(lab)
        keys = {k["api_key"] for k in api.get("get/api-key/all")} | {lab.api_key}
        # the route for the address of the server asks another server, which can take a while
        texts = [reader.http.get(f"{reader.base}get/{a}", timeout=120).text for all_ in visits.values() for a in all_]
        found = sum(any(k in text for k in keys) for text in texts)
        step(f"read {len(texts)} things, keys in them: {found}")
        assert found == 0
        judge({"a read-only key changes something"} if state(lab) != before or past - records(lab) else set())
    finally:
        api.post("delete/api-key", [key["id"]], f"{TAG} reader")


def test_wrong_method_and_broken_requests(api, lab, description):
    """Requests with the wrong method, broken JSON or an unknown address change nothing"""
    before, wrong = state(lab), []
    for route in description.write:
        address = f"{api.base}{re.sub(r'{[^}]+}', 'all', route)}"
        r = api.http.get(address, timeout=60)
        if r.status_code != 405 and '"error"' not in r.text:
            wrong.append(f"GET {route}: HTTP {r.status_code} {r.text[:80]!r}")
        r = api.http.post(address, data="{broken", headers={"Content-Type": "application/json"}, timeout=60)
        if r.status_code != 400:
            wrong.append(f"broken JSON to {route}: HTTP {r.status_code} {r.text[:80]!r}")
    for route in description.read:
        r = api.http.post(f"{api.base}{re.sub(r'{[^}]+}', 'all', route)}", json={}, timeout=60)
        if r.status_code != 405:
            wrong.append(f"POST {route}: HTTP {r.status_code} {r.text[:80]!r}")
    for action in ("get", "add", "edit", "delete"):
        r = api.http.request("GET" if action == "get" else "POST", f"{api.base}{action}/nonsense", timeout=60,
                             json={"items": ["x"], "attr": {"x": 1}})
        if r.status_code != 404:
            wrong.append(f"{action}/nonsense: HTTP {r.status_code}")
    step(f"{2 * len(description.write) + len(description.read) + 4} wrong requests, {len(wrong)} not refused")
    for line in wrong[:20]:
        step(line)
    assert not wrong
    assert state(lab) == before
