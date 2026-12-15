export const meta = {
  name: 'fix-tests',
  description: 'Software Factory targeted test fix: the test writer corrects only the named locked tests (and their test-plan rows) that the user agreed are wrong, then runs them and the full suite',
}

const A = typeof args === 'string' ? JSON.parse(args) : (args || {})
if (!A.runDir) throw new Error('fix-tests needs args { runDir, cases, reason, models? }')
const cases = Array.isArray(A.cases) ? A.cases.filter((c) => typeof c === 'string' && c.trim()) : []
if (!cases.length) throw new Error('fix-tests needs at least one test ID in args.cases, for example ["TC-04"]')
if (!A.reason) throw new Error('fix-tests needs args.reason: what is wrong with the tests and what the correct behaviour is')
// 'pass' after a build (the code exists, so a corrected test must pass);
// 'fail' before a build, at checkpoint 2 (strict TDD: a corrected test must still fail for the right reason).
const expect = A.expect === 'fail' ? 'fail' : 'pass'
const models = A.models || {}
const withModel = (role, opts) => (models[role] ? { ...opts, model: models[role] } : opts)

const schema = {
  type: 'object',
  required: ['changed_files', 'cases', 'targeted_run_green', 'full_suite_green', 'notes'],
  properties: {
    changed_files: { type: 'array', items: { type: 'string' } },
    cases: {
      type: 'array',
      items: {
        type: 'object',
        required: ['id', 'change', 'result'],
        properties: {
          id: { type: 'string' },
          change: { type: 'string', description: 'What was wrong and what you changed.' },
          result: { type: 'string', enum: ['passing', 'failing', 'not-changed'] },
        },
      },
    },
    targeted_run_green: { type: 'boolean' },
    full_suite_green: { type: 'boolean' },
    out_of_scope: {
      type: 'array',
      items: { type: 'string' },
      description: 'Anything you noticed outside the listed tests that looks wrong. Report it; do not change it.',
    },
    notes: { type: 'string' },
  },
}

const prompt = (extra) =>
  `Change request run directory: ${A.runDir}\n\nTargeted fix of locked tests. The user agreed that only these tests are wrong: ${cases.join(', ')}.\n\nWhat is wrong and what the correct behaviour is:\n${A.reason}\n\nChange only those tests and their rows in test-plan.md. Do not change any other test, fixture, helper or source file, and do not run lock-tests or commit.\n\n${
    expect === 'pass'
      ? 'The implementation already exists, so each corrected test is expected to pass. Do not run factory.py red. Run the fixed tests, then the full suite (commands.test).'
      : 'No implementation exists yet, so each corrected test must still fail for the right reason (strict TDD). Re-record the red run with factory.py red --files <the changed test files>. Then run the full suite: every test that is not new in this change request must still pass.'
  }\n\nReport per test ID.${extra || ''}`

phase('Fix tests')
let result = await agent(prompt(), withModel('test_writer', { label: 'fix tests', agentType: 'software-factory:test-writer', schema }))
if (!result) {
  result = await agent(prompt('\n\n(Retry: the first attempt returned no result.)'), withModel('test_writer', { label: 'fix tests retry', agentType: 'software-factory:test-writer', schema }))
}

const unknown = result ? result.cases.map((c) => c.id).filter((id) => !cases.includes(id)) : []
const missing = result ? cases.filter((id) => !result.cases.some((c) => c.id === id)) : cases
const problems = !result
  ? ['test writer returned no result']
  : [
      ...missing.map((id) => `${id}: not reported`),
      ...unknown.map((id) => `${id}: changed but not in the approved list`),
      ...result.cases.filter((c) => c.result !== (expect === 'pass' ? 'passing' : 'failing')).map((c) => `${c.id}: ${c.result}, expected ${expect === 'pass' ? 'passing' : 'failing'}`),
      // Before a build the new tests fail by design, so a red full suite is expected then.
      ...(expect === 'pass' && !result.full_suite_green ? ['full suite is not green'] : []),
    ]

return { requested: cases, expect, result, problems }
