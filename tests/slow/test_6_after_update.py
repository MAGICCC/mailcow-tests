"""After an update with mailcow's own update.sh: did it treat the settings of the admin well?"""
import json

import pytest
import requests

from helpers import on_mailcow, step

SECRETS_AND_NAMES = {"MAILCOW_HOSTNAME", "DBNAME", "DBUSER", "DBPASS", "DBROOT", "REDISPASS", "API_KEY", "API_ALLOW_FROM",
                     "SOGO_URL_ENCRYPTION_KEY", "TZ", "COMPOSE_PROJECT_NAME", "IPV4_NETWORK", "IPV6_NETWORK",
                     "ENABLE_IPV6", "SKIP_LETS_ENCRYPT", "MAILCOW_PASS_SCHEME", "HTTP_PORT", "HTTPS_PORT", "SMTP_PORT"}


@pytest.fixture(scope="module")
def updated(lab):
    if on_mailcow(lab, "[ -f /root/mailcow.conf.before ] && echo yes || true") != "yes":
        pytest.skip("this version was not installed with update.sh")


def test_code_is_up_to_date(lab, updated):
    """update.sh brought the newest code, without conflicts"""
    git = on_mailcow(lab, "git merge-base --is-ancestor $(cat /root/e2e-commit) HEAD && echo merged || echo 'not merged'\n"
                          "git diff --name-only --diff-filter=U | wc -l\n"
                          "git grep -lE '^(<<<<<<<|>>>>>>>) ' -- data _modules '*.sh' '*.yml' ':!data/web/js' | wc -l").split("\n")
    step(f"commit: {git[0]}, open conflicts: {git[1]}, files with conflict marks: {git[2]}")
    assert git == ["merged", "0", "0"]
    # mailcow's developers may have changed the branch since the update
    tested, newest, code = on_mailcow(lab, "cat /root/e2e-commit; git ls-remote origin refs/heads/$(cat /root/e2e-branch) | "
                                           "cut -f1; code=0; ./update.sh --check >/dev/null 2>&1 </dev/null || code=$?; "
                                           "echo $code").split("\n")
    step(f"update.sh --check: exit code {code} (0 = updates, 3 = no updates)"
         + ("" if newest == tested else f", the branch has changed during this run: {newest[:8]}"))
    assert code == ("3" if newest == tested else "0")


def test_settings_survived(lab, updated):
    """mailcow.conf keeps its passwords and settings and has all new options"""
    conf = json.loads(on_mailcow(lab, "python3 /home/claude/e2e/job/compare-conf.py"))
    for name, value in conf.items():
        step(f"{name}: {', '.join(value) or 'none' if isinstance(value, list) else value}")
    assert not SECRETS_AND_NAMES & set(conf["changed"] + conf["removed"])
    assert not conf["missing"], "options that update.sh should have added"
    assert not conf["twice"]


def test_changed_files_survived(lab, updated):
    """Changes of the admin in mailcow's own files are still there"""
    zones = on_mailcow(lab, "grep -c 'mailcow-e2e: private test zones' data/conf/unbound/unbound.conf || true")
    step(f"own lines in unbound.conf: {'still there' if zones == '1' else 'gone'}")
    assert zones == "1"


def test_web_interface_knows_its_version(lab, updated):
    """The web interface shows the new version"""
    info = on_mailcow(lab, "grep -oE 'GIT_COMMIT=\"[0-9a-f]+' data/web/inc/app_info.inc.php; cat /root/e2e-commit").split("\n")
    step(f"web interface: {info[0][-40:][:8]}, installed: {info[1][:8]}")
    assert info[0].endswith(info[1])
    assert requests.get(f"https://{lab.web}/", verify=False, timeout=60).status_code == 200
