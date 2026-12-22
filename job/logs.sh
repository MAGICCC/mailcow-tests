#!/usr/bin/env bash
# mailcow's own logs since the given time, for failed tests. Runs on the mailcow VM as root.
cd /opt/mailcow-dockerized && docker compose logs --no-color -t --since "$1" \
  postfix-mailcow dovecot-mailcow rspamd-mailcow sogo-mailcow nginx-mailcow php-fpm-mailcow netfilter-mailcow
