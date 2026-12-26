---
paths:
  # Both spellings: the repo root form, and the form seen when a session is
  # launched from inside frontend/ (a common working directory here).
  - "frontend/src/**/*.{ts,tsx,css}"
  - "frontend/index.html"
  - "src/**/*.{ts,tsx,css}"
  - "index.html"
---

# Frontend blockers: the UI grammar

Every rule here is a blocker. Rule numbers are permanent, because existing tests and the
archived review passes in `docs/history/` cite them. Where two rules overlap, the more specific
one governs. A code comment states its constraint in plain language and does not cite a
rule number. Rules that bind every file are in the root `AGENTS.md`.
React correctness and honest copy are in `frontend.md`, and the review queue's rules are in
`review-queue.md`.
Holds 18, 40–45, 47, 67, 69, 138–139.

## UI grammar

The whole UI uses one control grammar, so each job is done one way. A new variant of any control
below is a blocker.

**18. Reuse the existing shared component, token, or pattern.** This includes tabs, segmented
controls, notices, loading affordances, form-field labels, confirmation dialogs, CSS success and
accent colors, and modal sizing (`dvh` on mobile). Never introduce a parallel one-off
implementation, an undefined CSS variable, a native `confirm()`, or white-on-`--accent` text
that fails WCAG AA.

**40. A number with a unit is always one of two components.** A changeable unit uses
`QuantityInput`. A fixed unit ("days", "people", "seasons", "/ 10", "%", "+ votes") uses
`FixedQuantity`, with the unit as a suffix inside the same box. Both live in
`components/QuantityInput.tsx` and share the `.qty` chrome. Never put a bare
`<input type="number">` beside loose unit text. Never add a new input size. Every text, number,
and select box follows the one control standard in `styles/00-tokens.css`, which sets
`--control-pad` padding, `--border-strong`, `--radius-sm`, the `--bg` fill, and the accent focus
ring. Width is the only thing that may vary.

**41. A choice between two visible options is the shared `Segmented`**
(`components/Segmented.tsx`). A `<select>` is only for open lists (rating sources, fields,
units, servers, log levels). A segmented control that grows past three options may become a
select. A binary choice never hides inside a dropdown. `Switch` stays the one on/off control. A
settings-bearing group renders its sub-controls only while its toggle is on. While the toggle is
off they are hidden, never disabled, matching the gates.

**42. A warning renders beside the control that fixes it.** Policy warnings anchor by `field` to
their rule, through `WARNING_ANCHORS` and `WarnBlock` in `PolicyEditor`. A new warning field
gets an anchor, or you let it fall through to the bottom stack on purpose. An anchor that claims
a field must render it, because the claim is what removes the field from the bottom stack. That
stack catches only what no anchor claims, so it never catches a warning an anchor claimed and
did not render. A `WarnBlock` inside a conditional subtree therefore takes its warning off the
page entirely on any branch where that subtree does not mount. Its anchor names that condition
as its `guard`, so it claims the field only while the condition holds (#145).
`PolicyEditor.warnings.test.tsx` proves both directions. It drives every anchor through the
state its guard requires and through every branch the guard does not name, so a missing guard
fails as loudly as a wrong one (#167).
Action failures render `<Notice tone="error">` (`components/Notice.tsx`) with a plain-language
lead ("The scan didn't start: …"). A hand-written `.notice` is banned, and
`test_every_notice_goes_through_the_one_component_that_announces_it` fails on one. Bare red
`.error` text stays only in the review surfaces and in the simulator's dedicated failure panel.

**43. One save affordance per page.** The Policy editor's sticky `.savebar` is that page's one
save affordance. It names what is dirty, states when each part takes effect, saves everything
with one click, and offers Discard. General settings has its own `.savebar`
(`components/GeneralPanel.tsx`). New savable state joins its page's bar. Never add a second
Save button beside one.

**44. Settings-bearing groups are cards, and plain toggles are rows.** A protection or group
with sub-configuration is a `.rules-card` with its `Switch` in `.card-head`, as the rating floor
and the rewatch keep cards in `PolicyEditor.tsx` are. The season card shares the container. An
on/off with nothing else stays a bare `.rule-row`. Rows of repeated per-item controls align in
one grid with a shared label column, never one boxed well per row.

**45. Help text binds to exactly one control, directly beneath it.** Never write one help
paragraph that covers two controls. Never detach help from the row it explains.

**138. An anchored popover is measured against the viewport before it is drawn.** A popover
placed absolutely at `left: 0` inside its anchor fits only while the anchor sits far enough from
the right edge. On a phone the toolbar wraps until `＋ Filter` sits flush against that edge.
Whatever runs past the edge is unreachable, because the page has no horizontal scroll. Every
anchor-aligned popover takes its offset from `usePopoverShift` (`components/popoverFit.ts`) and
reads it back as `--pop-shift`. It also caps its width, so one long value cannot make it wider
than the screen. Measure on every render, never only once on open, because a list that
refilters as you type changes width while it is open. The shift pulls leftward only and stops at
the near gutter. A popover pushed right of its anchor loses its visual link to the control that
opened it. A popover dragged off the left edge loses the side every label starts on. Two
popovers use another method and are correct as they are. `.user-dropdown` is `right: 0` in a
corner it never leaves. The spare-length menu and the collection picker both clamp their own
`position: fixed` coordinates through the shared `useFixedMenu` hook
(`components/popoverFit.ts`). A new popover left-aligned to an anchor with no fit pass is a
blocker. Fixing one of these popovers and leaving its twin is a blocker too (rule 72).

**139. Text the operator did not choose is given a break opportunity.** A requester handle, a
title, a path, or a host can arrive from a portal, a file system, or someone else's keyboard as
one long unbroken string. On a phone that string paints through the box that holds it. A
scrolling page slides sideways. A clipping container, such as a side panel or a sheet, makes the
tail unreachable, which is rule 138's failure by a different route. An element that renders text
from outside the app carries `overflow-wrap: anywhere`. Wrap the text, never truncate it. Two
handles that differ only in their tail truncate to the same string, and the operator reading
them is deciding whose files to delete. A new surface adds a row to the `SITES` table in
`index-outside-text.test.ts`, which checks every surface listed there. The fix lands on every
surface that renders the same value (rule 72). The Scales card's `.fair-name` and the person
panel's `.scales-head-id h2` are one name in two places.

**67. Values coupled across TSX and CSS derive from one declaration.** A width, gap, or count
that must agree between a component and a stylesheet lives in one custom property that both
read, or both sites carry a cross-reference comment. The `--btns` track (rule 51) is the model,
and the rule covers every such value.

**69. The icon link the app rewrites at runtime is declared last in `index.html`.** Static
fallback icons precede the dynamic one. `test_dynamic_favicon_link_is_declared_last` fails on an
icon link after `#favicon`.

## The queue's action grammar

This rule sets how a queue card shows hover and selection. The Spare/Reap row grammar is in
`.claude/rules/review-queue.md`.

**47. Card hover is the accent, additive on the open card.** A card's hover is the accent edge,
never gray. On hover, the open (`card-selected`) card keeps its accent selection bar and deepens
it. It never trades the bar for the plain hover, which reads as a deselect. Any `:hover` that
can also be `.active` or selected re-asserts the selected treatment at equal or higher
specificity.
