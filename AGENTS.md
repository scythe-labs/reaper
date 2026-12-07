# Reaper: guide for agent sessions

Reaper is a self-hosted web tool. It finds media nobody watches, explains why each item is
expendable, and removes what the operator approves through Sonarr or Radarr. The backend is
Python 3.13 and FastAPI, the frontend is React 19 and Vite, and both ship in one container.

> **Prime directive.** Reaper deletes irreplaceable data from a server other people depend on.
> Every ambiguity resolves toward keeping the file. When in doubt, fail closed.

Every agent tool reads this file, and `CLAUDE.md` imports it. The conventions in
[`CONTRIBUTING.md`](CONTRIBUTING.md) bind an agent session exactly as they bind a human
contributor. Where the two files cover the same subject, CONTRIBUTING is the copy to correct.

## Where the engineering rules live

Reaper has 148 numbered rules. A violation of any of them blocks the change. The numbers are
permanent, because tests and the archived review passes in `docs/history/` cite them. Never
renumber a rule or reuse a number. A code comment or test docstring states its constraint in
plain language and cites no rule number. `tests/test_repo_hygiene.py` fails on a citation of a
rule that does not exist.

Eleven rules bind every file and live below. The rest live in `.claude/rules/`, and each file's
`paths:` frontmatter names the files it governs. Claude Code loads a rule file when it reads a
matching path. Any other agent reads the governing file before it works in that tree. Where two
rules overlap, the more specific one governs.

| File | Governs | Rules |
| --- | --- | --- |
| `.claude/rules/backend.md` | `src/reaper/**/*.py`, `alembic/**/*.py` — architecture, the deletion path, sweeping siblings | 1–5, 22, 23, 26, 30, 31, 38, 71, 73, 97, 111–113, 116, 117, 124, 127, 140, 142, 143 |
| `.claude/rules/backend-evidence.md` | `src/reaper/**/*.py`, `alembic/**/*.py` — evidence, identity, policy evaluation, reporting | 6, 27–29, 32, 35, 52, 63, 65, 70, 77, 78, 90–93, 96, 103–109 |
| `.claude/rules/backend-io.md` | `src/reaper/**/*.py`, `alembic/**/*.py` — clients, storage, jobs, schema removal | 8–10, 13, 33, 34, 55–59, 81, 82, 87–89, 94, 95, 102, 110, 114, 115, 128, 129, 131, 148 |
| `.claude/rules/auth.md` | `src/reaper/auth/**`, `secrets.py`, `crypto.py`, `logbuffer.py`, `logging.py`, `services/{backup,restore,admin_password,login}.py`, `api/{settings,plex,backup,deps,auth}.py` — credentials, sessions, at-rest key material | 11, 12, 14, 74–76, 83, 84, 98–101, 125, 126, 130 |
| `.claude/rules/frontend.md` | `frontend/src/**/*.{ts,tsx,css}` and `frontend/index.html` — React correctness, honest copy | 17, 19, 20, 36, 39, 53, 54, 60–62, 66, 79, 80, 85, 86, 146 |
| `.claude/rules/frontend-ui-grammar.md` | `frontend/src/**/*.{ts,tsx,css}` and `frontend/index.html` (rule 69 governs it) — UI grammar | 18, 40–45, 47, 67, 69, 138, 139 |
| `.claude/rules/review-queue.md` | `ReviewQueue`, `OverrideControls`, `ShowPanel`, `SeasonList`, `reviewFate`, `styles/24-overrides.css`, `styles/25-select-mode.css` — fate, overrides, the two-level spare, the queue's action grammar | 46, 48–51, 120–123 |
| `.claude/rules/tests.md` | `tests/**/*.py`, `frontend/src/**/*.test.ts{,x}`, `frontend/src/test/**` — test discipline | 37, 118, 119, 132, 133, 135–137, 141, 145, 147 |

This table, each rule file's `Holds` line, and the rule count state one fact in several places.
`test_every_index_of_the_rules_matches_the_rules` names each one that disagrees.

Most candidate rules do not earn a number. First, extend an existing rule that covers the class.
Second, if the violation is greppable, write a gate in `test_repo_hygiene.py` and no rule that
narrates it. Only then append a rule to the governing file, from 149. Split a rule file by topic
before it passes 200 lines. An instruction file (this one, `CLAUDE.md`, `.claude/rules/`, a
`SKILL.md`) states instructions, exceptions and mechanics. A retold incident goes to
`docs/history/` or the tracker.

## Golden rules

