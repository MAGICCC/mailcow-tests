#!/usr/bin/env bash
# Waits until mailcow answers and its slow starters are done. Changes nothing. Runs on the mailcow VM as root.
cd /opt/mailcow-dockerized || exit 1
. ./mailcow.conf

greets() {  # greets PORT TEXT: the service sends this greeting
  local line
  line=$(timeout 6 bash -c "exec 3<>/dev/tcp/127.0.0.1/$1 && head -n 1 <&3" 2>/dev/null)
  [[ $line == "$2"* ]]
}
api() { [ "$(curl -sk -m 5 -o /dev/null -w '%{http_code}' -H "X-API-Key: $API_KEY" https://127.0.0.1/api/v1/get/status/version)" = 200 ]; }
healthy() { ! docker compose ps --format '{{.Status}}' | grep -q 'health: starting'; }
spam_filter() { docker compose exec -T rspamd-mailcow rspamadm control stat >/dev/null 2>&1; }

for _ in $(seq 1 120); do
  waiting=''
  api || waiting+=' API'
  healthy || waiting+=' health-checks'
  greets 143 '* OK' || waiting+=' IMAP'
  greets 587 '220' || waiting+=' SMTP'
  spam_filter || waiting+=' spam-filter'
  [ -n "$waiting" ] || exit 0
  sleep 3
done
echo "mailcow is not ready after 6 minutes, still waiting for:$waiting" >&2
docker compose ps --format '{{.Name}} {{.Status}}' >&2
exit 1
