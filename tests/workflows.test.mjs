// Control-flow tests for the workflow scripts, run against a mocked workflow runtime.
// Run: node --test tests/
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'

const AsyncFunction = (async () => {}).constructor

function load(name) {
  const src = fs
    .readFileSync(new URL(`../workflows/${name}.js`, import.meta.url), 'utf8')
    .replace(/^export const meta/m, 'const meta')
  return new AsyncFunction('agent', 'parallel', 'pipeline', 'phase', 'log', 'args', src)
}

// Mirrors the runtime: parallel() takes functions; a failed agent becomes null.
const parallel = async (fns) => {
  assert.ok(fns.every((f) => typeof f === 'function'), 'parallel() needs functions, not promises')
  return Promise.all(fns.map(async (f) => { try { return await f() } catch { return null } }))
}
const pipeline = async (items, fn) => Promise.all(items.map(fn))

// Scripted agent: responders keyed by agent type (without the plugin prefix).
function runtime(responders) {
  const calls = []
  const phases = []
  const agent = async (prompt, opts = {}) => {
    const type = (opts.agentType || 'general').split(':').pop()
    const n = calls.filter((c) => c.type === type).length
    calls.push({ type, prompt, opts })
    const r = responders[type]
    if (!r) throw new Error(`unexpected agent ${type}`)
    return typeof r === 'function' ? r(n, prompt, opts) : r
  }
  const phase = (t) => phases.push(t)
  return { agent, phase, calls, phases, count: (t) => calls.filter((c) => c.type === t).length }
}

const run = (name, rt, args) => load(name)(rt.agent, parallel, pipeline, rt.phase, () => {}, args)

const impl = { summary: 'done', files_changed: ['src/a.ts'], reused: [], gate_passed: true, addressed: [], disputed: [], concerns: [] }
const gatePass = { pass: true, failed: [], checks: [{ name: 'tests', status: 'pass' }] }
const gateFail = { pass: false, failed: ['tests'], checks: [{ name: 'tests', status: 'fail', detail: 'boom', output_tail: 'AssertionError in csv' }] }
const clean = (critic) => ({ critic, verdict: 'pass', summary: 'fine', findings: [] })
const blocker = (critic, title = 'Off by one in totals') => ({
  critic, verdict: 'block', summary: 'bug',
  findings: [{ severity: 'blocker', location: 'src/a.ts:10', title, evidence: 'input [] crashes', suggestion: 'guard empty' }],
})
const review = { reviewPath: 'r/review.md', verdict: 'ready', headline: 'ok', open_items: 0 }
const critics = (fn) => ({ 'critic-correctness': fn, 'critic-design': fn, 'critic-spec-fit': fn })

test('build: green first time -> ready, no fix rounds, three critics', async () => {
  const rt = runtime({ implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review, ...critics((n, p, o) => clean(o.agentType)) })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'ready')
  assert.equal(out.fixRounds, 0)
  assert.equal(rt.count('implementer'), 1)
  assert.equal(rt.calls.filter((c) => c.type.startsWith('critic-')).length, 3)
  assert.equal(rt.count('gate-reviewer'), 1)
})

test('build: gate fails once then passes -> one fix round with the failure in the prompt', async () => {
  const rt = runtime({
    implementer: impl, 'gate-reviewer': review, ...critics(() => clean('c')),
    'check-runner': (n) => (n === 0 ? gateFail : gatePass),
  })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'ready')
  assert.equal(out.fixRounds, 1)
  assert.equal(rt.count('implementer'), 2)
  assert.match(rt.calls.filter((c) => c.type === 'implementer')[1].prompt, /AssertionError in csv/)
})

test('build: gate never passes -> escalated after max rounds, critics review once with the failures', async () => {
  const rt = runtime({ implementer: impl, 'check-runner': gateFail, 'gate-reviewer': review, ...critics((n, p, o) => clean(o.agentType)) })
  const out = await run('build', rt, { runDir: 'r', maxFixRounds: 2 })
  assert.equal(out.status, 'escalated')
  assert.equal(out.fixRounds, 2)
  assert.equal(rt.count('implementer'), 3, 'no extra fix round after the escalation critique')
  const criticCalls = rt.calls.filter((c) => c.type.startsWith('critic-'))
  assert.equal(criticCalls.length, 3)
  assert.ok(criticCalls.every((c) => /AssertionError in csv/.test(c.prompt) && /code or the test is wrong/.test(c.prompt)))
  assert.match(rt.calls.find((c) => c.type === 'gate-reviewer').prompt, /critics_on_escalation/)
  assert.match(out.escalationReason, /gate still failing/)
  assert.ok(out.gateFailures.length > 0)
})

