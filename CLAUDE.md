# codegraph

Python 3.9+, no dependencies. Tests: `python3 -m unittest`. Run on itself: `python3 -m codegraph --open`.

- Before reading many files, ask the graph: `codegraph find|node|impact|branch` (see `skills/codegraph/SKILL.md`).
- Every language adapter fills `graph.py`'s model and registers in `__main__.py` with `@adapter`.
- Tickets live in the Linear project "CodeGraph" (prefix ASP, shared with the Marteko project).
