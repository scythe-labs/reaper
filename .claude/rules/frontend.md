---
paths:
  # Both spellings: the repo root form, and the form seen when a session is
  # launched from inside frontend/ (a common working directory here).
  - "frontend/src/**/*.{ts,tsx,css}"
  - "frontend/index.html"
  - "src/**/*.{ts,tsx,css}"
  - "index.html"
---

# Frontend blockers: React correctness and honest copy

Every rule here is a blocker. Rule numbers are permanent, because existing tests and the
archived review passes in `docs/history/` cite them. Where two rules overlap, the more specific
one governs. A code comment states its constraint in plain language and does not cite a
rule number. Rules that bind every file are in the root `AGENTS.md`.
The UI grammar is in `frontend-ui-grammar.md`, the backend rules are in `backend.md`, and the
review queue's rules are in `review-queue.md`.
Holds 17, 19–20, 36, 39, 53–54, 60–62, 66, 79–80, 85–86, 146.

## React correctness

**17 / 36. Gating and always-on UI handles both `isPending` and `error` explicitly.** Render an
explicit unknown or error fallback for safety indicators and setup gates. A component whose
contract is "always visible" never returns `null` on a missing or failed query. Every async
onClick is a mutation with a rendered error state.

**19. Stable keys, stable effect dependencies.** A list key comes from a stable server id,
never a display name (rule 63). Use `useRef` for a mutable flag that lives across renders, and
reset state with `useEffect` when a prop changes identity. `src/test/setup.ts` fails a run on
duplicate sibling keys, and eslint `react-hooks/exhaustive-deps` covers effect dependencies.

**20. Independent bulk operations use `Promise.allSettled`, never `Promise.all`.** After the
batch settles, reconcile UI state even when part of it failed. Invalidate the queries, and clear
or retain the selection.

**39. Drafts and dirty checks compare canonical forms.** Never compare serialized state with raw
`JSON.stringify` across the frontend/backend boundary. After a save, re-seed from the server
response.

**60. Interactive children of a keyboard-handling row stop Enter/Space propagation.** A control
nested in a row or card that has its own Enter/Space handler either stops propagation, or the
container checks `e.target === e.currentTarget`. Adding a control to such a row without one of
these is a blocker. Prefer a design with no such row. A `role="button"` container whose key handler
has no such guard cancels every button inside it (#169). A queue card is a plain element with a real control on
its title (`components/CardOpen.tsx`). That control needs no guard, because nothing above it can
cancel it. This rule is for a row that must own a key. It is never permission to build one.

**79. A cache-invalidation helper that claims completeness is grep-verified against every query
key.** A detail panel keyed on a row id is closed or re-resolved when its snapshot is replaced.
Invalidation alone fails there, because the key itself points at superseded data.

**80. Every close affordance runs the modal's close guard.** Browser Back, gestures, and any new
dismissal path honor the same `canClose` that the scrim, Escape, and ✕ honor. A back-layer close
that bypasses a declared guard is a blocker.

**146. A dirty or blocked signal that a component reports upward is two claims, and both are
checked in every state the component can render.** A component lifts "this panel is holding
something" into a parent so the parent can guard on it. That report asserts two facts. There is
something to lose, and the operator can still reach it. The two facts are computed in different
places. Re-read every early return as a state in which the report still fires. State what the
parent is told while the component renders "loading", while it renders its failure branch, and
after it unmounts. Sometimes the reported set and the acting surface differ by design, for
example when a bar must not name a control the operator cannot reach. Then compute them
separately and state why where you compute them. Never derive one from the other and leave a
comment that claims they cannot disagree. A guard whose signal outlives the surface that
satisfies it does not guard. Its only exit is the destructive button.

## Honesty of what the UI asserts

**53. A rendered limit checks its enable switch.** Any UI string, summary clause, or simulator
note that states a cap, budget, or bound branches on the setting that enables enforcement.
Showing the stored figure while the switch is off is a blocker.

**54. A preset that promises enforcement stages the enabling switch too.** Applying a preset
(`components/policyPresets.ts`) sets every switch its help text implies, along with the values
behind each switch.

**61. Prose about a removal consults the effective decision, never the scan verdict alone.** Any
note, chip, or sentence that asserts an item "will be removed" or "will be kept" branches on
`override_effective`. That includes held reaps and opposing season-level decisions. Rule 49 is
the same obligation for color, and rule 77 is the same obligation for backend aggregation.

**62. Every number on the Reap page derives from the planner's exact set.** The headline, the
ledger, and the per-line counts consult the same branches the planner does. That includes the
unknown-size allowance through `useHoldsBackUnmeasured()`. Every stored override state, held
reaps included, appears in the ledger or is explicitly summarized.

**66. Server-defined lists render from the server response.** A hardcoded frontend copy of a
backend id list (jobs, phases, states) is a blocker when the server already returns the list.
Fallback copy handles unknown ids only. A map from those ids to operator copy is the same
mirror, and rule 103's drift guard binds it. Rule 103 lives in `.claude/rules/backend.md`, which
never loads for the file that carries the copy, so the obligation is stated here too. Derive the
map's keys from one declaration, or make a test fail when the set changes. `gateMeta` is the
worked case. `policyMeta.ts` types it off a `GateId` union, and `test_api_type_mirror.py` pins
that union against the enum. `jobMeta` (`JobsPanel.tsx`) is guarded by `test_repo_hygiene.py`,
and `REPAIR_NOTICES` (`PolicyEditor.tsx`) by `test_policy_repairs.py`. Do not count on the
fallback here. The fallback is what makes a missing member silent (#551). `signalMeta`,
`RAMP_SPECS` (`signalRamp.ts`) and `BUILTIN_SIGNAL_IDS` have the same shape and have no guard
yet. `phaseLabel` (`ScanBar.tsx`) mirrors the phase list in `src/reaper/api/scan.py` and has no
guard either.

**85. Success copy fires on settled state.** A toast, timestamp, or "done" indicator is set only
after the operation it describes has completed (refetch settled, final chunk streamed). It is
never set when the operation is issued.

**86. Copy describing a clock, zone, or schedule renders the effective stored setting.** That is
the setting that governs it, never a static guess about the deployment.
