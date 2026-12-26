# Opening issues

Every finding this run does not fix goes to the tracker, so the work survives the session. File
confirmed findings as defects and unproven ones as questions. Nothing goes to a reference file.
The tracker is GitHub, reached with `gh`. A finding can also land as an inline PR comment with
`/code-review --comment` where that fits better than an issue.

**First, check that the finding exists on `dev`.** Do this before anything else about the
finding, including severity, the class, and the duplicate check. Establish which tree the
finding lives on.

```
git show origin/dev:<path> | grep -n '<the thing>'
```

**Fix a defect that the diff under review introduced in that diff. Never file it.** The tracker
describes what an operator can hit, and nobody can hit an unlanded branch. Filing it ships a
known-broken change and asks someone else to notice.

**A verdict holds only for the tree it was measured on.** When you refute a candidate, name the
ref you read. The index's third column, `refuted at <sha>`, holds it. Check that the ref is the
one the candidate was raised against. A refutation measured on a different tree does not count.

**When a branch defect needs an issue anyway.** That happens when the fix is deferred, or spans
work someone else holds. The title says `on <branch>`. The body opens with
`on <branch>, not on dev`, the base commit, and the `git show` output that proves the contrast.
Without that opening, a verifier checks the issue against `dev` and closes it, correctly.

**File one issue per fix, never one per finding.** One issue describes one edit. If two findings
would be closed by the same edit, they are one issue.

**A class is what one edit closes, never what shares a subject.** The test applies both ways. One
theme, such as screen-reader support, can hold several classes, for example a card's name, a
live region, focus containment, and a menu's keyboard path. Each needs its own edit, so each is
its own issue. In the other direction, two sites can look unrelated and share one mechanism,
such as a cached value used as the input to a write or a gate. Those two sites are one class.

**Sweep the class before you file, so the issue states the full extent.** Rule 72 binds a fix to
every sibling. This binds the filing the same way, because a defect at one site is a question
about the whole tree. Grep for the other sites before you write the body. The sweep must be
thorough, and it need not be perfect. A later pass may still find a site the sweep missed, and
raising it then is right.

**A class stays one issue only while one commit can close it.** An issue that cites more than
about eight sites rarely gets closed, and an issue nobody closes leaves the problem in place.
Past about eight sites, or across two `Kind/` values or two `Priority/` tiers, file the class as
several closable issues that share one `class:` line. One issue carries one `Kind/` and one
`Priority/`. Folding a `Security`/`High` site into a `Bug`/`Medium` class issue drops it out of
the filter the backlog is triaged from, which is the same as not filing it.

**A new site in a filed class.** If the class issue is open and the new site does not outrank its
`Priority/`, append the site to that issue. If the class issue is closed, file a new one that
carries the same `class:` line and cites the closed one. Nobody reads a closed issue. If the new
site outranks the class, file it as its own issue at its own priority.

**Two cases are not over-splitting, and a sweep must not force them together.** Findings that
share a subject but need different edits are different classes, however similar they read. A
finding that did not exist until an earlier fix shipped could not have been swept for. A later
pass that finds one has not caught a sweep failure.

| Findings | Grouping |
| --- | --- |
| one class, up to ~8 sites, one `Kind/` and one `Priority/`, one verdict | one issue, with each site a checklist row under *Where* |
| one class, but a site outranks the others, or takes a different `Kind/`, or is undemonstrated while they are proven | that site gets its own issue with its own labels, carrying the same `class:` line |
| one class, more than ~8 sites | a tracking issue that lists per-file issues, never one issue that holds every site. Past eight sites nobody closes it |
| siblings under rule 72 (the same defect in sibling functions) | one issue, because the rule requires them fixed together |
| tier 1–2, each a distinct class | one issue each. Each needs its own commit and is worth doing on its own |
| tier 3–4 | grouped by shared root cause, or by shared file and theme. The body lists each as a checklist row |

**When two rows disagree, follow the one that keeps the issue closable.** Never average
`Priority/` down to fit. Splitting a class costs a `class:` line. Burying a `Critical` inside a
cosmetic bundle can cost the operator a file.

**File an unproven candidate too, as a question.** Never put it in a reference file. Never leave
it in `.claude/review-findings/`, which is gitignored scratch that is deleted with the worktree.
The labels carry the difference, so a reader sees it without opening the issue. An issue asserts
that a defect exists. So an issue whose trigger a verifier declined to demonstrate takes
`Status/Need More Info` and no `Reviewed/` label at all.

| Verdict | Third label | The tracker reads it as |
| --- | --- | --- |
| CONFIRMED | `Reviewed/Confirmed` | a defect exists. Fix it |
| PLAUSIBLE, or never verified | `Status/Need More Info` | a trigger nobody has shown. Prove it or kill it |

