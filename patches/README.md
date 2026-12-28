# Fixes for the known bugs

Patches for the bugs that the tests have found in mailcow. The reports link to them. They are suggestions and **not part
of mailcow**: they have only been tried on the test server.

| Patch | What it fixes | Fits |
|---|---|---|
| [message-placeholders](message-placeholders.patch) | All pages stay blank after certain messages in Romanian, Spanish, Hungarian, Korean and Slovenian. Already fixed in `staging`, the next release will have it | 2026-12a, 2026-12b |
| [mailboxes-of-unknown-domain](mailboxes-of-unknown-domain.patch) | The API returns the mailboxes of all domains if a domain does not exist | `staging`, 2026-12a |
| [restore-after-installation](restore-after-installation.patch) | A new mailcow cannot restore a backup before its first update. For servers that are already installed, `update.sh` does the same | `staging`, 2026-12a |
| [right-to-left](right-to-left.patch) | Arabic is shown from left to right | `staging`, 2026-12a |
| [remember-language](remember-language.patch) | The chosen language is forgotten after the session | `staging`, 2026-12a |
| [empty-lists](empty-lists.patch) | Script error on the mail page while lists are empty | `staging`, 2026-12a |
| [quotation-marks](quotation-marks.patch) | Help texts end at the first quotation mark, backslashes in Turkish and Vietnamese | `staging` |
| [html-tags-in-translations](html-tags-in-translations.patch) | Misspelled or unclosed tags in 24 translations. Already fixed in `staging`, the next release will have it | 2026-12b |
| [mailbox-buttons-too-wide](mailbox-buttons-too-wide.patch) | Buttons above the mailboxes are pushed out of the page in Lithuanian | `staging`, 2026-12a |
| [rename-mailbox](rename-mailbox.patch) | After a mailbox got a new name, webmail and calendar can fail, and aliases with several recipients, spam settings, temporary addresses, quarantine and the sending limit keep the old one | `staging`, 2026-12a |
| [default-quota](default-quota.patch) | The dialog for a new mailbox suggests an unlimited one instead of the default of the domain | `staging`, 2026-12a |
| [mail-while-dovecot-restarts](mail-while-dovecot-restarts.patch) | Mail that comes in while Dovecot is stopped or restarts is sent back to the sender instead of waiting | `staging`, 2026-12a |
| [mailbox-changes-at-once](mailbox-changes-at-once.patch) | For up to five minutes a full mailbox stays full after it got more space, and a disabled mailbox, an old password or a deleted app password still works for mail programs. The same for somebody who left the company, according to LDAP or Keycloak | `staging`, 2026-12a |
| [warning-when-full](warning-when-full.patch) | If one mail takes a mailbox over its limit, the user gets no warning. Needs a new Dovecot image, see below | `staging`, 2026-12a |
| [php-address](php-address.patch) | If PHP gets another address in Docker's network, the web interface, the API and new logins fail until nginx is restarted | `staging`, 2026-12a |
| [relay-hosts](relay-hosts.patch) | A colon in the password of a relay host or transport is stored as `\:`, so the login fails. The message after adding one has no name in it | `staging`, 2026-12a |
| [dkim-import](dkim-import.patch) | A valid DKIM key is refused now and then | `staging`, 2026-12a |
| [api-error-messages](api-error-messages.patch) | Many wrong API requests get an empty answer with HTTP 200, and the error shows up in the next answer | `staging`, 2026-12a |
| [api-empty-requests](api-empty-requests.patch) | An empty API request creates a temporary address without domain, or an OAuth2 app without address | `staging`, 2026-12a |
| [api-app-password](api-app-password.patch) | A single app password cannot be read through the API | `staging`, 2026-12a |
| [unknown-container](unknown-container.patch) | The status page waits for a minute if a container does not exist any more, for example after an update | `staging`, 2026-12a |
| [deleted-domain-leftovers](deleted-domain-leftovers.patch) | A deleted domain leaves its footer, the recipient for copies of quota warnings and the permission of others to send as this domain, a deleted mailbox its setting for tagged mail. A new one with the same name gets them again | `staging`, 2026-12a |

They do not depend on each other and can be applied in any order. As of 25 December 2026. With all of them except
`deleted-domain-leftovers`, which is newer, `staging` [passes every test and 25 of the 28 known bugs are
gone](../reports/2026-12-23-230412-staging.md).

Three known bugs have no patch:

- A phone gets no mail in a mailbox that nothing else has opened yet. The cause is in SOGo, which mailcow only packages.
- While nginx, PHP or the database is down, a login to send mail is answered with "wrong password" instead of "try again
  later". Dovecot does not tell Postfix the difference, so this needs a bigger change.
- In a shared folder the limit of the person who writes counts, not that of its owner. Dovecot does not look up the owner's
  limit.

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
