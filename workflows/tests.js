export const meta = {
  name: 'tests',
  description: 'Software Factory stage 2: design positive, negative and edge test cases from the approved spec, consolidate them into test-plan.md, then write failing tests (strict TDD red phase)',
}

const A = typeof args === 'string' ? JSON.parse(args) : (args || {})
if (!A.runDir) throw new Error('tests needs args { runDir, mode?, models? }')
const models = A.models || {}
const withModel = (role, opts) => (models[role] ? { ...opts, model: models[role] } : opts)
const lite = A.mode === 'lite'
const feedback = A.feedback ? `\n\nThe user reviewed an earlier version and asked for these changes:\n${A.feedback}` : ''

const caseSchema = {
  type: 'object',
  required: ['category', 'cases', 'spec_gaps'],
  properties: {
    category: { type: 'string' },
    cases: {
      type: 'array',
      items: {
        type: 'object',
        required: ['id', 'criterion', 'title', 'given', 'when', 'then', 'level', 'target_file'],
        properties: {
          id: { type: 'string' },
          criterion: { type: 'string', description: 'AC-n or BR-n' },
          title: { type: 'string' },
          given: { type: 'string' },
          when: { type: 'string' },
          then: { type: 'string' },
          level: { type: 'string', enum: ['unit', 'integration', 'e2e'] },
          target_file: { type: 'string' },
        },
      },
    },
    spec_gaps: { type: 'array', items: { type: 'string' } },
  },
}

const categories = lite ? ['all'] : ['positive', 'negative', 'edge']

phase('Design')
const designs = await parallel(
  categories.map((category) => () =>
    agent(
      `Change request run directory: ${A.runDir}\nYour category: ${category}\n\nDesign the test cases for this category from spec.md and map.md. Do not write files.${feedback}`,
      withModel('test_designer', { label: category, agentType: 'software-factory:test-designer', schema: caseSchema }),
    ),
  ),
)

phase('Plan')
const plan = await agent(
  `Change request run directory: ${A.runDir}\nYour category: consolidate\n\nConsolidate these designs into ${A.runDir}/test-plan.md. Every AC and BR in the spec needs at least one test.${feedback}\n\nDesigns (JSON):\n${JSON.stringify(designs.filter(Boolean), null, 2)}`,
  withModel('test_designer', {
    label: 'consolidate',
    agentType: 'software-factory:test-designer',
    schema: {
      type: 'object',
      required: ['planPath', 'case_count', 'uncovered_criteria', 'spec_gaps'],
      properties: {
        planPath: { type: 'string' },
        case_count: { type: 'integer' },
        uncovered_criteria: { type: 'array', items: { type: 'string' } },
        spec_gaps: { type: 'array', items: { type: 'string' } },
      },
    },
  }),
)

const writerSchema = {
  type: 'object',
  required: ['test_files', 'stubs', 'tests', 'existing_suite_green', 'red_recorded', 'notes'],
  properties: {
    test_files: { type: 'array', items: { type: 'string' } },
    stubs: { type: 'array', items: { type: 'string' } },
    tests: {
      type: 'array',
      items: {
        type: 'object',
        required: ['name', 'status'],
        properties: {
          name: { type: 'string' },
          status: {
            type: 'string',
            enum: ['failing-right-reason', 'failing-wrong-reason', 'passing-unexpectedly', 'passing-regression-guard'],
            description: 'passing-regression-guard: a test that existed before this change request and must keep passing (for example one adapted to a new signature). New tests may not use it.',
          },
          reason: { type: 'string' },
        },
      },
    },
    existing_suite_green: { type: 'boolean' },
    red_recorded: { type: 'boolean' },
    notes: { type: 'string' },
  },
}

// A pre-existing test that must stay green is expected to pass, so it is reported, not treated as a problem.
const OK_STATUSES = new Set(['failing-right-reason', 'passing-regression-guard'])
const guards = (w) => (w ? w.tests.filter((t) => t.status === 'passing-regression-guard').map((t) => `${t.name}${t.reason ? ` (${t.reason})` : ''}`) : [])

const problems = (w) =>
  !w
    ? ['test writer returned no result']
    : [
        ...w.tests.filter((t) => !OK_STATUSES.has(t.status)).map((t) => `${t.name}: ${t.status}${t.reason ? ` (${t.reason})` : ''}`),
        ...(w.existing_suite_green ? [] : ['existing test suite is no longer green']),
        ...(w.red_recorded ? [] : ['red run not recorded with factory.py red']),
      ]

phase('Write tests')
let written = await agent(
  `Change request run directory: ${A.runDir}\n\nWrite the tests in test-plan.md and complete the red phase.${feedback}`,
  withModel('test_writer', { label: 'write', agentType: 'software-factory:test-writer', schema: writerSchema }),
)

let rounds = 0
while (problems(written).length && rounds < 2) {
  rounds += 1
  phase(`Fix tests (round ${rounds})`)
  written = await agent(
    `Change request run directory: ${A.runDir}\n\nYour previous attempt left these problems. Fix them, re-run factory.py red, and report again:\n- ${problems(written).join('\n- ')}\n\nPrevious report (JSON):\n${JSON.stringify(written, null, 2)}`,
    withModel('test_writer', { label: `fix ${rounds}`, agentType: 'software-factory:test-writer', schema: writerSchema }),
  )
}

return { plan, written, fixRounds: rounds, open_problems: problems(written), regression_guards: guards(written) }
