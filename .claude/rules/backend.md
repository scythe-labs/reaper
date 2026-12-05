---
paths:
  - "src/reaper/**/*.py"
  - "alembic/**/*.py"
---

# Backend blockers: architecture and the deletion path

Every rule here is a blocker. Rule numbers are permanent, because existing tests and the
archived review passes in `docs/history/` cite them. Where two rules overlap, the more specific
one governs. A code comment states its constraint in plain language and does not cite a
rule number. The rules that bind every file are in the root `AGENTS.md`.
The other backend rules are in `backend-evidence.md` and `backend-io.md`. The SPA's rules are
in `frontend.md`.
Holds 1–5, 22–23, 26, 30–31, 38, 71, 73, 97, 111–113, 116–117, 124, 127, 140, 142–143.

## Architecture

- `src/reaper/clients/` is the only place HTTP lives. The one sanctioned exception is
  `notify/discord.py`'s webhook POST (see rule 33). `GuardedTransport`, and its `GuardedSession`
  twin for plexapi, refuses any mutating request unless deletion is armed on the host and the
  executor also declared the intent to the journal first.
- `src/reaper/engine/` holds `gates` (hard, fail-closed protections), `signals` (soft weighted
  pressure), `verdict.decide_verdict` (the one condemn/abstain/protect decision), and the "why"
  record. `score()` is unsigned pressure over a fixed denominator, so missing or keep-arguing
  evidence can only lower the score. Keep it unsigned. A signed score off a neutral baseline
  inverts under failure, as the "Why unsigned" note atop `signals.py` explains.
- `src/reaper/services/` holds `snapshot` (gather → freeze → hash → score), `planner` (build the
  journaled plan), `executor` (the real send and its interlocks), plus grace, leaving_soon,
  scan_runner, and whitelist.
- `src/reaper/api/` holds the FastAPI routers. `frontend/src/` holds the React SPA.
- A scan is a snapshot. It freezes and hashes all evidence before scoring, so a transient timeout
  can never flip an item's fate during the scan.

## The safety / deletion path

**1. Omitted field ≠ explicit empty collection.** On any destructive or filtering path, treat
`None` and `[]` differently. An empty selection fails closed. It never expands to
"everything."

**2. Never fail open.** When a whitelist or keep-list sync, a protection source, or an optional
dependency (Plex) fails, degrade the snapshot to un-executable. Never proceed on empty or
unverifiable protection data. There is one exception. A failed whitelist refresh may use the
stored membership from a recent successful sync, within `snapshot.WHITELIST_STALE_AFTER` (48h),
because the stored copy still protects everything on it. Past that bound, or with no record of
a successful sync, degrade.

**3 / 22. One decision function.** The condemn/abstain/protect decision lives only in
`engine/verdict.decide_verdict`. Five callers import it: `snapshot`, `simulate`, `condemned`,
`policy_warnings.inspect`, and the threshold curve (`api/policy.threshold_curve_rows`). The
"nothing will be flagged for removal" warning in `policy_warnings.inspect` depends on the
decision staying monotone in score and coverage. The threshold curve depends on it staying
monotone in score. Never write `score >= threshold` or `coverage_bp >= floor` inline outside
it. Never reimplement scoring, coverage, rounding, or floors anywhere they can drift.

**4 / 71. Reset time-window clocks on re-entry, and clear them when an item leaves the set.**
Never let a stale first-flagged timestamp skip a safety window. When an override that kept an
item off the reap list is removed, delete the FirstFlagged row before
`record_first_flagged_bulk` runs, unconditionally. Never trust `last_seen_condemned_at`
continuity across a period when the item was invisible to the operator.

**5 / 30. Rank, cap, and count over the exact set acted on.** Filter first (content-bearing
seasons, non-spared deletable items, fetched-vs-all groups), then rank or count. Never expand
caps or counts over items that a later step filters out. Any number shown beside a destructive
button derives from the same set the server acts on.

**23. Every re-decision surface handles every stored verdict state.** When you add or consume a
Candidate verdict, enumerate every state at every consumer. The states are protect,
abstain-blocked, abstain-by-coverage, abstain-by-score, condemn, overrides, and expired. Add the
blocked and override cases to `tests/test_simulate_permutations.py` in the same change.

**26. Journal and state-transition writes on the deletion path are durably committed at each
step.** Never rely on `flush()` inside a run-long transaction for anything described as an
audit record. Make every state-transition guard an atomic `UPDATE … WHERE state = :expected`.

**31. Derived condemn-lane values round toward keeping.** When you reduce precision on any
field that can add deletion pressure (dates from years, sizes, ages), choose the bound that
produces less pressure.

**38 / 117. A gate or option the operator can enable must be able to fire.** If every fact
builder sets its input `Absent`, either wire the input or retire the gate. To retire a gate,
remove it from `GATE_TYPES` and add it to `PolicyBody.RETIRED_GATES`, which drops it from a
stored policy on load. A gate that was a live protection gets a load shim instead (rule 105).
Keep its `GateId` so stored explanations still decode. `build_gates` still refuses an unknown
id. `test_every_unbuildable_gate_id_is_declared_retired` fails on a gate retired neither way.
Delete dead safety-adjacent code. A method "for when the interlock lands" ships with its
interlock and its tests, or does not exist.

**73. A password-gated destructive confirm is content-bound.** The confirm request carries a
server-verified token derived from the exact content the operator reviewed. The server
recomputes the token, or stores it at stage time. The action refuses if the content changed
since review. The execute route's phrase is the model. Any new stage-review-confirm flow
(restore, import, bulk apply) carries the same binding.

