---
paths:
  - "src/reaper/**/*.py"
  - "alembic/**/*.py"
---

# Backend blockers: evidence, identity, policy, and reporting

Every rule here is a blocker. Rule numbers are permanent, because existing tests and the
archived review passes in `docs/history/` cite them. Where two rules overlap, the more specific
one governs. A code comment states its constraint in plain language and does not cite a
rule number. The rules that bind every file are in the root `AGENTS.md`.
The other backend rules are in `backend.md` and `backend-io.md`.
Holds 6, 27–29, 32, 35, 52, 63, 65, 70, 77–78, 90–93, 96, 103–109.

## Evidence, degradation, and the fact layer

**27 / 90. A protection container that cannot be found is an error, never an empty result.**
Before any atomic `DELETE` and reinsert of protection membership, tell a genuine empty apart
from three cases. They are a missing container, a malformed body, and a populated container
that filters down to zero usable items. When members are already stored, each of the three
must raise, so the previous membership survives and the snapshot degrades.

**28. Failure of any evidence source degrades the snapshot.** Every `except` around a source
read in the scan pipeline appends to `pre_scan_degradations` or calls `context.degrade`. A bare
`log.warning` on a source failure is a review-blocker. Watch history is a source. Treat a
success response that carries a null or malformed body as a failure, never as a genuine empty.
- *Sanctioned exception:* a per-item missing size does not degrade the snapshot. Degradation
  is snapshot-global, and a degraded snapshot cannot be planned at all, so one unsizable movie
  would block the operator's entire run. Instead, that item alone is held back from every plan
  (`planner.build_plan`) and refused again at send (`executor._may_send_unmeasured`). The send
  refusal also requires the frozen size to measure the same quantity the live re-read will. The
  operator is told the count and which items. Both refusals yield to the owner's allowance
  (`ProfileSettings.max_unmeasured_per_run`). Above zero, a bounded number of unmeasured items
  are planned, charged to the item caps, and sent with the growth interlock unavailable.
  `size_confirmed` is the counting-side predicate (`_deletable`, `api.runs._planned_candidates`).
  It is not the send refusal. Never collapse the send refusal back to it, because that drops the
  comparable-quantity check. This exception covers the item's own size only. A source that
  fails to respond still degrades.
- *Sanctioned exception:* a log-only `except` is allowed only where the fallback keeps the
  file. The comment beside it names the fallback: the item abstains, a protection widens, or a
  slower complete path runs. A source whose loss can withdraw a protection or add pressure
  always degrades.

**35. New `Facts` fields are populated, or explicitly `Absent` with a comment, in every fact
builder.** Two builders read evidence, `snapshot.build_facts` and
`season_scan.build_season_facts`. A field populated in only one of them silently changes scores
and coverage in the other. Two more sites construct a `Facts`. `facts_codec.facts_from_dict`
thaws only what a builder already wrote. `preview._bare_facts` calls `Facts(**observations)`,
which raises at runtime for a field with no default, and its `# type: ignore` on the unpack
hides that from mypy. Grep for `Facts(` to find every site.

**65 / 91. Silent recovery on operator-configured safety values is forbidden, and a config read
failure is not "nothing configured."** A fallback that replaces saved profile or policy values
surfaces a flag the UI renders, and degrades the scan, following the `ActivePolicy` pattern. A
log line alone is a blocker. On any safety-scoping path, a read error degrades the snapshot.
Only a successful read that finds nothing may fall back to the permissive default. A transient
error must never silently widen what can be reaped. Copy must never call the wider scope the
"safe" fallback, because widening is the condemn direction.

**70. Time-bounded state has exactly one durable realization point, shipped with the feature.**
Realize any stored decision that expires (a timed spare, a deadline, a TTL) with code that
writes the transition. An in-memory filter at read time is not a realization. Every live
consumer converges after the write. A docstring saying "the next scan realizes it" requires
the scan to persist that realization in the same change.

**92. Degradation is detected by a typed flag on the context, never by substring-matching a
free-text reason.** Any `"some-source" in " ".join(reasons)` coupling between producer and
consumer is a blocker. The reason string is operator copy, and it gets reworded. Carry an
explicit boolean (`activity_degraded`).

**93. `Absent` means "we looked and there is genuinely nothing." A source that could not be read
is `Unknown`.** Never route a read failure to `Absent`. `Absent` withdraws the protection
library-wide and prints a why-panel that asserts a check that never ran. `Unknown` blocks the
gate and takes the full keep discount. A genuine `Absent` on a numeric signal routes to
`NOT_APPLICABLE` (evaluated, weight retained, coverage intact), never to the `UNREADABLE`
branch. `SEASON_RANK` and the graded custom path already do this. Degrading the snapshot is
necessary but not sufficient. A comment that claims degradation already prevents this is a
defect to fix.

**104. A value derived two ways in two modules is derived once in a shared helper, and the
helper defines what a record lacking it thaws as.** Dormancy days (`engine/dormancy.py`),
condemn/score/coverage, and any parallel field list (`_OBS_FIELDS`) each have exactly one
derivation. Prefer `dataclasses.fields(...)` over a hand-maintained parallel list. Moving a
derivation to the write side moves the problem to the read side, so state the thaw explicitly.
A key that a stored snapshot predates thaws as `Unknown`, never as `Absent` and never as a
`KeyError`.

