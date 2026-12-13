---
name: init
description: Set up the Software Factory in the current repository — detect the stack and its test, lint, typecheck and coverage commands, record a coverage baseline for existing code, capture code conventions, and create the docs skeleton and CLAUDE.md section. Use when the user runs /software-factory:init or asks to set up or reconfigure the factory in a repo.
argument-hint: "[reconfigure]"
---

# Set up the Software Factory in this repo

The helper CLI is referred to as `F`:

```
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/factory.py"
```

User input: `$ARGUMENTS`

Ask instead of assuming whenever detection is ambiguous. Use AskUserQuestion (at most 4 questions per call, recommended option first).

## 1. Preconditions

1. Confirm this is a git repository (`git rev-parse --show-toplevel`). If not, offer to run `git init`. Don't run it without a yes.
2. If `.factory/config.json` already exists and the user did not say `reconfigure`, show the current config summary and ask whether to reconfigure. Stop if not.
3. Check that dynamic workflows are available in this session (the Workflow tool is listed). If not, tell the user that the Software Factory's autonomous stages need them: on Pro, turn on "Dynamic workflows" in `/config`. Setup can continue, but `/software-factory:factory` won't run without them.

## 2. New or existing repo

- **new**: there are no commits, or no source files yet (only README, license, config).
- **existing**: there is source code.

If it's borderline, ask. Run `F init-repo --kind <new|existing>`. This creates `.factory/config.json`, `.factory/.gitignore`, the docs skeleton (changes index, decisions index, business rules register) and the Software Factory section in CLAUDE.md, without overwriting anything that already exists.

## 3. Detect the stack and commands

Read `${CLAUDE_PLUGIN_ROOT}/skills/init/reference/stacks.md`. Inspect the manifest and config files it lists (package.json and lockfiles, pyproject.toml, go.mod, Cargo.toml, build.gradle, *.csproj, Gemfile, Makefile, CI workflow files). CI files often hold the real commands, so prefer them.

Fill in: `stack.*`, `commands.test`, `commands.test_files` (with a `{files}` placeholder, or null), `commands.lint`, `commands.typecheck`, `commands.coverage`, `coverage.format`, `coverage.report`, and `tests.patterns` (adjust the defaults to where this repo keeps tests).

- **Existing repo**: show what you detected in one compact table and ask the user to confirm or correct it. Then, with their OK, run the test command once to prove it works. If coverage tooling is missing (for example `@vitest/coverage-v8` or `pytest-cov`), say what's needed and ask before installing anything.
- **New repo**: there is nothing to detect. Ask what the stack will be (language, framework, test runner, package manager). Offer to scaffold minimal test and coverage tooling now so the first change request can run red and green tests; do it only if they agree. Coverage rule for new repos: 80% total.

Write the values with `F config --set key=value …` (each value is parsed as JSON, else kept as a string; quote the whole pair for the shell, for example `'commands.test=npm test'` or `'coverage.min_changed=85'`).

## 4. Coverage baseline (existing repos)

Explain the rule: total coverage must never drop below the baseline recorded now, and lines changed by each change request need 80% coverage. Ask before running, since it runs the whole suite. Then run `F baseline` and report the number. If the suite fails today, stop and tell the user: the factory needs a green baseline. Offer to record the baseline anyway only if they explicitly accept that the gate will treat today's failures as their problem to fix first.

If the repo's coverage format isn't supported (see stacks.md), say so and ask whether to set `coverage.enforce` to false or add a conversion step to the coverage command.

## 5. Conventions

- **Existing repo**: spawn the `software-factory:codebase-mapper` agent with the angle `conventions`. It writes `.factory/conventions.md`. Read it and show the user a five-line summary.
- **New repo**: write a short `.factory/conventions.md` from the user's stack choices (layout, naming, test style, error handling) and ask them to correct it.

## 6. Pipeline settings

Show the defaults and ask whether to change any: default mode (full), max fix rounds (2), branch prefix (`cr/`), commit per stage (on), and the model per role (mapper haiku; test designer, test writer, implementer and scribe sonnet; critics and gate reviewer opus). Write changes with `F config --set`.

## 7. Finish

1. Show the files created or changed.
2. Ask whether to commit them now as `chore: set up Software Factory` on the current branch. The factory needs at least one commit and a clean tree before the first change request. Commit only if they agree.
3. Tell them how to start: `/software-factory:factory <describe the change>`.
