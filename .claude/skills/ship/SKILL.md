---
name: ship
description: Open a Reaper pull request, read its CI, land it on dev, and promote dev to main as a release. Use when opening or landing a PR, when asking whether CI is green or why it is red, and when cutting a release.
---

# Shipping a Reaper change

## Open the pull request

- Rebase onto `origin/dev` and re-run the gates first. A branch that was current when cut can
  still merge into a tree its tests never ran against.
- Write the title as a Conventional Commit (CONTRIBUTING.md). It becomes the squash commit's
  subject and a line in the release notes, and `.github/workflows/pr-validation.yml` checks it.
- Set the `Kind/` and `Priority/` labels with `gh pr create --label "Kind/Bug,Priority/Critical"`,
  or with `gh pr edit <n> --add-label` later. An unknown label fails the whole `gh pr create`
  call, so read the set with `gh label list`.
- The description becomes the squash commit's body. End it at the `Co-Authored-By` trailer.
  Write `Closes #N` only for an issue the PR closes, because GitHub reads "Does not close #N" as
  closing it.
- A draft will not merge. `gh pr ready <n>` clears the draft state, so a `WIP:` title needs no
  stripping.

## Read CI

To ask whether CI is green, run `gh pr checks <n>`, which costs less than reading a log. It
lists one row per job, and `CI gate` is the required check. A fresh PR sits pending for minutes,
and `--watch` blocks until it settles. A `paths` filter that skips a workflow publishes no check
run. An `if:` that skips a job still publishes one, marked `skipped`, and `CI gate` counts it as
a pass. Which jobs run depends on the files changed. For a PR that is its diff. For a push it is
everything since the branch's last green CI run. `ci.yml`'s `changes` job sorts paths into three
lanes, and the first match wins. `manual/*`/`website/*` is site (#589),
`docs/*`/`.claude/*`/`*.md` is prose, and everything else is code. Prose runs `hygiene` alone.
Code runs `check`, `frontend` and `docker`. Site runs `site`, plus `hygiene` and `frontend`,
because the guards that read `manual/` and `website/` live in those two (#783). The manual
publishes from Cloudflare Pages, which reads `dev` directly, so `site` gates nothing.
`codeql.yml` and `weblate-notes.yml` carry their own path lists, and
`tests/test_repo_hygiene.py` pins all three by name.

To read a CI log, start with `gh run view --log-failed`. It prints only the failing steps, and
that is almost always enough. `gh run list --branch <branch>` finds the run,
`gh run view <id> --log` dumps it in full, and `gh run watch <id>` blocks until it finishes.
Confirm the run is for the sha you think it is. Compare `gh run view <id> --json headSha`
against `git rev-parse HEAD`. After a squash-merge or a fresh push, the newest run for a branch
is often for a different commit than the one you hold.

## Land on dev

The repository allows only squash merges. An agent session merges its own pull request. Skip
the merge only for work where the maintainer said not to. Confirm `CI gate` passes in
`gh pr checks <n>`. Answer every review comment, with a fix or a reply. Then run
`gh pr merge --squash <n>`. GitHub deletes the head branch on merge.

A squash-merge lands a sha CI never tested, because GitHub replays the change onto whatever
`dev` is at merge time. After you land several PRs back to back, re-run the gates on the merged
`dev`.

Phases that must stay separate PRs stack. Cut each phase's branch from the previous phase's tip.
After the previous phase squash-merges, run `git rebase --onto origin/dev <old tip>` to move the
next phase onto `dev`.

## Promote dev to main

`main` is release-only. Promote `dev` with a squash-merged pull request from a promotion branch.
The promotion branch carries `main`'s tip without touching the tree. That moves the PR's merge
base to `main` and limits the diff to what landed since the last release.

```
git fetch origin
git checkout -b promote-<version> origin/dev
git merge -s ours origin/main -m "Merge main back so the promotion diffs against the last release"
git push -u origin promote-<version>
gh pr create --base main --head promote-<version> --label "Kind/Release,Priority/High"
```

The `Kind/Release` label keeps this pull request out of the next release's notes, because
`.github/release.yml` excludes that label (#934).

Clean the release notes before the promotion merges. `release.yml` drafts them with
`gh release create --generate-notes`, so the notes are the merged PR titles, sorted into sections
by `Kind/` label in `.github/release.yml`, never by the title's type. Fix a long or vague title
with `gh pr edit <n> --title`, and a label that disagrees with its title with `--add-label` and
`--remove-label`. Preview the notes without creating anything.

```
gh api repos/scythe-labs/reaper/releases/generate-notes -f tag_name=<new tag> \
  -f target_commitish=<sha> -f previous_tag_name=<last tag> -q .body
```

A title edited after merge changes the PR page and future notes. The squash subject already on
`dev` keeps the old wording.

Then run `gh pr merge --squash <n>`. The ours-strategy merge keeps `dev`'s tree bit for bit, and
release.yml verifies that before tagging. It never conflicts, whatever the histories look like.
The release tag keeps the branch's head commit alive. That commit's first parent is `dev`'s line,
so the next release's generated notes cover only the PRs that landed since this one. After the
release publishes, put a short intro written for operators above the generated list.
