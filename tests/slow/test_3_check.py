"""Runs after the restore, the reboot and the update: is everything still there, and does it still work?"""
import pytest
import requests

from helpers import Mailbox, dkim_valid, new_mail, step, wait_for
from keep import CALENDAR, DOMAIN, OUTSIDE, load
from test_1_fill import inventory


@pytest.fixture(scope="module")
def state():
    return load()


@pytest.fixture(scope="module")
def anna(lab, state):
    return Mailbox(lab.mail, f"anna@{DOMAIN}", state["anna"])


@pytest.fixture(scope="module")
def ben(lab, state):
    return Mailbox(lab.mail, f"ben@{DOMAIN}", state["ben"])


def test_settings(api):
    """Domain, mailboxes, alias and filter are there with the same settings"""
    boxes = {m["username"]: m for m in api.get(f"get/mailbox/all/{DOMAIN}") if m["domain"] == DOMAIN}
    step(f"mailboxes: {', '.join(sorted(boxes))}")
    assert sorted(boxes) == [f"anna@{DOMAIN}", f"ben@{DOMAIN}"]
    assert int(boxes[f"anna@{DOMAIN}"]["quota"]) == 200 * 1024 * 1024
    alias = next(a for a in api.get("get/alias/all") if a["address"] == f"team@{DOMAIN}")
    assert sorted(alias["goto"].split(",")) == sorted(boxes)
    assert any(f["script_desc"] == "keep" for f in api.get(f"get/filters/anna@{DOMAIN}"))


def test_passwords(anna, ben, state):
    """Old passwords and app passwords still work, wrong ones do not"""
    wait_for("login", anna.can_log_in, 60)
    assert ben.can_log_in()
    assert Mailbox(anna.host, anna.address, state["app"]).can_log_in()
    assert not Mailbox(anna.host, anna.address, "wrong").can_log_in()


def test_all_mails(anna, ben, state):
    """Every mail is unchanged, in its folder, with its read and flagged marks"""
    for box in (anna, ben):
        before, now = state["mails"][box.address], inventory(box)
        missing = [m for m in before if m not in now]
        assert not missing, f"{box.address}: {len(missing)} of {len(before)} mails missing or changed"


def test_dkim_key(api, peer, anna, state):
    """The DKIM key is the same and new mail is signed with it"""
    key = api.get(f"get/dkim/{DOMAIN}")
    assert key["pubkey"] == state["dkim"]
    msg = new_mail(anna.address, OUTSIDE)
    assert anna.send(msg, OUTSIDE).code == 250
    assert dkim_valid(peer.wait(msg).raw, record=key["dkim_txt"])


def test_new_mail_and_filter(peer, anna):
    """New mail arrives and the filter still sorts it"""
    msg = new_mail(OUTSIDE, anna.address, List_Id="<newsletter.peer.test>")
    reply = peer.send(msg, anna.address)
    assert reply.code == 250, reply
    assert anna.wait(msg).folder == "Newsletters"


def test_calendar(lab, anna):
    """The calendar entry is still there"""
    def entry():
        r = requests.get(f"https://{lab.web}/SOGo/dav/{anna.address}/{CALENDAR}", auth=(anna.address, anna.password),
                         verify=False, timeout=60)
        return r.text if r.status_code == 200 else ""
    assert "Meeting that must survive" in wait_for("calendar entry", entry, 60)
