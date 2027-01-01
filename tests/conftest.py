"""Fixtures of the tests, and the recorder that writes down what each test did."""
import json
import os
import re
import secrets
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import helpers
from helpers import Api, Mailbox, Peer

DOMAIN = "cow.test"  # the client's DNS server has MX, SPF and DMARC for this name
SOGO_DOMAIN = "calendar.test"  # only for logins to SOGo, no mail


def read_conf(path):
    lines = (line.strip() for line in Path(path).read_text().splitlines())
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


def new_password():
    return secrets.token_urlsafe(18) + "aA1!"  # report.py knows this ending and blanks such passwords


@pytest.fixture(scope="session")
def lab():
    conf = read_conf(Path(__file__).parent.parent / "lab.conf")
    return SimpleNamespace(web=conf["MAILCOW_IP"], mail=conf["MAILCOW_TUN"], client=conf["CLIENT_TUN"],
                           stranger=conf["STRANGER_TUN"], attacker=conf["ATTACKER_TUN"],
                           mail6=conf["MAILCOW_TUN6"], client6=conf["CLIENT_TUN6"], stranger6=conf["STRANGER_TUN6"],
                           api_key=read_conf(Path.home() / "e2e.env")["API_KEY"], home=Path.home())


@pytest.fixture(scope="session")
def api(lab):
    return Api(lab.web, lab.api_key)


def remove_domain(api, name):
    """Removes a domain with everything in it"""
    def delete(route, items, about):
        if items:
            api.post(f"delete/{route}", items, about)
    # For an unknown domain mailcow returns the mailboxes of all domains, so what comes back is checked
    delete("mailbox-group", [g["id"] for g in api.get("get/mailbox-group/all") or [] if g["domain"] == name], f"of {name}")
    delete("resource", [r["name"] for r in api.get("get/resource/all") or [] if r["domain"] == name], f"of {name}")
    boxes = [m["username"] for m in api.get(f"get/mailbox/all/{name}") or [] if m["domain"] == name]
    delete("mailbox", boxes, ", ".join(boxes))
    delete("alias", [a["id"] for a in api.get("get/alias/all") or [] if a["domain"] == name], f"of {name}")
    delete("domain", [name] if any(d["domain_name"] == name for d in api.get("get/domain/all") or []) else [], name)
    delete("dkim", [name] if api.get(f"get/dkim/{name}") else [], name)


def add_domain(api, name, **options):
    remove_domain(api, name)  # left over from an interrupted run
    api.post("add/domain", {"domain": name, "active": 1, "aliases": 20, "mailboxes": 30, "defquota": 100,
                            "maxquota": 1000, "quota": 5000, "dkim_selector": "dkim", "key_size": 2048, **options},
             name)


@pytest.fixture(scope="session")
def domain(api):
    add_domain(api, DOMAIN, mailboxes=200, aliases=200, quota=50000)  # shared by many tests
    yield DOMAIN
    remove_domain(api, DOMAIN)


@pytest.fixture
def extra_domain(api):
    """Creates further domains for one test and removes them afterwards"""
    names = []

    def create(name, **options):
        names.append(name)
        add_domain(api, name, **options)
        return name
    yield create
    for name in names:
        remove_domain(api, name)


@pytest.fixture(scope="session")
def new_mailbox(api, lab):
    def create(name, domain=DOMAIN, quota=100):
        password = new_password()
        api.post("add/mailbox", {"local_part": name, "domain": domain, "name": name, "password": password,
                                 "password2": password, "quota": quota, "active": 1, "force_pw_update": 0},
                 f"{name}@{domain}")
        return Mailbox(lab.mail, f"{name}@{domain}", password)
    return create


@pytest.fixture(scope="session")
def alice(domain, new_mailbox):
    return new_mailbox("alice")


@pytest.fixture(scope="session")
def bob(domain, new_mailbox):
    return new_mailbox("bob")


@pytest.fixture(scope="session")
def peer(lab):
    with Peer(lab.client, lab.mail, lab.home / "peer") as peer:
        yield peer


@pytest.fixture
def browser(lab):
    from browser import Browser
    with Browser(lab.mail) as browser:
        yield browser


# --- recorder: one line of JSON per test in $E2E_RESULTS, one readable line in $E2E_CONSOLE ---

