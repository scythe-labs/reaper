---
paths:
  - "src/reaper/**/*.py"
  - "alembic/**/*.py"
---

# Backend blockers: clients, storage, jobs, and schema

Every rule here is a blocker. Rule numbers are permanent, because existing tests and the
archived review passes in `docs/history/` cite them. Where two rules overlap, the more specific
one governs. A code comment states its constraint in plain language and does not cite a
rule number. The rules that bind every file are in the root `AGENTS.md`.
The other backend rules are in `backend.md` and `backend-evidence.md`.
Holds 8–10, 13, 33–34, 55–59, 81–82, 87–89, 94–95, 102, 110, 114–115, 128–129, 131, 148.

## Clients & HTTP

**9 / 110. All external HTTP goes through the shared client's error-mapping and retry layer, and
every client method maps its failures to the client's domain error type.** Never call
`self._client.request` directly. One read that lets a raw transport exception escape defeats
every `except <Domain>Error` in the call chain. A method documented "never fatal" catches
`Exception`, never only one mapped type. Make each `@retry` predicate match the exceptions the
code actually raises. Never convert an exception into a type the retry predicate then fails to
match.

**10. Report the accurate error/status.** Map a name clash to `409`, never `404`. Report the
actual timeout kind, never a hardcoded budget. Honor upstream retry signals instead of dropping
them.

**33. All HTTP lives in `clients/`.** A raw `httpx2` or `requests` usage outside
`src/reaper/clients/` is a blocker unless this rule names it below as a sanctioned exception.
The guard classifies and gates GET-shaped mutating endpoints by path. It never assumes one is
safe by its method. Public unauthenticated GETs go through `clients/public.py`.
- *Sanctioned exception:* `notify/discord.py`'s webhook POST. The webhook URL embeds a
  per-operator secret path that the guard's exact-path allow-list cannot express. The API edge
  validates the URL to Discord's hosts. The client only sends outbound notifications.
- *Sanctioned exception:* `launcher.py`'s loopback self-probe, which uses stdlib urllib against
  this process's own health route before it opens the operator's browser. It asks Reaper
  itself, carries no credentials, and can mutate nothing. The container HEALTHCHECK is the same
  probe.

**34. Every constructed client has an owner that closes it.** A client constructed outside an
exit stack, or without entering one in the same scope, is a leak. Add the close path in the
same diff as the construction. Every branch counts, including early returns and exceptions
raised before the `try`. Construct the client only after the guard that can return early, or
wrap construction through use in one `try/finally` or `AsyncExitStack`. When the caller's own
stack has already entered the client, register the close with `push_async_callback`, never a
second `enter_async_context`.

**56 / 89. Every windowed list read goes through the complete-or-raise paging helper.** Page
through `clients/plex.py`'s `_iter_pages`, or assert `totalSize` completeness. Raw
`server.query(...)` and raw multi-id metadata reads that can silently truncate are banned. Any
unbounded loop gets a page backstop. `plex.SWEEP_MAX_PAGES` raises at the backstop and is the
model. `history_sync.MAX_HISTORY_PAGES` warns and stops instead. Pagination advances and
terminates on the raw page count, never a filtered one. A defensive filter that can shrink a
page raises on an anomaly instead of silently resizing the page. A total-size fallback never
defaults to the page size. A complete-or-raise docstring is a contract. Input that violates it
raises, and the function never returns a partial result. A truncated read of a protection
source silently stops that protection covering most of the library.

**57. Plex removals address the stored spelling, and sections resolve by key.** Group items by
the exact stored tag spelling, casefold-matched as `remove_label` does. Resolve sections with
`sectionByID`. `test_plex_sections_are_never_resolved_by_title` fails on any
`library.section(` call in `src/`. Where only a title is known and it is ambiguous, ask each
same-titled library in turn (`lists.PlexCollection` is the model), never only the first match.

**88. Case-fold both sides of every label, tag, collection, or list-name match, through
`reaper.text.fold`.** When one side of a lookup is lower-cased, lower-case the other too.
Lower-casing the source but not the operator's configured value is a fail-open protection bug.
The protection stops matching and nothing announces it. Every new name-matching path ships a
mixed-case test. `test_repo_hygiene.py` bans spelling `.strip().casefold()` again in `src/`.
This rule covers names only. A path takes a different fold (`identity.to_basename`,
`to_segments`), and so does a token that is not a name.

**114. A sleep, retry budget, or allocation whose size comes from a remote server is clamped**
to both a ceiling and the caller's remaining deadline. `PlexTvClient.wait_for_pin` in
`clients/plextv.py` is the model. `notify/discord.py` clamps to a ceiling only. Any other site
that honors `Retry-After` matches `wait_for_pin`.

## Storage, bounds, and logged secrets

**58. A check-then-write re-reads inside the write transaction.** A state check may run on a
separate read connection only if the write transaction re-reads the state it acts on. DDL or
destructive writes driven by pre-lock reads are a blocker.

**59. Multi-key JSON settings update per key or under a guarded merge.** A read-modify-write of a
whole settings dict across an `await` is a blocker.

**81. A baseline edit, even one reverted within hours, obligates a guarded migration.** Never
edit the baseline. `test_alembic_baseline_is_frozen` fails on any byte change to it. If the
baseline was ever wrong in a merged commit, every additive migration that covers that window
carries the heal migration's reflection guard, so in-window databases upgrade instead of
boot-looping.

**94. Every `WHERE col IN :keys` over a scan-sized set is chunked on `db.KEY_CHUNK`.**
`test_every_scan_sized_in_clause_is_chunked_or_classified` fails on any site with no written
classification, and a new spelling ships with the walk that reads it. A new
`parent_rating_key`-style filter also needs its covering index. Reconcile a `cache.db` index by
name and create the missing one in place, never by bumping the column-shape tuple, which drops
the whole mirror.

