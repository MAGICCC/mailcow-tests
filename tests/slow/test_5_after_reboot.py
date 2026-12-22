"""After the reboot: nothing that mailcow had accepted may be lost."""
from helpers import MailServer, Mailbox, wait_for
from keep import DOMAIN, load


def test_accepted_mail_arrived(lab):
    """The mail that was accepted right before the reboot is in the mailbox"""
    state = load()
    anna = Mailbox(lab.mail, f"anna@{DOMAIN}", state["anna"])
    wait_for("mail in the mailbox", lambda: anna.find(state["fresh"]))


def test_queue_survived(api, lab):
    """The waiting mail is still in the queue and gets delivered"""
    state = load()
    with MailServer(lab.stranger, name="mx.plain.test") as plain:
        api.post("edit/mailq", {"items": ["none"], "attr": {"action": "flush"}}, "flush")
        wait_for("waiting mail delivered", lambda: plain.find(state["waiting"]))
