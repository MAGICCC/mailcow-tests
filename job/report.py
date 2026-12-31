"""Turns the results of a run into a report for GitHub (report.md) and a short summary for the terminal.

    report.py RESULTS_DIR STARTED SLOW VERSION BASE_VERSION
    report.py --index REPORTS_DIR       list of all published reports, for reports/README.md
    report.py --latest REPORTS_DIR      the last few of them, for README.md
    report.py --tested REPORTS_DIR BRANCH COMMIT    exit code 0 if there is a report of a full run for this commit

Reports may be published, so passwords, the API key and addresses of the private network are blanked.
"""
import html
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ICONS = {"passed": "✅", "failed": "❌", "known bug": "🐞", "fixed": "🎉", "skipped": "⏭️"}
REPO = "https://github.com/mailcow/mailcow-dockerized"


def read_conf(path):
    lines = (line.strip() for line in path.read_text().splitlines()) if path.exists() else []
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))


class Redactor:
    def __init__(self):
        conf, state = read_conf(Path(__file__).parent.parent / "lab.conf"), Path.home() / "e2e-state.json"
        self.words = {conf.get("MAILCOW_IP"): "[mailcow VM]", conf.get("CLIENT_IP"): "[client VM]",
                      read_conf(Path.home() / "e2e.env").get("API_KEY"): "[API key]"}
        if state.exists():
            data = json.loads(state.read_text())
            self.words.update({data[k]: "[password]" for k in ("anna", "ben", "app")})
        self.words.pop(None, None)

    def __call__(self, text):
        for word, name in self.words.items():
            text = text.replace(word, name)
        text = re.sub(r"[\w-]{20,}aA1!", "[password]", text)
        text = re.sub(r"\b[0-9A-F]{6}(-[0-9A-F]{6}){4}\b", "[API key]", text)
        # real IPv6 addresses, but not the documentation ones that the tests use
        text = re.sub(r"\b(?!2001:0?db8:)[23][0-9a-f]{3}:[0-9a-f:]{4,}", "[public address]", text, flags=re.I)
        # 172.22.1.x stays: mailcow's containers, the same everywhere
        return re.sub(r"\b(10\.\d+|192\.168|172\.(1[6-9]|2[013-9]|3[01]))\.\d+\.\d+\b", "[private address]", text)


def count(tests):
    result = {}
    for t in tests:
        result[t["outcome"]] = result.get(t["outcome"], 0) + 1
    return result


def words(counts):
    order = ("failed", "passed", "known bug", "fixed", "skipped")
    names = {"known bug": ("known bug", "known bugs"), "fixed": ("known bug fixed", "known bugs fixed")}
    return ", ".join(f"{counts[k]} {names.get(k, (k, k))[counts[k] != 1]}" for k in order if counts.get(k))


def duration(seconds):
    return f"{seconds:.1f} s" if seconds < 10 else f"{seconds:.0f} s" if seconds < 90 else f"{seconds / 60:.0f} min"


def block(lines):
    # HTML instead of ``` because the text could contain ``` itself
    return "<pre>" + html.escape("\n".join(lines), quote=False) + "</pre>"


def server_log(path, test):
    """mailcow's log lines from the time of a failed test, without the noise"""
    def stamp(seconds):
        return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    first, last, found = stamp(test["start"] - 1), stamp(test["end"] + 1), []
    if path.exists():
        for line in path.open(errors="replace"):
            match = re.match(r"(\S+?)-mailcow-1\s*\|\s*(\d{4}-\S{14})\S*\s(.*)", line)
            if match and first <= match[2] <= last and re.search(
                    r"reject|error|warning|fail|denied|status=|rspamd_task_write_log|ban", match[3], re.I) \
                    and not re.search(r"RCPT RESOLVER|NOTIFY: pushover|User auth for user", match[3]):
                found.append(f"{match[2][11:]} {match[1]}: {match[3][:300]}")
    return sorted(set(found))[-25:]  # some lines are saved twice


def version_of(text):
    branch, commit, date, tag = (text.split() + ["", "", "", ""])[:4]
    return {"branch": branch, "commit": commit, "date": date, "tag": tag}


