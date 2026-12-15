---
name: setup
description: Guide the current repository into codegraph - install the command, take over or build the status file, register the repository, offer the CLAUDE.md block. Use when the user types /codegraph:setup, or says "set up codegraph", "add this repo to codegraph", "codegraph doctor".
argument-hint: [repo path or name]
---

# /codegraph:setup

Goal: get one repository into codegraph with at most four questions. Talk to the user in their language, short.

## Steps

1. **The command.** Run `codegraph --version`. If it is missing, ask once ("Install the `codegraph` command with pipx?"). On yes: `pipx install git+https://github.com/aspirebrian-lab/codegraph`. No pipx: offer `python3 -m pip install --user git+https://github.com/aspirebrian-lab/codegraph`.
2. **Look first.** Run `codegraph setup [repo] --json` (nothing given means this folder). It changes nothing except registering a repository whose status file already exists. Read: `taken_over` (a status file was found and is used, no questions), `status` (`current` or stale with `stale` files), `needs` (what you must ask), `workflow` (`on`, `off`, `offered` or `n/a`), `tools` (those with `ok: false` have a `hint`: tell the user, one line each), `proposed_key`, `claude_md_diff`.
3. **Ask, with AskUserQuestion, only what is open (max four):**
   - storage, when `needs` has it: `repo` (the status file `.codegraph/` is committed, travels with git; recommended for a team) or `local` (stays on this machine, in `~/.codegraph/<name>/`);
   - scan, when `needs` has it: `auto` (scanned on this machine after commits and merges) or `manual` (only `codegraph refresh` / "Scan now");
   - GitHub workflow, when `workflow` is `offered` (storage `repo` only): yes (GitHub keeps `.codegraph/` current after every merge; needs Actions allowed to push) or no (the `codegraph export` in each PR keeps it current; the default). Storing `.codegraph/` in the repository does not mean automating it: always ask, never assume;
   - CLAUDE.md, when `claude_md_diff` is there: show the diff, ask whether to write the block.
   Never ask when a status file was taken over.
4. **Run it with the answers:** `codegraph setup [repo] --storage S --scan A [--workflow yes|no] --claude-md yes|no [--key KEY] [--project "P"] --json`. Run setup with the answers before showing the CLAUDE.md diff again: the block's wording depends on the workflow choice. Pass `--key` from `proposed_key` when the user does not object, `--project` when the ticket's project is known.
5. **Show the result:** what was done (`actions`), `status`, the start page command `codegraph --open`, and missing tools. `all_set: true` means nothing was needed.
6. **Offer to commit** the lines in `commit` (the `.codegraph/` folder, the workflow, CLAUDE.md). Only run them after a yes; never push without it.

The user can turn the workflow on or off later: `codegraph setup --workflow yes|no`.

`codegraph doctor` checks every repository in the list (storage, scan, tools, status, workflow, CLAUDE.md block); use it when the user asks whether all is well.
