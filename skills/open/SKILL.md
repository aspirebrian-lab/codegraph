---
name: codegraph-open
description: Open the codegraph web app - the start page with every registered repository, or the interactive graph of one repository. Use when the user types /codegraph:open, or asks to show, open or visualize the code graph ("toon de graph", "open codegraph", "laat de visualisatie zien").
argument-hint: [repo path or name]
---

# /codegraph:open

Starts the local web app on `127.0.0.1` and opens it in the browser. Without an argument: the start page (one card per repository, scan buttons, incoming branches). With a repository (path or registered name, see `codegraph repos`): that repository's graph.

## Steps

1. **Already running?** If you started it earlier in this session and it still runs, give its address again; do not start a second one.
2. **Start it in the background**, it serves until stopped:

   ```bash
   codegraph --open            # the start page
   codegraph <repo> --open     # one repository's graph (builds it first when needed)
   ```

   Use your tool's background option (for Bash: `run_in_background`). The first line it prints is `open http://127.0.0.1:<port>/... (Ctrl+C to stop)`; it also opens that address in the default browser.
3. **Tell the user** the address in one line. If the session has a browser pane, you may open the address there too.
4. **No repository yet?** If the start page has no cards, suggest `/codegraph:setup`.

To stop it, stop the background task you started.
