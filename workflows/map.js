export const meta = {
  name: 'map',
  description: 'Software Factory stage 1: map the codebase for a change request from three angles (impact, reuse, tests and risk) and merge them into map.md',
}

const A = typeof args === 'string' ? JSON.parse(args) : (args || {})
if (!A.runDir || !A.request) throw new Error('map needs args { runDir, request, models? }')
const models = A.models || {}
const withModel = (role, opts) => (models[role] ? { ...opts, model: models[role] } : opts)

const angleSchema = {
  type: 'object',
  required: ['angle', 'summary', 'findings', 'questions'],
  properties: {
    angle: { type: 'string' },
    summary: { type: 'string', description: 'Five lines at most.' },
    findings: { type: 'string', description: 'Markdown. Every claim cites path:line or path -> Symbol.' },
    questions: { type: 'array', items: { type: 'string' }, description: 'Questions only the requester can answer.' },
  },
}

const angles = ['impact', 'reuse', 'tests-risk']

phase('Map')
const results = await parallel(
  angles.map((angle) => () =>
    agent(
      `Change request run directory: ${A.runDir}\n\nRequest:\n${A.request}\n\nYour angle: ${angle}\n\nMap the codebase from this angle and return your findings. Do not write files.`,
      withModel('mapper', { label: angle, agentType: 'software-factory:codebase-mapper', schema: angleSchema }),
    ),
  ),
)

phase('Merge')
const merged = await agent(
  `Change request run directory: ${A.runDir}\n\nRequest:\n${A.request}\n\nYour angle: merge\n\nMerge these angle findings into ${A.runDir}/map.md, de-duplicated, keeping every citation. Collect the open questions, removing any the code already answers.\n\nFindings (JSON):\n${JSON.stringify(results.filter(Boolean), null, 2)}`,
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

return { ...merged, anglesCompleted: results.filter(Boolean).length, anglesRequested: angles.length }
