"""Right before the reboot: mail that is still on its way."""
from helpers import Mailbox, new_mail, step, wait_for
from keep import DOMAIN, OUTSIDE, load, save


def test_mail_on_its_way(api, lab, peer):
    """Accept one mail and leave one in the queue, just before the reboot"""
    state = load()
    anna = Mailbox(lab.mail, f"anna@{DOMAIN}", state["anna"])
    # nobody listens at plain.test right now, so this one has to wait
    waiting = new_mail(anna.address, "old@plain.test")
    assert anna.send(waiting, "old@plain.test").code == 250
    wait_for("mail waits in the queue", lambda: any(q["sender"] == anna.address for q in api.get("get/mailq/all") or []))
    fresh = new_mail(OUTSIDE, anna.address)
    assert peer.send(fresh, anna.address).code == 250
    step("reboot follows immediately")
    save({**state, "waiting": waiting["Message-ID"], "fresh": fresh["Message-ID"]})