**95. Every numeric API bound is validated at the boundary with `ge`/`le`, and every
destructive-path list or string carries `max_length`.** A `min()` cap with no floor lets
`limit=-1` become `LIMIT -1`, which is unbounded.

**131. A bound enforced by a consumer derives from the same declaration the producer honors.**
A backup writer that can exceed the member cap of its own restore produces an artifact that
restore refuses. Where a producer and a consumer must agree on a limit, both read one constant.
A test writes at the limit and reads the result back. This is rule 67 generalized from the
TSX/CSS pair to any producer/consumer bound.

**13. Never log a URL that carries a secret.** Keep a secret in a request body or header
wherever the upstream accepts one. Tautulli, MDBList, and plexapi require the key in the query
string, so trace an outbound call by its path only (`base.trace_call`), never the URL with its
query. `logging.redact_secrets` scrubs a query string that reaches a log anyway. Default to
`verify=True` for TLS. Derive at-rest keys with a salted KDF. An operator-supplied key below
the entropy floor logs a warning (`secrets._warn_if_weak`).

## Jobs, notifications, and side effects

**8. Notifications and side-effecting writes are idempotent across repeated calls.** Key them on
durably persisted state (an announced-set), never on a diff that is never persisted. Gate
announcements so preview or read-only mode cannot send them again.

**55. A job's off switch governs every path that runs the job.** Startup catch-ups, recovery
paths, and other side entrances honor the stored off value, or the off-warning copy names the
exception explicitly. That copy states the real, code-verified consequence of turning the job
off, including degradation that blocks runs, never a guessed softer one.

**82. A persistent sink degrades loudly, once.** Any always-on writer (the log file mirror in
`logbuffer.py`) that can fail after setup carries a one-shot degradation flag, surfaced where
its output is consumed. A bare `suppress(Exception)` around a steady-state write whose output is
documented as an audit trail is a blocker.

**87. A guarded startup replay is mirrored on every runtime replay of the same data.** When
startup wraps a stored-value replay in a tolerant guard (malformed cron, bad zone), every
settings-save or reschedule path that replays the same stored values carries the same guard. A
save of values that boot survives then never returns a 500 with half of them applied.

**102. A task created with `create_task` has a done-callback that logs its exception.** A
fire-and-forget startup or maintenance task must not swallow a raise at GC time.

**128. Cancellation does bounded work.** Never run a network settle-wait, a poll loop, or a
purge inside a `CancelledError` handler or its `finally`. A hard cancel is usually the container
shutting down. Holding shutdown open for tens of seconds can also leave the remote half-tidied.
Make the state durable there, and defer the cosmetic tidy-up to the next run.
`executor._commit_and_finalize`'s `canceled` branch is the model.

**129. State with a TTL has a sweeper, not only lazy expiry on presentation.** Expired auth
sessions that are pruned only when the same token is presented again grow the table forever.
Pair every expiry rule with the job that enforces it. Rule 55 applies, so the sweeper's off
switch governs every path that runs it.

**115. A protection-list slug that changes shape disables its predecessor in the same sync
pass, after the replacing sync lands.** Slugs derived from operator settings (match mode,
instance id) leave orphaned rows that `enabled = 1` keeps protecting forever, so a tightening
the operator saved never takes effect. Either disable every slug the current run did not
produce, or keep the setting out of the slug. Retire a slug only on a successful sync, and only
for a family whose source was reachable. A failed sync's slug holds exactly the membership
that must survive.

## Schema removal

**148. Schema leaves in two releases, never in one, and never by accumulating instead.**
Release M removes the reads, the writes, and the ORM attribute. It also ships whatever revision
the column needs to keep working without Python holding it up. For a `NOT NULL` column with no
server default, that is an `alter_column` that adds one, because the Python-side `default=`
goes away with the attribute and the next `INSERT` omits the column. Release M+1 drops the
column. Only a release in which both images can read the same schema makes the operator's
rollback survivable. A `downgrade()` that recreates the column does not bring its data back.

`docs/DECISIONS.md`'s Migrations section records what "rollback" means here, and why the cost
is measured against the alternative rather than against zero.

The M+1 revision has three obligations. Put every drop for a table inside one
`batch_alter_table` block for that table, because each block is another full copy of the table
(#564). Order the calls `drop_index`, then `drop_constraint`, then `drop_column`. Alembic
reflects an index on a column being dropped and recreates it against a column that is gone.
That mistake is invisible on a fresh database and fatal on a populated one. Assert the
surviving indexes and named constraints in a test, never by eye. A batch recreate silently
drops expression indexes, triggers, and `AUTOINCREMENT`, and Alembic's docs record that unnamed
CHECK constraints do not survive it.

Leave `recreate` at its default. On SQLite the default already recreates the table for a drop.
`recreate="always"` adds nothing here and forces a rebuild on backends that would not need one.

Never accumulate a column or field whose only job is compatibility. When a stored or wire string
becomes a typed reason (`engine/reason.py`), store the key's JSON in the column that held the
sentence, and let `from_wire`'s bare-string path read the older rows. The wire carries one typed
field per fact. A log line derives its English at write time with `refusal.english`. Before you
add a column or field, name the reader that cannot read the typed one. A hypothetical SQL browser
or API client does not count. The English `detail` on an HTTP error body is the one field kept
for API clients (`docs/DECISIONS.md`, Server copy).

A column that holds anything the operator chose is not dead just because no code reads it.
Prove it write-only across `src/`, `tests/`, and `frontend/src/` before release M, and say in
the PR body what you grepped. Rule 143's sweep applies to a column exactly as it does to a set.