- **Nothing identifying in the tree.** This binds code, docs, tests, and commit messages alike.
  Write no real titles, hosts, paths, usernames, or library stats. Record findings from real data
  as ratios and shapes, never as raw counts. `docs/README.md` states the one exception,
  screenshots of the maintainer's own instance, and its limits.
- **American English everywhere**, identifiers and commit messages included. CONTRIBUTING.md's
  Writing section has the exceptions.
- **Treat Reaper as production code.** It will be released. Write for an unknown operator, never
  for one specific server.
- **Never let an unverified claim about Plex or the \*arr apps carry a design.** Find the design
  that stays correct whether or not the claim holds. Say in the plan which claim it retired.
- **Operator copy is read at a glance, never twice.** CONTRIBUTING.md's *Text an operator reads*
  sets its shape and length, and rule 21 sets its vocabulary. Put the explanation in help text
  bound to the control, under the same length limit. Delete cut copy, and never move it into a
  code comment. After you write an operator string, cut it once more.
- **Mock up UI/UX before touching code.** The `reaper-artifact` skill
  (`.claude/skills/reaper-artifact/SKILL.md`) builds the mockup. Edit frontend code only after
  the mockup is approved.
- **Ship additive, non-breaking migrations. Never make a tester rebuild their DB.**
  CONTRIBUTING.md's Database migrations section has the mechanics. Rule 148 is the only way to
  remove schema.
- **A change that alters what the app does updates `docs/STATUS.md` in the same commit.** Edit
  the line that is now wrong, and never append a new line beside it. Its budget is
  120 lines and 100 columns. `docs/README.md` says what goes to `STATUS.md`, `DECISIONS.md` and
  `LEARNINGS.md`.
- **A bug you are not fixing becomes an issue before the session ends. Don't wait to be
  asked.** This covers a defect found while building something else. Filing needs no approval.
  Say what you filed in the summary. `.claude/skills/reaper-review/references/opening-issues.md`
  holds every mechanic, label and cap, and it binds every session. Read it before filing.
- **A defect your own unlanded branch created is fixed on that branch, never filed.** Ask "is
  this on `dev`?" before severity, with `git show origin/dev:<path>`.
- **Spend fix effort on what an operator can reach.** Before you fix an issue, show the realistic
  path to it, such as a click or ordinary data. With no path, say so on the issue and leave the
  fix. Reaper serves one operator, and every account is an admin. Never fix or file a defect that
  needs a second admin account. That scope never relaxes the operator's own safety, such as
  session revocation on a password change, the recovery code, and the arming credential.
- **Commit as you go, and keep the pull request focused. Don't wait to be asked.** One pull
  request tells one story. A fix ships with the test that pins it and the doc line it corrects.
  Unrelated work gets its own branch. The PR description becomes the squash commit, so end it at
  the `Co-Authored-By` trailer and add no session URL.

## Rules that apply everywhere

**7 / 24. A comment states what the code must do or must never do, and never argues for
it.** Cut history, hypotheticals about a change nobody made, and answers to "why not X". Put them
in the pull request or `docs/`. Many existing comments break this rule. Never match their voice
or length, whatever an instruction to match surrounding comments says. CONTRIBUTING.md's Code
comments section has an example. A comment may not claim a safeguard that is not implemented. A
comment that names a safeguard cites the function that implements it. Before merging, verify
that the function exists and is called. If you cannot cite it, correct the comment in the same
commit.

**15. The shipped artifact keeps building in CI.** Install from the committed lockfile with
digest-pinned base images. Never let unpinned `>=` floors resolve fresh at build time. CI runs
`docker build`, so don't build the image locally to satisfy a gate.

**16. Every operator-configurable credential lives in the DB-backed, encrypted, UI-editable
surface and is documented in `.env.example`.** Never strand a setting as env-only and
undocumented while the UI advertises its outcome.

