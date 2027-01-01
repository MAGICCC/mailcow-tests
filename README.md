# mailcow-tests

End-to-end tests for [mailcow: dockerized](https://github.com/mailcow/mailcow-dockerized). They send real mail through a
real mailcow and check what arrives, on a release, a branch or a pull request.

## Latest results

<!-- latest -->
| | Run (UTC) | Version | Result | Time |
|---|---|---|---|---:|
| ✅ | [2027-01-01 12:10](reports/2027-01-01-121000-staging.md) | staging [`d891e391`](https://github.com/mailcow/mailcow-dockerized/commit/d891e391df7add7c16cc0aefa1b03d2555e0d9cb) **with patches** | 286 passed, 4 known bugs, 26 known bugs fixed (full run) | 65 min |
| ✅ | [2027-01-01 02:10](reports/2027-01-01-021008-staging.md) | staging [`d891e391`](https://github.com/mailcow/mailcow-dockerized/commit/d891e391df7add7c16cc0aefa1b03d2555e0d9cb) | 287 passed, 30 known bugs (full run) | 72 min |
| ✅ | [2026-12-31 18:59](reports/2026-12-31-185955-master.md) | master [`0219af29`](https://github.com/mailcow/mailcow-dockerized/commit/0219af297fcdc09f691b25137fda90aa7f881285) | 287 passed, 30 known bugs (full run) | 70 min |
| ✅ | [2026-12-31 10:39](reports/2026-12-31-103909-master.md) | master [`0219af29`](https://github.com/mailcow/mailcow-dockerized/commit/0219af297fcdc09f691b25137fda90aa7f881285) | 262 passed, 27 known bugs (full run) | 66 min |
| ❌ | [2026-12-31 02:10](reports/2026-12-31-021021-staging.md) | staging [`7d5a3942`](https://github.com/mailcow/mailcow-dockerized/commit/7d5a3942bac42000b8f3f5f91a07cfd8b845b7dc) | 1 failed, 254 passed, 28 known bugs, 3 known bugs fixed (full run) | 69 min |
<!-- /latest -->

[All reports](reports/README.md). Every report shows each test step by step. For the bugs found so far there are
[patches](patches/README.md).

## What is tested

| Area | Tests |
|---|---|
| **Installation** | All containers run, TLS on every port, web interface, API |
| **Mail flow** | Receiving with SPF, DKIM and DMARC, sending with TLS and DKIM, aliases, attachments, umlauts, POP3, calendar login, full mailbox, open relay, forged senders, spam. If the other server shows a wrong certificate (DANE, MTA-STS), the mail is held back |
| **Security** | Viruses, Word files with macros, forged colleagues, password guessing and unbanning, app passwords, read-only API key, limits of domain admins. Everything that an admin can forbid users and domain admins is refused by the server, not only hidden. Hostile mail: two mails in one (SMTP smuggling), viruses in archives, zip bombs, too big. Broken mail in 27 variants gets a clear answer and can be opened with IMAP, in the webmail, on a phone and in the quarantine |
| **Mail features** | Filters, forwarding, out-of-office, block and allow lists, spam limit per mailbox, learning from the Junk folder, quarantine and the mail about it, domains with umlauts, catch-all, alias domains, temporary aliases, plus addresses into a folder or with a tag in the subject, BCC, footers, sending limits, forced TLS, relay hosts, disabled mailboxes. Searching in mail. What is too old or too much is deleted: quarantine, mail of deleted mailboxes, expired addresses, notes about logins. For the whole server: recipient maps, TLS rules, forwarding hosts, filters before and after those of the users, block and allow lists, bad words |
| **Mailbox limits** | Used space is counted correctly, warnings at 80 % and 95 %, what still works in a full mailbox, more space takes effect at once, limits of the domain and of domain admins, shared folders |
| **Web interface** | In a real Chromium: login and logout, two-factor with an authenticator app, security keys and passkeys, each as admin, domain admin and user. Every page with all its tabs in every language, on a PC and a phone: script errors, missing fields, placeholders in texts, right-to-left. All translated messages. Resetting the password of the admin with mailcow's script |
| **Mail apps** | Outlook, Thunderbird, iPhone and Mac find the right servers, and every login they are offered works. ActiveSync like on a phone: get, read, send and delete mail, calendar in both directions |
| **Webmail** | By clicking: read, write and delete mail. Contacts from the phone and colleagues are suggested as recipients. Invitations to colleagues and to guests outside, rooms that cannot be booked twice |
| **Working in the web interface** | By clicking, as admin and domain admin: add, change and remove a domain, a mailbox and an alias, each checked with real mail. Users change their password, or reset a forgotten one by mail. Script code in names, descriptions, mail and logins never runs on any page |
| **Accounts of a company** | Login through LDAP and OpenID Connect: a mailbox with the first login, new passwords, people who leave and their successors, forged answers of the login page, the directory is down |
| **Moving and sharing mailboxes** | Import from another server with folders, flags and dates, also into a mailbox that is too small, and with a login at a provider like Microsoft or Google (OAuth) instead of a password. Renaming a mailbox with everything that belongs to it, shared folders, groups, sending as another address |
| **The API** | Everything can be added, read, changed and deleted, and every setting is stored. A deleted domain leaves nothing behind. All 110 read routes answer what mailcow's documentation promises. Wrong requests get an error. An admin, a domain admin, a user, a read-only key and nobody at all try every route: who may do what |
| **Backup and restore** (slow) | Fill mailcow, back up, delete everything, restore, compare every mail, password, key, filter and calendar entry |
| **Reboot** (slow) | Mail accepted right before the reboot arrives, the queue survives |
| **Update** (slow) | At the end the release before is installed and updated with mailcow's own `update.sh`: the same comparison again, and passwords, settings and changed files of the admin are kept |
| **Self-healing** (slow) | Every container is crashed once, comes back by itself and has to do its job again: ClamAV finds a virus, the ban service bans, the scheduler runs a job. A frozen Dovecot is restarted by the watchdog. Its alerts reach the admin by mail and in a chat |
| **Outages** (slow) | Ten services are stopped one after the other, no DNS server answers, the disk is full, the power fails while mail comes in, PHP gets another address. No mail that was accepted may get lost, and none may be refused for good |
| **Certificates** (slow) | From an own certificate authority: the first one, more names, renewal before the old one ends, the authority is down, a certificate per domain. Every service has to show the new one |
| **IPv6** (slow) | No open relay over IPv6, with IPv6 turned off and on. Receiving and sending over IPv6 |
| **Health** | After all other tests: no crashed container, no restart by the watchdog, enough memory, no crash in the logs |

## Run

```bash
./run.sh                              # all quick tests against what is installed
./run.sh --branch staging             # first delete mailcow and install a branch or tag from scratch
./run.sh --branch pull/1234/head      # the same for a pull request
./run.sh --slow --branch staging      # also backup, restore, reboot, outages and update
./run.sh --reset                      # first put the whole VM back to the snapshot of the setup
./run.sh --patched --branch staging   # with the fixes from patches/, known bugs should then be gone
./run.sh -v                           # show every step
./run.sh -k quota                     # only tests with "quota" in the name
./run.sh --languages fr,pt -k 5_web   # only the web interface, in French and Portuguese
./run.sh --publish                    # upload the report afterwards
```

The tests run on the client VM. If your connection breaks, they go on, and `./run.sh --attach` shows them again. The exit
code is 0 only if everything passed.

After a run, `results/<run>/` has the report, the full pytest log and mailcow's own logs. Only the report is uploaded, by
`--publish` or later with `./publish.sh`. Passwords, keys and private addresses are blanked in it. mailcow's own log lines
are included only for failed tests.

Reports are public, so security holes are not described in them. If script code runs in the web interface, or somebody can
do more than he should, the report only says that it happened. What it was, is in `~/e2e-private.txt` on the client VM. Once
you have reported it to mailcow, copy the line without its date to `~/e2e-known-holes.txt`, and it does not fail the run any
more.

The pages of the web interface are opened in English, German and Arabic, with `--slow` in all languages.

## Every night

```bash
./schedule.sh              # every night at 03:10
./schedule.sh 04:30        # another time
./schedule.sh --status     # next start and what happened last
./schedule.sh --now        # start it right away
./schedule.sh --remove     # stop doing it
```

The client VM then tests `staging` and `master` on its own and uploads the reports, your PC can be off.

- **Unchanged branches are skipped:** if there already is a report of a full run for the newest commit.
- **Versions that cannot be installed yet wait:** mailcow often publishes a new container image some hours after the change
  that needs it. The branch is then tried again the next night, `./schedule.sh --status` says what is missing.
- **Every run starts from scratch:** mailcow is deleted with all its data, the server restarts, and the version to test is
  installed. Only the update test at the end begins with an older one: `staging` is updated from the current release,
  `master` from the release before.
- **Upload:** the VM has its own key. `./schedule.sh` shows it, add it as a deploy key with write access to your
  repository. Until then the reports wait on the VM. `REPO=you/your-fork ./schedule.sh` uses another repository.
- **Verified commits:** the VM signs its commits. `./schedule.sh` also shows the signing key. Add it to your GitHub account
  as a *Signing Key*, then GitHub shows them as verified. After each upload the VM asks GitHub whether the commit arrived
  and its signature is accepted, `./schedule.sh --status` shows the answer.
- **By hand at the same time:** the nightly run waits until yours is done, and `./run.sh` does not start during a nightly
  run.
- The VM uses the tests from GitHub, so changes have to be pushed to have an effect at night.

## Set up

You need two Debian 13 VMs that can reach each other, real VMs and not containers. mailcow gets 8 GB RAM and 40 GB disk,
the client 2 GB and 16 GB.

1. Copy `lab.conf.example` to `lab.conf` and enter the addresses.
2. Set `LAB` in it to a script that manages your VMs. It needs these commands, for example on top of the Proxmox API:

   | Command | Does |
   |---|---|
   | `list` | one line per VM, starting with its ID and a tab |
   | `create ID NAME IP CORES RAM_MB DISK_GB` | creates and starts a VM with the user `claude`, who may use `sudo` |
   | `ssh IP [COMMAND]` | runs a command as that user, input and output are passed through |
   | `start ID`, `snapshot ID NAME`, `rollback ID NAME` | what the names say |
3. Run `./setup.sh`. It installs mailcow and the client and takes the snapshot.

## Good to know

- **Only for a test server.** The quick tests delete and create domains that end in `.test`. `--slow` and `--branch` delete mailcow with all its data.
- **How the VMs talk:** through a tunnel with addresses that do not exist on the internet, so mailcow sees an outside
  sender. The client answers DNS for the test domains. Nothing leaves your network except downloads and blocklist lookups.
- **Differences from a normal mailcow:** `unbound.conf` sends the test domains to the client and skips the Spamhaus lookup
  for the tunnel, and rspamd's `mx_check.conf` accepts the test sender. Both are written by `setup/mailcow-vm.sh`.
- **IPv6:** mailcow runs with IPv6 turned off, except for the IPv6 tests. While it is on, only the test client can connect
  over IPv6, even if the VM has a public address. Docker's proxy is off (`"userland-proxy": false`). mailcow recommends
  that when IPv6 is turned off, because it is an open relay over IPv6 otherwise.
- **Certificates** are self-signed, so the tests check the TLS version but not the certificate.
- **Admin login:** user `admin`, the password is in `/root/mailcow-admin.txt` on the mailcow VM.

## Add a test

Write a function in one of the `tests/test_*.py` files. The first line of its docstring is the title in the report. The
helpers in `tests/helpers.py` note every step by themselves, `step("...")` adds your own.

```python
def test_two_recipients(peer, alice, bob):
    """One mail to two mailboxes arrives in both"""
    msg = new_mail("paula@peer.test", [alice.address, bob.address])
    assert peer.send(msg, [alice.address, bob.address]).code == 250
    alice.wait(msg)
    bob.wait(msg)
```

A test that fails because of a bug in mailcow gets `@pytest.mark.known_bug("what is wrong")`. It then does not fail the
run, and the report says so when the bug is fixed. With `patch="name"` the report links to `patches/name.patch`.
