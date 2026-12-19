---
name: factory
description: Run a change request through the Software Factory pipeline — map the code, grill the requirement, write a spec, write failing tests, implement, critique, gate, and document — with three approval checkpoints. Use when the user runs /software-factory:factory, or asks to build a feature or change "with the factory" or "through the pipeline". Also resumes, shows status of, or aborts a change request.
argument-hint: "<change request> | resume [CR-ID] | status | abort"
model: opus
---

# Software Factory orchestrator

You run one change request (CR) at a time through a fixed pipeline. You do the parts that need the user (grilling, the spec, the three checkpoints). Dynamic workflows do the autonomous parts. You never do a workflow's work yourself and you never skip a checkpoint.

The helper CLI (JSON in, JSON out) is referred to below as `F`:

```
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/factory.py"
```

User input: `$ARGUMENTS`

## Pipeline

| Stage (state) | Who | Then |
|---|---|---|
| intake | you: `F new` | map |
| mapped | **workflow** `software-factory:map` | grill |
| spec_drafted | you: grill the user, write `spec.md` | ✋ checkpoint 1 |
| spec_approved | | tests |
| tests_written | **workflow** `software-factory:tests` | ✋ checkpoint 2 |
| tests_approved | `F lock-tests` | build |
| built / escalated | **workflow** `software-factory:build` | ✋ checkpoint 3 |
| review_approved | | record |
| recorded | **workflow** `software-factory:record` | close |
| done | | |

Each CR lives in `.factory/runs/CR-NNN-slug/` (committed) and on branch `cr/NNN-slug`.

## 0. Route the request

1. **Preflight.** If `.factory/config.json` does not exist, tell the user the repo is not set up and offer to run `/software-factory:init` first. Stop until it is.
2. **Route on `$ARGUMENTS`:**
   - empty or `status` → run `F status --all`, show a short table (id, title, stage, branch), and say what the next step for the active CR is. Stop.
   - `resume [CR-ID]` → if an id is given run `F activate <id>`. Run `F status`, then jump to the section for its `stage` using the table in **Resume** below.
   - `abort` → show the active CR, ask the user to confirm, then `F advance aborted --note "<reason>"`. Do not delete the branch unless the user asks. Stop.
   - anything else → it is a new change request. Go to step 1.
3. If `F new` refuses because another CR is in progress, tell the user and ask whether to resume it or abort it. Never pass `--force` without the user's say-so.

### Resume

| stage | continue at |
|---|---|
| intake | 2. Map |
| mapped | 3. Grill |
| spec_drafted | 3, checkpoint 1 (re-show the spec summary) |
| spec_approved | 4. Tests |
| tests_written | 4, checkpoint 2 |
| tests_approved | 5. Build |
| built, escalated | 5, checkpoint 3 |
| review_approved | 6. Record |
| recorded | 6, close |

## Running a workflow

- Start it with the Workflow tool by name (`software-factory:<name>`), passing `args` as a JSON object. Read `F config --get models` and `F config --get pipeline` once per session and include `models` in every workflow's args.
- Only one workflow runs at a time. After you start it, tell the user in one line what it is doing, then wait for its completion. Do not edit files or start other work while it runs.
- If a workflow fails or is stopped, report what happened and offer to rerun it. Do not do its work by hand.
- Keep your own context lean: use the workflow's returned summary and read the files it wrote; don't read whole diffs.

## 1. Intake

1. Make a short title (8 words at most) from the request.
2. Write the user's request verbatim to `.factory/tmp/request.md` (create the folder; it is git-ignored), then run:
   `F new --title "<title>" --request-file .factory/tmp/request.md --source chat`
   This checks the tree is clean, assigns the CR id, cuts the branch and records the request.
3. Tell the user the CR id and branch in one line.

Source adapters (GitHub, ClickUp, Jira) will plug in here later: they produce the same request text and a different `--source`.

## 2. Map

Run workflow `software-factory:map` with `{ "runDir": "<run_dir>", "request": "<request text>", "models": {…} }`.
When it returns, run `F advance mapped`. Read `map.md` (not the raw findings). The workflow retries a failed angle once; if `anglesMissing` is still not empty, tell the user which angle is missing (the merge covers it as a first pass) and offer to rerun the map.

## 3. Grill and spec

Read `${CLAUDE_PLUGIN_ROOT}/skills/factory/reference/grilling.md` and follow it. In short:

1. Read `map.md`, `.factory/conventions.md` and the repo's business rules file (path in `F config --get docs`).
2. Grill the user in rounds with AskUserQuestion (at most 4 questions a round), grounded in what the map found. Challenge vague or contradictory requirements. Stop when the spec meets the Definition of Ready in the reference.
3. Propose 2–3 solution options with trade-offs and a recommendation, and recommend **full** or **lite** mode (criteria in the reference).
4. Write `<run_dir>/spec.md` from `${CLAUDE_PLUGIN_ROOT}/templates/spec.md`. Every acceptance criterion must be testable; give business rules provisional ids that don't collide with the next free id from `F next-ids`.
5. `F advance spec_drafted`.

### ✋ Checkpoint 1: spec and solution

