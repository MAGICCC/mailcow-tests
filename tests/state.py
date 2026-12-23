"""Everything mailcow has stored, to see what a request has changed, and to put settings back"""
import re

from helpers import on_mailcow

# written by mailcow itself all the time, or only a record of what happened
NOT_OURS = ("logs", "sasl_log", "quota2", "quota2replica", "sogo_sessions_folder", "sogo_cache_folder", "sogo_user_profile",
            "_sogo_static_view", "versions", "forced_sync")
# settings in Redis have names in capitals. These are not settings
NOT_SETTINGS = "LOG$|^RS$|^RS_|HEALTH|^PM_|FAIL_TIME|SHORTCOUNTRY|^BAYES|BANS|QUEUE|CACHE"
REDIS = "docker compose exec -T redis-mailcow sh -c 'redis-cli -a $REDISPASS --no-auth-warning --raw eval \"$0\" 0' "
KEYS = f"""local keys = {{}}
for _, k in ipairs(redis.call("KEYS", "*")) do
  local ours = k:match("^[A-Z][A-Z0-9_]+$")
  for part in ("{NOT_SETTINGS}"):gmatch("[^|]+") do if k:match(part) then ours = nil end end
  if ours then table.insert(keys, k) end
end
table.sort(keys)
"""


def lua(lab, script):
    return on_mailcow(lab, "cat > /tmp/e2e.lua <<'LUA'\n" + KEYS + script + "\nLUA\n" + REDIS + '"$(cat /tmp/e2e.lua)"')


def rows(lab, tables):
    dump = on_mailcow(lab, ". ./mailcow.conf\ndocker compose exec -T mysql-mailcow mysqldump -u$DBUSER -p$DBPASS "
                           f"--skip-extended-insert --skip-comments --no-create-info --skip-triggers {tables} 2>/dev/null "
                           "| grep '^INSERT' || true")
    return {re.sub(r"^INSERT INTO `(\w+)` VALUES ", r"\1: ", line) for line in dump.split("\n") if line}


def records(lab):
    """What mailcow notes about the past. New ones are added all the time, but nobody should be able to remove any"""
    return rows(lab, "$DBNAME logs sasl_log")


def state(lab):
    """All rows of the database and all settings in Redis, as a set of lines"""
    ignore = " ".join(f"--ignore-table=$DBNAME.{table}" for table in NOT_OURS)
    redis = lua(lab, """local out = {}
for _, k in ipairs(keys) do
  local kind = redis.call("TYPE", k).ok
  if kind == "string" then table.insert(out, k .. " = " .. redis.call("GET", k):gsub("%s+", " ")) end
  if kind == "hash" then
    local all = redis.call("HGETALL", k)
    for i = 1, #all, 2 do table.insert(out, k .. "." .. all[i] .. " = " .. all[i + 1]:gsub("%s+", " ")) end
  end
  if kind == "list" then table.insert(out, k .. " = " .. table.concat(redis.call("LRANGE", k, 0, -1), ", "):gsub("%s+", " ")) end
end
return out""")
    return rows(lab, f"{ignore} $DBNAME") | {line for line in redis.split("\n") if line}


MAPS = "data/conf/rspamd/custom/global_smtp_from_blacklist.map"


def save_settings(lab):
    on_mailcow(lab, f"cp -p {MAPS} /root/e2e-map")
    lua(lab, 'for _, k in ipairs(keys) do redis.call("COPY", k, "e2e:" .. k, "REPLACE") end return #keys')


def restore_settings(lab):
    on_mailcow(lab, f"cat /root/e2e-map > {MAPS}")
    lua(lab, """for _, k in ipairs(keys) do if redis.call("EXISTS", "e2e:" .. k) == 0 then redis.call("DEL", k) end end
for _, k in ipairs(redis.call("KEYS", "e2e:*")) do redis.call("RENAME", k, k:sub(5)) end
return 1""")
