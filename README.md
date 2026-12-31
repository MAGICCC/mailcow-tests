# Website of mailcow-tests

This branch has only the website, <https://magiccc.github.io/mailcow-tests/>. The tests themselves are on
[`master`](https://github.com/MAGICCC/mailcow-tests).

| File | |
|---|---|
| `setup.md` | The page about the setup. Addresses, sizes and times in `{{ }}` come from the scripts and the newest report |
| `pages.py` | Fills in `setup.md`, and writes a page for every area of the tests from the newest full run of `master` |
| `zensical.toml` | Name, menu and colours of the website, built with [Zensical](https://zensical.org) |

The workflow *Website* on `master` builds and publishes it: after every new report, when the tests or the setup change, and
when something changes here. Only the numbers follow the scripts by themselves. If the setup works differently, change the
text in `setup.md` too. A new area of tests also needs a line in the menu in `zensical.toml`.

## Look at it before publishing

```bash
git clone https://github.com/MAGICCC/mailcow-tests suite
pip install zensical==0.1.8
python3 pages.py suite
zensical serve
```
