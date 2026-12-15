# codegraph

A local code graph of a git repository: functions, types and files, who uses what, and every
unmerged branch as **incoming work**, with what it changes and what that could affect.

- Runs on your machine. No server, no account, no dependencies besides Python 3.9+ and git.
- One page per repository: hover a branch to see its changes (orange) and what they affect (pink).
- Compact text answers for AI models, so they read the graph instead of whole files.

## Install

```bash
pipx install git+https://github.com/aspirebrian-lab/codegraph
```

Or `python3 -m pip install --user git+https://github.com/aspirebrian-lab/codegraph`.

As a Claude Code plugin (adds the `codegraph` and `/prime` skills):

```
/plugin marketplace add aspirebrian-lab/codegraph
/plugin install codegraph@codegraph
```

The plugin calls the `codegraph` command, so install that too.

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

### Your repositories

```bash
codegraph add ~/code/app --key ABC   # register it, with the ticket prefix of its tickets
codegraph repos                      # name, path, keys, base, last indexed commit, incoming branches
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
- Python: a call on a value whose class is not known is only linked when one method in the
  repository has that name (shown dashed).
- Functions that a branch adds are not nodes yet; the branch shows their file as changed.
- A branch built on another branch includes that branch's changes.