An unproven body carries one extra section, above the fingerprint line.

```
**What would settle it.** The test to write, the call site to grep, the journey to drive.
```

Write that section for someone who has never seen the finding. That person is the only one who
will read it. "Needs verification" settles nothing and leaves the issue open forever.

A question leaves the unproven state in one command.

- **Proven.** Run `gh issue edit <n> --add-label "Reviewed/Confirmed" --remove-label "Status/Need
  More Info"`. One call does both. Do not re-file. The issue keeps its number, its body, and its
  history. Edit the body too, and name what settled it, such as the test that was written or the
  journey that was driven. Strike the sentence that said nobody had demonstrated it. A body that
  still reads "was not demonstrated" under a `Reviewed/Confirmed` label is a false statement
  about the work. Rule 134's standard applies to the tracker too. Two issues promoted in the
  same second were not both demonstrated.
- **Refuted, or stale because the cited code moved.** Run `gh issue edit <n> --add-label
  "Reviewed/Invalid"`, then `gh issue close <n>`. Then append the reasoning to
  `.claude/skills/reaper-review/references/refuted.md`, naming the issue number. Leave `Status/Need More Info` on the issue as
  the record of how it arrived. The list above filters open issues, so a closed one drops out on
  its own. The `refuted.md` row stops the next pass from re-raising the candidate. A pass reads
  `refuted.md` before it looks at anything, and it never reads closed issues.

**Cap each session at 8 confirmed issues and 4 unproven ones.** The cap counts per session, never
per review run, because most findings arrive while building something else. A cap that binds
only `/reaper-review` misses where most findings come from. The unproven cap is lower because
such an issue asserts less and still costs someone a judgment call to close. Past either cap, put
the remainder into a single tracking issue that lists them all, labeled like the issues it
carries. Nothing is lost, and the tracker does not flood. In the run summary, say how many
findings were rolled up. A cap that hides what it dropped reads as "that was everything."

**The cap merges findings by class, never by coincidence.** Sites of one defect belong in one
issue, up to the site limit above. The cap is no reason to put two unrelated defects in one issue. A
bundle that nobody can close in one commit hides its contents from every filter. So the remainder
goes into a tracking issue that lists the findings, never into a single issue that holds them
all. If the cap is binding, the usual cause is a class filed one site at a time. Merge that class
and the count falls.

**Check for duplicates first.** Run `gh issue list --state all --search "<class-slug>"`. It
searches bodies, so it matches the fingerprint below. Re-running a review must not re-file what
is already open. Each body carries a stable fingerprint to match on.

```
finding: <path>:<symbol> — <short-slug>
class:   <mechanism-slug>
```

Match on those lines, never on the line number, which drifts with every edit above it.
`finding:` identifies this issue. `class:` names the mechanism, and it lets the duplicate check
work across sites. Grep for the class slug first. Reuse an existing class slug verbatim, never a
new synonym.

A site-shaped `finding:` line cannot link two sites of one mechanism. The `class:` line does. For
example, `GeneralPanel.tsx:api-key-row — stale-api-key-set-drops-the-confirm` and
`PlexPanel.tsx:saveVerify — absolute-write-from-cached-value` are one mechanism, a cached value
used as the input to a write or a gate. The two `finding:` lines share no matchable text. A
shared `class: cached-value-drives-a-write` matches where neither `finding:` line can, because a
class that spans several files has no single path to match on.

**A fingerprint that hits an open `Status/Need More Info` issue is the question this run just
answered. Do not skip it as a duplicate.** Upgrade it or close it with the two commands above. Do
not file a fresh issue for a candidate an earlier pass already asked about. That leaves the
question open beside its own answer, and the next pass has to settle it twice.

Create the issue with the reviewed commit pinned, so a reader can detect a finding read against a
stale tree. Label it, so it shows up in the views people read the tracker through. `gh` has no
field for the reviewed sha, so put it in the body beside the fingerprint as a `reviewed:` line.
The duplicate search above can match on that line too.

```
gh issue create --title "<outcome, in plain language>" \
  --body "<body>

finding:  <path>:<symbol> — <short-slug>
class:    <mechanism-slug>
reviewed: $(git rev-parse --short HEAD)" \
  --label "Kind/Bug,Priority/Critical,Reviewed/Confirmed"      # unproven: "…,Status/Need More Info"
```

**Put three labels on every issue you file, one from each axis.** An unlabeled issue is missing
from every "what is critical" and "what is a bug" filter, and the backlog is triaged from those
filters. Only someone already scrolling past it will find it, which is the same as not filing it.
`gh label list` lists the labels that exist. Never invent one. If nothing fits, say so in the run
summary instead of filing the issue bare. A label name with spaces survives the comma split, so
`Status/Need More Info` needs no escaping beyond the quotes already there.

