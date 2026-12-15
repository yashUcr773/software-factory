export const meta = {
  name: 'build',
  description: 'Software Factory stage 3: implement against locked tests, run the gate, have independent critics review, loop fixes up to the retry limit, then write the review report',
}

const A = typeof args === 'string' ? JSON.parse(args) : (args || {})
if (!A.runDir) throw new Error('build needs args { runDir, mode?, maxFixRounds?, models?, feedback? }')
const models = A.models || {}
const withModel = (role, opts) => (models[role] ? { ...opts, model: models[role] } : opts)
const maxRounds = Number.isInteger(A.maxFixRounds) ? A.maxFixRounds : 2
const critics = A.mode === 'lite' ? ['critic-correctness'] : ['critic-correctness', 'critic-design', 'critic-spec-fit']

const implSchema = {
  type: 'object',
  required: ['summary', 'files_changed', 'reused', 'gate_passed', 'addressed', 'disputed', 'concerns'],
  properties: {
    summary: { type: 'string' },
    files_changed: { type: 'array', items: { type: 'string' } },
    reused: { type: 'array', items: { type: 'string' } },
    gate_passed: { type: 'boolean' },
    addressed: { type: 'array', items: { type: 'string' } },
    disputed: { type: 'array', items: { type: 'string' }, description: 'Findings not applied, each with the reason.' },
    concerns: { type: 'array', items: { type: 'string' } },
  },
}

const gateSchema = {
  type: 'object',
  required: ['pass'],
  properties: {
    pass: { type: 'boolean' },
    failed: { type: 'array', items: { type: 'string' } },
    checks: { type: 'array', items: { type: 'object' } },
    error: { type: 'string' },
  },
}

const criticSchema = {
  type: 'object',
  required: ['critic', 'verdict', 'summary', 'findings'],
  properties: {
    critic: { type: 'string' },
    verdict: { type: 'string', enum: ['pass', 'block'] },
    summary: { type: 'string' },
    findings: {
      type: 'array',
      items: {
        type: 'object',
        required: ['severity', 'location', 'title', 'evidence', 'suggestion'],
        properties: {
          severity: { type: 'string', enum: ['blocker', 'major', 'minor', 'nit'] },
          location: { type: 'string', description: 'path:line' },
          title: { type: 'string' },
          evidence: { type: 'string' },
          suggestion: { type: 'string' },
        },
      },
    },
  },
}

const implement = (prompt, label) =>
  agent(
    `Change request run directory: ${A.runDir}\n\n${prompt}`,
    withModel('implementer', { label, agentType: 'software-factory:implementer', schema: implSchema }),
  )

const runGate = (label) =>
  agent('gate', withModel('check_runner', { label, agentType: 'software-factory:check-runner', schema: gateSchema }))

const gateFailures = (g) => {
  if (!g) return ['the gate did not run']
  if (g.error) return [`gate crashed: ${g.error}`]
  return (g.checks || [])
    .filter((c) => c && c.status === 'fail')
    .map((c) => `${c.name}: ${c.detail || ''}\n${c.output_tail || ''}`.trim())
}

const critique = async (round, note = '') => {
  const results = await parallel(
    critics.map((name) => () =>
      agent(
        `Change request run directory: ${A.runDir}\n\nReview the implementation (review round ${round}). Return your verdict and findings.${note}`,
        withModel('critic', { label: `${name} r${round}`, agentType: `software-factory:${name}`, schema: criticSchema }),
      ),
    ),
  )
  // Re-run any critic that failed to return once, so a missing review is never read as a pass.
  const filled = []
  for (let i = 0; i < critics.length; i += 1) {
    let r = results[i]
    if (!r) {
      r = await agent(
        `Change request run directory: ${A.runDir}\n\nReview the implementation (review round ${round}, retry). Return your verdict and findings.${note}`,
        withModel('critic', { label: `${critics[i]} r${round} retry`, agentType: `software-factory:${critics[i]}`, schema: criticSchema }),
      )
    }
    filled.push(r ? { ...r, critic: critics[i] } : { critic: critics[i], verdict: 'missing', summary: 'critic failed twice', findings: [] })
  }
  return filled
}

const blocking = (reviews) =>
  reviews.flatMap((r) => (r.findings || []).filter((f) => f.severity === 'blocker' || f.severity === 'major').map((f) => ({ ...f, critic: r.critic })))