test('build: critic blocker fixed in round 1 -> ready, finding passed to implementer', async () => {
  const rt = runtime({
    implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review,
    'critic-correctness': (n) => (n === 0 ? blocker('critic-correctness') : clean('critic-correctness')),
    'critic-design': clean('critic-design'), 'critic-spec-fit': clean('critic-spec-fit'),
  })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'ready')
  assert.equal(out.fixRounds, 1)
  assert.match(rt.calls.filter((c) => c.type === 'implementer')[1].prompt, /Off by one in totals/)
  assert.equal(rt.count('check-runner'), 2, 'gate re-runs after the fix')
})

test('build: persistent blocker -> escalated with open blockers', async () => {
  const rt = runtime({
    implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review,
    'critic-correctness': blocker('critic-correctness'), 'critic-design': clean('d'), 'critic-spec-fit': clean('s'),
  })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'escalated')
  assert.equal(out.fixRounds, 2)
  assert.equal(out.openBlockers.length, 1)
  assert.match(out.escalationReason, /still open/)
})

test('build: minor findings do not block and are reported', async () => {
  const minor = { critic: 'x', verdict: 'pass', summary: 's', findings: [{ severity: 'minor', location: 'a:1', title: 'rename', evidence: 'e', suggestion: 's' }] }
  const rt = runtime({ implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review, ...critics(() => minor) })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'ready')
  assert.equal(out.minorFindings.length, 3)
})

test('build: a critic that fails once is retried', async () => {
  const rt = runtime({
    implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review,
    'critic-correctness': (n) => { if (n === 0) throw new Error('stalled'); return clean('critic-correctness') },
    'critic-design': clean('d'), 'critic-spec-fit': clean('s'),
  })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'ready')
  assert.equal(rt.count('critic-correctness'), 2)
})

test('build: a critic that fails twice escalates instead of passing', async () => {
  const rt = runtime({
    implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review,
    'critic-correctness': () => null, 'critic-design': clean('d'), 'critic-spec-fit': clean('s'),
  })
  const out = await run('build', rt, { runDir: 'r' })
  assert.equal(out.status, 'escalated')
  assert.match(out.escalationReason, /critic-correctness/)
  assert.equal(rt.count('implementer'), 1, 'no pointless fix round')
})

test('build: lite mode runs only the correctness critic; args may be a JSON string; models applied', async () => {
  const rt = runtime({ implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review, 'critic-correctness': clean('c') })
  const out = await run('build', rt, JSON.stringify({ runDir: 'r', mode: 'lite', models: { implementer: 'opus' } }))
  assert.equal(out.status, 'ready')
  assert.deepEqual(rt.calls.filter((c) => c.type.startsWith('critic-')).map((c) => c.type), ['critic-correctness'])
  assert.equal(rt.calls.find((c) => c.type === 'implementer').opts.model, 'opus')
})

test('build: missing runDir fails fast', async () => {
  await assert.rejects(run('build', runtime({}), {}), /needs args/)
})

const design = (cat) => ({ category: cat, cases: [{ id: 'TC-1', criterion: 'AC-1', title: 't', given: 'g', when: 'w', then: 't', level: 'unit', target_file: 'tests/a.test.ts' }], spec_gaps: [] })
const plan = { planPath: 'r/test-plan.md', case_count: 3, uncovered_criteria: [], spec_gaps: [] }
const good = { test_files: ['tests/a.test.ts'], stubs: [], tests: [{ name: 'TC-1', status: 'failing-right-reason' }], existing_suite_green: true, red_recorded: true, notes: '' }
const designer = (n, p) => (/consolidate/.test(p) ? plan : design(p.match(/category: (\w+)/)[1]))

test('tests: full mode designs three categories, consolidates, writes once', async () => {
  const rt = runtime({ 'test-designer': designer, 'test-writer': good })
  const out = await run('tests', rt, { runDir: 'r' })
  assert.equal(rt.count('test-designer'), 4)
  assert.equal(rt.count('test-writer'), 1)
  assert.equal(out.fixRounds, 0)
  assert.deepEqual(out.open_problems, [])
})

test('tests: wrong-reason failures trigger a fix round', async () => {
  const bad = { ...good, tests: [{ name: 'TC-1', status: 'failing-wrong-reason', reason: 'ImportError' }] }
  const rt = runtime({ 'test-designer': designer, 'test-writer': (n) => (n === 0 ? bad : good) })
  const out = await run('tests', rt, { runDir: 'r' })
  assert.equal(out.fixRounds, 1)
  assert.match(rt.calls.filter((c) => c.type === 'test-writer')[1].prompt, /ImportError/)
})