**21. Every operator-facing string is plain language.** This binds frontend strings and backend
`detail`/message strings alike, including notices, tooltips, empty states, and error text. Lead
with the outcome and say what it means for their files. Keep internal vocabulary out of it. That
means no rating keys, no tmdb/imdb/tvdb ids, and no "collision", "guard", "coverage bp" or
abstain-as-jargon. If a normal person wouldn't say it, reword it. Use no em dashes in
operator-facing copy. Never separate two facts with a middot or a dash, because a screen reader
voices or drops it. Use a comma (#177). Arrows ("Policy → Deletion") are fine. A middot that is
only decoration carries `aria-hidden`. The test is whether a reader who never hears the
character still gets the sentence. A string that is plain but long still fails.

**25. Operator copy may only reference features that are wired.** Confirm the route or UI path
exists before writing text that names a mechanism (backtest, cap, interlock). A DB constraint or
schema for an unwired feature is a blocker, never a placeholder.

**64. Removing a surface removes its whole supply chain in the same change.** The supply chain
is the route, schemas, client method, props, query-key invalidations, and comments naming it.
Grep for the query key and the prop name before closing.

**68. Generated assets ship with their generator.** A comment saying an asset is generated names
a committed, runnable script, such as `frontend/scripts/gen-icons.mjs` or
`scripts/policy_lab_extract.py`. A drift test covers every generated artifact. An artifact that
cannot have one says why beside its generator.

**72. A fix lands on every sibling of the thing you fixed, in the same change.** Grep for the
siblings before closing. Then fix each one, or defer it in writing. A "when next touched"
deferral is due in the first commit that touches the sibling, whatever that commit is for. This
rule covers a copied function, such as a paging loop, section resolution, or error mapping.
Rules 127, 140, 142 and 143 define a sibling for an interlock that claims "every", a value you
re-qualified, a discriminator you typed, and a set whose membership you changed. When one of
them applies, check the others too.

**134. A gate is judged by its exit code, never by the output you kept.** A pipeline exits with
its last command's status, so `npm --prefix frontend run build | tail -4` reports `tail`'s
success while `tsc` fails. Run each gate on its own and read the status
(`cmd > /tmp/out 2>&1; echo "exit: $?"`). Pipe only a command whose success you are not
deciding on. `| head` also kills the writer partway, and the command reports that as its own
result. This rule binds every verification in this file.

**144. Generating one copy of an operator-facing claim raises the risk on every copy you did
not generate.** One fact about what the app does is normally stated in several places, such as
a help paragraph, an API description, and the error body that fires when the app enforces it.
Grep the sibling copies of any sentence you are about to generate. Then either generate them
from the same declaration, or point the generated copy's test at them by name, with a failure
message that names the other file. A rounded claim fails toward telling the operator the app is
safer than it is.

## Branches, gates, and the dev box

- `dev` is the default branch. All work lands there through a squash-merged pull request. `main`
  is release-only, so never push to it.
- Cut each branch from the latest `origin/dev`. In a worktree, run
  `git log --oneline origin/dev..HEAD` first. Empty output means the branch is current. Rebase
  and re-run the gates before you open the PR.
- A pull request carries its `Kind/` and `Priority/` labels. `Reviewed/` stays off a PR.
- An agent session squash-merges its own pull request once `CI gate` passes and every review
  comment has an answer. The exception is work where the maintainer said not to. The `ship`
  skill (`.claude/skills/ship/SKILL.md`) holds how to read CI, land a pull request, and promote
  `dev` to `main`.
- CONTRIBUTING.md's Verification gates section lists the gates. Run the full set before a
  commit. Drive a change that is observable in the app end to end with the `verify` skill
  (`.claude/skills/verify/SKILL.md`). Green tests alone do not cover it.
- Local Vitest can hide `act()` warnings that CI prints. Run
  `npm --prefix frontend run test -- <file> --disableConsoleIntercept` to see them.
- Run the app with `scripts/dev-local.sh`, never by hand. The `verify` skill covers ports,
  login, and the rules for `data/`. API calls need the header `X-Reaper-CSRF: 1`.
- Secrets live in a gitignored `.env.local`. Never paste real keys into the transcript or a
  commit.

## Safety model

Two independent layers sit under every mutation, and neither is trusted alone.

1. The executor's `dry_run`, the default, walks every interlock and records what it would send.
   It sends nothing.
2. The transport guard refuses any mutating call unless the host is armed and the intent was
   also journaled first. The guard is a property of the host that a browser cannot reach.

Deletion is armed only from the UI, behind a password. The one route that deletes is
`POST /api/runs/{id}/execute`. It requires both the armed host and the exact content-bound
confirmation phrase, which the server recomputes. The scheduler never deletes. Each of the
executor's interlocks resolves toward keeping the file. They include the manifest re-check, caps
that abort and never truncate, the canary, and the per-item streaming veto and
played-since-approval check.

## Where things are documented

`docs/README.md` says what belongs in which file, and its map is the list to correct.
`docs/STATUS.md` is where to start. Before you change behavior a daggered `STATUS.md` row
describes, read its `docs/DECISIONS.md` section, which records any reversal. Read
`docs/SIGNALS.md` before you touch `engine/signals.py`, `engine/policy.py`, `engine/gates.py` or
`api/review.py`. `docs/history/` is frozen, so never edit an archived file.
