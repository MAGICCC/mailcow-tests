# Fixes for the known bugs

Patches for the bugs that the tests have found in mailcow. The reports link to them. They are suggestions and **not part
of mailcow**: they have only been tried on the test server.

| Patch | What it fixes | Fits |
|---|---|---|
| [message-placeholders](message-placeholders.patch) | All pages stay blank after certain messages in Romanian, Spanish, Hungarian, Korean and Slovenian | `staging`, 2026-12a |
| [mailboxes-of-unknown-domain](mailboxes-of-unknown-domain.patch) | The API returns the mailboxes of all domains if a domain does not exist | `staging`, 2026-12a |
| [restore-after-installation](restore-after-installation.patch) | A new mailcow cannot restore a backup before its first update. For servers that are already installed, `update.sh` does the same | `staging`, 2026-12a |
| [right-to-left](right-to-left.patch) | Arabic is shown from left to right | `staging`, 2026-12a |
| [remember-language](remember-language.patch) | The chosen language is forgotten after the session | `staging`, 2026-12a |
| [empty-lists](empty-lists.patch) | Script error on the mail page while lists are empty | `staging`, 2026-12a |
| [quotation-marks](quotation-marks.patch) | Help texts end at the first quotation mark, backslashes in Turkish and Vietnamese | `staging` |
| [html-tags-in-translations](html-tags-in-translations.patch) | Misspelled or unclosed tags in 24 translations | `staging` |
| [mailbox-buttons-too-wide](mailbox-buttons-too-wide.patch) | Buttons above the mailboxes are pushed out of the page in Lithuanian | `staging`, 2026-12a |
| [rename-mailbox](rename-mailbox.patch) | After a mailbox got a new name, webmail and calendar can fail, and aliases with several recipients, spam settings, temporary addresses, quarantine and the sending limit keep the old one | `staging`, 2026-12a |
| [default-quota](default-quota.patch) | The dialog for a new mailbox suggests an unlimited one instead of the default of the domain | `staging`, 2026-12a |

They do not depend on each other and can be applied in any order. As of 23 December 2026. With all of them applied to
`staging`, [every test passes and 13 of the 14 known bugs are gone](../reports/2026-12-23-131654-staging.md).

One known bug has no patch: a phone gets no mail in a mailbox that nothing else has opened yet. The cause is in SOGo, which
mailcow only packages.

## Try them

On a test server, in mailcow's folder:

```bash
git apply --check remember-language.patch    # says nothing if the patch fits
git apply remember-language.patch
rm -rf data/web/templates/cache/*/           # compiled pages
docker compose restart php-fpm-mailcow
```

Undo it with `git apply --reverse`. `./run.sh --patched --branch staging` applies all of them to the test server and runs the
tests. Bugs that are gone are then reported as fixed.

## Suggest them to mailcow

- One pull request per patch, against `staging`, see mailcow's
  [guidelines](https://github.com/mailcow/mailcow-dockerized/blob/staging/CONTRIBUTING.md). `git am --keep-cr --keep-non-patch`
  turns a patch into a commit with its description.
- mailcow maintains its translations on [translate.mailcow.email](https://translate.mailcow.email/engage/mailcow-dockerized/).
  The changes to `lang.*.json` are better made there.