test('tests: unresolved problems are reported after two fix rounds', async () => {
  const bad = { ...good, existing_suite_green: false }
  const rt = runtime({ 'test-designer': designer, 'test-writer': bad })
  const out = await run('tests', rt, { runDir: 'r' })
  assert.equal(out.fixRounds, 2)
  assert.deepEqual(out.open_problems, ['existing test suite is no longer green'])
})

test('tests: lite mode uses one designer for all categories; feedback reaches agents', async () => {
  const rt = runtime({ 'test-designer': designer, 'test-writer': good })
  await run('tests', rt, { runDir: 'r', mode: 'lite', feedback: 'add a leap-year case' })
  assert.equal(rt.count('test-designer'), 2)
  assert.match(rt.calls[0].prompt, /category: all/)
  assert.ok(rt.calls.every((c) => /leap-year/.test(c.prompt)))
})

test('map: three angles in parallel then a merge on sonnet', async () => {
  const rt = runtime({
    'codebase-mapper': (n, p) =>
      /angle: merge/.test(p)
        ? { mapPath: 'r/map.md', summary: 's', questions: ['q'] }
        : { angle: 'x', summary: 's', findings: 'f', questions: [] },
  })
  const out = await run('map', rt, { runDir: 'r', request: 'add export', models: { mapper: 'haiku' } })
  assert.equal(rt.count('codebase-mapper'), 4)
  assert.equal(out.anglesCompleted, 3)
  assert.equal(rt.calls[0].opts.model, 'haiku')
  assert.equal(rt.calls[3].opts.model, 'sonnet')
  assert.deepEqual(out.anglesMissing, [])
})

test('map: questions are optional in the angle schema and listed before findings', async () => {
  const rt = runtime({
    'codebase-mapper': (n, p) =>
      /angle: merge/.test(p)
        ? { mapPath: 'r/map.md', summary: 's', questions: [] }
        : { angle: 'x', summary: 's', findings: 'f' },
  })
  const out = await run('map', rt, { runDir: 'r', request: 'add export' })
  const schema = rt.calls[0].opts.schema
  assert.ok(!schema.required.includes('questions'))
  const keys = Object.keys(schema.properties)
  assert.ok(keys.indexOf('questions') < keys.indexOf('findings'))
  assert.match(rt.calls[0].prompt, /do not put the questions inside findings/)
  const mergePrompt = rt.calls.find((c) => /angle: merge/.test(c.prompt)).prompt
  assert.match(mergePrompt, /"questions": \[\]/)
  assert.equal(out.anglesCompleted, 3)
})

test('map: a failed angle is retried once and then counts as completed', async () => {
  let impactTries = 0
  const rt = runtime({
    'codebase-mapper': (n, p) => {
      if (/angle: merge/.test(p)) return { mapPath: 'r/map.md', summary: 's', questions: [] }
      if (/angle: impact/.test(p) && impactTries++ === 0) throw new Error('schema retry cap exceeded')
      return { angle: 'x', summary: 's', findings: 'f', questions: [] }
    },
  })
  const out = await run('map', rt, { runDir: 'r', request: 'add export' })
  assert.equal(impactTries, 2)
  assert.match(rt.calls.find((c) => c.opts.label === 'impact (retry)').prompt, /previous attempt/)
  assert.equal(out.anglesCompleted, 3)
  assert.deepEqual(out.anglesMissing, [])
  assert.doesNotMatch(rt.calls.at(-1).prompt, /These angles failed/)
})

test('map: an angle that fails twice is reported and the merge is told to cover it', async () => {
  const rt = runtime({
    'codebase-mapper': (n, p) => {
      if (/angle: merge/.test(p)) return { mapPath: 'r/map.md', summary: 's', questions: [] }
      if (/angle: tests-risk/.test(p)) throw new Error('schema retry cap exceeded')
      return { angle: 'x', summary: 's', findings: 'f', questions: [] }
    },
  })
  const out = await run('map', rt, { runDir: 'r', request: 'add export' })
  assert.equal(rt.calls.filter((c) => /angle: tests-risk/.test(c.prompt)).length, 2)
  assert.equal(out.anglesCompleted, 2)
  assert.deepEqual(out.anglesMissing, ['tests-risk'])
  assert.match(rt.calls.at(-1).prompt, /These angles failed and have no findings: tests-risk/)
})

test('map: every angle failing twice stops before the merge', async () => {
  const rt = runtime({ 'codebase-mapper': () => { throw new Error('down') } })
  await assert.rejects(run('map', rt, { runDir: 'r', request: 'add export' }), /every angle failed/)
  assert.equal(rt.count('codebase-mapper'), 6)
})

test('record: one scribe call', async () => {
  const res = { cr_doc: 'docs/changes/CR-001-x.md', adrs: [], business_rules: ['BR-001'], files: [], id_mapping: 'none' }
  const rt = runtime({ scribe: res })
  assert.deepEqual(await run('record', rt, { runDir: 'r' }), res)
})

