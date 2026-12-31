---
title: Setup
---

# How the test servers work together

These tests send real mail through a real [mailcow: dockerized](https://github.com/mailcow/mailcow-dockerized) and check
what arrives. It takes two servers, one private tunnel, and a mailcow that is installed from scratch for every full run.
[See the tests](tests/index.md).

## Overview

Two virtual machines do all the work. One has mailcow on it. The other one, the client, runs the tests and plays everybody
that a mail server has to deal with. Your PC only starts a run and shows it. At night it is not needed.

<div class="setup">
<svg fill="none" stroke="currentColor" viewBox="-2 -2 716 488" role="img" aria-label="Your PC starts a run on the client. The client sends mail and clicks to mailcow through a tunnel, and uses the API and SSH directly. It gets new tests from GitHub and uploads reports. mailcow downloads its images from the internet.">
<defs><marker id="tip" orient="auto-start-reverse" markerWidth="5" markerHeight="5" refX="4" refY="2.5"><path d="M0 0L5 2.5L0 5Z"/></marker></defs>
<rect x="246" y="112" width="220" height="138" rx="8" class="tunnel"/>
<text fill="currentColor" stroke="none" x="258" y="132" class="small bold">Tunnel</text>
<path class="line" d="M116 56V110" marker-end="url(#tip)"/>
<path class="line" d="M232 174H478" marker-end="url(#tip)"/>
<path class="line" d="M480 230H234" marker-end="url(#tip)"/>
<path class="line" d="M232 304H478" marker-end="url(#tip)"/>
<path class="line" d="M78 348V426" marker-end="url(#tip)"/>
<path class="line" d="M154 428V350" marker-end="url(#tip)"/>
<path class="line" d="M596 428V350" marker-end="url(#tip)"/>
<rect x="0" y="0" width="232" height="56" rx="8"/>
<text fill="currentColor" stroke="none" x="116" y="33" text-anchor="middle"><tspan class="bold">Your PC</tspan>, only to start runs</text>
<rect x="0" y="112" width="232" height="236" rx="8"/>
<text fill="currentColor" stroke="none" x="18" y="144" class="bold">The client</text>
<text fill="currentColor" stroke="none" x="18" y="172">Runs the tests</text>
<text fill="currentColor" stroke="none" x="18" y="198">Outside mail server</text>
<text fill="currentColor" stroke="none" x="18" y="224">DNS for .test</text>
<text fill="currentColor" stroke="none" x="18" y="250">Browser and mail apps</text>
<text fill="currentColor" stroke="none" x="18" y="276">Company directory</text>
<text fill="currentColor" stroke="none" x="18" y="302">Certificate authority</text>
<rect x="480" y="112" width="232" height="236" rx="8"/>
<text fill="currentColor" stroke="none" x="498" y="144" class="bold">mailcow</text>
<text fill="currentColor" stroke="none" x="498" y="172">The version to test,</text>
<text fill="currentColor" stroke="none" x="498" y="194">in Docker containers</text>
<text fill="currentColor" stroke="none" x="498" y="232">Deleted and installed</text>
<text fill="currentColor" stroke="none" x="498" y="254">again in every full run</text>
<rect x="0" y="428" width="232" height="56" rx="8"/>
<text fill="currentColor" stroke="none" x="116" y="461" text-anchor="middle"><tspan class="bold">GitHub</tspan>, this project</text>
<rect x="480" y="428" width="232" height="56" rx="8"/>
<text fill="currentColor" stroke="none" x="596" y="461" text-anchor="middle"><tspan class="bold">Internet</tspan></text>
<text fill="currentColor" stroke="none" x="356" y="162" class="small" text-anchor="middle">mail and clicks</text>
<text fill="currentColor" stroke="none" x="356" y="218" class="small" text-anchor="middle">mail and DNS questions</text>
<text fill="currentColor" stroke="none" x="356" y="292" class="small" text-anchor="middle">API and SSH, direct</text>
<text fill="currentColor" stroke="none" x="128" y="89" class="small">SSH</text>
<text fill="currentColor" stroke="none" x="68" y="392" class="small" text-anchor="end">reports</text>
<text fill="currentColor" stroke="none" x="166" y="392" class="small">new tests</text>
<text fill="currentColor" stroke="none" x="608" y="392" class="small">downloads</text>
</svg>
</div>

## The two servers

Both are real virtual machines with Debian 13, not containers.

| | Client | mailcow |
|---|---|---|
| **Size** | {{ CLIENT size }} | {{ MAILCOW size }} |
| **Job** | Runs pytest, writes the report, uploads it at night | Runs mailcow and nothing else |
| **Installed** | pytest, Chromium, dnsmasq, Dovecot, OpenLDAP, Pebble | Docker and mailcow: dockerized |
| **In a full run** | Stays as it is | mailcow is deleted, the server restarts, the version to test is installed |

The client can log in to the mailcow server with SSH. It needs that to crash containers, run mailcow's own backup and
update scripts, or restart the whole server.

## The tunnel

If both servers simply talked over your network, mailcow would see private addresses and treat them differently from the
internet. So there is a tunnel between them with addresses that exist nowhere else. For mailcow the mail then comes from
outside.

| Who | IPv4 | IPv6 |
|---|---|---|
| mailcow | `{{ MAILCOW_TUN }}` | `{{ MAILCOW_TUN6 }}` |
| Outside mail server | `{{ CLIENT_TUN }}` | `{{ CLIENT_TUN6 }}` |
| Stranger | `{{ STRANGER_TUN }}` | `{{ STRANGER_TUN6 }}` |
| Attacker | `{{ ATTACKER_TUN }}` | none |

mailcow never bans addresses that are reserved for documentation, like most of these. That is why the attacker has one from
an old range that nobody uses any more.

!!! note "What does not go through the tunnel"

    API requests and SSH go directly from the client to mailcow. Only downloads and blocklist lookups leave your network.

## Names and DNS

The client has a DNS server for everything that ends in `.test`. mailcow asks it for these names, all others are looked up
on the internet as usual.

| Name | What it is |
|---|---|
| `cow.test` | mailcow's own mail domain, the server is `mail.cow.test` |
| `peer.test` | An outside mail server with correct SPF, DKIM and DMARC |
| `stranger.test` | A server that may not send for anybody |
| `plain.test` | A mail server without TLS |
| `six.test` | A mail server that only has IPv6 |
| `cert.test` | Every name in it leads to mailcow, for the certificate tests |

## Who the client plays

| Role | How |
|---|---|
| **Outside mail server** | Sends signed mail to port 25 and keeps what mailcow delivers to it |
| **Stranger and attacker** | Send from addresses without permission, or guess passwords |
| **Users and admins** | A real Chromium, as on a PC and on a phone, also with security keys and an authenticator app |
| **Phone** | Speaks ActiveSync: get, read, send and delete mail, calendar |
| **Company directory** | An LDAP server, and a login page for OpenID Connect |
| **Old mail server** | A Dovecot that mailboxes are imported from |
| **Certificate authority** | Pebble. It checks names like Let's Encrypt and can be switched off |

## What is different from a normal mailcow

- It asks the client about the test domains, and does not ask Spamhaus about the addresses of the tunnel.
- The spam filter does not check whether the server of `peer.test` can be reached.
- IPv6 is off, except for the IPv6 tests. Docker's proxy is off too, as mailcow recommends in that case.
- Certificates are self-signed, except in the certificate tests.

## What one test does

This is the first test of [Mail flow](tests/mail-flow.md). It takes about a second.

1. The client adds the domain `cow.test` and the mailbox `alice@cow.test` through the API.
2. It signs a mail from `paula@peer.test` with DKIM and sends it to port 25, through the tunnel.
3. mailcow asks the client's DNS server for SPF, DKIM and DMARC of `peer.test`, and accepts the mail.
4. The client logs in as Alice and waits for the mail.
5. It checks that the mail is in the inbox and that all three checks say "pass".

Every step is written down with its time. The [tests](tests/index.md) show them.

## A full run

The newest one, of {{ date }}, took {{ took }}. The update comes last, because it needs an older mailcow to start from.

| Stage | What happens | Time |
|---|---|---:|
| **Installation** | mailcow is deleted, the server restarts, the version to test is installed | {{ time of Installation }} |
| **[Backup and restore](tests/backup-and-restore.md)** | Fill mailcow, back up, delete everything, restore, compare | {{ time of Backup and restore }} |
| **[Reboot](tests/reboot.md)** | Mail that was accepted right before has to arrive | {{ time of Reboot }} |
| **Quick tests** | Mail, security, web interface in all languages, mail apps, API | {{ time of the quick tests }} |
| **[Self-healing](tests/self-healing.md)** | Every container is crashed once and has to do its job again | {{ time of Self-healing }} |
| **[Outages](tests/outages.md)** | Services stop, DNS is gone, the disk is full, the power fails | {{ time of Outages }} |
| **[Certificates](tests/certificates.md)** | The first one, more names, renewal, the authority is down | {{ time of Certificates }} |
| **[IPv6](tests/ipv6.md)** | No open relay with IPv6 off or on, mail in both directions | {{ time of IPv6 }} |
| **[Update](tests/update.md)** | The release before is installed, filled, updated and compared | {{ time of Update }} |

## Every night

1. At {{ night }} the client gets the newest tests from GitHub.
2. It looks for new commits in mailcow's branches `staging` and `master`. A branch that has not changed is skipped.
3. If mailcow has not published all container images yet, the branch waits for the next night.
4. Each branch gets a full run, one after the other.
5. The report is uploaded to GitHub, and this website is built again.

## Set up your own

You need the two virtual machines from above, and a script that manages them, for example with the Proxmox API.

1. Copy `lab.conf.example` to `lab.conf` and enter the addresses of both servers.
2. Enter your script as `LAB` in the same file. The
   [README](https://github.com/MAGICCC/mailcow-tests#set-up) lists the commands it needs.
3. Run the setup, then the tests:

```bash
./setup.sh                         # installs both servers
./run.sh                           # quick tests
./run.sh --slow --branch staging   # full run
./schedule.sh                      # every night
```

!!! warning "Only for a test server"

    The tests delete mailcow with all its data. The setup stops if it finds a mailcow that it has not installed itself.
