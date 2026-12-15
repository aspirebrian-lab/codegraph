---
name: setup
description: Guide the current repository into codegraph - install the command, take over or build the status file, register the repository, offer the CLAUDE.md block. Use when the user types /codegraph:setup, or says "set up codegraph", "add this repo to codegraph", "codegraph doctor".
argument-hint: [repo path or name]
---

# /codegraph:setup

Goal: get one repository into codegraph with at most three questions. Talk to the user in their language, short.

## Steps

1. **The command.** Run `codegraph --version`. If it is missing, ask once ("Install the `codegraph` command with pipx?"). On yes: `pipx install git+https://github.com/aspirebrian-lab/codegraph`. No pipx: offer `python3 -m pip install --user git+https://github.com/aspirebrian-lab/codegraph`.
2. **Look first.** Run `codegraph setup [repo] --json` (nothing given means this folder). It changes nothing except registering a repository whose status file already exists. Read: `taken_over` (a status file was found and is used, no questions), `status` (`current` or stale with `stale` files), `needs` (what you must ask), `tools` (those with `ok: false` have a `hint`: tell the user, one line each), `proposed_key`, `claude_md_diff`.
3. **Ask, with AskUserQuestion, only what is open (max three):**
   - storage, when `needs` has it: `repo` (the status file `.codegraph/` is committed, travels with git; recommended for a team) or `local` (stays on this machine, in `~/.codegraph/<name>/`);
   - scan, when `needs` has it: `auto` (kept current by a GitHub workflow for `repo`, in the background for `local`) or `manual`;
   - CLAUDE.md, when `claude_md_diff` is there: show the diff, ask whether to write the block.
   Never ask when a status file was taken over.
4. **Run it with the answers:** `codegraph setup [repo] --storage S --scan A --claude-md yes|no [--key KEY] [--project "P"] --json`. Pass `--key` from `proposed_key` when the user does not object, `--project` when the ticket's project is known.
5. **Show the result:** what was done (`actions`), `status`, the start page command `codegraph --open`, and missing tools. `all_set: true` means nothing was needed.
6. **Offer to commit** the lines in `commit` (the `.codegraph/` folder, the workflow, CLAUDE.md). Only run them after a yes; never push without it.

`codegraph doctor` checks every repository in the list (storage, scan, tools, status, workflow, CLAUDE.md block); use it when the user asks whether all is well.
