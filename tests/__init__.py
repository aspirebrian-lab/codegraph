import os

# The tests often run inside Claude Code. They are not its work: without these, the commands they
# start count no tokens (test_tokens.py sets them itself).
for name in ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID"):
    os.environ.pop(name, None)
