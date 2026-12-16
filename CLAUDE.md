# codegraph

Python 3.9+, no dependencies. Tests: `python3 -m unittest`. Run on itself: `python3 -m codegraph --open`.

- Every language adapter fills `graph.py`'s model and registers in `__main__.py` with `@adapter`.
- Tickets live in the Linear project "CodeGraph" (prefix ASP, shared with the Marteko project).

<!-- codegraph:start -->
## Codegraph (codegraph)
A local graph of who uses what. Work the way you normally do; ask it when that is quicker or surer than searching:
- What uses X, so what a change could break: `codegraph impact <symbol>`. Which tests reach it: `codegraph tests <symbol>`.
- What an open branch changes and affects, also for a review: `codegraph branch <name>`.
- `/codegraph:prime ASP-123` only when the user asks for it.
After the change is committed and the PR is made, the status file (`.codegraph/STATUS.md`): leave `.codegraph/` out of the PR: the GitHub workflow writes it after the merge, and two open PRs that both carry it conflict.
<!-- codegraph:end -->
