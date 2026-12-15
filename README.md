# codegraph

A local code graph of a git repository: functions, types and files, who uses what, and every
unmerged branch as **incoming work**, with what it changes and what that could affect.

- Runs on your machine. No server, no account, no dependencies besides Python 3.9+ and git.
- One page per repository: hover a branch to see its changes (orange) and what they affect (pink).
- Compact text answers for AI models, so they read the graph instead of whole files.

## Quick start

Install the plugin in Claude Code, once. In the desktop app: **+** next to the prompt box,
**Add plugins**, add the marketplace `aspirebrian-lab/codegraph` and install **codegraph**. In a
terminal session:

```
/plugin marketplace add aspirebrian-lab/codegraph
/plugin install codegraph@codegraph
```

Then, in each repository: `/codegraph:setup`. Nothing else to install: the plugin brings the
`codegraph` command (Python 3.9+ and git are all it needs).

Setup takes over an existing status file or builds one, registers the repository, and asks at most
four questions: where the status file lives, scan automatically or on request, whether a GitHub
workflow keeps `.codegraph/` current (only for storage in the repository; optional), and whether to
add the rules block to `CLAUDE.md`. Safe to run again.

### Commands in Claude

| Command | What it does |
|---|---|
| `/codegraph:setup [repo]` | add a repository, or check one; asks at most four questions |
| `/codegraph:open [repo]` | open the web app: all repositories, or one repository's graph |
| `/codegraph:prime <ticket>` | cheap context for one ticket: the ticket, the code it is about, branches that touch it |
| `/codegraph:codegraph` | Claude uses this one by itself: it asks the graph before reading files |

### The `codegraph` command (Claude runs these; you can too)

| Command | What it does |
|---|---|
| `codegraph --open` / `codegraph <repo> --open` | the web app (start page / one graph) |
| `codegraph overview` | what this repository is: parts, languages, branches |
| `codegraph find <name>` | where something is defined |
| `codegraph node <name> [--body]` | what it is, who uses it, what it uses |
| `codegraph impact <name>` | what could break if it changes |
| `codegraph branch <name>` | what a branch changes and affects |
| `codegraph prime` | the ticket brief behind `/codegraph:prime` |
| `codegraph setup` / `codegraph doctor` | set up a repository / check every repository |
| `codegraph refresh [repo]` | scan again (storage local: also writes the status file) |
| `codegraph export [--check] [--workflow]` | write or check `.codegraph/`; add the GitHub workflow |
| `codegraph claude-md [--write]` | the rules block for `CLAUDE.md` |
| `codegraph add` / `remove` / `repos` | the list of repositories |

Without Claude Code: `pipx install git+https://github.com/aspirebrian-lab/codegraph`, then the same
commands.

## Use

```bash
codegraph --open                 # the start page: every repository, index and open them
codegraph app --open             # build one repository and open its graph
codegraph ~/code/app --base main # another repository, another base branch
codegraph overview               # what this repository is
codegraph find connect           # where something is defined
codegraph node Server.start      # what it is, who uses it, what it uses (--body for the code)
codegraph impact compile_app     # what a change could affect
codegraph branch feat/login      # what a branch changes and affects
codegraph prime --key ABC < ticket.txt   # a short brief for one ticket
```

The page is served on `127.0.0.1` only (`--port` picks the port). `codegraph <repo>` without
`--open` still writes one self-contained `index.html` you can open or share.

The base branch is indexed once in its own git worktree and cached in `~/.cache/codegraph`
(`CODEGRAPH_CACHE` changes that). Branches are compared with it on every run.

### Keep the graph in the repository

```bash
codegraph export        # writes .codegraph/ for the base branch; commit it
```

`.codegraph/` holds one small text file per crate or package: per source file its symbols
(name, kind, lines, first doc line) and what they call and use, sorted, one symbol per line.
No code bodies and no paths outside the repository. Marteko's own repository: 25 files, 729 KB.

Every command reads it:

- no source file changed since the export: the graph comes from `.codegraph/`, no indexing,
  no language tools needed;
- some changed: the languages whose tools are installed are indexed again; a language whose
  tool is missing (no `rust-analyzer`) comes from `.codegraph/`, without the changed files.

Export on the base branch after a merge. Exporting again without source changes gives no diff.

#### Keep it current

Two ways, chosen in setup:

- **By hand (default):** `codegraph export --base HEAD` in each PR and commit `.codegraph/`. The
  `CLAUDE.md` block makes Claude do this after it makes the PR.
- **GitHub workflow (optional):** `codegraph setup --workflow yes`, or by hand:

```bash
codegraph export --workflow   # writes .github/workflows/codegraph.yml; commit and push it
codegraph export --check --base HEAD   # exit 1 and the files that differ when .codegraph/ is out of date
```

