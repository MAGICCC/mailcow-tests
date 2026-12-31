"""mailcow throws away what is too old or too much: quarantine, deleted mailboxes, temporary addresses, notes about logins"""
import secrets

import pytest

from helpers import in_quarantine, keep_refused_mail, new_mail, on_mailcow, quiet, run_job, sql, step, wait_for

VMAIL = "docker compose exec -T dovecot-mailcow "


@pytest.fixture
def refuse(api, domain, lab, peer, new_mailbox):
    """Sends mail that is refused as spam"""
    def send(box, subject, size=0):
        msg = new_mail("mallory@peer.test", box.address, subject=subject, text="Buy now\n" + ("x" * 70 + "\n") * (size // 71))
        assert peer.send(msg, box.address, sign=False, source=lab.stranger, helo="stranger.test").code >= 500
    yield send
    keep_refused_mail(api)


def held(api, *boxes):
    """Subjects of the mail in quarantine"""
    addresses = [box.address for box in boxes]
    return {q["subject"] for q in api.get("get/quarantine/all") or [] if q["rcpt"] in addresses}


def test_quarantine_has_limits(api, refuse, new_mailbox):
    """The quarantine keeps only the newest mails of a mailbox, and none that are too big

    Others do not lose anything because one mailbox gets a lot of spam."""
    keep_refused_mail(api, retention_size="3", max_size="1")
    flooded, calm = new_mailbox("flooded"), new_mailbox("calm")
    refuse(calm, "too big", size=1500 * 1024)
    refuse(calm, "calm")
    in_quarantine(api, calm)
    for number in range(1, 6):
        refuse(flooded, f"spam {number}")
        with quiet():
            wait_for("mail in quarantine", lambda: f"spam {number}" in held(api, flooded), 30)
    for box, sent in ((flooded, "5 mails"), (calm, "1 small mail and 1 with 1.5 MB")):
        step(f"{box.address}: sent {sent}, kept are: {', '.join(sorted(held(api, box)))}")
    assert held(api, flooded) == {"spam 3", "spam 4", "spam 5"}
    assert held(api, calm) == {"calm"}


def test_old_quarantine_mail_is_deleted(api, lab, refuse, new_mailbox):
    """Mail that is older than the limit disappears from the quarantine

    mailcow looks for old mail once a night, the test starts that job itself."""
    keep_refused_mail(api, max_age="30")
    box = new_mailbox("oldspam")
    ages = {"new": 0, "29 days old": 29, "31 days old": 31, "a year old": 365}
    for subject in ages:
        refuse(box, subject)
    wait_for("all mails in quarantine", lambda: held(api, box) == set(ages), 30)
    for subject, days in ages.items():
        sql(lab, f"UPDATE quarantine SET created = NOW() - INTERVAL {days} DAY WHERE rcpt = '{box.address}' AND subject = '{subject}'")
    run_job(lab, "dovecot", "dovecot_clean_q_aged")
    step(f"still there: {', '.join(sorted(held(api, box)))}")
    assert held(api, box) == {"new", "29 days old"}


def test_mail_of_deleted_mailboxes(api, lab, peer, new_mailbox):
    """The mail of a deleted mailbox is kept for some days in case it was a mistake, and then deleted

    The time is MAILDIR_GC_TIME in mailcow.conf. The test checks that the job uses it, and then lets the job believe that the
    time is over."""
    gone, stays = (new_mailbox(f"{name}-{secrets.token_hex(3)}") for name in ("gone", "stays"))
    mails = {}
    for box in (gone, stays):
        sender = f"p-{secrets.token_hex(4)}@peer.test"
        mails[box] = new_mail(sender, box.address)
        assert peer.send(mails[box], box.address).code == 250
        box.wait(mails[box])

    def files(box):
        """Where files of this mailbox are, without those of others"""
        name = box.address.split("@")[0]
        found = on_mailcow(lab, VMAIL + "find /var/vmail /var/vmail_index -maxdepth 3 -name '*" + name.replace("-", "*") + "*'").split("\n")
        step(f"{name}: {', '.join(sorted(found)) if any(found) else 'nothing left'}")
        return {path.split("/")[3] if "_garbage" not in path else "garbage" for path in found if path}
    before = files(gone)
    assert before and "garbage" not in before
    api.post("delete/mailbox", [gone.address], gone.address)
    assert files(gone) == {"garbage"}
    job = "dovecot_maildir_gc"
    run_job(lab, "dovecot", job)
    assert files(gone) == {"garbage"}, "deleted too early"
    script = "/usr/local/bin/maildir_gc.sh"
    minutes = on_mailcow(lab, "grep -oP '^MAILDIR_GC_TIME=\\K.*' mailcow.conf")
    assert f"-cmin +{minutes} " in on_mailcow(lab, VMAIL + f"cat {script}"), "the job does not use the time in mailcow.conf"
    step(f"the job deletes after {int(minutes) / 1440:.0f} days")
    on_mailcow(lab, VMAIL + f"cp -p {script} /tmp/gc.sh; " + VMAIL + f"sed -i 's/-cmin +{minutes} /-cmin +0 /' {script}")
    try:
        run_job(lab, "dovecot", job)
    finally:
        on_mailcow(lab, VMAIL + f"cp -p /tmp/gc.sh {script}; " + VMAIL + "rm /tmp/gc.sh")
    assert not files(gone)
    assert stays.find(mails[stays]["Message-ID"]), "the mail of another mailbox is gone too"
    step(f"{stays.address} still has its mail")


def start_event(lab, name):
    """The database cleans up once a day by itself. This lets it begin now"""
    sql(lab, f"ALTER EVENT {name} ON SCHEDULE EVERY 1 DAY STARTS CURRENT_TIMESTAMP")
    step(f"started {name} in the database")


def test_expired_temporary_address(api, lab, domain, peer, new_mailbox):
    """A temporary address refuses mail as soon as its time is over, and disappears after a day at most"""
    box = new_mailbox(f"shopper-{secrets.token_hex(3)}")

    def addresses():
        return {a["description"]: a["address"] for a in api.get(f"get/time_limited_aliases/{box.address}") or []}

    def mail_to(address):
        return peer.send(new_mail(f"p-{secrets.token_hex(4)}@peer.test", address), address).code
    for what in ("over", "valid", "permanent"):
        api.post("add/time_limited_alias", {"username": box.address, "domain": domain, "description": what, "validity": 1,
                                            "permanent": int(what == "permanent")}, f"{what}, for {box.address}")
    all_of_them = addresses()
    assert len(all_of_them) == 3
    assert mail_to(all_of_them["over"]) == 250
    for what in ("over", "permanent"):
        sql(lab, f"UPDATE spamalias SET validity = UNIX_TIMESTAMP() - 5 WHERE address = '{all_of_them[what]}'")
    step("the time of two addresses is over, one of them is permanent")
    assert mail_to(all_of_them["over"]) == 550
    assert mail_to(all_of_them["valid"]) == 250
    assert mail_to(all_of_them["permanent"]) == 250
    start_event(lab, "clean_spamalias")
    wait_for("the old address is gone", lambda: set(addresses()) == {"valid", "permanent"}, 15)


def test_old_notes_about_logins(lab, new_mailbox):
    """Notes about logins disappear after 31 days, except the last login of every mailbox"""
    box = new_mailbox(f"login-{secrets.token_hex(3)}")
    ex = f"former-{secrets.token_hex(3)}@{box.address.split('@')[1]}"
    logins = [(box.address, "192.0.2.1", 3), (box.address, "192.0.2.2", 40), (box.address, "192.0.2.3", 90),
              (ex, "192.0.2.4", 40)]
    quiet_one = new_mailbox(f"rare-{secrets.token_hex(3)}")
    logins += [(quiet_one.address, "192.0.2.5", 100), (quiet_one.address, "192.0.2.6", 200)]
    sql(lab, "INSERT INTO sasl_log (service, app_password, username, real_rip, datetime) VALUES " + ", ".join(
        f"('imap', 0, '{user}', '{ip}', NOW() - INTERVAL {days} DAY)" for user, ip, days in logins))

    ours = f"FROM sasl_log WHERE username IN ('{box.address}', '{quiet_one.address}', '{ex}')"

    def noted():
        return set(sql(lab, f"SELECT real_rip {ours}").split())
    try:
        assert len(noted()) == len(logins)
        start_event(lab, "clean_sasl_log")
        wait_for("old notes are gone", lambda: len(noted()) < len(logins), 15)
        left = [f"{user} {days} days ago" for user, ip, days in logins if ip in noted()]
        step(f"left: {', '.join(left)}")
        assert noted() == {"192.0.2.1", "192.0.2.5"}
    finally:
        sql(lab, f"DELETE {ours}")
