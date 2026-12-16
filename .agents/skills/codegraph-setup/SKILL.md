---
name: codegraph-setup
description: Guide the current repository into codegraph - install the command, take over or build the status file, register the repository, offer the CLAUDE.md block. Use when the user types /codegraph:setup, or says "set up codegraph", "add this repo to codegraph", "codegraph doctor".
argument-hint: [repo path or name]
---

# /codegraph:setup

Goal: get one repository into codegraph with at most five questions. Talk to the user in their language, short.

## Steps

1. **The command.** `codegraph` comes with this plugin: its `bin/` is on your shell's PATH, so nothing needs installing. Run `codegraph --version`; if it fails, Python 3.9+ is missing: tell the user to install it from python.org.
2. **Look first.** Run `codegraph setup [repo] --json` (nothing given means this folder). It changes nothing except registering a repository whose status file already exists. Read: `taken_over` (a status file was found and is used, no questions), `status` (`current` or stale with `stale` files), `needs` (what you must ask), `workflow` (`on`, `off`, `offered` or `n/a`), `tools` (only those this repository's languages need; `optional: true` only adds exact links), `tools_offer` (the commands that install the missing ones), `proposed_key`, `claude_md_diff`.
3. **Ask, with AskUserQuestion, only what is open (max five; four in one call, the rest in the next):**
   - tools, when `tools_offer` is there: show the commands and ask whether to install them now. Yes first, marked recommended: without them links are by name, or missing (C#, Rust). They are installed for the user, not in the repository. Never install without this yes;
   - storage, when `needs` has it: `repo` (the status file `.codegraph/` is committed, travels with git; recommended for a team) or `local` (stays on this machine, in `~/.codegraph/<name>/`);
   - scan, when `needs` has it: `auto` (**recommended**: scanned on this machine after commits and merges, so the graph sets itself right) or `manual` (only `codegraph refresh` / "Scan now"; the start page shows "base moved" until then). Put auto first, marked recommended;
   - GitHub workflow, when `workflow` is `offered` (storage `repo` only): yes (**recommended**: GitHub exports again after every merge, so `.codegraph/` on the base branch is always exact; needs Actions allowed to push) or no (only the `codegraph export` in each PR updates it: each PR sees only its own branch, so with parallel PRs, or commits made without Claude, the base branch's graph falls behind). Put yes first, marked recommended. Storing `.codegraph/` in the repository does not mean automating it: always ask, never assume;
   - CLAUDE.md, when `claude_md_diff` is there: show the diff, ask whether to write the block.
   When a status file was taken over, ask only about tools.
4. **Run it with the answers:** `codegraph setup [repo] --storage S --scan A [--tools yes|no] [--workflow yes|no] --claude-md yes|no [--key KEY] [--project "P"] --json`. Run setup with the answers before showing the CLAUDE.md diff again: the block's wording depends on the workflow choice. Pass `--key` from `proposed_key` when the user does not object, `--project` when the ticket's project is known.
5. **Show the result:** what was done (`actions`), `status`, the start page command `codegraph --open`, and each tool in `tools` that is still missing with its `problem` or `hint` (e.g. Node.js must be installed first: give the link). `all_set: true` means nothing was needed.
6. **Offer to commit** the lines in `commit` (the `.codegraph/` folder, the workflow, CLAUDE.md). Only run them after a yes; never push without it.

The user can turn the workflow on or off later: `codegraph setup --workflow yes|no`.

`codegraph doctor` checks every repository in the list (storage, scan, tools, status, workflow, CLAUDE.md block); use it when the user asks whether all is well.