The workflow runs on every push to the base branch: it installs codegraph and the language tools
it needs (rust-analyzer for Rust; for the Marteko repository itself, a debug build of `marteko`),
exports, and commits `.codegraph/` as `github-actions[bot]` when it changed (`[skip ci]`, so no
other workflow runs on that commit). Branches need not export: the run after the merge does it.

- **Private codegraph:** add a repository secret `CODEGRAPH_TOKEN`, a fine-grained token with
  read access to the codegraph repository's contents.
- **Protected base branch:** allow `github-actions[bot]` to push, or the commit step fails.
- **Cost:** one Linux job per push to the base. Python only: under a minute. Rust: the
  rust-analyzer run, a few minutes on a large workspace; Marteko adds a `cargo build`.
- **Merges:** `.codegraph/.gitattributes` merges these files by keeping both sides' lines, so a
  merge never stops on them; the next export writes them clean.
- **No pre-commit hook:** indexing a Rust workspace takes minutes, too slow before every commit.

### Storage and scan mode

Each repository has two settings (in `repos.json`):

| Setting | Values | Meaning |
|---|---|---|
| `storage` | `repo` | the graph is `.codegraph/` in the repository, committed, so others skip indexing |
| | `local` | the graph stays on this computer, in `~/.codegraph/<name>/` (`CODEGRAPH_HOME` changes that); nothing is written into the repository |
| `scan` | `manual` / `auto` | who starts a scan; the start page offers "Scan now" in manual mode |

Missing settings: `storage` is `repo` when the repository already has `.codegraph/meta.json`,
else `local`; `scan` is `manual`.

```bash
codegraph add ~/code/app --storage local --scan manual   # also changes an existing entry
codegraph refresh app        # scan the base; storage local: write the graph and STATUS.md (-v: progress)
                             # storage repo: .codegraph/ is only written by `codegraph export` and GitHub
```

Switching `--storage` moves the files and prints what to commit (`git add .codegraph`) or delete
(`git rm -r .codegraph`). Both folders also hold a short `STATUS.md`: the base and commit of the
last scan, languages, size, incoming branches, notes (a missing tool) and when it was scanned.
Every command, the page and `prime` read the graph from the storage, with the same fast path
(no source changed since its commit: no indexing).

### Your repositories

```bash
codegraph add ~/code/app --key ABC   # register it, with the ticket prefix of its tickets
codegraph repos                      # name, path, keys, storage/scan, base, last indexed commit, incoming branches
codegraph node Server.start --repo app   # a registered name works wherever a path does
codegraph remove app
```

`prime --key ABC` picks the repository from this list. When two repositories share a prefix
(one tracker team, several projects), give each its project and pass the ticket's project:

```bash
codegraph add ~/code/app --key ABC --project "App"
codegraph add ~/code/site --key ABC --project "Website"
codegraph prime --key ABC --project "Website" < ticket.txt
```

The list lives in `~/.config/codegraph/repos.json` (`CODEGRAPH_CONFIG` changes that). The first
format, `{"ABC": "/path"}`, is still read and is rewritten on the next `add`.

## Claude rules (CLAUDE.md)

`codegraph claude-md [repo|name] [--storage repo|local] [--scan auto|manual] [--write]` adds a short
block of rules to the repository's `CLAUDE.md`, so Claude uses codegraph by itself in the whole
ticket flow: context from the graph before reading files, `impact` before a change, the status file
updated after the PR, `branch` in reviews. Without `--write` it only prints the diff. The block sits
between `<!-- codegraph:start -->` and `<!-- codegraph:end -->`; running it again replaces that block
in place and leaves the rest of the file alone. Defaults: `storage` and `scan` from the repo's entry
in `repos.json`, else storage `repo` when `.codegraph/` exists (otherwise `local`) and scan `manual`.

## Languages

| Language | How | Needs |
|---|---|---|
| Rust | `rust-analyzer scip` | `rustup component add rust-analyzer` |
| Marteko `.mko` | the layout, and `marteko lsp` for uses | `marteko` on PATH, or `CODEGRAPH_MARTEKO` |
| Python | Python's own `ast`: imports, `self`, annotations | nothing |

A language with a SCIP indexer (TypeScript, Python, Java, C#, Go ...) can reuse
`rust.from_scip`. A language with only a language server can follow `marteko.py`.
Register a new one in `codegraph/__main__.py` with `@adapter(name, detect)`.

## Develop

```bash
python3 -m unittest            # the tests, no dependencies
python3 -m codegraph --open    # codegraph on its own code
```

Tickets: the CodeGraph project in Linear.

## Limits

- Code behind `#[cfg(...)]` for another OS is not indexed on this machine.
- No links between languages.
- Without its tool, a language's files changed since the last export are left out of the graph.
- Python: a call on a value whose class is not known is only linked when one method in the
  repository has that name (shown dashed).
- Functions that a branch adds are not nodes yet; the branch shows their file as changed.
- A branch built on another branch includes that branch's changes.
