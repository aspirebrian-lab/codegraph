# codegraph

Python 3.9+, no dependencies. Tests: `python3 -m unittest`. Run on itself: `python3 -m codegraph --open`.

- Before reading many files, ask the graph: `codegraph find|node|impact|branch` (see `skills/codegraph/SKILL.md`).
- Every language adapter fills `graph.py`'s model and registers in `__main__.py` with `@adapter`.
- Tickets live in the Linear project "CodeGraph" (prefix ASP, shared with the Marteko project).

<!-- codegraph:start -->
## Codegraph (codegraph)
1. Taking a ticket, once its goal is clear: get context from codegraph first (`/codegraph:prime ASP-123`, `codegraph find|node|impact`) when it is not in this conversation or your memory yet, or when it is older than the graph's last scan (see `.codegraph/STATUS.md` or `codegraph overview`). Read files only after that, and only those the graph points to.
2. Before changing code: `codegraph impact <symbol>` on what will change; name what it could affect.
3. After the change is committed and the PR is made: update the status file: run `codegraph export --base HEAD` and commit `.codegraph/` into the PR (the GitHub workflow writes it clean after the merge).
4. Reviews: `codegraph branch <name>`.
Scan mode manual: nothing scans by itself; `codegraph refresh` (or "Scan now" on the start page) scans on request.
<!-- codegraph:end -->