test('build: review prompt tells the reviewer the orchestrator commits', async () => {
  const rt = runtime({ implementer: impl, 'check-runner': gatePass, 'gate-reviewer': review, ...critics((n, p, o) => clean(o.agentType)) })
  await run('build', rt, { runDir: 'r' })
  assert.match(rt.calls.find((c) => c.type === 'gate-reviewer').prompt, /orchestrator commits the working tree/)
})

test('tests: a pre-existing test kept green as a regression guard is not a problem', async () => {
  const withGuard = { ...good, tests: [...good.tests, { name: 'shows the app title', status: 'passing-regression-guard', reason: 'existing test, must stay green' }] }
  const rt = runtime({ 'test-designer': designer, 'test-writer': withGuard })
  const out = await run('tests', rt, { runDir: 'r' })
  assert.equal(rt.count('test-writer'), 1, 'no fix round for a regression guard')
  assert.deepEqual(out.open_problems, [])
  assert.equal(out.regression_guards.length, 1)
  assert.match(out.regression_guards[0], /shows the app title/)
})

test('tests: a new test that passes unexpectedly still triggers a fix round', async () => {
  const passing = { ...good, tests: [{ name: 'TC-1', status: 'passing-unexpectedly' }] }
  const rt = runtime({ 'test-designer': designer, 'test-writer': (n) => (n === 0 ? passing : good) })
  const out = await run('tests', rt, { runDir: 'r' })
  assert.equal(out.fixRounds, 1)
  assert.deepEqual(out.open_problems, [])
})

const fixed = (ids, result = 'passing', extra = {}) => ({
  changed_files: ['src/a.test.ts'], cases: ids.map((id) => ({ id, change: 'expected value corrected', result })),
  targeted_run_green: result === 'passing', full_suite_green: result === 'passing', notes: '', ...extra,
})

test('fix-tests: one test-writer call scoped to the named tests; clean result has no problems', async () => {
  const rt = runtime({ 'test-writer': fixed(['TC-04', 'TC-19']) })
  const out = await run('fix-tests', rt, { runDir: 'r', cases: ['TC-04', 'TC-19'], reason: 'expected value 10x too big' })
  assert.equal(rt.count('test-writer'), 1)
  const prompt = rt.calls[0].prompt
  assert.match(prompt, /only these tests are wrong: TC-04, TC-19/)
  assert.match(prompt, /expected value 10x too big/)
  assert.match(prompt, /expected to pass/)
  assert.equal(out.expect, 'pass')
  assert.deepEqual(out.problems, [])
})

test('fix-tests: flags tests outside the list, missing reports and a red suite', async () => {
  const rt = runtime({ 'test-writer': { ...fixed(['TC-04', 'TC-99']), full_suite_green: false } })
  const out = await run('fix-tests', rt, { runDir: 'r', cases: ['TC-04', 'TC-06'], reason: 'r' })
  assert.ok(out.problems.some((p) => /TC-06: not reported/.test(p)))
  assert.ok(out.problems.some((p) => /TC-99: changed but not in the approved list/.test(p)))
  assert.ok(out.problems.includes('full suite is not green'))
})

test('fix-tests: before a build (expect fail) corrected tests must stay red and the red run is re-recorded', async () => {
  const rt = runtime({ 'test-writer': fixed(['TC-04'], 'failing') })
  const out = await run('fix-tests', rt, { runDir: 'r', cases: ['TC-04'], reason: 'r', expect: 'fail' })
  assert.match(rt.calls[0].prompt, /factory\.py red/)
  assert.deepEqual(out.problems, [], 'a red suite is expected before a build')
  const rt2 = runtime({ 'test-writer': fixed(['TC-04'], 'passing') })
  const out2 = await run('fix-tests', rt2, { runDir: 'r', cases: ['TC-04'], reason: 'r', expect: 'fail' })
  assert.match(out2.problems[0], /TC-04: passing, expected failing/)
})

test('fix-tests: retries once when the writer returns nothing; needs cases and a reason', async () => {
  const rt = runtime({ 'test-writer': (n) => (n === 0 ? null : fixed(['TC-04'])) })
  const out = await run('fix-tests', rt, { runDir: 'r', cases: ['TC-04'], reason: 'r' })
  assert.equal(rt.count('test-writer'), 2)
  assert.deepEqual(out.problems, [])
  await assert.rejects(run('fix-tests', runtime({}), { runDir: 'r', cases: [], reason: 'r' }), /at least one test ID/)
  await assert.rejects(run('fix-tests', runtime({}), { runDir: 'r', cases: ['TC-1'] }), /args.reason/)
})
