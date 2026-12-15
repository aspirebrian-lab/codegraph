---
name: prime
description: Load the minimum context for one ticket in a fresh or cleared chat, cheaply - the Linear ticket, the repo and branch state, the code the ticket is about (via codegraph) and open branches that touch it. Use when the user types /prime with a ticket id (ABC-123) or a short task description, or says "prime", "load context for ABC-123", "start ticket ..".
argument-hint: <ticket id or task text>
---

# /prime

Goal: after `/clear`, get enough context to work on one ticket for ~1–2k tokens, instead of reading the repo.

## Steps

1. **Ticket.** If the argument looks like a ticket id (`ABC-123`), fetch it with the Linear `get_issue` tool: fields `title`, `description`, `status`, `gitBranchName`, `labels`, and `relations` (`includeRelations: true`). Load the Linear tool with ToolSearch first if needed. If the argument is free text, that text is the ticket.
2. **Brief.** Pipe the title and description into the script. Pass `--key` with the ticket prefix (the repo is looked up in `~/.config/codegraph/repos.json`), or `--repo` when the user is in a repo or names one, and `--branch` with the ticket's `gitBranchName`:

   ```bash
   printf '%s\n\n%s' "<title>" "<description>" | codegraph prime --key ASP --branch "<gitBranchName>"
   ```

   It prints: repo and branch state, uncommitted files, recent commits, the matching symbols with `path:line`, who uses them and what they use, and open branches that touch the same files. It builds the code graph once if it is missing (~20 s).
3. **Do not read whole files yet.** Pull more only when needed: `codegraph node <name> --body`, `impact <name>`, `branch <name>` (see the codegraph skill).
4. **Answer the user** (short, in their style and language):
   - one line: what the ticket asks,
   - up to 3 bullets: where in the code it lands (`path:line`), what it could affect, open branches or uncommitted work that matter,
   - the first step you propose, as one question.

   Do not start changing code until the user says go, unless the argument said so. If the user's `ticket` skill fits the task, offer to continue with it.

## Notes

- A new repo prefix: add `"KEY": "/abs/path/to/repo"` to `~/.config/codegraph/repos.json`.
- When no symbol matches, the ticket is probably about new code: say so and use `codegraph find` with a few likely words.
- The graph describes the base branch (`main`); code that only exists on the current branch must be read directly.
