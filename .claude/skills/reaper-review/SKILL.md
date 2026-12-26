---
name: reaper-review
description: Review Reaper code for defects, ranked by how close they sit to the deletion path. Use for any code review of this repo — a diff, a lane (safety/seam/backend/frontend), a whole-tree pass before promoting dev to main, or an over-engineering audit.
---

# Reviewing Reaper

**The prime directive sets the rank.** Reaper deletes irreplaceable data from someone else's
server. Rank a defect by how close it sits to a file being removed, never by a generic severity
rubric. A crash in a settings form is an annoyance. A protection that evaluates to "nothing
configured" is the worst outcome this codebase has, and it is usually silent.

## Argument

The argument may name a lane from the table below. A target may follow the lane. A target is a
commit, a branch, or paths. Both parts are optional, and normally you leave the lane out. With
no lane, derive it from the diff (see *Selecting the lane*). With no target, review the working
diff. A lane named in the argument overrides the derivation and runs alone.

Do not use positional `$1` substitution in this skill. It does not reliably resolve to the first
word of a multi-word argument.

With `fix` anywhere in the argument (`/reaper-review fix`, `/reaper-review safety fix`), apply
the findings after you report them. *Applying the fixes* below has the steps.

## Selecting the lane

**Derive the lane. Do not ask.** The changed paths determine the lanes mechanically. Read the
diff first (`git diff --name-only`, or `git diff --name-only origin/dev...HEAD` on a branch) and
match each changed path against this table.

| A changed path matching… | fires |
| --- | --- |
| `src/reaper/engine/{gates,verdict,signals,policy}.py`, `src/reaper/services/{executor,planner,snapshot,season_pruning}.py`, `src/reaper/clients/{base,plex}.py`, `src/reaper/api/runs.py`, `frontend/src/components/{DeletionToggle,ReapConfirm}.tsx`, `frontend/src/useSafety.ts` | `safety` |
| `src/reaper/api/*.py` (any router or `schemas.py`), `frontend/src/api.ts`, or a changed component prop/query key | `seam` |
| anything else under `src/reaper/**`, `alembic/**`, or `frontend/src/**` | `diff` |

**The lanes are additive, and each runs as its own pass.** A change that touches the executor
and adds a route fires `safety`, `seam`, and `diff`, so it gets three passes. Each lane asks a
different question. A reviewer who holds all three at once checks each side and skips the
contract between them, and `seam` exists to check that contract.

Run the lanes concurrently, as separate subagents, never as one widened prompt. Each lane hands
its findings back as text. The session that spawned the lanes makes the one `ReportFindings`
call (see *Output*).

**Name the lanes that fired.** Before you report findings, say in one line which lanes fired and
why, for example `safety (executor.py), seam (api/runs.py, api.ts), 2 lanes`. If the operator
disagrees, they can name a lane in the argument next time. The line makes a wrong derivation
visible.

A diff that touches only docs, tests, or config fires no lane. Say so and stop. Do not invent a
pass.

## The lanes

| Lane | Scope |
| --- | --- |
| `diff` | the changed lines themselves, and what they reach. The baseline pass. It runs for any code change, beside whatever else fired. |
| `safety` | `engine/{gates,verdict,signals,policy}.py`, `services/{executor,planner,snapshot,season_pruning}.py`, both transport guards, the execute route `POST /runs/{run_id}/execute` in `api/runs.py`, and the arming UI. The guards are `clients/base.py`'s `GuardedTransport` and its `GuardedSession` sibling in `clients/plex.py`. Under rule 72, review a fix to one guard against any other. The lane spans both trees on purpose. |
| `seam` | route ↔ `api/schemas.py` ↔ frontend client method ↔ props ↔ query keys, for every surface the change touches. A single-tree pass sees half of a seam defect, such as the confirmation phrase rendered client-side against the one the server recomputes, query-key invalidation after execute, or a route shape the SPA misreads. |
| `backend` | `src/reaper/**`, `alembic/**` |
| `frontend` | `frontend/src/**` |

`backend` and `frontend` are whole-tree passes. They are expensive. Run them before a `dev` →
`main` promotion, never on a normal change.

For the deep pre-promotion pass on the deletion path, run the saved workflow
`Workflow({name: 'reaper-safety-review'})` instead of doing it by hand. It fans out 7 reviewers
over the safety files and verifies only the tier 1–2 candidates, which holds it near 16–19
agents. **Ask before you run that workflow.** It is a large, billable fan-out. A normal change
never needs it.

## Before you look for anything

**Grep `references/refuted.md` for each candidate before you report it. Do not read the
file.** The file indexes candidates that a previous pass raised and an independent verifier
killed. Its key is the same fingerprint an issue carries, `<path>:<symbol> — <slug>`. The check
matters only once you have something to report. So run it then, once per candidate, against the
path and the symbol you are about to name.

```
grep -in 'season_pruning\|plan_series_prune' .claude/skills/reaper-review/references/refuted.md
```

On a hit, read the row, then accept it or beat it. Re-raising a refuted candidate costs a full
verify cycle and returns nothing. On no hit, report. Each row records the commit it was refuted
at. If the cited code has changed since that commit, the refutation is stale and the candidate
is live again. Two sections after the index are not refutations and bind nothing. The file says
which two. A proposed simplification gets the same check against
`references/simplifications-refuted.md`.

