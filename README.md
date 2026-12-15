# Software Factory

A Claude Code plugin that runs every feature or change through the same disciplined pipeline:

**map the code → grill the requirement → spec → failing tests → implement → independent critique → review gate → docs and business rules**

You approve at three checkpoints. Everything between them runs on its own as [dynamic workflows](https://code.claude.com/docs/en/workflows), with the stage order, retry limits and gate logic written as code rather than left to the model.

## Install

```bash
# from a local clone
claude plugin marketplace add ~/path/to/software-factory
claude plugin install software-factory@software-factory

# or from GitHub, once pushed
claude plugin marketplace add <owner>/software-factory
claude plugin install software-factory@software-factory
```

Requirements: Claude Code with dynamic workflows turned on (on Pro: "Dynamic workflows" in `/config`), `git`, and `python3` 3.9 or newer. No other dependencies.

## Use

```text
/software-factory:init                          # once per repo
/software-factory:factory Add CSV export of expenses filtered by month
/software-factory:factory status
/software-factory:factory resume [CR-007]
/software-factory:factory abort
```

Run the factory skill on Opus or Fable: the skill sets `model: opus` because the grilling and spec stage is where mistakes are most expensive.

## Pipeline

| # | Stage | Runs as | Model | Output |
|---|---|---|---|---|
| 0 | Intake | skill | — | CR id, branch `cr/NNN-slug`, `request.md` |
| 1 | Map | workflow `map`: 3 mappers in parallel (impact, reuse, tests and risk), then a merge | Haiku, Sonnet | `map.md` |
| 2 | Grill + spec | main session, with you | Opus | `spec.md`: acceptance criteria, business rules, edge cases, 2–3 options, tasks, full/lite recommendation |
| | **✋ Checkpoint 1** | | | approve the spec, the solution and the mode |
| 3 | Tests | workflow `tests`: positive, negative and edge designers in parallel, consolidate, write tests, prove red | Sonnet | `test-plan.md`, test files, `tests-red.json` |
| | **✋ Checkpoint 2** | | | approve, and the tests are locked (hashed) |
| 4 | Build | workflow `build`: implement → gate → 3 critics → fix (≤ 2 rounds) → review | Sonnet, Opus | code, `gate.json`, `review.md` |
| | **✋ Checkpoint 3** | | | approve, request changes, fix specific tests, reopen tests or spec |
| 5 | Record | workflow `record` | Sonnet | CR doc, ADRs, business rules, changes index |

There is a commit after each stage on the CR branch. The factory never pushes, opens a pull request or merges unless you ask.

### Strict TDD

The test writer is the only agent allowed to write tests. New tests must fail for the right reason (an assertion or "not implemented", not a syntax or import error), and the existing suite must stay green. Once you approve them at checkpoint 2 they are locked:

- A `PreToolUse` hook blocks any subagent other than the test writer from editing a locked test (Edit, Write, and shell commands such as `sed -i`, redirection, `rm`, `git checkout`).
- The gate re-hashes every locked test, which catches anything the hook's heuristics miss.
- Your main session is never blocked. To change a test on purpose, use the paths at checkpoint 2 or 3:
  - **Fix specific tests**: workflow `fix-tests` runs only the test writer on the test IDs you name, for example when a test has a wrong expected value and the code is right. You see the diff and approve it, and the tests are locked again. It takes minutes, not a full test-design run.
  - **Reopen the tests**: the whole tests workflow runs again with your feedback, for when the test design itself is wrong.
- A pre-existing test that has to stay green, such as one adapted to a new signature, is reported as a regression guard, not as a problem.

### Independent critics

After the gate passes, three read-only critics that never saw the build process review the diff:

- **correctness**: bugs, edge cases, error handling, security, regressions, and tests too weak to fail.
- **design**: reuse of existing code, simplicity, conventions, the right layer, and whether a clearly better approach exists.
- **spec-fit**: every AC and BR delivered and tested, nothing in the non-goals built, no scope creep.

Blocker and major findings go back to the implementer, and the gate and critics run again. After 2 fix rounds (configurable) the run escalates to you with exactly what is still open. If the gate is still failing then, the critics review anyway and say for each failure whether the code or the test is wrong, so an escalated report still carries their findings.

### Review gate

`factory.py gate` runs the configured test, lint, typecheck and coverage commands and checks the test locks. Coverage rules:

| Repo kind | Rule |
|---|---|
| new | total coverage ≥ 80% |
| existing | total never drops below the baseline recorded at init, and lines changed by the CR have ≥ 80% coverage |

Supported coverage report formats: `lcov`, `cobertura`, `coverage-json` (coverage.py) and `go` (coverprofile). Test files and `coverage.exclude` patterns are left out of the changed-line figure.

### Lite mode

After grilling, the planner recommends full or lite mode, and you choose at checkpoint 1. Lite keeps TDD, the gate, the correctness critic and the docs. It uses one test designer instead of three and drops the design and spec-fit critics. Set the default with `pipeline.default_mode`.

## What it writes in your repo

```
.factory/
  config.json            commands, coverage rules, models, docs paths
  conventions.md         captured at init
  runs/CR-001-slug/      committed: request, map, spec, test plan, red run, gate, review, state
docs/
  changes/README.md      index of every change request
  changes/CR-001-slug.md what was asked, built, why, and where in the code (file → symbol)
  decisions/ADR-001-*.md decision records
  business-rules.md      the register of business rules (BR-n), with where each is enforced
CLAUDE.md                a Software Factory section pointing to all of the above
```

## Configuration

`.factory/config.json` (edit by hand or with `factory.py config --set key=value`):

| Key | Default | Meaning |
|---|---|---|
| `repo_kind` | `existing` | `new` or `existing`; picks the coverage rule |
| `commands.test`, `test_files`, `lint`, `typecheck`, `coverage` | detected | shell commands; `test_files` takes a `{files}` placeholder |
| `tests.patterns` | common test globs | which files count as tests (locks, changed-line coverage) |
| `coverage.format`, `coverage.report` | `lcov`, `coverage/lcov.info` | report the gate parses |
| `coverage.min_total`, `min_changed`, `baseline_total`, `tolerance`, `exclude`, `enforce` | 80, 80, set at init, 0, [], true | coverage rules |
| `pipeline.default_mode` | `full` | `full` or `lite` |
| `pipeline.max_fix_rounds` | 2 | fix rounds before escalating |
| `pipeline.branch_prefix` | `cr/` | CR branch prefix |
| `pipeline.require_clean_tree` | true | refuse to start a CR with uncommitted changes |
| `models.<role>` | haiku / sonnet / opus | model per role: mapper, test_designer, test_writer, implementer, critic, gate_reviewer, scribe, check_runner |
| `docs.*` | `docs/changes`, `docs/decisions`, `docs/business-rules.md` | where docs go |

## Plugin layout

```
.claude-plugin/        plugin.json, marketplace.json
skills/factory/        orchestrator skill + grilling reference
skills/init/           setup skill + stack detection reference
agents/                10 role agents (mapper, test designer/writer, implementer, 3 critics, gate reviewer, scribe, check runner)
workflows/             map.js, tests.js, fix-tests.js, build.js, record.js
hooks/hooks.json       locked-test guard
scripts/factory.py     state, branches, locks, gate, coverage, docs (stdlib only)
templates/             config, spec, test plan, review, CR doc, ADR, business rules
tests/                 python and node tests for the plumbing and workflow control flow
```

## Development

```bash
python3 -m unittest discover -s tests -v     # CLI, coverage maths, guard hook
node --test tests/workflows.test.mjs         # workflow control flow against a mocked runtime
claude plugin validate .
claude --plugin-dir .                         # try it without installing
```

## Known limits

- One active change request per repo at a time.
- Workflows can't pause for input, so each autonomous stage is its own workflow, and a workflow run resumes only inside the session that started it. The pipeline itself resumes across sessions from `state.json`.
- The guard hook's shell-command checks are heuristics; the gate's hash check is the real enforcement.
- JaCoCo XML isn't parsed directly; convert it to Cobertura or LCOV in the coverage command.

## Roadmap

- Intake adapters for GitHub issues, ClickUp and Jira (they feed the same request text into intake with a different `--source`).

## License

MIT. See [LICENSE](LICENSE).
