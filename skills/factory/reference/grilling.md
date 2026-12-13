# Grilling the requirement

The spec is the most expensive thing to get wrong: every later stage builds on it. Your job is to find what the requester hasn't said yet, before any code exists.

## Principles

1. **Ground every question in the code.** Use `map.md`. "Expenses already have a `category_id` (src/models/expense.ts:14). Should export group by it, or list flat?" beats "How should we group things?"
2. **Don't ask what the code or docs answer.** Check `map.md`, `.factory/conventions.md` and the business rules file first.
3. **Challenge, don't transcribe.** Point out contradictions, hidden scope, conflicts with existing business rules, and things that sound simple but aren't. Suggest cutting scope when a smaller version delivers most of the value.
4. **Offer a recommended answer.** Every question gets options with your recommendation first, marked "(Recommended)", and a one-line "why it matters" in each option's description.
5. **Rounds, not interrogations.** At most 4 questions per AskUserQuestion call. Ask the questions that change the design first. Usually 2–4 rounds; a small change may need one.
6. **Write down decisions as you go.** Each answer becomes an AC, a BR, an edge case, or a non-goal.

## Question bank

Pick what applies. Don't ask all of these.

**Goal and users**: who uses this and why; what does success look like; what happens today without it.

**Scope**: the smallest version that is useful; what is explicitly out (non-goals); is this one CR or should it be split.

**Behaviour and data**: inputs and outputs; data shape and where it is stored; defaults; ordering, grouping, pagination; formatting (dates, currency, locale); what gets created, updated or deleted.

**Business rules**: limits, thresholds and validation; who is allowed to do what; calculations and rounding; does it conflict with or change an existing rule in the business rules file.

**Errors and edges**: empty, zero, one, maximum; invalid input; duplicates; concurrent edits; partial failure and retries; time zones and DST; very large data; unicode.

**Compatibility**: existing callers and data; migrations and backfills; API or contract changes; feature flags; rollout and rollback.

**Non-functional**: performance budget; security and privacy (PII, secrets, audit); accessibility; observability (logs, metrics); offline or degraded behaviour.

**UX** (if there is a UI): where it lives; empty, loading and error states; copy; mobile.

## Definition of Ready (stop grilling when all are true)

- Every acceptance criterion is written as Given / When / Then and could fail a test.
- Every business rule is explicit, has a provisional id, and says what happens when it's violated.
- Edge cases from the bank that apply have a decided behaviour (or are explicitly non-goals).
- Non-goals are listed.
- No open question blocks the design. Questions that don't block are listed in the spec with an owner.

## Solution options

After grilling, propose 2–3 genuinely different options (not one real option and two straw men). For each: the approach, what existing code it reuses (cite the map), effort, risk, and trade-offs. Recommend one and say why. If only one sensible option exists, say so and explain what you ruled out.

Then break the chosen option into **tasks**: ordered, each small enough for one implementer pass, each naming the files it touches and the ACs it satisfies.

## Full or lite mode

Recommend **lite** only when all of these hold:

- roughly 3 files or fewer change, and no new module or service;
- no change to a data schema, public API or contract, auth or permissions, or money handling;
- no new business rule, or one simple rule;
- low regression risk according to the map.

Otherwise recommend **full**. Lite keeps strict TDD, the gate, the correctness critic and the docs. It drops the three parallel test designers (one designer covers all categories) and the design and spec-fit critics. Say which criteria drove your recommendation.
