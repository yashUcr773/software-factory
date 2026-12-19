export const meta = {
  name: 'map',
  description: 'Software Factory stage 1: map the codebase for a change request from three angles (impact, reuse, tests and risk) and merge them into map.md',
}

const A = typeof args === 'string' ? JSON.parse(args) : (args || {})
if (!A.runDir || !A.request) throw new Error('map needs args { runDir, request, models? }')
const models = A.models || {}
const withModel = (role, opts) => (models[role] ? { ...opts, model: models[role] } : opts)

// `questions` is listed before `findings` and is optional: mappers tended to fold their questions into the long
// findings markdown and drop the array, which failed the schema on every retry and lost the whole angle.
const angleSchema = {
  type: 'object',
  required: ['angle', 'summary', 'findings'],
  properties: {
    angle: { type: 'string' },
    summary: { type: 'string', description: 'Five lines at most.' },
    questions: {
      type: 'array',
      items: { type: 'string' },
      description: 'Questions only the requester can answer, one per item. Use [] when there are none.',
    },
    findings: { type: 'string', description: 'Markdown. Every claim cites path:line or path -> Symbol.' },
  },
}

const OUTPUT_RULES =
  'Return your result with these fields: angle, summary (five lines at most), questions (an array of strings, ' +
  'one question per item, [] if none; do not put the questions inside findings), and findings (markdown, every ' +
  'claim cited). Keep findings under about 6,000 characters: cite locations instead of quoting code.'

const angles = ['impact', 'reuse', 'tests-risk']

const mapAngle = (angle, retry) =>
  agent(
    `Change request run directory: ${A.runDir}\n\nRequest:\n${A.request}\n\nYour angle: ${angle}\n\n` +
      (retry
        ? 'A previous attempt at this angle returned no valid result. Search narrowly and keep the findings short.\n\n'
        : '') +
      `Map the codebase from this angle and return your findings. Do not write files.\n\n${OUTPUT_RULES}`,
    withModel('mapper', { label: retry ? `${angle} (retry)` : angle, agentType: 'software-factory:codebase-mapper', schema: angleSchema }),
  )

const normalise = (r, angle) =>
  r ? { ...r, angle: r.angle || angle, questions: Array.isArray(r.questions) ? r.questions : [] } : null

phase('Map')
const first = await parallel(angles.map((angle) => () => mapAngle(angle, false)))
const results = first.map((r, i) => normalise(r, angles[i]))

// One retry for any angle that failed, so a single bad run does not silently drop an angle.
for (let i = 0; i < angles.length; i++) {
  if (results[i]) continue
  log(`map: angle ${angles[i]} failed; retrying once`)
  try {
    results[i] = normalise(await mapAngle(angles[i], true), angles[i])
  } catch (e) {
    log(`map: angle ${angles[i]} failed again: ${e && e.message ? e.message : e}`)
  }
}

const completed = results.filter(Boolean)
const anglesMissing = angles.filter((_, i) => !results[i])
if (completed.length === 0) throw new Error('map: every angle failed, even after a retry; nothing to merge')

phase('Merge')
const missingNote = anglesMissing.length
  ? `\n\nThese angles failed and have no findings: ${anglesMissing.join(', ')}. Say so at the top of map.md, and cover their sections from your own quick checks of the code, marked as a first pass.`
  : ''
const merged = await agent(
  `Change request run directory: ${A.runDir}\n\nRequest:\n${A.request}\n\nYour angle: merge\n\nMerge these angle findings into ${A.runDir}/map.md, de-duplicated, keeping every citation. Collect the open questions, removing any the code already answers.${missingNote}\n\nFindings (JSON):\n${JSON.stringify(completed, null, 2)}`,
  {
    label: 'merge',
    agentType: 'software-factory:codebase-mapper',
    model: models.mapper_merge || 'sonnet',
    schema: {
      type: 'object',
      required: ['mapPath', 'summary', 'questions'],
      properties: {
        mapPath: { type: 'string' },
        summary: { type: 'string' },
        questions: { type: 'array', items: { type: 'string' } },
      },
    },
  },
)

return { ...merged, anglesCompleted: completed.length, anglesRequested: angles.length, anglesMissing }
