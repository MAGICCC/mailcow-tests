"""Writes the pages of the website from the tests on the branch master and their newest report.

    pages.py SUITE [REPORT]      SUITE is a folder with the branch master. Without REPORT it takes the newest full run of master

docs/index.md is made from setup.md, with the numbers of the scripts and the report filled in. docs/tests/ has a page for
every area. Their descriptions come from the table in README.md, the links to the code from tests/.
Zensical then builds the website, see zensical.toml.
"""
import ast
import html
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SUITE = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(SUITE / "job"))
from report import REPO as MAILCOW, all_metas, duration, read_conf, read_meta, table, words  # noqa: E402

GITHUB = "https://github.com/MAGICCC/mailcow-tests/blob/master"
OUT = HERE / "docs/tests"
# icon in the report -> heading, and the kind of box that Zensical draws
KINDS = {"❌": ("Failed", "failure"), "🐞": ("Known bugs", "bug"), "🎉": ("Fixed in this version", "tip"),
         "✅": ("Passed", "success"), "⏭️": ("Left out", "note")}
TEST = re.compile(r"<details><summary>(\S+) (.*?) <i>\((.*?)\)</i></summary>\n(.*?)\n</details>", re.S)


def descriptions():
    rows = re.findall(r"^\| \*\*(.+?)\*\*.*? \| (.+) \|$", (SUITE / "README.md").read_text(), re.M)
    return dict(rows)


