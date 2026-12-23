"""Everything that mailcow's API can create and change, with data that works. Used by test_9_api.py"""
from dataclasses import dataclass, field

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from conftest import new_password


@dataclass
class Kind:
    """Something that can be added and deleted"""
    name: str
    add: str  # route after add/
    data: dict
    list: str  # route after get/ that lists all of them
    mine: dict  # how to recognize the new one in the list
    key: str = "id"  # what the other routes call it by
    delete: str = ""  # route after delete/, the same as for adding if empty
    changes: list = field(default_factory=list)  # (route after edit/, attributes, what the list shows afterwards)
    one: str = ""  # route after get/ for a single one, {} is its key


def dkim_key():
    key = rsa.generate_private_key(65537, 2048)
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()


def kinds(tag, domain, other, user, source=0):
    """tag: part of all names. domain: with the mailbox user@domain. other: a second domain without mailboxes. source: ID of
    a sync source, there is always one"""
    password, box = new_password(), f"{user}@{domain}"
    account = {"password": password, "password2": password}
    template = {"quarantine_notification": "daily", "quarantine_category": "reject", "tagged_mail_handler": "none"}
    return [
        Kind("admin", "admin", {"username": f"{tag}-admin", **account, "active": 1}, "admin/all",
             {"username": f"{tag}-admin"}, "username", changes=[("admin", {"active": 0}, {"active": 0})], one="admin/{}"),
        Kind("domain admin", "domain-admin", {"username": f"{tag}-da", **account, "domains": [domain], "active": 1},
             "domain-admin/all", {"username": f"{tag}-da"}, "username", one="domain-admin/{}",
             changes=[("domain-admin", {"active": 0, "domains": [domain, other]}, {"active": 0}),
                      ("da-acl", {"da_acl": ["quarantine"]}, {})]),
        Kind("API key", "api-key", {"description": f"{tag} key", "access": "ro", "allow_from": "192.0.2.10", "active": 1},
             "api-key/all", {"description": f"{tag} key"}, one="api-key/{}",
             changes=[("api-key", {"allow_from": ["192.0.2.11"], "active": 0}, {"active": 0, "allow_from": ["192.0.2.11"]})]),
        Kind("domain", "domain", {"domain": f"new.{domain}", "description": "Before", "aliases": 10, "mailboxes": 10,
                                  "defquota": 100, "maxquota": 100, "quota": 1000, "active": 1, "tags": ["customer"]},
             "domain/all", {"domain_name": f"new.{domain}"}, "domain_name", one="domain/{}",
             changes=[("domain", {"description": "After", "mailboxes": 11},
                       {"description": "After", "max_num_mboxes_for_domain": 11}),
                      ("rl-domain", {"rl_value": 7, "rl_frame": "h"}, {"rl": {"value": "7", "frame": "h"}})]),
        Kind("domain template", "domain/template", {
            "template": f"{tag} domains", "max_num_aliases_for_domain": 40, "max_num_mboxes_for_domain": 25,
            "def_quota_for_mbox": 20, "max_quota_for_mbox": 50, "max_quota_for_domain": 500, "active": 1},
             "domain/template/all", {"template": f"{tag} domains"}, one="domain/template/{}",
             changes=[("domain/template", {"template": f"{tag} domains", "max_num_aliases_for_domain": 41,
                                           "max_num_mboxes_for_domain": 25, "def_quota_for_mbox": 20,
                                           "max_quota_for_mbox": 50, "max_quota_for_domain": 500}, {})]),
        Kind("mailbox", "mailbox", {"local_part": f"{tag}-new", "domain": domain, "name": "Before", **account, "quota": 10,
                                    "active": 1, "tags": ["sales"]},
             f"mailbox/all/{domain}", {"username": f"{tag}-new@{domain}"}, "username", one="mailbox/{}",
             changes=[("mailbox", {"name": "After", "quota": 11}, {"name": "After", "quota": 11 * 1024 ** 2})]),
        Kind("mailbox template", "mailbox/template", {"template": f"{tag} mailboxes", "quota": 20, "active": 1, **template},
             "mailbox/template/all", {"template": f"{tag} mailboxes"}, one="mailbox/template/{}",
             changes=[("mailbox/template", {"template": f"{tag} mailboxes", "quota": 21, **template}, {})]),
        Kind("alias", "alias", {"address": f"{tag}-info@{domain}", "goto": box, "active": 1, "public_comment": "Before"},
             f"alias/all/{domain}", {"address": f"{tag}-info@{domain}"}, one="alias/{}",
             changes=[("alias", {"public_comment": "After"}, {"public_comment": "After"})]),
        Kind("alias domain", "alias-domain", {"alias_domain": f"alias.{domain}", "target_domain": domain, "active": 1},
             "alias-domain/all", {"alias_domain": f"alias.{domain}"}, "alias_domain", one="alias-domain/{}",
             changes=[("alias-domain", {"active": 0, "target_domain": other}, {"active": 0, "target_domain": other})]),
        Kind("temporary address", "time_limited_alias", {"username": box, "domain": domain, "description": f"{tag} shop",
                                                         "validity": 1},
             f"time_limited_aliases/{box}", {"description": f"{tag} shop"}, "address",
             changes=[("time_limited_alias", {"permanent": 1}, {"permanent": 1})]),
        Kind("app password", "app-passwd", {"username": box, "app_name": f"{tag} phone", "app_passwd": password,
                                            "app_passwd2": password, "protocols": ["imap_access"], "active": 1},
             f"app-passwd/all/{box}", {"name": f"{tag} phone"}, one="app-passwd/{}",
             changes=[("app-passwd", {"username": box, "active": 0}, {"active": 0})]),
        Kind("BCC rule", "bcc", {"local_dest": box, "bcc_dest": f"{tag}@peer.test", "type": "rcpt", "active": "1"},
             "bcc/all", {"bcc_dest": f"{tag}@peer.test"}, one="bcc/{}",
             changes=[("bcc", {"active": "0"}, {"active": 0})]),
        Kind("rule of a domain", "domain-policy", {"domain": domain, "object_list": "wl", "object_from": f"*@{tag}.peer.test"},
             f"policy_wl_domain/{domain}", {"value": f"*@{tag}.peer.test"}, "prefid"),
        Kind("rule of a mailbox", "mailbox-policy", {"username": box, "object_list": "bl", "object_from": f"*@{tag}.peer.test"},
             f"policy_bl_mailbox/{box}", {"value": f"*@{tag}.peer.test"}, "prefid"),
        Kind("forwarding host", "fwdhost", {"hostname": "192.0.2.77", "filter_spam": "1"}, "fwdhost/all",
             {"host": "192.0.2.77"}, "host", one="fwdhost/{}", changes=[("fwdhost", {"keep_spam": "1"}, {"keep_spam": "yes"})]),
        Kind("group", "mailbox-group", {"domain": domain, "name": f"{tag} group", "local_part": f"{tag}-group",
                                        "members": [box], "active": 1},
             f"mailbox-group/all/{domain}", {"name": f"{tag} group"}, one="mailbox-group/{}",
             changes=[("mailbox-group", {"description": "After"}, {"description": "After"})]),
        Kind("OAuth app", "oauth2-client", {"redirect_uri": f"https://{tag}.peer.test/callback"}, "oauth2-client/all",
             {"redirect_uri": f"https://{tag}.peer.test/callback"}, one="oauth2-client/{}",
             changes=[("oauth2-client", {"redirect_uri": f"https://{tag}.peer.test/callback", "renew_secret": 1}, {})]),
        Kind("recipient map", "recipient_map", {"recipient_map_old": f"{tag}@old.test", "recipient_map_new": box, "active": "1"},
             "recipient_map/all", {"recipient_map_old": f"{tag}@old.test"}, one="recipient_map/{}",
             changes=[("recipient_map", {"active": "0"}, {"active": 0})]),
        Kind("relay host", "relayhost", {"hostname": f"[{tag}.peer.test]:587", "username": "me", "password": password},
             "relayhost/all", {"hostname": f"[{tag}.peer.test]:587"}, one="relayhost/{}",
             changes=[("relayhost", {"active": "0"}, {"active": 0})]),
        Kind("transport", "transport", {"destination": f"{tag}.peer.test", "nexthop": "[192.0.2.78]:25", "username": "",
                                        "password": "", "is_mx_based": "0", "active": "1"},
             "transport/all", {"destination": f"{tag}.peer.test"}, one="transport/{}",
             changes=[("transport", {"nexthop": "[192.0.2.79]:25", "active": "0"}, {"nexthop": "[192.0.2.79]:25", "active": 0})]),
        Kind("resource", "resource", {"domain": domain, "description": f"{tag} room", "kind": "location",
                                      "multiple_bookings": 0, "active": 1},
             "resource/all", {"description": f"{tag} room"}, "name", one="resource/{}",
             changes=[("resource", {"description": f"{tag} room", "multiple_bookings": 3, "active": 1},
                       {"multiple_bookings": 3})]),
        Kind("TLS rule", "tls-policy-map", {"dest": f"{tag}.peer.test", "policy": "encrypt", "active": "1"},
             "tls-policy-map/all", {"dest": f"{tag}.peer.test"}, one="tls-policy-map/{}",
             changes=[("tls-policy-map", {"policy": "dane", "parameters": ""}, {"policy": "dane"})]),
        Kind("sync source", "syncjob_source", {"name": f"{tag} source", "host": "192.0.2.80", "port": 993, "enc": "SSL",
                                               "auth_type": "PLAIN", "scope": "all", "active": 1},
             "syncjob_source/all", {"name": f"{tag} source"}, one="syncjob_source/{}",
             changes=[("syncjob_source", {"description": "After"}, {"description": "After"})]),
        Kind("sync job", "syncjob", {"username": box, "source_id": source, "user1": f"{tag}-old", "password1": password,
                                     "mins_interval": 43800, "active": 0},
             "syncjobs/all/no_log", {"user1": f"{tag}-old"}, changes=[("syncjob", {"mins_interval": 40000}, {"mins_interval": 40000})]),
        Kind("filter", "filter", {"username": box, "script_desc": f"{tag} filter", "script_data": "keep;",
                                  "filter_type": "prefilter", "active": 1},
             f"filters/{box}", {"script_desc": f"{tag} filter"}, changes=[("filter", {"active": 0}, {"active": 0})]),
        Kind("Rspamd rule", "rsetting", {"desc": f"{tag} rule", "content": "priority = 1;\nrcpt = \"nobody@nowhere.test\";\n"
                                                                           "apply \"default\" {\n  symbols_disabled = [];\n}",
                                         "active": "1"},
             "rsetting/all", {"desc": f"{tag} rule"}, one="rsetting/{}", changes=[("rsetting", {"active": "0"}, {"active": 0})]),
    ]