**List the open questions before you start.** Run
`gh issue list --label "Status/Need More Info"`. These issues hold candidates that a previous
pass raised and could not prove, so it filed them as questions. Each body has a *What would
settle it* section that names the evidence it wants. If this pass can supply that evidence
cheaply, supply it. Settling one question is worth more than a fresh tier-4 finding, and it
costs one label edit either way. The staleness rule from `refuted.md` applies here too. Each
question is pinned to the commit it was raised at. If its citation changed, re-derive the
question instead of trusting it.

**Do not restate the numbered rules.** `.claude/rules/*.md` holds them. They load automatically
when you read a file they govern. For example, reading `src/reaper/engine/gates.py` loads
`backend.md` before you can edit it. So the rules are already in your context. Never paste them
into a prompt. Never re-derive them. Never close a review with a summary of them. Cite a rule by
number (`violates rule 93`). The numbers are permanent, so a citation stays valid.

## What counts as a finding

Report a defect only when you can state its concrete trigger and what the operator loses. The
trigger is the input or state that produces the wrong output. "This could be fragile" is not a
finding.

Rank by blast radius, in this order.

1. **A protection that cannot fire, or fires and does not protect.** This is the silent class.
   Rules 38/117, 93, 105 and 115 each cover a guard that read as live while it covered nothing.
2. **A path that widens what gets deleted.** Examples are a fail-open on a read error, an empty
   selection that expands to everything, and a cap or count computed over a different set than
   the one acted on.
3. **Loss of the audit trail, or of the operator's ability to intervene.** Examples are a
   journal write that is not durable, and a spare that arrives too late to matter.
4. **Everything else.** This covers correctness, security, performance, and production
   readiness.

Within a lane, order findings by that scale, never by a critical/high/medium label alone.

Also sweep for the following, and rank what you find on the scale above.

- Hacks and workarounds, such as `TODO`, `FIXME`, `temp`, and `workaround`.
- Comments that claim a safeguard. Under rule 7/24 an uncited safety claim is a blocker on its
  own.
- Comments that argue for the code instead of stating what it must do. Under rule 7/24 this is a
  Low finding, and its fix cuts the argument.
- Missing error handling that fails silently.
- Hardcoded values that belong in config.
- Duplication that has already drifted between its copies. Flag a refactor only when a real
  defect lives in the duplication. "This could be tidier" is noise.

## Verify before reporting

Give every candidate an adversarial pass that tries to refute it. Open the cited lines, grep the
real call sites, and check that the trigger can occur. When uncertain, default to refuted.

Correct the line numbers during verification. A stale line reference costs the fixing agent a
search and can lead to a plausible wrong edit.

## Output

Report findings with the `ReportFindings` tool, most severe first. Do not also write them out as
prose. Do not produce a standalone markdown report. The fixing agent reads the structured list
directly, and a document in between costs a full write and a full read for the same content.

**Only the session that holds the conversation can call `ReportFindings`.** A subagent cannot
hold the tool, so naming it in an agent definition's `tools:` grants nothing. A lane hands its
findings to the session that spawned it, as text, one block per finding. Each block carries the
fields `ReportFindings` takes, which are `file`, `line`, `category`, `short_summary`, `summary`,
`failure_scenario`, and `verdict`. That session merges the lanes, orders all findings by blast
radius, and makes one call.

A whole-tree `backend` or `frontend` pass is the one exception to the standalone-report ban. Its
report goes in `docs/history/`, under the freeze banner that directory requires.

Two things go in the working tree instead of the report.

- **Every refuted candidate.** Append it to `references/refuted.md`, with the commit it was
  refuted at. Without that row, the next pass re-raises it.
- **A finding whose class no numbered rule covers.** Extend a rule, write a gate, or append one
  rule, in the order `AGENTS.md` gives. A new rule goes in the scoped file in `.claude/rules/`
  that governs the class, numbered from where `AGENTS.md` says the list continues. Write it in
  the file, in the same change. Do not emit a list of "agent rules". That list duplicates `.claude/rules/` and spends
  numbers that are permanent.

## Applying the fixes

Apply fixes only when the argument said `fix`. Report first, then apply. Never apply silently.

Apply only findings whose verdict is CONFIRMED, and only the fix the finding names. Do not edit
on a PLAUSIBLE finding. Its trigger was never proven, and an edit to the deletion path on that
basis trades a hypothetical bug for a real diff. File it as a question instead, per *Opening
issues*. Say which findings you skipped and why.

Before you hand back, run the gates the change touches. For backend edits, run at minimum
`uv run ruff format .`, `uv run ruff check .`, `uv run mypy src/reaper tests/`, and the test files
that cover what you changed. If a fix breaks a test, the finding was wrong about the mechanism.
Return the corrected variant, or withdraw the finding to `references/refuted.md`.

Commit each fix with the test that pins it, per `AGENTS.md`.

## Opening issues

File each finding this run does not fix. `references/opening-issues.md` holds the rules.

## Do not

- On a `diff` lane, re-review stable code that the diff did not touch.
- Report the same defect in two places because it has two aspects.
- Propose a fix you have not checked against the tests that cover the code. Checked means you
  applied the fix and ran those tests.
