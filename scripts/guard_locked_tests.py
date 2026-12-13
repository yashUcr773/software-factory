#!/usr/bin/env python3
"""PreToolUse hook: stop subagents from changing tests locked at checkpoint 2.

Reads the hook input on stdin. Blocks (exit 2, reason on stderr) when all hold:
  - a change request is active and in a locked stage (tests approved, building),
  - the call comes from a subagent other than the test writer
    (the main session, where the user is in control, is never blocked),
  - the tool would write to a locked test file.

The review gate also re-hashes every locked test, so anything this heuristic
misses (for example a script that rewrites a file) still fails the gate.
"""
import json
import os
import re
import sys
from pathlib import Path

LOCKED_STAGES = {"tests_approved", "built", "escalated"}
WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# Shell commands that modify a file named anywhere in the command.
MUTATING = re.compile(
    r"(\bsed\s+(-[a-zA-Z]*i|--in-place)|\bperl\s+-[a-zA-Z]*i|\bmv\b|\brm\b|\bcp\b|\btruncate\b"
    r"|\bdd\b|\bln\b|\bchmod\b|\bgit\s+(checkout|restore|rm|mv|stash|reset)\b|\bawk\b.*\binplace\b)"
)


def allow():
    sys.exit(0)


def block(path: str, cr: str):
    sys.stderr.write(
        f"Blocked by Software Factory: {path} is a locked test for {cr}. "
        "The tests were approved at checkpoint 2 and must not change during implementation. "
        "Change the implementation so the test passes. If you believe the test itself is wrong, "
        "stop and explain why in your final response so the user can decide whether to reopen the tests.\n"
    )
    sys.exit(2)


def main():
    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        allow()

    agent_type = data.get("agent_type") or ""
    if not agent_type or agent_type.split(":")[-1] == "test-writer":
        allow()

    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    active = root / ".factory" / "active"
    if not active.exists():
        allow()
    state_path = root / active.read_text().strip() / "state.json"
    try:
        state = json.loads(state_path.read_text())
    except (OSError, json.JSONDecodeError):
        allow()
    if state.get("stage") not in LOCKED_STAGES:
        allow()
    locked = set((state.get("locked_tests") or {}).keys())
    if not locked:
        allow()

    tool = data.get("tool_name", "")
    tin = data.get("tool_input") or {}
    cwd = Path(data.get("cwd") or root)
    cr = state.get("id", "the active change request")

    if tool in WRITE_TOOLS:
        raw = tin.get("file_path") or tin.get("notebook_path") or ""
        if not raw:
            allow()
        p = Path(raw)
        p = p if p.is_absolute() else cwd / p
        try:
            rel = p.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            allow()
        if rel in locked:
            block(rel, cr)
        allow()

    if tool == "Bash":
        cmd = tin.get("command") or ""
        for rel in locked:
            names = {rel, str((root / rel).resolve())}
            if not any(n in cmd for n in names):
                continue
            for n in names:
                esc = re.escape(n)
                if re.search(rf">>?\s*['\"]?{esc}", cmd) or re.search(rf"\btee\b[^|;&]*{esc}", cmd):
                    block(rel, cr)
            if MUTATING.search(cmd):
                block(rel, cr)
    allow()


if __name__ == "__main__":
    main()
