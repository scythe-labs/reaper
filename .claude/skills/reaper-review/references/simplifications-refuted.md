# Simplifications refuted

The whole-repo over-engineering audit verified each row below at `0f49efdb` (#918). Grep this
file before you propose a simplification. A hit means read the row, then accept it or beat it. If
the cited code changed since `0f49efdb`, re-derive the candidate.

| Candidate | Why it stays |
| --- | --- |
| `scripts/policy_lab_extract.py` and `scripts/baseline_capture.py` argv parsers to argparse | Tests pin near-miss error text and negative-id refusals that argparse cannot give. |
| `scripts/log-instructions-loaded.sh` fallback for a missing python3 | Without it `${detail}` is unbound under `set -u`. |
| `frontend/src/api.ts` `runSteps` and `RunSteps` | A reviewed ship-ahead decision (#645, `docs/history/SIMPLIFICATION_PLAN.md` C7). |
| One shared constructor for the \*arr client construction sites | `test_every_arr_client_is_built_with_the_same_arguments` binds every site. A shared constructor binds only the sites that call it. |
| `engine/identity.py` getattr kind dispatch | Dispatch fails open on a mistyped kind in the deletion-targeting module and loses mypy typing. |
| `db/models.py` `AutonomyGrant` | A placeholder for an open decision. Dropping the class while the table stands fails `alembic check`. |
| `DeletionToggle` focus handling to `useSuccessorFocus` | A different mechanism. |
| Cross-file CSS grouped-selector merges | The per-feature style files exist to avoid that coupling. |
| The `test_override_truth` boot helper, and the `instances.py` codec collapse | Each helper cost more than the duplication. |

Also leave these alone: safety-layer redundancy, literal `t()` switches, count-pinned drift
guards, i18n gate tests, `format_icu`, the `refusal.MESSAGES` divergence, the `as_reason` mixin,
`composeIn`, and lone smoke tests.

An apply phase runs the full suite after its last batch. Per-batch gates can miss a repin, such
as `_VOUCHED_TEST_SURFACES`.