**97. Anything counting what was deleted counts the file's removal, not the bookkeeping after
it.** A live re-resolve that returns no files goes to `_mark_skipped`, recorded under
`error.reap.step.season_files_vanished`. It never counts the approved size as deleted, and it
never overwrites an already-VERIFIED step. A step whose file is confirmed gone but whose
follow-up (exclusion, refresh) failed stays FAILED, because VERIFIED would make the journal
claim a verification that failed. That step still charges the rolling caps through the
durable `file_removed_at` column.

**111. The executor's send loop and `execute()` each carry a catch-all that records terminal
state.** An unmapped exception after a file is already deleted must not leave the step `SENT`,
the run `EXECUTING`, and the report `None`, with nothing able to reconcile them. An unexpected
per-item exception goes through `_fail`. An unexpected run-level exception records `ABORTED` and
returns the report. It never re-raises into a caller that does not persist the report.

**112. The executor re-reads the operator's spare decisions before every item.** A decision map
loaded once at run start ignores a Spare clicked during a multi-minute reap, and the file is
deleted. Refresh only the per-item spare and effective-set checks. Intersect them with the
frozen run-start set, so the refresh can only remove items and never adds one the operator did
not approve. Cap math stays on the run-start set (rule 5/30). Route the refresh through the
production `condemned.effective_verdict`, never through a second membership copy.

**113. A run's approval is bound to the policy it was planned under.** Record `run.policy_hash`
and enforce it at execute time. The refusal's operator copy tells the operator to re-scan,
because a policy edit does not trigger a scan on its own. Execute refuses a plan built after the
edit as well as one built before it. Never leave a hash recorded and unread.

**124. A protection derived from viewing position anchors on the most recent play as well as
the highest ordinal, never on the ordinal alone.** Anchoring the mid-binge guard on the highest
season number alone gives a re-watcher or an out-of-order viewer no protection at all.
Anchoring on the latest play alone drops the hold on the newest season when a viewer dips back
into an old one. Each viewer anchors on the season of their latest play and on the highest
season they played (`season_pruning.sequential_protections`). A position derived by arithmetic
can also land outside the set that exists. It then protects nothing while it reads as a live
guard. Before you treat the next season as cover, check that it exists on disk. Specials are an
anchor only when `keep_specials` is off, and a specials anchor holds the specials alone, never
season 1.

**116. A degraded snapshot's side effects are gated with its plan.** An un-plannable snapshot is
also un-announced. Grace clocks, the Leaving Soon shelf, and Discord all read the condemned set.
None of them may act on evidence the scan declared untrustworthy.

## Sweeping the siblings (rule 72's four backend instances)

The four rules below are one obligation, rule 72's. Grep the siblings, then fix each one or
defer it in writing. The rules differ only in what counts as a sibling. When one applies, check
the other three, because a change rarely creates only one kind of sibling.

**127. An interlock whose docstring says it covers every path is invoked on every path.** When a
docstring says "every", grep for each route into that interlock. In the same change, either
wire the missing routes or narrow the claim. Rule 117 is the same failure for a gate that
cannot fire, and rule 7/24 covers the claim itself.

**140. Sweep every reader of a value you re-qualified, not only the reader that motivated the
change.** When a new fact bounds another fact's validity (a history reach, a coverage span, an
as-of instant), grep every `read=` and `facts.<field>` site for the bounded fact. That covers
built-in gates, signals, graded keeps, the operator-authored rule registry (`engine/fields.py`),
and the season roll-up. Make each site consult the bound, or record in writing why it need not.
Sweep the value, never only the field name. A reader that holds the re-qualified number in a
local variable is invisible to a grep for the field it came from. A bound that only one reader
honors holds in one lane and silently fails in the next, which looks the same as the bug the
bound was added to fix. `Facts.history_reach_days` is the case.

**142. Replacing an inferred discriminator with a typed one is not done until every consumer
that made the same inference reads the type.** Where a consumer sits across a serialization
boundary, shipping the field there is part of the fix, never a follow-up. A wording check, a
substring check, or a prefix check (rule 92's shape) is usually copied, because the producer's
sentence is the only thing every reader can see. Grep the retired check's exact spelling across
both trees. For each surviving site, either carry the field to it (`api/schemas.py` → `api.ts`
→ the component, rule 64's supply chain) or defer it in writing and name that supply chain, so
the deferral is actionable. Carry the three-state where old records lack the key. A `bool` with
a `False` default silently asserts one shape about every legacy row, and `bool | None` lets it
assert neither. `GateResult.defers_to_owner` is the case.

**143. Sweep every consumer that iterates a set whose membership you changed.** Moving items
from `prunable` to `protected` is the keep direction and looks strictly safer in the diff. It
can still remove a protection when a second protection is defined over the set you drained.
`_detect_conflicts` iterates `prunable`, so when every season is held, the keep-rule conflict
stops being raised. Before closing,
grep every iteration of the set (`for … in plan.prunable`, and every comprehension and
membership test over it), and ask what stops firing when the set is empty.

A corollary covers how a hold is encoded. A hold that stands for "we could not answer this" is
`blocked`, never a bare PROTECT. Rule 93's Known/Absent/Unknown distinction applies to gate
results exactly as it does to facts. Conflating them tells the operator a check passed when it
never ran. `engine/verdict.py` records what a block does and does not hold today. Read it
there, and never infer it from the encoding.
