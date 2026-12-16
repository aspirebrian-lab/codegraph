# codegraph

Python 3.9+, no dependencies. Tests: `python3 -m unittest`. Run on itself: `python3 -m codegraph --open`.

- Before reading many files, ask the graph: `codegraph find|node|impact|branch` (see `skills/codegraph/SKILL.md`).
- Every language adapter fills `graph.py`'s model and registers in `__main__.py` with `@adapter`.
- Tickets live in the Linear project "CodeGraph" (prefix ASP, shared with the Marteko project).

<!-- codegraph:start -->
## Codegraph (codegraph)
1. Taking a ticket, once its goal is clear: get context from codegraph first (`/codegraph:prime ASP-123`, `codegraph find|node|impact`) when it is not in this conversation or your memory yet, or when it is older than the graph's last scan (see `.codegraph/STATUS.md` or `codegraph overview`). Then read code per symbol, several in one call: `codegraph node <name or path:line> ... --body`. Open a file only for what the graph does not hold (markup, config, uncommitted code), and then only that part.
2. Before changing code: `codegraph impact <symbol>` on what will change; name what it could affect.
3. After the change is committed and the PR is made, the status file: leave `.codegraph/` out of the PR: the GitHub workflow writes it after the merge, and two open PRs that both carry it conflict.
4. Reviews: `codegraph branch <name>`.
<!-- codegraph:end -->
