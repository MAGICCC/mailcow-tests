"""Sending to servers that announce how they can be recognised (DANE and MTA-STS). If somebody gets in between, mailcow has to
keep the mail instead of handing it over"""
import secrets

import pytest

from helpers import MailServer, new_mail, on_mailcow, step, wait_for
from signed import Policies, SignedZone, key_of

TRUSTED = "/etc/ssl/certs/ca-certificates.crt"
TLSPOL, POSTFIX = "docker compose exec -T postfix-tlspol-mailcow sh -c ", "docker compose exec -T postfix-mailcow sh -c "
CONF, MARK = "data/conf/unbound/unbound.conf", "# mailcow-e2e-signed:"
# only a reload is not enough: once, no name on the internet was found after it
NEW_DNS = """
docker compose restart unbound-mailcow 2>&1
timeout 60 bash -c 'until docker compose exec -T unbound-mailcow dig @127.0.0.1 +dnssec com | grep -q "flags:.* ad"; do sleep 0.5; done'
"""
# the file with the settings stays the same one, because Docker shows mailcow this file and not the folder
CLEAN = rf"""
if grep -q '^{MARK}' {CONF}; then
  sed '/^{MARK}/,$d' {CONF} > /tmp/e2e-unbound && cat /tmp/e2e-unbound > {CONF}
  {NEW_DNS}
fi
for container in postfix-tlspol postfix; do
  docker compose exec -T $container-mailcow sh -c \
    '[ ! -f /root/e2e-trusted ] || {{ cat /root/e2e-trusted > {TRUSTED}; rm /root/e2e-trusted; }}'
done
"""
APPLY = """
docker compose restart postfix-tlspol-mailcow 2>&1
docker compose exec -T postfix-mailcow postfix reload 2>&1
docker compose exec -T postfix-mailcow timeout 60 bash -c 'until (: < /dev/tcp/postfix-tlspol/8642) 2>/dev/null; do sleep 0.3; done'
"""
STS = {"sts-right": ("enforce", "mx.peer.test"), "sts-wrong": ("enforce", "mx-sts"), "sts-no-tls": ("enforce", "mx-plain"),
       "sts-only-testing": ("testing", "mx-sts"), "sts-no-policy": (None, "mx-sts")}


@pytest.fixture(scope="module")
def zone(lab, peer):
    """Domains at the outside mail server. Each of them announces something else, for the same certificate"""
    zone = SignedZone(lab.client)
    full = {name: f"{name}.{zone.name}" for name in ("mx-right", "mx-wrong", "mx-forged", "mx-plain", "mx-sts", "mx-none")}
    right, wrong = key_of(lab.home / "peer/tls.crt"), "3 1 1 " + secrets.token_hex(32)
    zone.records |= {
        "mx-right": [f"A {lab.client}"], "_25._tcp.mx-right": [f"TLSA {right}"],
        "mx-wrong": [f"A {lab.client}"], "_25._tcp.mx-wrong": [f"TLSA {wrong}"],
        "mx-forged": [f"A {lab.client}"], "_25._tcp.mx-forged": [f"TLSA {wrong}"],
        "mx-plain": [f"A {lab.stranger}"], "_25._tcp.mx-plain": [f"TLSA {right}"],
        "mx-sts": [f"A {lab.client}"], "mx-none": [f"A {lab.client}"],
        **{name.removeprefix("mx-"): [f"MX 10 {full[name]}."] for name in full if name != "mx-sts"},
        "moved": [f"MX 10 {full['mx-right']}."]}
    # without the key of the zone, an attacker can only make records that have no valid signature
    zone.forged = {("_25._tcp.mx-forged", "TLSA"): right, ("moved", "MX"): f"10 {full['mx-none']}."}
    zone.records["sts-plain-a"] = [f"A {lab.stranger}"]  # no TLSA record, so that only the policy counts
    policies = {}
    for name, (mode, mx) in STS.items():
        mx = mx if "." in mx else f"sts-plain-a.{zone.name}" if mx == "mx-plain" else f"{mx}.{zone.name}"
        zone.records |= {name: [f"MX 10 {mx}."], f"_mta-sts.{name}": ['TXT "v=STSv1; id=1;"'],
                         f"mta-sts.{name}": [f"A {lab.client}"]}
        policies[f"{name}.{zone.name}"] = mode and f"version: STSv1\r\nmode: {mode}\r\nmx: {mx}\r\nmax_age: 86400\r\n"
    on_mailcow(lab, CLEAN)  # left over from an interrupted run
    with zone, Policies(lab.client, policies) as web, MailServer(lab.stranger, name="mx.plain.test") as zone.plain:
        trust = web.certificate + (lab.home / "peer/tls.crt").read_text()
        try:
            on_mailcow(lab, f"cat >> {CONF} <<'X'\n{MARK} a signed zone on the test client\n"
                            f"server:\n  trust-anchor: \"{zone.anchor}\"\n"
                            f"forward-zone:\n  name: \"{zone.name}.\"\n  forward-addr: {lab.client}@{zone.port}\nX\n{NEW_DNS}")
            for run in (TLSPOL, POSTFIX):
                on_mailcow(lab, run + f"'cp {TRUSTED} /root/e2e-trusted; cat >> {TRUSTED}' <<'X'\n{trust}X")
            on_mailcow(lab, APPLY)
            step("mailcow's DNS server knows the key of the zone, and mailcow trusts the two certificates")
            yield zone
        finally:
            on_mailcow(lab, CLEAN + APPLY)


