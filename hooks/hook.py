# Started by hooks.json with `python`, `python3` and `py -3`: which of them exists differs per
# system. The first that is new enough reads the event; the others then find nothing to read.
# This file must also parse on Python 2, which may still be the `python` of an old system.
import os
import sys

if sys.version_info >= (3, 9):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if sys.argv[1:]:  # before a read: which reader it is about
        from codegraph import offer
        offer.main(sys.argv[1])
    else:
        from codegraph import hook
        hook.main()
