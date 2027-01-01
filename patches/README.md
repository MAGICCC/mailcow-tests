# Fixes for the known bugs

Patches for the bugs that the tests have found in mailcow. The reports link to them. They are suggestions and **not part
of mailcow**: they have only been tried on the test server.

| Patch | What it fixes | Fits |
|---|---|---|
| [mailboxes-of-unknown-domain](mailboxes-of-unknown-domain.patch) | The API returns the mailboxes of all domains if a domain does not exist | 2026-12a to 2026-12c, `staging` |
| [right-to-left](right-to-left.patch) | Arabic is shown from left to right | 2026-12a to 2026-12c, `staging` |
| [remember-language](remember-language.patch) | The chosen language is forgotten after the session | 2026-12a to 2026-12c, `staging` |
| [empty-lists](empty-lists.patch) | Script error on the mail page while lists are empty | 2026-12a to 2026-12c, `staging` |
| [quotation-marks](quotation-marks.patch) | Help texts end at the first quotation mark, backslashes in a Vietnamese text | 2026-12a to 2026-12c, `staging` |
| [mailbox-buttons-too-wide](mailbox-buttons-too-wide.patch) | Buttons above the mailboxes are pushed out of the page in Lithuanian | 2026-12a to 2026-12c, `staging` |
| [rename-mailbox](rename-mailbox.patch) | After a mailbox got a new name, webmail and calendar can fail, and aliases with several recipients, spam settings, temporary addresses, quarantine and the sending limit keep the old one | 2026-12a to 2026-12c, `staging` |
| [default-quota](default-quota.patch) | The dialog for a new mailbox suggests an unlimited one instead of the default of the domain | 2026-12a to 2026-12c, `staging` |
| [mail-while-dovecot-restarts](mail-while-dovecot-restarts.patch) | Mail that comes in while Dovecot is stopped or restarts is sent back to the sender instead of waiting | 2026-12a to 2026-12c, `staging` |
| [mailbox-changes-at-once](mailbox-changes-at-once.patch) | For up to five minutes a full mailbox stays full after it got more space, and a disabled mailbox, an old password or a deleted app password still works for mail programs. The same for somebody who left the company, according to LDAP or Keycloak | 2026-12a to 2026-12c, `staging` |
| [warning-when-full](warning-when-full.patch) | If one mail takes a mailbox over its limit, the user gets no warning. Needs a new Dovecot image, see below | 2026-12a to 2026-12c, `staging` |
| [php-address](php-address.patch) | If PHP gets another address in Docker's network, the web interface, the API and new logins fail until nginx is restarted | 2026-12a to 2026-12c, `staging` |
| [relay-hosts](relay-hosts.patch) | A colon in the password of a relay host or transport is stored as `\:`, so the login fails. The message after adding one has no name in it | 2026-12a to 2026-12c, `staging` |
| [dkim-import](dkim-import.patch) | A valid DKIM key is refused now and then | 2026-12a to 2026-12c, `staging` |
| [api-error-messages](api-error-messages.patch) | Many wrong API requests get an empty answer with HTTP 200, and the error shows up in the next answer | 2026-12a to 2026-12c, `staging` |
| [api-empty-requests](api-empty-requests.patch) | An empty API request creates a temporary address without domain, or an OAuth2 app without address | 2026-12a to 2026-12c, `staging` |
| [api-app-password](api-app-password.patch) | A single app password cannot be read through the API | 2026-12a to 2026-12c, `staging` |
| [unknown-container](unknown-container.patch) | The status page waits for a minute if a container does not exist any more, for example after an update | 2026-12a to 2026-12c, `staging` |
| [deleted-domain-leftovers](deleted-domain-leftovers.patch) | A deleted domain leaves its footer, the recipient for copies of quota warnings and the permission of others to send as this domain, a deleted mailbox its setting for tagged mail. A new one with the same name gets them again | 2026-12a to 2026-12c, `staging` |
| [relay-host-of-a-domain](relay-host-of-a-domain.patch) | A domain admin who may choose the relay host of a domain can choose one, but it is not stored | 2026-12a to 2026-12c, `staging` |
| [reset-admin-without-terminal](reset-admin-without-terminal.patch) | `mailcow-reset-admin.sh -y` prints a password that does not work if another script calls it without a terminal | 2026-12a to 2026-12c, `staging` |
| [webhook-example](webhook-example.patch) | In a new installation, the example in `mailcow.conf` for alerts to a chat has lost its placeholders. Every alert then says only `****` | 2026-12a to 2026-12c, `staging` |
| [quarantine-attachments](quarantine-attachments.patch) | A mail whose attachment has a very long name cannot be opened in the quarantine. Of two attachments with the same name only the first one can be read, and one with an apostrophe in its name not at all | 2026-12a to 2026-12c, `staging` |

They do not depend on each other and can be applied in any order. As of 1 January 2027 they fit every version in the table.
With them, except the last one, which is newer, `staging` of 31 December [passed every test and 26 of the 30 known bugs
were gone](../reports/2027-01-01-121000-staging.md). The fourth one that is left needs the new Dovecot image.

Three known bugs have no patch:

- A phone gets no mail in a mailbox that nothing else has opened yet. The cause is in SOGo, which mailcow only packages.
- While nginx, PHP or the database is down, a login to send mail is answered with "wrong password" instead of "try again
  later". Dovecot does not tell Postfix the difference, so this needs a bigger change.
- In a shared folder the limit of the person who writes counts, not that of its owner. Dovecot does not look up the owner's
  limit.

## Fixed in mailcow

These patches are gone, because a release has the fix. The tests are still there and would notice if a bug came back.

| Bug | Fixed in |
|---|---|
| All pages stayed blank after certain messages in Romanian, Spanish, Hungarian, Korean and Slovenian | 2026-12c |
| Misspelled or unclosed tags in 24 translations | 2026-12c |
| A new mailcow could not restore a backup before its first update. Servers installed with an older version get the setting from `update.sh` | 2026-12c |
| The web interface and the calendar refused an umlaut in the address (never had a patch, [#7840](https://github.com/mailcow/mailcow-dockerized/pull/7840)) | 2026-12b |

## Try them

On a test server, in mailcow's folder:

```bash
git apply --check remember-language.patch    # says nothing if the patch fits
git apply remember-language.patch
rm -rf data/web/templates/cache/*/           # compiled pages
docker compose up -d                         # if docker-compose.yml has changed
docker compose restart php-fpm-mailcow postfix-mailcow nginx-mailcow
```

`warning-when-full` changes a script inside of the Dovecot image. To try it without building the image again, put the changed
script over the old one in `docker-compose.override.yml`, then run `docker compose up -d`:

```yaml
services:
  dovecot-mailcow:
    volumes:
      - ./data/Dockerfiles/dovecot/quota_notify.py:/usr/local/bin/quota_notify.py
```

It has to stay executable: `chmod +x data/Dockerfiles/dovecot/quota_notify.py`.

Undo it with `git apply --reverse`. `./run.sh --patched --branch staging` applies all of them to the test server and runs the
tests. Bugs that are gone are then reported as fixed.

## Suggest them to mailcow

- One pull request per patch, against `staging`, see mailcow's
  [guidelines](https://github.com/mailcow/mailcow-dockerized/blob/staging/CONTRIBUTING.md). `git am --keep-cr --keep-non-patch`
  turns a patch into a commit with its description.
- mailcow maintains its translations on [translate.mailcow.email](https://translate.mailcow.email/engage/mailcow-dockerized/).
  The changes to `lang.*.json` are better made there.