**105. A stored policy body that gains a protection-bearing field ships a loader shim in the
same change, and the shim degrades the scan.** When a field moves out of a gate row into the
body, the loader migrates a body written before the move. Key the migration on the raw key
being absent. An explicit `[]` is an operator who cleared it deliberately (rule 1). Never key
it on `schema_version`, which cannot discriminate across a change that did not bump it. Recover
only where something was protecting. Leave a disabled gate alone. The migrated body sets
`ActivePolicy.repaired`, degrades the scan, and opens the editor on it as an unsaved draft.
Without the shim, the protection silently evaluates to "nothing configured."

**107. A field offered in the policy vocabulary is populated by the fact builder for every media
type it is offered on.** A `FieldSpec` with no `media_types=` is offered on both policies. If
the season builder hardcodes it `Absent`, restrict the spec in the same change, on both lanes.
Removal weights sum to a fixed 100, so a condemn rule on an always-`Absent` field permanently
depresses every score in that media type. Warn an operator who holds a stored rule that just
became unofferable. Never drop the rule silently.

## Identity, joins, and keys

**6. Disambiguate cross-system joins by a stable identifier.** Bind on an external id first.
Year plus title is the last tier (`identity.title_year_match`). There a unique title binds
unless the known years conflict, and a duplicate title needs a year that singles out one item.
Refuse to bind on any other ambiguity (return Unknown / ABSTAIN). Never let the last write silently win
in a `dict[title, row]` map.

**29 / 106. Every id the item carries, of every kind and every spelling, goes into every
lookup.** Pass imdb, tmdb, and tvdb together to `membership_index.lookup` or any cross-system
join. Pass both `imdb_id` and `plex_imdb_id` to `membership_index.lookup`, on the movie path
exactly as on the TV path. Never pick one with `item.imdb_id or item.plex_imdb_id`, because the
two can differ. Passing one id where two exist is a fail-open protection bug. When you add a new
id kind to storage, grep for every lookup call site and update each one in the same change.

**52. A bare tmdb id is not a stable key across media kinds.** Movie and TV tmdb ids share one
integer space. Every map, index, or lookup keyed on a tmdb id carries the media kind with the
number, on both the write side and the read side, unless the map holds one media kind only.

**63. Rows are keyed and aggregated by a stable server id, never a display name.** If the schema
lacks an id, add one in the same change. Key a person on an id unique across every source: the
linked id when present, else the per-user id qualified by its portal (`fairness._identity`).
Never key on a value that can be None. This binds membership indexes and path tables as much
as display rows. Any dict whose key can collide is a bug, and a display name can always collide.

**109. An identity tier that can corroborate a bind is computed even when an earlier tier already
bound, as a cross-check only and never as an originator.** Pass the binding ids explicitly
instead of reordering a priority tuple, so a corroborating id kind can add an abstain but never
originate a bind. Never put a `tier1 is None` guard in front of a corroborating tier. That
guard makes the documented contradiction veto structurally undetectable. Treat a multi-hit tier
as silence, never as a contradiction. A hit inside the earlier tier's merged group is
agreement.

## Policy evaluation

**32. Typed condition values validate against the field's type at the boundary, and evaluation
never raises out of a scan.** `Condition.validate_for` refuses a mistyped value at save.
`fields.evaluate` holds the rest: an evaluation error marks that item blocked, and a stored
policy never crashes `score()` or `evaluate_all`.

**108. A text condition value is rejected at the save boundary when it strips to empty, or
when it carries the separator its fact is joined on.** `contains ""` matches every item and
applies the rule's full weight library-wide. `in ""` can never match and reports as a green
"checked, did not fire." Reject `value.strip() == ""` for CONTAINS and IN. Reject an IN target
whose split yields no elements, so a comma-only list cannot pass.

When a stored string will become an element of a joined fact, refuse the separator where the
name is typed as well as on the rule built from it, and say so in the operator's words.
`list_config._clean_name` and `Condition._validate_value_type` hold the detail.

## Reporting, attribution, and stored explanations

**77. Backend reporting surfaces consult effective overrides.** Any service that summarizes
items as removable, reclaimable, or kept (Scales, breakdowns) merges live override
state the same way the review routes do. Otherwise its copy states explicitly that it shows scan
verdicts only.

**78. Attribution honors the request's scope.** When a request carries a season scope, or any
partial scope, per-person figures bind only the scoped subset. Whole-title binding is allowed
only for unscoped requests, or when the copy beside the number states the granularity.

**96. A why-panel extractor never raises a row off the queue, and its fallback resolves toward
keeping.** Guard every `json.loads` and model construction on a stored explanation with
`(ValueError, TypeError)`. The fallback value is the conservative one, never the permissive
one. A match record that is present but unreadable is a BAD match that holds the reap. It is
never treated as absent, which would clear the reap. A genuinely absent record stays
permissive. Show the unreadable state to the operator, and never print a fabricated number in
its place.

**103. A hardcoded list that mirrors the model or schema set carries a drift guard.** The restore
auth-purge list, generated-asset manifests, and server-defined id lists either derive from one
declaration or are covered by a test that fails when the set changes. When the guard flags a
member, classify it in writing as considered-and-kept. Never silence the guard.
