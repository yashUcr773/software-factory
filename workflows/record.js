export const meta = {
  name: 'record',
  description: 'Software Factory stage 4: write the change-request document with its code-location map, decision records, business-rule updates and the changes index',
}

const A = typeof args === 'string' ? JSON.parse(args) : (args || {})
if (!A.runDir) throw new Error('record needs args { runDir, models? }')
const models = A.models || {}

phase('Record')
const result = await agent(
  `Change request run directory: ${A.runDir}\n\nThe user approved this change request at checkpoint 3. Record it: the CR document, decision records, business rules, the changes index and the CLAUDE.md section.`,
  {
    label: 'scribe',
    agentType: 'software-factory:scribe',
    ...(models.scribe ? { model: models.scribe } : {}),
    schema: {
      type: 'object',
      required: ['cr_doc', 'adrs', 'business_rules', 'files', 'id_mapping'],
      properties: {
        cr_doc: { type: 'string' },
        adrs: { type: 'array', items: { type: 'string' } },
        business_rules: { type: 'array', items: { type: 'string' }, description: 'BR ids added or changed' },
        files: { type: 'array', items: { type: 'string' } },
        id_mapping: { type: 'string', description: 'Provisional to final id changes, or "none".' },
      },
    },
  },
)

return result