def sources():
    """Title of a test -> where its code is"""
    found = {}
    for path in sorted((SUITE / "tests").rglob("test_*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.FunctionDef) and node.name.startswith("test_") and ast.get_docstring(node):
                found[ast.get_docstring(node).split("\n")[0].strip()] = f"{path.relative_to(SUITE)}#L{node.lineno}"
    return found


def known_bugs(text):
    """Title of a test -> what goes wrong, as HTML with the link to the patch"""
    found = {}
    for title, about, name, link in re.findall(
            r"^- \S+ \*\*(.*?)\*\*: (.*?)(?: → \[(.*?)\]\(\.\./(.*?)\))?$", text, re.M):
        about = about.replace("**", "").rstrip(".") + "."
        found[title] = about + (f' <a href="{GITHUB}/{link}">See the {name}</a>.' if link else "")
    return found


def steps(text):
    lines = []
    for line in text.split("\n"):
        match = re.match(r"\s*([\d.]+ s)  (.*)", line)
        if match:
            lines.append(list(match.groups()))
        elif lines:
            lines[-1][1] += "\n" + line  # a step with several lines
        else:
            lines.append(["", line])
    rows = (f"<li><span>{at}</span><span>{what.replace('-&gt;', '→')}</span></li>" for at, what in lines)
    return '<ol class="steps">' + "".join(rows) + "</ol>"


def seconds(text):
    number, unit = text.split()
    return float(number) * {"s": 1, "min": 60}[unit]


def setup_page(times, meta):
    """setup.md has places like {{ MAILCOW_TUN }}. If something is not found any more, the build stops with an error"""
    def find(pattern, content):
        match = re.search(pattern, content, re.M)
        assert match, f"not found: {pattern}"
        return match.groups()
    values = {k: v.strip() for k, v in read_conf(SUITE / "lab.conf.example").items()}
    for name in ("MAILCOW", "CLIENT"):
        cores, ram, disk = find(rf'lab create "\$' + name + r'_VMID" \S+ \S+ (\d+) (\d+) (\d+)', (SUITE / "setup.sh").read_text())
        values[f"{name} size"] = f"{cores} cores, {int(ram) // 1024} GB RAM, {disk} GB disk"
    values["night"] = find(r"^time=\$\{1:-(\d\d:\d\d)\}", (SUITE / "schedule.sh").read_text())[0]
    values["took"], values["date"] = duration(meta["took"]), meta["date"][:10]
    slow = ("Installation", "Backup and restore", "Reboot", "Self-healing", "Outages", "Certificates", "IPv6")
    for name, time in times.items():
        values["time of " + ("Update" if name.startswith("Update to ") else name)] = time
    values["time of the quick tests"] = duration(sum(
        seconds(time) for name, time in times.items() if name not in slow and not name.startswith("Update to ")))
    def value(match):
        # a run that was stopped does not have all stages
        return values.get(match[1], "not run") if match[1].startswith("time of ") else values[match[1]]
    return re.sub(r"\{\{ (.+?) \}\}", value, (HERE / "setup.md").read_text())


def box(number, test, bugs, code):
    icon, title, time, body = test
    log = re.search(r"<pre>(.*?)</pre>", body, re.S)
    why = html.escape(html.unescape(body[:log.start()] if log else body).strip(), quote=False)
    plain = html.unescape(title)
    # tests with several variants have the variant in brackets at the end
    where = code.get(plain) or code.get(re.sub(r" \((?:[^()]|\([^()]*\))*\)$", "", plain)) or "job/job.sh"
    parts = [f'<details class="{KINDS[icon][1]}" id="test-{number}">',
             f'<summary>{title}<span class="time">{time}</span></summary>']
    parts += [f"<p>{why}</p>"] if why else []
    parts += [f'<p><strong>What goes wrong:</strong> {bugs[title]}</p>'] if title in bugs else []
    parts += [steps(log[1])] if log else []
    parts += [f'<p><a href="{GITHUB}/{where}">Code of this test</a></p>', "</details>"]
    return "\n".join(parts)


def main(report):
    text, meta = report.read_text(), read_meta(report)
    bugs, code, about = known_bugs(text), sources(), descriptions()
    times = dict(re.findall(r"^\| \S+ (.+?) \| .+? \| (.+?) \|$", text, re.M))
    run = f"{GITHUB}/reports/{report.name}"
    version = f"`{meta['branch']}`, commit [`{meta['commit'][:8]}`]({MAILCOW}/commit/{meta['commit']})"
    nav = (HERE / "zensical.toml").read_text()
    (HERE / "docs/index.md").write_text(setup_page(times, meta))
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)

    rows, broken, total = [], [], 0
    areas = re.split(r"^<details(?: open)?><summary><b>(.*?)</b>: (.*?)</summary>$", text[text.index("## All tests"):], flags=re.M)
    for name, result, body in zip(areas[1::3], areas[2::3], areas[3::3]):
        name = html.unescape(name)
        title = re.sub(r"^Update to .*", "Update", name)
        file = re.sub(r"\W+", "-", title.lower()).strip("-") + ".md"
        if f"tests/{file}" not in nav:
            print(f"zensical.toml: tests/{file} is missing in the menu", file=sys.stderr)
        page = [f"# {title}", "", about[title].rstrip(".") + "." if title in about else "", "", f"{result}, took {times[name]}.".capitalize()]
        tests = list(enumerate(TEST.findall(body), 1))
        total += len(tests)
        for icon, (heading, _) in KINDS.items():
            some = [(n, t) for n, t in tests if t[0] == icon]
            if some:
                page += ["", f"## {heading} ({len(some)})"]
            for n, t in some:
                page += ["", box(n, t, bugs, code)]
                if icon in "❌🐞":
                    broken.append(f"- [{html.unescape(t[1])}]({file}#test-{n})")
        (OUT / file).write_text("\n".join(page) + "\n")
        rows.append(f"| [{title}]({file}) | {result} | {times[name]} |")
    assert total == sum(meta["counts"].values()), f"found {total} tests in {report.name}, expected {meta['counts']}"

    page = ["# What is tested", "",
            f"The newest full run of mailcow's {version}: **{words(meta['counts'])}** in {duration(meta['took'])}, "
            f"on {meta['date']} UTC. Pick an area and open a test to see what it did, step by step.", "",
            "| Area | Result | Time |", "|---|---|---:|", *rows, "",
            f"The same run as one long page: [report on GitHub]({run}).", ""]
    if broken:
        page += ["## Tests that show a bug", "",
                 "A known bug does not fail the run. When mailcow has fixed it, the next report says so. For most of "
                 f"them there is a [patch]({GITHUB}/patches/README.md).", "", *broken, ""]
    page += ["## Latest runs", "", table(all_metas(SUITE / "reports")[:5], f"{GITHUB}/reports/"), "",
             f"[All runs]({GITHUB}/reports/README.md)", ""]
    (OUT / "index.md").write_text("\n".join(page))
    print(f"{total} tests in {len(rows)} areas from {report.name}")


if __name__ == "__main__":
    if len(sys.argv) > 2:
        main(Path(sys.argv[2]))
    else:
        main(next(SUITE / "reports" / m["file"] for m in all_metas(SUITE / "reports")
                  if m["slow"] and m["commit"] and not m.get("patched") and m["branch"] == "master"))
