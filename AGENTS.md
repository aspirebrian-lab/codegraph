# Codegraph instructions

These instructions apply to coding agents working in this repository, including Codex/T3 and Claude Code. The files in `skills/*/SKILL.md` are the full workflows; read the matching one when a request triggers it. In T3, treat a request such as “prime ASP-67”, “open the graph”, or “set up codegraph” as the equivalent of the matching `/codegraph:*` skill. Slash commands are Claude Code plugin commands and are not required in T3.

## The graph, when it helps

Work and read code the way you normally do. `codegraph impact`, `tests` and `branch` answer what searching answers badly: what a change could break, which tests reach it, and which open branches touch the same code. Check `codegraph --version`; if the command is unavailable, use the repository's `bin/codegraph` or `python3 -m codegraph` from this checkout.

## Task workflows

- Ticket or fresh-context request: follow `skills/prime/SKILL.md`. If a Linear connector/tool is available, fetch the ticket; otherwise use ticket details already in the conversation or ask for them. Do not invent ticket content. Run the local `codegraph prime` brief and inspect relevant symbols. The skill's “ask before changing” rule applies unless the user already authorized implementation.
- Visualize/open request: follow `skills/open/SKILL.md`. Start `codegraph --open` (or `codegraph <repo> --open`) in the available terminal and give the local address. If this environment cannot open a browser, provide the address for the user to open.
- Setup/register request: follow `skills/setup/SKILL.md`. Use the JSON setup flow, ask only for unresolved choices, and never install tools or commit without the required user authorization.
- General graph or impact request: follow `skills/codegraph/SKILL.md` and answer from graph output, noting when the graph is stale or incomplete.

## Repository changes

Preserve existing user changes. Do not commit or push unless the user asks. Use the project's `CLAUDE.md` for additional repository-specific conventions.