def write_report(out, started, slow, version, base, updated=""):
    tests = [json.loads(line) for line in (out / "tests.jsonl").open()]
    clean, version, base, updated = Redactor(), version_of(version), version_of(base), version_of(updated)
    counts, groups = count(tests), {}
    patched = os.environ.get("E2E_PATCHED") == "yes"
    for t in tests:
        groups.setdefault(t["group"], []).append(t)
    failed = counts.get("failed", 0)
    begin = datetime.strptime(started, "%Y-%m-%dT%H:%M:%SZ")
    took = max(t["end"] for t in tests) - begin.replace(tzinfo=timezone.utc).timestamp()
    meta = {"id": out.name, "date": begin.strftime("%Y-%m-%d %H:%M"), "branch": version["branch"],
            "commit": version["commit"], "counts": counts, "slow": slow == "yes", "took": round(took),
            **({"patched": True} if patched else {})}

    def commit(v):
        if not v["commit"]:
            return "could not be installed"
        return f"[`{v['commit'][:8]}`]({REPO}/commit/{v['commit']}) from {v['date']}"

    md = [f"<!-- mailcow-tests {json.dumps(meta)} -->",
          f"# {'❌' if failed else '✅'} mailcow `{version['branch']}`{' with patches' if patched else ''}: {words(counts)}", "",
          "| | |", "|---|---|",
          f"| **Tested version** | {version['branch']}, {commit(version)} |"]
    if base["commit"] and base["commit"] != version["commit"]:
        newer = f", to {commit(updated)}, because the branch had changed" if updated["commit"] not in ("", version["commit"]) else ""
        md.append(f"| **Update tested** | from {base['tag'] or base['branch']}, {commit(base)}{newer} |")
    if patched:
        md.append("| **Changed** | with the fixes from [patches](../patches/README.md) |")
    md += [f"| **Run** | {meta['date']} UTC, took {duration(took)}"
           f"{', with backup, restore, reboot and update' if 'Reboot' in groups else ''} |", "",
           "| Area | Result | Time |", "|---|---|---:|"]
    for name, items in groups.items():
        c = count(items)
        md.append(f"| {'❌' if c.get('failed') else '✅'} {name} | {words(c)} | "
                  f"{duration(sum(t['end'] - t['start'] for t in items))} |")

    if failed:
        md += ["", "## Failed"]
        for t in (t for t in tests if t["outcome"] == "failed"):
            md += ["", f"### ❌ {t['title']}", "", f"{t['group']}. {t['details']}", "",
                   block(t["error"].split("\n")[:12]), "", "What the test did:", "", steps(t)]
            log = server_log(out / "mailcow.log", t)
            if log:
                md += ["", "<details><summary>mailcow's log at that time</summary>", "", block(log), "", "</details>"]
    bugs = [t for t in tests if t["bug"]]
    if bugs:
        md += ["", "## Known bugs in mailcow", ""]
        for t in bugs:
            md.append(f"- {ICONS[t['outcome']]} **{html.escape(t['title'])}**: {html.escape(t['bug'], quote=False)}"
                      + (". **Fixed " + ("with the patch" if patched else "in this version") + "**"
                         if t["outcome"] == "fixed" else "")
                      + (f" → [patch](../patches/{t['patch']}.patch)" if t.get("patch") else ""))
    md += ["", "## All tests", "", "Open a test to see what it did, step by step."]
    for name, items in groups.items():
        c = count(items)
        md += ["", f"<details{' open' if c.get('failed') else ''}>"
                   f"<summary><b>{html.escape(name)}</b>: {words(c)}</summary>", ""]
        for t in items:
            md += [f"<details><summary>{ICONS[t['outcome']]} {html.escape(t['title'])} "
                   f"<i>({duration(t['end'] - t['start'])})</i></summary>", ""]
            md += [t["details"], ""] if t["details"] else []
            md += [steps(t), "", "</details>"]
        md += ["", "</details>"]
    md += ["", "---", "Made by [mailcow-tests](../README.md). Passwords, keys and private addresses are blanked.", ""]
    (out / "report.md").write_text(clean("\n".join(md)))

    text = [f"{'FAILED' if failed else 'OK'}: {words(counts)} in {duration(took)}"]
    text += [f"  ✗ {t['group']}: {t['title']}" for t in tests if t["outcome"] == "failed"]
    (out / "summary.txt").write_text(clean("\n".join(text) + "\n"))


def steps(test):
    noise = re.compile(r"^\s*(Image|Container|Volume|Network) ")  # progress of docker compose
    return block([f"{t:6.1f} s  {text}" for t, text in test["steps"] if not noise.match(text)] or ["no steps noted"])


def read_meta(path):
    match = re.match(r"<!-- mailcow-tests (.*) -->", path.open().readline())
    return {**json.loads(match[1]), "file": path.name} if match else None


def table(metas, folder=""):
    rows = ["| | Run (UTC) | Version | Result | Time |", "|---|---|---|---|---:|"]
    for m in metas:
        commit = f"[`{m['commit'][:8]}`]({REPO}/commit/{m['commit']})" if m["commit"] else "(not installed)"
        rows.append(f"| {'❌' if m['counts'].get('failed') else '✅'} | [{m['date']}]({folder}{m['file']}) | "
                    f"{m['branch']} {commit}{' **with patches**' if m.get('patched') else ''} | {words(m['counts'])}"
                    f"{' (full run)' if m['slow'] else ''} | {duration(m['took'])} |")
    return "\n".join(rows)


def all_metas(folder):
    metas = [read_meta(p) for p in Path(folder).glob("*.md") if p.name != "README.md"]
    return sorted((m for m in metas if m), key=lambda m: m["date"], reverse=True)


if __name__ == "__main__":
    if sys.argv[1] == "--index":
        print("# Test reports\n\nNewest first. A full run also tests backup, restore, reboot and update.\n")
        print(table(all_metas(sys.argv[2])))
    elif sys.argv[1] == "--latest":
        print(table(all_metas(sys.argv[2])[:5], "reports/"))
    elif sys.argv[1] == "--tested":
        branch, commit = sys.argv[3:]
        # with patches it is not the version that others get
        sys.exit(not any(m["slow"] and not m.get("patched") and (m["branch"], m["commit"]) == (branch, commit)
                         for m in all_metas(sys.argv[2])))
    else:
        write_report(Path(sys.argv[1]), *sys.argv[2:])
