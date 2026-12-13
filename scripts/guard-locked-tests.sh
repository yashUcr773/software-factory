#!/bin/sh
# PreToolUse guard: blocks subagents from editing test files locked at checkpoint 2.
# Fast path: no active change request in this project -> allow without starting Python.
root="${CLAUDE_PROJECT_DIR:-$PWD}"
[ -f "$root/.factory/active" ] || exit 0
exec python3 "$(dirname "$0")/guard_locked_tests.py"
