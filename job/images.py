#!/usr/bin/env python3
"""Prints the images that this version of mailcow needs and that nobody can download yet.

    images.py COMMIT

mailcow changes the version in docker-compose.yml first and publishes the image later, sometimes hours later. Until then
this version cannot be installed. Prints nothing if everything is there, or if it is not possible to find out."""
import json
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

COMPOSE = "https://raw.githubusercontent.com/mailcow/mailcow-dockerized/{}/docker-compose.yml"
KINDS = ", ".join(f"application/vnd.{kind}+json" for kind in (
    "oci.image.index.v1", "oci.image.manifest.v1", "docker.distribution.manifest.list.v2", "docker.distribution.manifest.v2"))


def get(url, method="GET", **headers):
    with urlopen(Request(url, method=method, headers=headers), timeout=30) as answer:
        return answer.read().decode()


def is_there(name, version):
    token = json.loads(get(f"https://ghcr.io/token?scope=repository:{name}:pull"))["token"]
    try:
        get(f"https://ghcr.io/v2/{name}/manifests/{version}", "HEAD", Authorization=f"Bearer {token}", Accept=KINDS)
    except HTTPError as e:
        if e.code == 404:
            return False
        raise
    return True


try:
    images = sorted(set(re.findall(r"^\s*image: ghcr\.io/(mailcow/[\w-]+):([\w.-]+)", get(COMPOSE.format(sys.argv[1])), re.M)))
    print(", ".join(f"{name}:{version}" for name, version in images if not is_there(name, version)))
except OSError as e:
    print(f"cannot check the images: {e}", file=sys.stderr)
