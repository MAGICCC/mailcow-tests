"""After the wipe, before the restore."""
import pytest

from helpers import on_mailcow, step
from keep import DOMAIN


def test_everything_is_gone(api):
    """The wiped mailcow has no domains any more

    Proves that the checks after the restore do not just find the old data."""
    domains = [d["domain_name"] for d in api.get("get/domain/all") or []]
    step(f"domains: {domains or 'none'}")
    assert DOMAIN not in domains and not domains


@pytest.mark.known_bug("generate_config.sh leaves DOCKER_COMPOSE_VERSION in mailcow.conf empty. Until update.sh has run "
                       "once, backup_and_restore.sh refuses to restore: \"Can not read DOCKER_COMPOSE_VERSION\"",
                       patch="restore-after-installation")
def test_fresh_installation_can_restore(lab):
    """A freshly installed mailcow can restore a backup

    That is the situation after losing a server."""
    line = on_mailcow(lab, "grep '^DOCKER_COMPOSE_VERSION=' mailcow.conf || true")
    step(f"mailcow.conf: {line or 'no DOCKER_COMPOSE_VERSION'}")
    assert line.removeprefix("DOCKER_COMPOSE_VERSION=") in ("native", "standalone"), "DOCKER_COMPOSE_VERSION is empty"