| Axis | Pick |
| --- | --- |
| `Kind/` | `Bug` for a defect. `Enhancement` for a rough edge that works as built. `Security` where the loss is confidentiality, auth, or a secret. `Testing` for a gap in the suite. `Documentation` for a doc-only correction |
| `Priority/` | `Critical` where a file can be lost, or a protection silently stops covering. `High` for a wrong decision the operator can still catch on the panel. `Medium` for a surface that misleads without costing a file. `Low` for something cosmetic |
| the verdict | `Reviewed/Confirmed` where the trigger was demonstrated, `Status/Need More Info` where it was not. Exactly one, never both, and never neither |

**Priority ranks the operator's loss, never the size of the fix.** A protection that quietly
stops protecting is `Critical` even when the patch is three lines, because it breaks the prime
directive. Ranked by effort, a one-line fail-open ends up below a font bug.

**On an unproven issue, rank the loss as if the trigger is real.** `Status/Need More Info`
already carries the doubt. Lowering the priority for it too counts the doubt twice, and a
possible fail-open then lands at `Low` where nobody looks at it again.

The title says what the operator loses, never where the code is wrong. Write *"A play made after
approval no longer rescues the file"*, never *"unreadable history body coerced to empty list."*
Rule 21 governs the title.

**Write the body in plain English too.** The body names files, symbols and rule numbers freely,
which the title may not. Everything around those names is ordinary sentences. Say what the
operator sees and what the code does, in the words you would use out loud. Write "a show card
reads 'titles' where the rest of the panel says 'shows'", never "the `mediaType` select is absent
from three sibling `Reason` calls". Use short sentences, active voice, no em dashes, and one
clause per fact. Rewrite a sentence that needed a second read. Never defend it.

Someone other than the filer usually picks up the issue weeks later. Their first question is
"what actually goes wrong". A body written in the review's shorthand answers that question last,
so the issue gets skipped and re-derived instead of fixed.

**This binds an issue you edit as much as one you file.** When you touch an issue body already in
the tracker for anything else, rewrite it then.

**Keep the body short.** A reader uses it to decide what to do. Use five short sections, in this
order and no others, or six on an unproven issue. If a section needs more than three sentences,
the finding is two issues. Issues #949 and #950 are the model bodies, so read one before filing
and match its register.

```
**What breaks.** One or two sentences: the trigger, and what the operator loses. Say the loss
in the present tense where there is one. Where there is none, for example a redundant interlock
whose partner still catches it, or a shape that costs nothing until someone writes the next one,
say exactly that and file it as a question. "Nothing today" is a statement about reachability and
never a reason to stay quiet: rule 38/117 wants a protection that cannot fire retired, and
`executor.py` trusts neither layer alone.

**Where.** `path/to/file.py:123` in `function_name`. A class covering more than one site lists
them here as `- [ ]` rows, one line each, path and symbol and trigger only. This is the one
section that may run past three sentences, and the only place a site list belongs.

**Why it happens.** Two or three sentences of mechanism. Cite the rule number if one applies.

**Fix.** The cheapest change that removes the loss, concretely. One or two sentences. Proposing
a redesign where a corrected comment or a one-line guard would do is how a `Low` finding becomes
a week nobody starts. This governs what you *propose*, never whether you file or how you rank:
priority still ranks the operator's loss and never the size of the fix.

**What would settle it.** Unproven issues only. The evidence that would prove or kill it.

finding: <path>:<symbol> — <short-slug>
```

On an unproven issue, *What breaks* says what would break if the trigger fires. *Fix* is the
repair that becomes right once it does. Neither section may state as fact what this pass could
not show.

Leave out the verification transcript, quoted diffs, and the reasoning chain. Those live in
`.claude/review-findings/`, and the issue can say "verifier notes in the run artifact" if anyone
needs them.

**File the issues, then show what you filed. Do not ask first.** The `AGENTS.md` golden rule is
the standing authorization. A defect leaves the session fixed or filed, and a round trip for
permission tends to leave it neither. In the run summary, report the list with issue numbers.
Split it into confirmed and unproven, and group it the way you filed it. The operator can then
see a grouping they would have made differently, and change it cheaply. An issue is edited or
closed in one command, and a lost finding is gone.

Two things still gate filing. Put the verdict in the labels on every issue, never only in the
prose. An issue with neither `Reviewed/Confirmed` nor `Status/Need More Info` is a claim nobody
can weigh or filter for. Run the duplicate check before every create. Re-running a review must
not re-file what is already open, and the duplicate check is what keeps the tracker from
flooding.
