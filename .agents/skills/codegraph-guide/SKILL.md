---
name: codegraph-guide
description: Local code graph of a git repository (functions, types, files, who uses what) with every unmerged branch shown as incoming work and what it could affect. Use it BEFORE reading many files to understand code: to find where a symbol lives, who calls it, what a change or a branch could break, or to get an overview of an unfamiliar repo. Also when the user asks for a code graph, a map of the code, "wat raakt deze branch", impact analysis, or names codegraph. Works offline; Rust, Python and Marteko today, more languages through adapters.
---

# codegraph

Indexes the **base branch** (`origin/HEAD`, else `main`/`master`) in its own git worktree, so line numbers match `git diff base...branch`. Branches are laid over it.

The `codegraph` command comes with the plugin (its `bin/` is on your shell's PATH). Outside Claude Code: `pipx install git+https://github.com/aspirebrian-lab/codegraph`.

## For you (the model): ask the graph, then read only what you need

Each answer is compact text, one fact per line, capped by `--limit` (default 15). Run from inside the repo, or pass `--repo <path or name>`; `codegraph repos` lists the registered names.

| Need | Command | Typical size |
|---|---|---|
| What is this repo, its parts, its branches | `codegraph overview` | ~25 lines |
| Where is X defined | `codegraph find <fragment> [--kind function]` | 1 line per match |
| What X is, who uses it, what it uses | `codegraph node <name or path:line>` | ~30 lines |
| …and its source | `codegraph node <name> --body` | + body |
| The code of several symbols, and nothing else | `codegraph node <name or path:line> ... --body` | the bodies |
| What breaks if X changes | `codegraph impact <name> [--depth 2]` | grouped per file |
| What a branch changes, adds and affects | `codegraph branch <name or fragment>` | per file + hops |
| Which tests to run for X, or for a branch | `codegraph tests <name> [--depth 3]`, `codegraph tests --branch <name> [--depth 3]` | 1 line per test + the command |
| Which lines of X never ran | `codegraph coverage <report>` once (lcov or Cobertura XML), then `codegraph node <name>` | 1 line extra |
| What codegraph gave and saved (an estimate: always say so) | `codegraph tokens [repo]` | 5 lines |
| What a branch leaves uncovered | `codegraph coverage [<report>] --branch <name>` | 1 line per symbol, least covered first |

Rules that keep tokens low:
- Start with `find` or `node`, not with reading whole files. Read code with `--body`, several symbols in one call, instead of `cat`, `sed` or Read on a file. Open a file only for what the graph does not hold (markup, styles, config, uncommitted code) or to edit it, and then only those lines.
- `tests` follows every link, so a central function is reached by most tests: `--depth 3` keeps the nearest. It says which tests *lead to* a symbol, not which lines ran, and it cannot see a test that starts the program as another process. `[by name]` is a link that can be wrong. "No test reaches X" means that the graph knows no link. Code reached through a registry, `getattr` or HTTP has none; a function that is only passed on by its bare name (`key=rank`), not called, can miss one on a branch (not in Python). The command of `--branch` is for a checkout of that branch.
- A read of a large code file can be stopped once, with its symbols and lines (a plugin hook). Take the ones you need with the `node ... --body` command it names; when the whole text is needed, the same read goes through the second time. The user can turn it off: `codegraph offer --off`.
- `coverage` reads a report that the test tool wrote; it runs no tests. It is of the files as they are now, or of `--commit <commit>`; for `--branch`, use a report made on that branch. "no coverage data" is not 0%: the report does not have that symbol. "out of date" means that its file in the graph is not the measured one: make a new report. In Python the `def` line runs on import, so a function that no test calls is often a little above 0%: look at the lines that never ran.
- An ambiguous name returns `path:line` handles: pass one back as the target.
- Through the ticket flow: (1) once the goal is clear, ask the graph (`/codegraph:prime <ticket>`, `find|node|impact`) unless that is already in the conversation or memory and not older than the graph's last scan (`STATUS.md`, `codegraph overview`); read only the files it points to. (2) Before changing code, `impact` on what changes; name what it could affect. (3) After the commit and the PR, the status file: storage repo with the GitHub workflow (`.github/workflows/codegraph.yml`): leave `.codegraph/` out of the PR, the workflow writes it after the merge; storage repo without it: `codegraph export --base HEAD` and commit `.codegraph/` into the PR; storage local: `codegraph refresh`. (4) Reviews: `codegraph branch <name>`.
- `codegraph claude-md [--write]` puts these rules in the repo's CLAUDE.md.
- If a command says there is no graph yet, build it once (below, ~1 min); it is cached per base commit.
- The graph describes the base branch. When the checked-out branch is scanned too (scan auto, or `codegraph refresh`), `find`, `node`, `impact` and `tests <name>` read that one and start with `(branch ...)`; `--base main` asks the base. Without that line, or for uncommitted code, read the file.

## For the user: the interactive page

```bash
codegraph [repo] [--base main] [--depth 3] [--refresh] [--no-lsp] [--open]
```

- Builds or reuses the graph, prints the path of a self-contained `index.html` (in `~/.cache/codegraph/<repo>-<hash>/`). Progress on stderr.
- `/codegraph:open` starts it for the user. `codegraph --open` (no repo) serves the **start page** on `127.0.0.1` only: one card per registered repository (base and commit, size, languages, incoming branches with changed/affected counts, warnings such as a missing `rust-analyzer`), a button to index one or index it again, and a click opens its graph with a way back. `codegraph <repo> --open` builds that repo first and opens its graph on the same server. `--port N` picks the port; in Claude's Browser pane open the printed address.
- Page: clusters per file coloured per crate/app; legend chips toggle groups (Alt-click = only that one) and can be filtered; **Incoming work** cards: hover = changed (orange) and affected up to 1–3 hops (pink), click keeps it; hover a node for details, impact and the branches that touch it; **Color by coverage** (only when `codegraph coverage` kept a report) colours by the lines that ran, with a legend; `/` searches, Escape clears.

## `.codegraph/` in the repository

`codegraph export` writes the base's graph as small sorted text files into `.codegraph/` to commit. With it, a fresh clone needs no indexing and no language tools; the build log says `from .codegraph/`. Suggest `codegraph export` (on the base branch, then commit) when the log says a tool is missing or that changed files were left out, and `codegraph export --workflow` so GitHub keeps it current after every merge. `codegraph export --check --base HEAD` tells whether it is current.

## Languages (adapters)

All adapters fill one model (`graph.py` in the codegraph package): nodes with a body range, edges `calls`/`uses`/`contains`, each marked `exact` or `name`.

| Language | How | Needs |
|---|---|---|
| Rust | `rust-analyzer scip` → SCIP (`rust.py`, `scip.py`) | `rustup component add rust-analyzer` |
| C# | `scip-dotnet` on the solution (`indexers.py`); an interface method links to its implementations | `dotnet tool install --global scip-dotnet` |
| TypeScript, JavaScript with a `tsconfig.json` | `scip-typescript` (`indexers.py`); without it by name (`javascript.py`) | `npm install -g @sourcegraph/scip-typescript` |
| Python | Python's own `ast` (`python.py`): imports, `self`, annotations; other calls by unique name. `scip-python` adds exact links | nothing; optional `npm install -g @sourcegraph/scip-python` |
| Other JavaScript, `<script>` in HTML | by name (`javascript.py`) | nothing |
| Anything else | a file node; code that names the file links to it (`files.py`, `loads.py`) | nothing |
| Marteko `.mko` | declarations from the layout; uses via `marteko lsp` go-to-definition (`marteko.py`, `lsp.py`) | `marteko` on PATH, `CODEGRAPH_MARTEKO`, or `target/*/marteko` in the repo |

Add a language: with a SCIP indexer (Java, Go …) call `indexers.add`; with only a language server, copy `marteko.py` and use `lsp.Client.definition`. Register it in the package's `__main__.py` with `@adapter(name, detect)`.

## Limits to mention when they matter

- Code behind `#[cfg(...)]` for another OS is not indexed on this machine (e.g. Linux-only code on a Mac).
- No edges between languages (Marteko that becomes Rust).
- Functions that a branch adds are not nodes yet; the branch shows their file as changed.
- A branch built on another branch includes that branch's changes (diff against the base).
- Marteko's language server has no "find references" yet, so Marteko indexing asks definition per name.