const firstPrompt = A.feedback
  ? `Implement the approved spec so the locked tests pass. The user also asked for:\n${A.feedback}`
  : 'Implement the approved spec so the locked tests pass.'

phase('Implement')
let impl = await implement(firstPrompt, 'implement')

let round = 0
let status = 'ready'
let escalationReason = ''
let gate = null
let reviews = []
const history = []

while (true) {
  phase(round === 0 ? 'Gate' : `Gate (fix round ${round})`)
  gate = await runGate(`gate r${round}`)
  const failures = gateFailures(gate)
  if (!gate || !gate.pass) {
    history.push({ round, gate_failed: failures })
    if (round >= maxRounds) {
      status = 'escalated'
      escalationReason = `gate still failing after ${round} fix round(s)`
      // Critics still review, so the user decides at checkpoint 3 with their findings,
      // including whether a failing locked test is itself wrong.
      phase('Critique (escalated)')
      reviews = await critique(
        round,
        `\n\nThe review gate is still failing after the last fix round, so this run will be escalated to the user. Review the code as it stands. For each failing check below, say whether the code or the test is wrong, with evidence.\n\n${failures.join('\n\n---\n\n')}`,
      )
      history.push({ round, critics_on_escalation: reviews.map((r) => ({ critic: r.critic, verdict: r.verdict, findings: r.findings })) })
      break
    }
    round += 1
    phase(`Fix (round ${round})`)
    impl = await implement(
      `Fix round ${round} of ${maxRounds}. The review gate failed. Fix every failing check without touching locked tests:\n\n${failures.join('\n\n---\n\n')}`,
      `fix r${round}`,
    )
    continue
  }

  phase(round === 0 ? 'Critique' : `Critique (fix round ${round})`)
  reviews = await critique(round)
  const blockers = blocking(reviews)
  history.push({ round, gate_passed: true, critics: reviews.map((r) => ({ critic: r.critic, verdict: r.verdict, findings: r.findings })) })
  const missing = reviews.filter((r) => r.verdict === 'missing').map((r) => r.critic)
  if (missing.length) {
    // A review that never happened is not a pass, and the implementer has nothing to fix.
    status = 'escalated'
    escalationReason = `critic(s) failed to run twice: ${missing.join(', ')}`
    break
  }
  if (blockers.length === 0) break
  if (round >= maxRounds) {
    status = 'escalated'
    escalationReason = `${blockers.length} blocker/major finding(s) still open after ${round} fix round(s)`
    break
  }
  round += 1
  phase(`Fix (round ${round})`)
  impl = await implement(
    `Fix round ${round} of ${maxRounds}. Independent critics found these blocker and major issues. Address each one, or dispute it with a reason, then re-run the gate:\n\n${JSON.stringify(blockers, null, 2)}`,
    `fix r${round}`,
  )
}

phase('Review')
const review = await agent(
  `Change request run directory: ${A.runDir}\n\nWrite review.md for checkpoint 3.\nRun status: ${status}${escalationReason ? ` (${escalationReason})` : ''}\nFix rounds used: ${round} of ${maxRounds}\nCritics run: ${critics.join(', ')}\n\nFinal gate result (JSON):\n${JSON.stringify(gate, null, 2)}\n\nRound history (JSON):\n${JSON.stringify(history, null, 2)}\n\nLast implementer report (JSON):\n${JSON.stringify(impl, null, 2)}\n\nThe orchestrator commits the working tree right after this workflow returns. Do not report uncommitted changes as a risk or a follow-up.`,
  withModel('gate_reviewer', {
    label: 'review',
    agentType: 'software-factory:gate-reviewer',
    schema: {
      type: 'object',
      required: ['reviewPath', 'verdict', 'headline', 'open_items'],
      properties: {
        reviewPath: { type: 'string' },
        verdict: { type: 'string', enum: ['ready', 'escalated'] },
        headline: { type: 'string' },
        open_items: { type: 'integer' },
      },
    },
  }),
)

return {
  status,
  escalationReason,
  fixRounds: round,
  maxFixRounds: maxRounds,
  gatePassed: Boolean(gate && gate.pass),
  gateFailures: gateFailures(gate),
  openBlockers: status === 'escalated' ? blocking(reviews) : [],
  minorFindings: reviews.flatMap((r) => (r.findings || []).filter((f) => f.severity === 'minor' || f.severity === 'nit').map((f) => ({ ...f, critic: r.critic }))),
  review,
}
