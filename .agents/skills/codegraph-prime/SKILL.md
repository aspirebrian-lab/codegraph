---
name: codegraph-prime
description: Load the minimum context for one ticket in a fresh or cleared chat, cheaply - the Linear ticket, the repo and branch state, the code the ticket is about (via codegraph) and open branches that touch it. Use when the user types /codegraph:prime (or /prime) with a ticket id (ABC-123) or a short task description, or says "prime", "load context for ABC-123", "start ticket ..".
argument-hint: <ticket id or task text>
---

# /codegraph:prime

Goal: after `/clear`, get enough context to work on one ticket for ~1–2k tokens, instead of reading the repo.

## Steps

1. **Ticket.** If the argument looks like a ticket id (`ABC-123`), fetch it with the Linear `get_issue` tool: fields `title`, `description`, `status`, `gitBranchName`, `project`, `labels`, and `relations` (`includeRelations: true`). Load the Linear tool with ToolSearch first if needed. If the argument is free text, that text is the ticket.
2. **Brief.** Pipe the title and description into the script. Pass `--key` with the ticket prefix and `--project` with the ticket's project (the repo is picked from `codegraph repos`), or `--repo` with a path or registered name when the user is in a repo or names one, and `--branch` with the ticket's `gitBranchName`:

   ```bash
   printf '%s\n\n%s' "<title>" "<description>" | codegraph prime --key ASP --project "<project>" --branch "<gitBranchName>"
   ```

   If it says the prefix has no repository, or that several share it, tell the user the `codegraph add` line it suggests; do not guess a repo.

   It prints: repo and branch state, uncommitted files, recent commits, the matching symbols with `path:line`, who uses them and what they use, and open branches that touch the same files. It builds the code graph once if it is missing (~20 s).
3. **Choose, then read only that.** The list is scored on words, so part of it is noise: you know what the ticket means, pick the symbols it really needs. Missing one you expect? `codegraph find <word>`. Read their code in one call, not as whole files:

   ```bash
   codegraph node <name or path:line> <name or path:line> ... --body --repo <name>
   ```

   Not needed to answer step 4? Then leave it until the user says go.
4. **Answer the user** (short, in their style and language):
   - one line: what the ticket asks,
   - up to 3 bullets: where in the code it lands (`path:line`), what it could affect, open branches or uncommitted work that matter,
   - the first step you propose, as one question.

   Do not start changing code until the user says go, unless the argument said so. If the user's `ticket` skill fits the task, offer to continue with it.

## Rest of the flow

Also after the go: read per symbol (step 3), not whole files with `cat`, `sed` or Read. Open a file only for what the graph does not hold (markup, styles, config, uncommitted code) or to edit it, and then only those lines. Before changing code: `codegraph impact <symbol>` on what changes, and name what it could affect. After the change is committed and the PR is made: the status file: storage repo with the GitHub workflow (`.github/workflows/codegraph.yml`): leave `.codegraph/` out of the PR, the workflow writes it after the merge; storage repo without it: `codegraph export --base HEAD` and commit `.codegraph/` into the PR; storage local: `codegraph refresh`. Reviews: `codegraph branch <name>`.

## Notes

- A new repo: `codegraph add <path> --key KEY` (add `--project "<name>"` when another repo uses the same prefix).
- When no symbol matches, the ticket is probably about new code: say so and use `codegraph find` with a few likely words.
- The graph describes the base branch (`main`). `find`, `node` and `impact` read the graph of the checked-out branch when its last commit is scanned (scan auto); the first line then says `(branch ...)`. Uncommitted code must be read directly.
