"""`codegraph export --workflow`: a GitHub Actions workflow that keeps `.codegraph/` current.

After every push to the base branch it exports the graph and commits `.codegraph/` when it
changed. The steps depend on the languages in the repository: rust-analyzer for Rust, the SCIP
indexers for C#, TypeScript and Python, the Marteko server for Marteko (built from the repository when it holds Marteko itself).
"""
from __future__ import annotations

import re
from pathlib import Path

from . import indexers, marteko, python

SOURCE = "github.com/aspirebrian-lab/codegraph"


def _has_crate(repo: Path, name: str) -> bool:
    for toml in repo.glob("*/Cargo.toml"):
        if re.search(rf'^name\s*=\s*"{re.escape(name)}"', toml.read_text(encoding="utf-8", errors="replace"), re.M):
            return True
    return False


def text(repo: Path, base: str = "main") -> str:
    rust = (repo / "Cargo.toml").exists()
    mko = bool(marteko.files(repo))
    cs, ts = bool(indexers.csharp_projects(repo)), bool(indexers.typescript_projects(repo))
    own = (repo / "codegraph" / "export.py").exists()  # this is codegraph itself
    langs = [n for n, on in (("Rust", rust), ("Marteko", mko), ("Python", bool(python.files(repo))),
                              ("C#", cs), ("TypeScript", ts)) if on]

    install = ("pip install ." if own else
               'pip install "git+https://' + SOURCE + '"')
    steps = [f"""      - uses: actions/checkout@v4
        with:
          fetch-depth: 0  # to compare with the commit of the last export
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - name: Install codegraph
        run: {install}"""]
    if rust:
        steps.append("""      - name: Install rust-analyzer
        run: rustup component add rust-analyzer  # for the toolchain the repository uses""")
    if cs:
        version = ("global-json-file: global.json" if (repo / "global.json").exists() else 'dotnet-version: "10.0.x"')
        steps.append(f"""      - uses: actions/setup-dotnet@v4
        with:
          {version}
      - name: Install scip-dotnet (exact C# links)
        run: |
          {indexers.INSTALL["scip-dotnet"]}
          echo "$HOME/.dotnet/tools" >> "$GITHUB_PATH\"""")
    npm = [t for t, on in (("scip-typescript", ts), ("scip-python", bool(python.files(repo)))) if on]
    if npm:
        steps.append(f"""      - name: Install {" and ".join(npm)} (exact links)
        run: npm install -g {" ".join("@sourcegraph/" + t for t in npm)}""")
    if mko and _has_crate(repo, "marteko"):
        steps.append("""      - name: Build the Marteko server (exact Marteko links)
        run: cargo build --bin marteko""")
    elif mko:
        steps.append("""      # Marteko: without a `marteko` on PATH (or CODEGRAPH_MARTEKO), .mko files are linked by name.""")
    steps.append("""      - name: Export the graph
        env:
          CODEGRAPH_CACHE: ${{ runner.temp }}/codegraph
        run: codegraph export --base HEAD
      - name: Commit .codegraph/ when it changed
        run: |
          git add .codegraph
          if git diff --cached --quiet; then echo "no change"; exit 0; fi
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git commit -m "Update .codegraph [skip ci]"
          git pull --rebase origin "$GITHUB_REF_NAME"
          git push origin "HEAD:$GITHUB_REF_NAME\"""")
    return f"""# Keeps .codegraph/ (the code graph, see `codegraph export`) current: after every push to
# {base} it exports the graph and commits .codegraph/ when it changed.
# Languages: {", ".join(langs) or "none found"}. Written by `codegraph export --workflow`.

name: codegraph

on:
  push:
    branches: [{base}]
    paths-ignore: [".codegraph/**"]
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: codegraph-${{{{ github.ref }}}}
  cancel-in-progress: false

jobs:
  export:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
""" + "\n".join(steps) + "\n"


def write(repo: Path) -> str:
    from .__main__ import default_base

    base = default_base(repo)
    base = base.split("/", 1)[1] if base.startswith("origin/") else base
    if base == "HEAD":
        base = "main"
    path = repo / ".github" / "workflows" / "codegraph.yml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text(repo, base).encode("utf-8"))
    return f"wrote {path} (push to {base} runs it; see the comment at the top)"