GROUPS = {"test_1_smoke": "Installation", "test_2_mailflow": "Mail flow", "test_2_secure": "Mail flow",
          "test_3_security": "Security", "test_3_rights": "Security", "test_3_hostile": "Security",
          "test_4_cleanup": "Mail features", "test_4_features": "Mail features",
          "test_4_quota": "Mailbox limits",
          "test_4_rules": "Mail features", "test_5_web": "Web interface", "test_6_apps": "Mail apps",
          "test_6_webmail": "Webmail",
          "test_7_clicks": "Working in the web interface", "test_8_directory": "Accounts of a company",
          "test_8_moving": "Moving and sharing mailboxes",
          "test_8_provider": "Moving and sharing mailboxes", "test_9_api": "The API",
          "test_9_health": "Health"}
MARKS = {"passed": "✓", "failed": "✗", "known bug": "!", "fixed": "✓", "skipped": "-"}


def pytest_addoption(parser):
    parser.addoption("--languages", default="en-gb,de-de,ar", help="open the web interface in these languages, or in all. "
                                                                   "The start of a code is enough")


def pytest_configure(config):
    config.addinivalue_line("markers", "known_bug(text, patch=None): fails because of a bug in mailcow that is described "
                                       "in text. patch is the name of a fix in patches/")


def pytest_collection_modifyitems(items):
    for item in items:
        bug = item.get_closest_marker("known_bug")
        if bug:
            # only a failed check is the known bug, a broken test is not
            item.add_marker(pytest.mark.xfail(reason=bug.args[0], strict=False, raises=AssertionError))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item):
    helpers.STEPS.clear()
    bug = item.get_closest_marker("known_bug")
    item.e2e = {"start": time.time(), "outcome": "passed", "error": "", "patch": bug.kwargs.get("patch", "") if bug else ""}
    result = yield
    write_result(item, item.e2e)
    return result


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    report = yield
    data = item.e2e
    if report.failed:
        data["outcome"] = "failed"
        where = {"setup": "while preparing the test: ", "teardown": "while cleaning up: "}.get(report.when, "")
        # the browser adds a stack trace of its own, which says nothing
        text = str(call.excinfo.value).split("\nStacktrace:")[0]
        data["error"] = (data["error"] + "\n" + where + text).strip()
        data["trace"] = report.longreprtext
    elif hasattr(report, "wasxfail"):
        data["outcome"] = "known bug" if report.skipped else "fixed"
        data["bug"] = report.wasxfail
        data["error"] = str(call.excinfo.value) if call.excinfo else ""
    elif report.skipped and data["outcome"] == "passed":
        data["outcome"] = "skipped"
    if report.when == "call":
        data["steps_end"] = len(helpers.STEPS)
    return report


def write_result(item, data):
    end = time.time()
    title = (item.function.__doc__ or item.name).strip().split("\n")[0].rstrip(".")
    variant = re.search(r"\[(.+)]$", item.name)
    if variant:
        title += f" ({variant[1]})"
    details = " ".join(line.strip() for line in (item.function.__doc__ or "").strip().split("\n")[1:]).strip()
    line = {"group": os.environ.get("E2E_STAGE") or GROUPS.get(item.path.stem, item.path.stem),
            "id": item.nodeid, "title": title, "details": details, "outcome": data["outcome"],
            "start": data["start"], "end": end, "error": data["error"], "bug": data.get("bug", ""), "patch": data["patch"],
            "trace": data.get("trace", ""),
            "steps": [[round(t - data["start"], 1), text] for t, text in helpers.STEPS[:data.get("steps_end")]]}
    if os.environ.get("E2E_RESULTS"):
        with open(os.environ["E2E_RESULTS"], "a") as f:
            f.write(json.dumps(line) + "\n")
    if os.environ.get("E2E_CONSOLE"):
        with open(os.environ["E2E_CONSOLE"], "a") as f:
            f.write(f"  {MARKS[data['outcome']]} {title} ({end - data['start']:.1f} s)\n")
            bad = data["outcome"] in ("failed", "known bug")
            if data.get("bug"):
                f.write(f"      {data['outcome']}: {data['bug']}\n")
            if bad or os.environ.get("E2E_VERBOSE") == "yes":
                f.writelines(f"      {t:5.1f} s  {text}\n" for t, text in line["steps"])
            if data["outcome"] == "failed":
                f.writelines(f"      {text}\n" for text in data["error"].split("\n")[:8])
