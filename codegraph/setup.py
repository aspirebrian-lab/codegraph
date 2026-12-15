"""`codegraph setup` and `codegraph doctor`: guide a repository into codegraph.

setup: tools -> take over an existing status file (in the repo or local) or build one ->
register in repos.json -> CLAUDE.md block -> summary and the git lines to commit.
Safe to run again: when everything is right it changes nothing and says "all set".

The status folder and the CLAUDE.md block come from `storage.py` and `claudemd.py`. Both are
imported lazily; without them local storage and the CLAUDE.md block are left out, and the
status file in the repository (`.codegraph/`) keeps working.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import export, files, indexers, marteko, repos
from .graph import READS, cached

INSTALL = ("comes with the Claude Code plugin (/plugin install codegraph@codegraph); "
           "without Claude Code: pipx install git+https://github.com/aspirebrian-lab/codegraph")
WORKFLOW = Path(".github") / "workflows" / "codegraph.yml"
SOURCE_SUFFIXES = (".py", ".rs", ".mko", ".cs", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".html", ".htm")


def _cli():
    from . import __main__ as cli
    return cli


def _optional(name: str):
    """The module `codegraph.<name>` (written by another ticket), or None."""
    try:
        return __import__(f"codegraph.{name}", fromlist=["_"])
    except ImportError:
        return None


# ---- what is there -------------------------------------------------------------------------

def languages(repo: Path) -> list:
    return [name for name, detect, _ in _cli().ADAPTERS if detect(repo)]


def tools(repo: Path, langs) -> list:
    """[{name, ok, hint, optional}]: git, Python, the codegraph command, and the tools the languages
    need. `optional`: the language works without it, with fewer exact links."""
    out = [
        {"name": "git", "ok": bool(shutil.which("git")), "hint": "install git: https://git-scm.com/downloads"},
        {"name": "python", "ok": sys.version_info >= (3, 9), "hint": "install Python 3.9 or newer"},
        {"name": "codegraph", "ok": bool(shutil.which("codegraph")), "hint": INSTALL},
    ]
    if "rust" in langs:
        out.append({"name": "rust-analyzer", "ok": bool(indexers.find("rust-analyzer")),
                    "hint": indexers.INSTALL["rust-analyzer"]})
    if "marteko" in langs:
        out.append({"name": "marteko", "ok": bool(marteko.find_server(repo)),
                    "hint": "put a `marteko` on PATH, or set CODEGRAPH_MARTEKO to its path"})
    for lang, tool in (("csharp", "scip-dotnet"), ("typescript", "scip-typescript"), ("python", "scip-python")):
        if lang in langs:
            out.append({"name": tool, "ok": bool(indexers.find(tool)), "hint": indexers.INSTALL[tool]})
    for t in out:
        t["optional"] = t["name"] in ("scip-typescript", "scip-python")
        t["installable"] = not t["ok"] and t["name"] in indexers.INSTALL  # setup can do it
    return out


def propose_key(repo: Path):
    """The ticket prefix from branch names like `aspirebrian/asp-12-title`: ASP."""
    def prefix(branch):
        m = re.search(r"(?:^|/)([A-Za-z]{2,6})-\d+", branch)
        return m.group(1).upper() if m else None
    try:
        current = _cli().git(repo, "branch", "--show-current")
        listed = _cli().git(repo, "branch", "-a", "--format=%(refname:short)").splitlines()
    except (subprocess.CalledProcessError, OSError):
        return None
    if prefix(current):
        return prefix(current)
    counts = Counter(p for p in map(prefix, listed) if p)
    return counts.most_common(1)[0][0] if counts else None


def _entry_for(repo: Path):
    return next((r for r in repos.load() if repos._same(r["path"], str(repo))), None)


def _persists() -> bool:
    """Does repos.json keep `storage` and `scan` (ASP-60)?"""
    return "storage" in repos._clean({"path": "x", "storage": "repo"})


def local_dir(repo: Path, entry):
    name = (entry or {}).get("name") or repo.name
    storage = _optional("storage")
    if storage is not None:
        return Path(storage.status_dir(repo, dict(entry or {"name": name, "path": str(repo)}, storage="local")))
    home = os.environ.get("CODEGRAPH_HOME")
    return (Path(home) if home else Path.home() / ".codegraph") / name


def read_meta(repo: Path, entry, where: str):
    """meta.json of the status file in `where` ('repo' or 'local'), or None."""
    folder = repo / export.FOLDER if where == "repo" else local_dir(repo, entry)
    try:
        return json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def find_status(repo: Path, entry):
    """(where, meta): the status file that is already there. The repository first."""
    if entry and entry.get("storage") in ("repo", "local"):
        order = [entry["storage"]]
    else:
        order = ["repo", "local"]
    for where in order:
        meta = read_meta(repo, entry, where)
        if meta and meta.get("commit"):
            return where, meta
    return None, None


def freshness(repo: Path, meta, commit: str):
    """('current', 0) or ('stale', N): the source files changed since the status file was made."""
    changed = _cli().changed_since(repo, meta["commit"], commit)
    if changed is None:
        return "stale", 0  # the commit it names is unknown here
    if meta.get("reads", 1) < READS:
        return "stale", 0  # made by an older codegraph that read fewer files
    files = [f for f in changed if f.endswith(SOURCE_SUFFIXES) or f.endswith("Cargo.toml")]
    return ("stale", len(files)) if files else ("current", 0)


def claude_md_state(repo: Path) -> str:
    path = repo / "CLAUDE.md"
    mod = _optional("claudemd")
    start = mod.START if mod else "<!-- codegraph:start -->"
    try:
        return "present" if start in path.read_text(encoding="utf-8") else "absent"
    except OSError:
        return "absent"


def inspect(repo: Path, entry) -> dict:
    """Everything `doctor` and `setup` need to know about a repository, changing nothing."""
    cli = _cli()
    langs = languages(repo)
    where, meta = find_status(repo, entry)
    workflow = (repo / WORKFLOW).exists()
    storage = (entry or {}).get("storage") or where
    scan = (entry or {}).get("scan") or "manual"  # the workflow is its own choice, not a scan mode
    out = {"languages": langs, "coverage": files.coverage(repo), "tools": tools(repo, langs), "found": where, "storage": storage, "scan": scan,
           "workflow": workflow, "claude_md": claude_md_state(repo), "status": "missing", "stale": 0}
    if meta:
        try:
            base = cli.default_base(repo)
            out["base"], out["commit"] = base, cli.git(repo, "rev-parse", base)
            out["status"], out["stale"] = freshness(repo, meta, out["commit"])
        except subprocess.CalledProcessError:
            out["status"] = "stale"
    return out


# ---- doctor --------------------------------------------------------------------------------

def doctor_block(entry: dict) -> list:
    head = f"{entry['name']}  {entry['path']}"
    try:
        repo = _cli().root_of(entry["path"])
    except (SystemExit, subprocess.CalledProcessError, OSError):
        return [head, "  missing: the folder is gone or is no git repository"]
    s = inspect(repo, entry)
    missing = [f"{t['name']} ({t['hint']})" for t in s["tools"] if not t["ok"] and not t["optional"]]
    extra = [f"{t['name']} ({t['hint']})" for t in s["tools"] if not t["ok"] and t["optional"]]
    status = {"current": "current", "missing": "missing: `codegraph setup`"}.get(
        s["status"], (f"{s['stale']} files stale" if s["stale"] else "out of date") + f": run `codegraph " + ("refresh" if s["storage"] == "local" else "export") + "`")
    lines = [head,
             f"  storage   {s['storage'] or 'none yet'}",
             f"  scan      {s['scan']}",
             "  languages " + (", ".join(s["coverage"]) or "none found"),
             "  tools     " + ("; ".join(["missing " + m for m in missing]) if missing else "all there")
             + ("; optional, for exact links: " + "; ".join(extra) if extra else ""),
             f"  status    {status}"]
    if s["storage"] in (None, "repo"):
        lines.append("  workflow  " + ("on: GitHub keeps .codegraph/ current after merges" if s["workflow"] else
                                      "off (recommended: `codegraph setup --workflow yes`)"))
    lines.append("  CLAUDE.md block " + ("present" if s["claude_md"] == "present" else "missing: `codegraph claude-md`"))
    return lines


def doctor(argv) -> None:
    argparse.ArgumentParser(prog="codegraph doctor", description="Check every registered repository.").parse_args(argv)
    listed = repos.load()
    if not listed:
        print("no repositories yet: `codegraph setup`")
    for entry in listed:
        print("\n".join(doctor_block(entry)))


# ---- setup ---------------------------------------------------------------------------------

class Say:
    """Human lines on stdout, nothing when --json."""
    def __init__(self, quiet):
        self.quiet = quiet

    def __call__(self, text=""):
        if not self.quiet:
            print(text)


def ask(question: str, choices, default: str) -> str:
    label = "/".join(c.upper() if c == default else c for c in choices)
    while True:
        answer = input(f"{question} [{label}] ").strip().lower()
        if not answer:
            return default
        for c in choices:
            if c.startswith(answer):
                return c
        print(f"  choose one of: {', '.join(choices)}")


def build_status(repo: Path, entry: dict, storage: str, say, again: bool = False) -> None:
    """Indexes the base and writes the status file: .codegraph/ or the local folder. `again`:
    also when a graph of this commit is there."""
    cli = _cli()
    with contextlib.redirect_stdout(sys.stderr):
        if storage == "repo":
            cli.export_command([str(repo), *(["--refresh"] if again else [])])
            return
        _, summary = cli.build(str(repo), refresh=again)
        from .graph import Graph
        base = cli.default_base(repo)
        commit = cli.git(repo, "rev-parse", base)
        graph = Graph.load(str(cached(cli.cache_of(repo), commit)))
        _optional("storage").write(graph, repo, entry, summary)


def run(a) -> dict:
    cli = _cli()
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not a.json and not a.yes
    say = Say(a.json)
    repo = cli.root_of(a.repo)
    entry = _entry_for(repo)
    name = (entry or {}).get("name") or repo.name
    state = inspect(repo, entry)
    storage_mod = _optional("storage")
    r = {"repo": name, "path": str(repo), "languages": state["languages"], "coverage": state["coverage"],
         "tools": state["tools"],
         "actions": [], "needs": [], "commit": []}

    say(f"codegraph setup: {name} ({repo})")
    say("languages: " + (", ".join(state["coverage"]) or "none found"))
    for t in state["tools"]:
        if not t["ok"]:
            say(f"  missing {t['name']}: {t['hint']}")
    if not shutil.which("git"):
        r["needs"].append("git")
        return r
    installed = install_tools(repo, a, interactive, r, say)

    try:
        base = cli.default_base(repo)
        commit = cli.git(repo, "rev-parse", base)
    except subprocess.CalledProcessError:
        sys.exit("this repository has no commits yet: commit once, then run `codegraph setup`")

    # What already exists is taken over without questions.
    found, meta = state["found"], None
    if found:
        meta = read_meta(repo, entry, found)
        status, stale = freshness(repo, meta, commit)
        say(f"found the status file ({'in the repository: .codegraph/' if found == 'repo' else 'local: ' + str(local_dir(repo, entry))}): "
            + ("current" if status == "current" else f"{stale} files stale" if stale else "out of date"))
        r["taken_over"] = True
    else:
        status, stale = "missing", 0

    storage = a.storage or (entry or {}).get("storage") or found
    scan = a.scan or (entry or {}).get("scan") or (state["scan"] if found else None)
    if found and storage != found:  # asked to switch
        if storage_mod is None or not hasattr(storage_mod, "move"):
            sys.exit("moving the status file between the repository and local needs `codegraph.storage` (ASP-60)")
        storage_mod.move(repo, dict(entry or {"name": name, "path": str(repo)}), storage)
        r["actions"].append(f"moved the status file to {storage}")
        found = storage
    if not found:
        if storage == "local" and storage_mod is None:
            sys.exit("local storage needs `codegraph.storage` (ASP-60): use --storage repo")
        if interactive:
            if not storage:
                say("The status file holds the graph. In the repository it travels with git; local stays on this machine.")
                storage = ask("Where should the status file live?", ["repo", "local"], "repo")
            if not scan:
                scan = ask("Scan automatically on this machine (after commits and merges; recommended) or only on request?",
                           ["auto", "manual"], "auto")
        elif a.yes:
            storage, scan = storage or "repo", scan or "auto"
        for question, value in (("storage", storage), ("scan", scan)):
            if not value:
                r["needs"].append(question)
        if r["needs"]:
            r.update(storage=storage, scan=scan, status="missing", proposed_key=propose_key(repo), all_set=False)
            say("no status file yet; still to decide: " + ", ".join(r["needs"]) + " (--storage repo|local --scan auto|manual, or --yes)")
            return r
    scan = scan or "auto"

    if found and installed:  # the graph was made without them
        say(f"building the graph again with {', '.join(installed)} ...")
        build_status(repo, dict(entry or {"name": name, "path": str(repo)}, storage=storage, scan=scan), storage, say, again=True)
        r["actions"].append("built the graph again with the new tools")
        status, stale = "current", 0
    if not found:
        say(f"building the graph ({base} @ {commit[:7]}) ...")
        build_status(repo, dict(entry or {"name": name, "path": str(repo)}, storage=storage, scan=scan), storage, say)
        r["actions"].append(f"wrote the status file ({'.codegraph/' if storage == 'repo' else 'local'})")
        status, stale = "current", 0

    r["workflow"] = workflow_choice(repo, storage, state["workflow"], a, interactive, r, say)

    # The list of repositories.
    keys = a.key or ([propose_key(repo)] if not (entry or {}).get("keys") and propose_key(repo) and (a.yes or a.json or not interactive) else [])
    if interactive and not a.key and not (entry or {}).get("keys"):
        guess = propose_key(repo) or ""
        typed = input(f"Ticket prefix of this repository, e.g. ASP{f' [{guess}]' if guess else ''} (empty for none): ").strip()
        keys = [typed or guess] if (typed or guess) else []
    want = dict(storage=storage, scan=scan)
    old = entry or {}
    new_keys = [k.upper() for k in keys if k.upper() not in old.get("keys", [])]
    new_projects = [p for p in a.project if p not in old.get("projects", [])]
    stale_fields = _persists() and any(old.get(k) != v for k, v in want.items())
    if entry is None or new_keys or new_projects or stale_fields:
        try:
            e = repos.add(str(repo), None, keys, a.project)
            if _persists():
                listed = repos.load()
                for x in listed:
                    if repos._same(x["path"], str(repo)):
                        x.update(want)
                repos.save(listed)
        except ValueError as err:
            sys.exit(str(err))
        r["actions"].append(("added to" if entry is None else "updated in") + " the list of repositories")
        entry = _entry_for(repo) or e
    r.update(storage=storage, scan=scan, key=(entry or {}).get("keys", []), projects=(entry or {}).get("projects", []),
             status=status, stale=stale, proposed_key=propose_key(repo))

    # CLAUDE.md
    r["claude_md"] = claude_md(repo, entry or {"name": name}, storage, scan, a, interactive, r, say,
                               workflow=(repo / WORKFLOW).exists())

    # The end.
    r["all_set"] = not r["actions"]
    say()
    if r["all_set"]:
        say("all set: nothing to change.")
    else:
        say("done:")
        for act in r["actions"]:
            say(f"  - {act}")
    if status == "stale":
        say(f"  note: {stale or 'some'} source files changed since the status file: run `codegraph "
            + ("refresh" if storage == "local" else "export") + "`")
    say(f"storage {storage}, scan {scan}" + (f", key {', '.join(r['key'])}" if r["key"] else ""))
    say("start page: codegraph --open")
    paths = [p for p in (export.FOLDER, WORKFLOW.as_posix(), "CLAUDE.md") if _pending(repo, p)]
    if paths:
        r["commit"] = [f"git -C {repo} add {' '.join(paths)}",
                       'git commit -m "Add codegraph status"', "git push"]
        say("to share this with your team (not done for you):")
        for line in r["commit"]:
            say("  " + line)
    return r


def install_tools(repo: Path, a, interactive, r, say) -> list:
    """Installs the missing tools for the languages of this repository, after a yes. Returns the
    names of the ones that are there now."""
    missing = [t for t in r["tools"] if t["installable"]]
    if not missing:
        return []
    commands = [indexers.INSTALL[t["name"]] for t in missing]
    answer = a.tools or ("yes" if a.yes else None)
    if answer is None:
        if not interactive:
            r["tools_offer"] = commands
            return []
        say("this repository needs them for exact links. They are installed for your user, with:")
        for c in commands:
            say("  " + c)
        answer = ask("Install them now?", ["yes", "no"], "yes")
    done = []
    for t in missing if answer == "yes" else []:
        say(f"installing {t['name']} ...")
        problem = indexers.install(t["name"], repo)
        if problem:
            t["problem"] = problem
            say(f"  not installed: {problem}")
        else:
            t.update(ok=True, installable=False)
            done.append(t["name"])
            r["actions"].append(f"installed {t['name']}")
    if done:
        r["coverage"] = files.coverage(repo)
    return done


def workflow_choice(repo: Path, storage: str, present: bool, a, interactive, r, say) -> str:
    """The GitHub workflow is its own choice: storing `.codegraph/` in the repository does not
    mean automating it. Returns on|off|offered|n/a. Writes or removes only on an explicit yes/no."""
    if storage != "repo":
        return "n/a"
    answer = a.workflow
    if answer is None:
        if present:
            return "on"
        if not interactive:
            r["workflow_offer"] = ("Recommended: a GitHub workflow keeps .codegraph/ on the base branch exact "
                                   "after every merge (--workflow yes). Without it, only the export in each PR "
                                   "updates it, and with parallel PRs the base branch's graph falls behind.")
            return "offered" if not a.yes else "off"
        say("Recommended: a GitHub workflow keeps .codegraph/ on the base branch exact after every merge.\n"
            "Without it, only the export in each PR updates it: with parallel PRs, or a commit made\n"
            "without Claude, the base branch's graph falls behind.")
        answer = ask("Add the GitHub workflow?", ["yes", "no"], "yes")
    if answer == "yes" and not present:
        with contextlib.redirect_stdout(sys.stderr):
            from . import workflow
            workflow.write(repo)
        r["actions"].append(f"wrote {WORKFLOW.as_posix()}")
    elif answer == "no" and present:
        (repo / WORKFLOW).unlink()
        r["actions"].append(f"removed {WORKFLOW.as_posix()}")
    return "on" if answer == "yes" else "off"


def _pending(repo: Path, path: str) -> bool:
    out = subprocess.run(["git", "status", "--porcelain", "--", path], cwd=repo, capture_output=True, text=True)
    return bool(out.stdout.strip())


def claude_md(repo, entry, storage, scan, a, interactive, r, say, workflow: bool = False) -> str:
    """Offers the block as a diff; writes only on yes. Returns present|offered|written|skipped|unavailable."""
    mod = _optional("claudemd")
    if mod is None:
        say("CLAUDE.md: the block needs `codegraph.claudemd` (ASP-61); skipped")
        return "unavailable"
    path = repo / "CLAUDE.md"
    key = (entry.get("keys") or [None])[0]
    block = mod.block(storage, scan, entry["name"], key, workflow=workflow)
    diff, text = mod.plan(path, block)
    if not diff:
        say("CLAUDE.md: the codegraph block is up to date")
        return "present"
    if a.claude_md == "no":
        return "skipped"
    answer = a.claude_md
    if not answer:
        r["claude_md_diff"] = diff
        if not interactive:
            say("CLAUDE.md: a codegraph block can be added (--claude-md yes):\n" + diff)
            return "offered"
        say(diff)
        answer = ask("Write this to CLAUDE.md?", ["yes", "no"], "no")
    if answer == "yes":
        path.write_bytes(text.encode("utf-8"))  # keep the file's own line ends, also on Windows
        r["actions"].append("wrote the codegraph block in CLAUDE.md")
        return "written"
    return "skipped"


def main(argv) -> None:
    p = argparse.ArgumentParser(prog="codegraph setup", description="Guide a repository into codegraph; safe to run again.")
    p.add_argument("repo", nargs="?", default=".", help="path or registered name (default: this folder)")
    p.add_argument("--storage", choices=["repo", "local"], help="the status file in the repository (.codegraph/) or on this machine")
    p.add_argument("--scan", choices=["auto", "manual"], help="keep the status file current automatically, or on request")
    p.add_argument("--key", action="append", default=[], help="ticket prefix, e.g. ASP (default: from branch names)")
    p.add_argument("--project", action="append", default=[], help="tracker project, when a prefix is shared")
    p.add_argument("--tools", choices=["yes", "no"],
                   help="install (yes) or leave (no) the missing tools for the languages of this repository")
    p.add_argument("--workflow", choices=["yes", "no"],
                   help="storage repo: add (yes) or remove (no) the GitHub workflow that keeps .codegraph/ current")
    p.add_argument("--claude-md", choices=["yes", "no"], help="write (yes) or skip (no) the CLAUDE.md block")
    p.add_argument("--yes", action="store_true", help="no questions: take the defaults for what is not given (installs missing tools; --tools no to leave them)")
    p.add_argument("--json", action="store_true", help="print the result as JSON (for the skill)")
    a = p.parse_args(argv)
    result = run(a)
    if a.json:
        print(json.dumps(result, indent=2))