def settings_of(box):
    """What can be set for a mailbox: (route after edit/, attributes, route after get/, what it shows afterwards)"""
    return [
        ("delimiter_action", {"tagged_mail_handler": "subject"}, None, {}),
        ("quarantine_category", {"quarantine_category": "all"}, f"mailbox/{box}", {}),
        ("quarantine_notification", {"quarantine_notification": "never"}, f"mailbox/{box}", {}),
        ("rl-mbox", {"rl_value": 9, "rl_frame": "m"}, f"rl-mbox/{box}", {"value": "9", "frame": "m"}),
        ("spam-score", {"spam_score": "6,12"}, f"spam-score/{box}", {"score": "6,12"}),
        ("tls_policy", {"tls_enforce_in": 1, "tls_enforce_out": 1}, f"mailbox/{box}", {}),
        ("user-acl", {"user_acl": ["pushover"]}, None, {}),
        ("mailbox/custom-attribute", {"attribute": ["desk"], "value": ["42"]}, f"mailbox/{box}",
         {"custom_attributes": {"desk": "42"}}),
        ("pushover", {"key": "u" * 30, "token": "a" * 30, "active": 1, "title": "e2e"}, None, {}),
    ]


def server_settings(tag, domain):
    """What can be set for the whole server: (route after edit/, items, attributes)"""
    return [
        ("passwordpolicy", None, {"length": 9, "chars": 1, "lowerupper": 0, "special_chars": 0, "numbers": 0}),
        ("imapsync_settings", None, {"max_parallel": 3, "max_kb_per_second": 2000}),
        ("fail2ban", ["none"], {"ban_time": "1801", "ban_time_increment": "1", "max_ban_time": "86400", "max_attempts": "10",
                                "retry_window": "600", "netban_ipv4": "32", "netban_ipv6": "128", "whitelist": "",
                                "blacklist": "", "manage_external": "0"}),
        ("quarantine", ["none"], {"action": "settings", "retention_size": "21", "max_size": "15", "max_score": "", "max_age": "365",
                                  "release_format": "raw", "exclude_domains": [], "sender": f"{tag}@{domain}", "subject": "",
                                  "bcc": "", "redirect": "", "html_tmpl": ""}),
        ("quota_notification", ["quota_notification"], {"sender": f"{tag}@{domain}", "subject": tag, "html_tmpl": ""}),
        ("quota_notification_bcc", ["quota_bcc"], {"domain": domain, "bcc_rcpt": f"{tag}@{domain}", "active": "1"}),
        ("reset-password-notification", None, {"from": f"{tag}@{domain}", "subject": tag, "text_tmpl": tag, "html_tmpl": tag}),
        ("app_links", None, {"app": [tag], "href": [f"https://{tag}.peer.test"], "user_href": [f"https://{tag}.peer.test"],
                             "hide": ["0"]}),
        ("custom_login", None, {"hide_user_quicklink": 1, "hide_domainadmin_quicklink": 0, "hide_admin_quicklink": 0,
                                "force_sso": 0}),
        ("ip_check", None, {"ip_check_opt_in": 1}),
        ("ui_texts", None, {"title_name": tag, "main_name": tag, "apps_name": tag, "help_text": tag, "ui_footer": tag,
                            "ui_announcement_text": tag, "ui_announcement_type": "info", "ui_announcement_active": 1}),
        ("ui_theme", None, {"ui_theme": "servercow"}),
        ("cors", None, {"allowed_origins": [f"https://{tag}.peer.test"], "allowed_methods": ["GET"]}),
        ("service_settings/acme", None, {"ADDITIONAL_SAN": f"{tag}.{domain}"}),
        ("rspamd-map", ["global_smtp_from_blacklist.map"], {"rspamd_map_data": f"/^{tag}@peer\\.test$/i"}),
        ("identity-provider", None, {
            "authsource": "generic-oidc", "authorize_url": f"https://{tag}.peer.test/a", "token_url": f"https://{tag}.peer.test/t",
            "userinfo_url": f"https://{tag}.peer.test/u", "client_id": tag, "client_secret": tag,
            "redirect_url": "https://mail.cow.test", "client_scopes": "openid profile email"}),
    ]
