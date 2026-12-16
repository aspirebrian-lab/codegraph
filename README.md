# codegraph

**See your code as a graph, and see what every open branch could break before it lands.**

codegraph maps a git repository: functions, types and files, and who uses what. Every branch
that is not merged yet shows up as **incoming work**: what it changes (orange) and what that
could affect (pink). Claude reads the same graph through short text answers, so it reads a few
lines instead of whole files.

- Runs on your machine. No server, no account. Needs Python 3.9+ and git, nothing else.
- Works as a Claude Code plugin (commands like `/codegraph:setup`) and as a plain `codegraph` command.
- Every file counts: Rust, C#, TypeScript, JavaScript, Python and Marteko in detail, any other file as a whole.

![The graph of a repository: each dot is a function, type or file, coloured by package](docs/graph-overview.png)

## Contents

1. [Install the plugin](#1-install-the-plugin)
2. [Set up a repository](#2-set-up-a-repository)
3. [Open the graph](#3-open-the-graph)
4. [Work with Claude](#4-work-with-claude)
5. [Keep the graph on main current: the GitHub Action (recommended)](#5-keep-the-graph-on-main-current-the-github-action-recommended)
6. [All commands](#6-all-commands)
7. [Reference](#7-reference)

## 1. Install the plugin

Once per computer.

**Claude desktop app (Code tab):**

1. Click **+** next to the prompt box and choose **Add plugins**.
2. Add the marketplace `aspirebrian-lab/codegraph`.
3. Install **codegraph**.

**Claude Code in a terminal:**

```
/plugin marketplace add aspirebrian-lab/codegraph
/plugin install codegraph@codegraph
```

That is all. The plugin brings the `codegraph` command with it, so there is nothing to `pip install`.
Check it in any session: ask Claude to run `codegraph --version`.

> No Python? Install Python 3.9 or newer from [python.org](https://www.python.org/downloads/).

## 2. Set up a repository

Open a session in your repository and type:

```
/codegraph:setup
```

Claude looks at the repository, builds the graph and asks at most five questions:

| Question | Choices | What to pick |
|---|---|---|
| Install the missing tools? | yes / no | **yes**: only for the languages in this repository, e.g. `scip-dotnet` for C#. Not asked when they are there |
| **Where does the graph live?** | **repo**: the folder `.codegraph/` is committed and travels with git, so teammates and CI skip indexing. **local**: it stays on your computer, in `~/.codegraph/<name>/`; nothing is written into the repository. | **repo** for a team, **local** to try it out or for a repository you don't own |
| **When is it scanned?** | **auto**: after commits and merges on this computer. **manual**: only when you ask (`codegraph refresh`, or **Scan now** on the start page). | **auto**: the graph keeps itself current. **manual** shows "base moved" on the start page until you scan |
| **Add the GitHub Action?** (only for **repo**) | **yes**: GitHub updates `.codegraph/` after every merge. **no**: only the PRs update it. | **yes**: see [section 5](#5-keep-the-graph-on-main-current-the-github-action-recommended) |
| **Add the rules block to `CLAUDE.md`?** | Shows the diff first. | **yes**, so Claude uses the graph by itself |

Then Claude offers to commit what setup wrote. Running `/codegraph:setup` again is safe: it only
checks and fixes. A repository that already has `.codegraph/` (a teammate set it up) is taken over
without questions.

## 3. Open the graph

```
/codegraph:open
```

Claude starts the web app on your computer and gives you the address (like
`http://127.0.0.1:8780`). Only your computer can reach it.

**The start page** lists every repository you set up, with its incoming branches and what each
one could affect. It updates by itself: a new local branch shows up within seconds, a branch or PR
pushed by someone else within about two minutes (it runs `git fetch`), and a merged one disappears.

![The start page: one card per repository, with its incoming branches](docs/start-page.png)

**Click a repository** to open its graph. Then:

- **Hover a branch** under *Incoming work* to see what it changes (orange), what it adds (green) and what that could
  affect (pink). **Click** it to keep the highlight while you look around.
- **Search** (`/`) for a function, type or file. Hover or click a node to see who uses it and what it uses.
- **Filter groups** at the bottom: click to hide a package, Alt-click to show only that one.

![A branch kept highlighted: its changes, what they affect, and its files](docs/graph-branch.png)

`/codegraph:open my-repo` opens one repository's graph directly. From a terminal:
`codegraph --open`.

## 4. Work with Claude

With the `CLAUDE.md` block in place, Claude uses the graph by itself. What that looks like on a ticket:

| Step | What happens | You can also type |
|---|---|---|
| Start a ticket | Claude gets the context from the graph: the code the ticket is about and the branches that touch it, before reading files | `/codegraph:prime ABC-123` |
| Before a change | Claude checks what could break | ask: *"what does changing `connect` affect?"* (`codegraph impact connect`) |
| Read the code | Claude reads the functions it chose, in one call, not whole files | `codegraph node connect Server.start --body` |
| After the PR | With the GitHub Action: nothing, it updates `.codegraph/` after the merge. Without it (storage **repo**): Claude runs `codegraph export --base HEAD` and commits `.codegraph/` into the PR | |
| Review | Claude reads what a branch changes and affects | `codegraph branch feat/login` |

You can ask in plain words too: *"where is the login handled?"*, *"who calls `Server.start`?"*.

## 5. Keep the graph on main current: the GitHub Action (recommended)

With storage **repo**, `.codegraph/` on your main branch is what everybody starts from: teammates,
Claude in a fresh session, the start page. It should match main's code. There are two ways to
update it, and **only the Action keeps it exact**.

**Without the Action**, the only update is the export Claude commits into each PR. That export is
made on the PR's branch, so it only knows that branch:

```
main ──●─────────────●───────────────●──────▶
        \           / merge PR A      / merge PR B
         ● PR A ───●                 /
          \  (graph knows A only)   /
           ● PR B ─────────────────●
              (graph knows B only)
```

After both merges, main has the code of A **and** B, but `.codegraph/` comes from one PR or a
line-by-line mix of both. It never saw the merged result. The same happens with:

- **parallel PRs**, the case above: the more PRs at once, the further main's graph drifts;
- **commits made without Claude**: a hotfix, an edit on github.com, a PR from a teammate who
  doesn't use the plugin;
- **merge conflicts** solved by hand: the graph doesn't know the resolution.

**With the Action**, GitHub exports the graph again after every push to main, on main's real code,
and commits `.codegraph/` when it changed. Main's graph is then always exact, whatever happened in
the PRs. The exports in the PRs still help: reviewers and Claude see the branch's own graph.

**Turn it on:** answer **yes** in `/codegraph:setup`, or later:

```
codegraph setup --workflow yes
```

This writes `.github/workflows/codegraph.yml`; commit and push it.

What it needs and costs:

- **Actions may push to main.** If main is protected, allow `github-actions[bot]` to push, or the
  commit step fails.
- **One small Linux job per merge.** Python only: under a minute. Rust: a few minutes for
  rust-analyzer on a large workspace.
- **No loops.** Its commit says `[skip ci]` and the Action ignores changes to `.codegraph/` itself.
- **Merges never stop on `.codegraph/`.** Its `.gitattributes` keeps both sides' lines; the next
  export writes them clean.

Turn it off with `codegraph setup --workflow no`. Check by hand whether `.codegraph/` is current:
`codegraph export --check --base HEAD` (exit 1 and the files that differ).

With storage **local** there is nothing in the repository, so there is no Action: your own
computer scans (`auto`) or you press **Scan now** (`manual`).

## 6. All commands

### In Claude

| Command | What it does |
|---|---|
| `/codegraph:setup [repo]` | add a repository, or check one; asks at most five questions |
| `/codegraph:open [repo]` | open the web app: all repositories, or one repository's graph |
| `/codegraph:prime <ticket>` | cheap context for one ticket: the ticket, the code it is about, branches that touch it |
| `/codegraph:codegraph` | Claude uses this one by itself: it asks the graph before reading files |

### In a terminal (Claude runs these; you can too)

| Command | What it does |
|---|---|
| `codegraph --open` / `codegraph <repo> --open` | the web app (start page / one graph) |
| `codegraph overview` | what this repository is: parts, languages, branches |
| `codegraph find <name>` | where something is defined |
| `codegraph node <name> ... [--body]` | what it is, who uses it, what it uses; several names with `--body`: only their code |
| `codegraph impact <name>` | what could break if it changes |
| `codegraph branch <name>` | what a branch changes, adds and affects |
| `codegraph tests <name>` / `codegraph tests --branch <name>` | which tests reach it, nearest first, what no test reaches, and the command that runs only those (`--depth N`: only tests within N steps) |
| `codegraph coverage <report>` / `codegraph coverage --branch <name>` | keep a coverage report, so `codegraph node` shows which lines never ran / what a branch changes or adds, least covered first |
| `codegraph prime` | the ticket brief behind `/codegraph:prime` |
| `codegraph tokens [repo]` | how many tokens codegraph gave Claude, and [an estimate of what it saved](#tokens-given-and-saved) |
| `codegraph offer [--off \| --on]` | whether Claude gets [the symbols of a large file](#symbols-before-a-large-read) before it reads it whole |
| `codegraph setup` / `codegraph doctor` | set up a repository / check every repository |
| `codegraph refresh [repo]` | fetch and scan what changed (storage local: also writes the status file) |
| `codegraph export [--check] [--workflow]` | write or check `.codegraph/`; add the GitHub Action |
| `codegraph claude-md [--write]` | the rules block for `CLAUDE.md` |
| `codegraph add` / `remove` / `repos` | the list of repositories |

Example:

```bash
codegraph find connect           # where something is defined
codegraph node Server.start      # what it is, who uses it, what it uses (--body for the code)
codegraph impact compile_app     # what a change could affect
codegraph branch feat/login      # what a branch changes, adds and affects
codegraph tests compile_app      # which tests reach it, and how to run only those
codegraph tests --branch feat/login
codegraph coverage lcov.info     # then `codegraph node` says "coverage 80%, never ran: 40-52"
codegraph coverage --branch feat/login
codegraph ~/code/app --base main # another repository, another base branch
```

**Without Claude Code:** `pipx install git+https://github.com/aspirebrian-lab/codegraph`, then the
same commands.

## 7. Reference

### How the graph is built and stored

The base branch is indexed once in its own git worktree and cached in `~/.cache/codegraph`
(`CODEGRAPH_CACHE` changes that). Branches are compared with it on every run. The page is served
on `127.0.0.1` only (`--port` picks the port). `codegraph <repo>` without `--open` writes one
self-contained `index.html` you can open or share.

`.codegraph/` holds one small text file per crate or package: per source file its symbols
(name, kind, lines, first doc line) and what they call and use, sorted, one symbol per line.
No code bodies and no paths outside the repository. Marteko's own repository: 25 files, 729 KB.

Every command reads it:

- no source file changed since the export: the graph comes from `.codegraph/`, no indexing,
  no language tools needed;
- some changed: the languages whose tools are installed are indexed again; a language whose
  tool is missing (no `rust-analyzer`) comes from `.codegraph/`, without the changed files.

Exporting again without source changes gives no diff.

### Line coverage

`codegraph tests` says which tests lead to a symbol; a coverage report says which lines ran.
codegraph does not run the tests itself, it reads what your test tool writes: lcov or Cobertura
XML. With coverage.py for example:

```bash
coverage run --source=app -m unittest && coverage lcov    # or: coverage xml
codegraph coverage coverage.lcov
```

- `codegraph node <name>` then shows the percentage and the lines that never ran, and the graph
  page gets a button **Color by coverage**, with a legend.
- The result is kept in the cache, outside the repository: only the last report.
- It belongs to the code that was measured: the files as they are now, or those of
  `--commit <commit>` (a report from CI). A file that is different in the graph shows "out of
  date", without a percentage. For `--branch`, use a report made on that branch.
- A symbol that is not in the report shows "no coverage data", never 0%.
- Paths may be from another computer or start at another folder. One change of folder is used for
  the whole report; files that it does not fit are named.

### Tokens given and saved

The start page has a **Tokens** card for all repositories together, the page of each repository has
its own, and `codegraph tokens [repo]` prints the same numbers: today, the last 7 days, in total.

| Number | What it is |
|---|---|
| Given | what codegraph printed for Claude, errors, progress lines and [offered symbols](#symbols-before-a-large-read) included |
| Whole files | the files whose code it showed (`node --body`), read whole |
| Saved, at most (estimate) | whole files minus given |

**It is an estimate, and a high one.** codegraph does not know whether Claude would have read those
files, or still reads them later. How it is worked out:

- One token is taken as 4 characters, for both numbers, rounded up. Claude's own count differs, most
  of all for code with many signs and numbers.
- Only code that was really shown counts as saved. What `find`, `impact`, `prime` and every other command
  print is only given, so it lowers the number.
- A file counts once per session, on the day it was first shown. After `/clear` a new session starts.
- Below 0 means that codegraph gave more than those files hold. It is shown like that.
- Only commands that run inside Claude Code count, not what you type in a terminal. Not counted: the
  web app (`--open`), `codegraph tokens` itself, and output sent to `/dev/null`. What a pipe such as
  `| head` cuts off does count.

The counts stay on this computer, in `tokens.jsonl` next to `repos.json`: only numbers and hashes, no
code, names, paths or questions.

```bash
codegraph tokens --off     # stop counting (--on: start again)
codegraph tokens --reset   # throw away what was counted
```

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
codegraph refresh app        # fetch, scan what changed; storage local: write the graph and STATUS.md (-v: progress)
                             # storage repo: .codegraph/ is only written by `codegraph export` and GitHub
```

Switching `--storage` moves the files and prints what to commit (`git add .codegraph`) or delete
(`git rm -r .codegraph`). Both folders also hold a short `STATUS.md`: the base and commit of the
last scan, languages, size, incoming branches, notes (a missing tool) and when it was scanned.
Every command, the page and `prime` read the graph from the storage, with the same fast path
(no source changed since its commit: no indexing).

### The graph follows Claude's work

The plugin has hooks that run `codegraph refresh --auto` in the background, without output:

- after Claude runs `git commit`, `push`, `merge` or `pull`, or `gh pr merge`;
- after Claude sets a Linear ticket to Done;
- when a session starts, also after `/clear`.

They fetch and do only what is needed, for the repository of the session (or, in a folder with
several repositories, the registered ones below it). With scan `auto` a moved base is indexed
again; with `manual` only the incoming branches are updated. A repository that was never scanned
is left alone. The last run is in `auto.log` in the repository's cache folder.

With scan `auto`, or after `codegraph refresh`, the checked-out branch gets a graph of its own.
`find`, `node` and `impact` read it and say so on the first line; `--base main` asks the base.

`CODEGRAPH_AUTO=0` in the environment turns the hooks off, also the one of the next section.

### Symbols before a large read

When Claude is about to read a large code file, the plugin stops that one call and answers with the
symbols of the file, their lines, and the command that shows only the chosen ones:

```
codegraph/server.py (248 lines asked):
  32-60 Jobs class
  35-37 Jobs.__init__() function
  ...
codegraph node codegraph/server.py:<line> ... --body --repo app
```

**Once per file per session.** When Claude asks for the same file again, the read goes through. It
works for the Read tool and for `cat`, `head`, `tail` and `sed -n 'a,bp'` in the Bash tool, also with
several in one command: then one answer names all the files, and nothing of that command has run.

It says nothing, and the read goes through, when:

- it is 150 lines of a file or less: the list would cost too much of what it can save;
- the graph has no symbols for it, or less than half of those lines is in a symbol (markup, styles);
- the file is not as in the graph: new, or changed and not scanned yet;
- the output goes into another command or a file, or the command does more than look;
- the repository is not in `codegraph repos` or has no graph yet (it never builds one);
- it cannot tell what the command does (variables, loops, `$(...)`), something fails, or it takes
  longer than 3 seconds.

What was offered is kept in `offered/` next to `repos.json`, only as hashes; a session is forgotten
after 7 days. The list counts as "given" in `codegraph tokens`.

```bash
codegraph offer --off     # never stop a read, on this computer (--on: again)
```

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

### Claude rules (CLAUDE.md)

`codegraph claude-md [repo|name] [--storage repo|local] [--scan auto|manual] [--write]` adds a short
block of rules to the repository's `CLAUDE.md`, so Claude uses codegraph by itself in the whole
ticket flow: context from the graph before reading files, `impact` before a change, the status file
updated after the PR, `branch` in reviews. Without `--write` it only prints the diff. The block sits
between `<!-- codegraph:start -->` and `<!-- codegraph:end -->`; running it again replaces that block
in place and leaves the rest of the file alone. Defaults: `storage` and `scan` from the repo's entry
in `repos.json`, else storage `repo` when `.codegraph/` exists (otherwise `local`) and scan `manual`.

### Languages

| Language | How | Needs |
|---|---|---|
| Rust | `rust-analyzer scip` | `rustup component add rust-analyzer` |
| Marteko `.mko` | the layout, and `marteko lsp` for uses | `marteko` on PATH, or `CODEGRAPH_MARTEKO` |
| C# | `scip-dotnet` on your solution | `dotnet tool install --global scip-dotnet` |
| TypeScript, and JavaScript in a project with a `tsconfig.json` | `scip-typescript` | `npm install -g @sourcegraph/scip-typescript`; without it, by name |
| Other JavaScript | by name: functions, classes and calls, also in `<script>` blocks of HTML | nothing |
| Python | Python's own `ast`: imports, `self`, annotations | nothing; with `npm install -g @sourcegraph/scip-python` more exact links |
| every other text file | a file node: a branch that changes it shows it | nothing |

`codegraph setup` looks at the languages in your repository and offers to install what is
missing, only for those languages. Skip it with `--tools no`.

Code that names a file of the repository (`"viewer.html"`) links to it, found by name: change the
file and that code shows as affected. `codegraph doctor` says what covers each language.

`scip-dotnet` runs `dotnet restore` and loads your projects. A project that loads with errors
on this machine (WPF on a Mac) is named in a note: links in it can be missing.

Another language with a SCIP indexer (Java, Go, ...) can reuse `indexers.add`. A language with only a language server can follow `marteko.py`.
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
- What a branch adds (its new functions, types and parts) is shown with that branch only, with links
  found by name. New fields and enum members are not shown, and neither is a file that does not parse.
- A branch built on another branch includes that branch's changes.

## License

MIT, see [LICENSE](LICENSE).