def reason(api, address):
    """Why a mail is still in the queue, or nothing if it is not there"""
    waiting = [str(r) for m in api.get("get/mailq/all") or [] for r in m["recipients"]]
    return next((r for r in waiting if address in r and "(" in r), None)


def send(api, peer, zone, box, delivered, held):
    """Sends a mail to each of these domains. Checks that it is delivered, or is held back for the given reason"""
    mails = {}
    for name in (*delivered, *held):
        mails[name] = new_mail(box.address, f"paula@{name}.{zone.name}", subject=name)
        assert box.send(mails[name], mails[name]["To"]).code == 250
    wrong = []
    for name in delivered:
        try:
            got = peer.wait(mails[name], 60)
            assert got.tls
        except AssertionError:
            wrong.append(f"{name} is not delivered")
            step(f"{name}: {reason(api, mails[name]['To'])}")
    for name, why in held.items():
        text = wait_for(f"{name} has been tried", lambda: reason(api, mails[name]["To"]) or any(
            s.find(mails[name]["Message-ID"]) for s in (peer, zone.plain)), 60)
        step(f"{name}: {'DELIVERED' if text is True else text}")
        if text is True or why not in text:
            wrong.append(f"{name}: {'delivered' if text is True else text}")
    assert not wrong
    return mails


@pytest.fixture
def empty_queue(api, zone):
    yield
    left = [m["queue_id"] for m in api.get("get/mailq/all") or [] if zone.name in str(m["recipients"])]
    if left:
        api.post("delete/mailq", left, "the mails that were held back")


def test_dane(api, peer, zone, alice, empty_queue):
    """A server with another key than the one in its signed DNS records (DANE) gets no mail. Forged records do not help either"""
    mails = send(api, peer, zone, alice, ["right", "none"], {
        "wrong": "certificate not", "plain": "TLS is required", "forged": "TLS configuration problem", "moved": "Name service error"})
    zone.records["_25._tcp.mx-wrong"] = zone.records["_25._tcp.mx-right"]
    zone.sign()
    step("the other server announces the right key now")

    def again():
        api.post("edit/mailq", {"items": ["mailqitems-all"], "attr": {"action": "flush"}}, "try again")
        return peer.find(mails["wrong"]["Message-ID"])
    wait_for("the mail is delivered", again, 60, 5)


def test_mta_sts(api, peer, zone, alice, empty_queue):
    """If a domain only accepts valid certificates (MTA-STS), mail is not handed over with another one or without TLS"""
    send(api, peer, zone, alice, ["sts-right", "sts-only-testing", "sts-no-policy"], {
        "sts-wrong": "certificate not", "sts-no-tls": "TLS is required"})