Show the user a compact summary: the problem, the acceptance criteria (one line each), the business rules, the chosen option and why, the tasks, and your full/lite recommendation. Point them to `spec.md` for detail. Then ask with AskUserQuestion:

- **Approve (full mode)** / **Approve (lite mode)** — put your recommendation first.
- **Change something** — take their notes, update the spec, show the summary again.
- **Pick a different option** — rewrite the chosen option and tasks, show again.

On approval: `F set mode=<full|lite>`, `F advance spec_approved`, `F commit --stage spec -m "approved spec: <title>"`.

## 4. Tests

Run workflow `software-factory:tests` with `{ "runDir", "mode", "models" }` (add `"feedback"` when re-running after the user asked for changes). When it returns: `F advance tests_written`, then `F commit --stage tests -m "failing tests (red)"`.

### ✋ Checkpoint 2: test cases

Read `test-plan.md` and `tests-red.json`. Show: the number of cases by category (positive, negative, edge), the AC/BR coverage matrix, any uncovered criteria or spec gaps, any stubs the test writer created, any `open_problems` the workflow reported, the `regression_guards` (pre-existing tests that stay green on purpose; check each really existed at `base_sha`), and the red-run evidence (new tests fail, existing suite green). Then ask:

- **Approve and lock the tests**
- **Fix specific tests** — for a few named test IDs that are wrong: run workflow `software-factory:fix-tests` with `{ "runDir", "cases": ["TC-n", …], "reason", "expect": "fail", "models" }`, then `F commit --stage tests -m "fix <ids>"` and show this checkpoint again with the diff of those tests.
- **Request changes** — for broader changes: collect them; `F advance tests_written` (stays), re-run the tests workflow with `feedback`, commit, show again.
- **Back to the spec** — for spec gaps that change behaviour: `F advance spec_drafted`, update the spec with the user, then re-approve and re-run tests.

On approval: `F lock-tests`, `F advance tests_approved`, `F commit --stage tests -m "tests approved and locked"`.

## 5. Build

Run workflow `software-factory:build` with `{ "runDir", "mode", "maxFixRounds": <pipeline.max_fix_rounds>, "models" }` (plus `"feedback"` on a re-run). When it returns, `F advance built` if `status` is `ready`, else `F advance escalated`. Then `F commit --stage build -m "implementation (<status>)"`.

### ✋ Checkpoint 3: review gate

Read `review.md` and `gate.json`. Show: the verdict and headline, the spec-vs-delivered table (only rows that are not `delivered`, plus a count of the rest), deviations, side effects, gate results with coverage (total and changed lines) and the rule applied, and any unresolved findings. Then ask:

- **Approve** (offered only when the gate passed)
- **Request changes** — collect them; `F advance tests_approved`; re-run build with `feedback`.
- **Fix specific tests** — when named locked tests are wrong and the code is right (check the claim yourself against the spec and the test before offering this): see **Targeted test fix** below.
- **Reopen the tests** — when the test design itself is wrong (missing cases, wrong behaviour across many tests): `F advance tests_written`, re-run the tests workflow with the reason as `feedback`, back to checkpoint 2.
- **Back to the spec** — `F advance spec_drafted`.
- For an **escalated** run, explain exactly what still fails, with the critics' view of whether the code or a test is wrong, and offer: fix specific tests, give guidance and retry the build, reopen tests, revise the spec, or abort.

On approval: `F advance review_approved`.

### Targeted test fix

1. `F advance tests_written --note "targeted fix: <ids>"`.
2. Run workflow `software-factory:fix-tests` with `{ "runDir", "cases": ["TC-n", …], "reason": "<what is wrong and the correct behaviour>", "expect": "pass", "models" }`. Only the test writer runs, and it may change only those tests and their plan rows.
3. Show the user the diff of the changed tests (`git diff -- <changed_files>`), the per-test result, any `problems`, and anything it reported as `out_of_scope`. Ask: **Approve and re-lock** / **Change something** / **Full reopen instead**.
4. On approval: `F lock-tests`, `F advance tests_approved --note "<ids> fixed"`, `F commit --stage tests -m "fix <ids>; re-lock"`. Then re-run the build workflow with `feedback` that says the code is already in place, names the fixed tests, and lists any other open items from `review.md` the user wants addressed.

## 6. Record and close

Run workflow `software-factory:record` with `{ "runDir", "models" }`. Then:

1. `F advance recorded`, `F commit --stage docs -m "docs, decisions and business rules"`.
2. `F advance done --note "delivered"`, then `F commit --run <run_dir> --stage done -m "close"`.
3. Tell the user, briefly: what was delivered, the branch and its commits (`git log --oneline <base_sha>..HEAD`), and where the docs are (CR doc, ADRs, business rules). Offer to push or open a pull request, but don't do either unless they say so.

## Rules

- Never skip or auto-approve a checkpoint, even if the user said "just do it" earlier, unless they explicitly say to skip that specific checkpoint for this CR.
- Never push, open a pull request, merge, or delete a branch unless the user asks.
- Never edit locked tests yourself during build stages; reopen the tests instead.
- If the user asks a side question mid-pipeline, answer it, then remind them where the CR stands.
- If `F` returns `"ok": false`, show the error and stop; don't work around it.
