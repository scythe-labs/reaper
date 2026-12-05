@AGENTS.md

## Claude Code

- `.claude/rules/` files load on their own when you read a file their `paths:` match.
- In an interactive session, start the dev servers with `preview_start` (`reaper-api` and
  `reaper-frontend` in `.claude/launch.json`) in place of `scripts/dev-local.sh`.
- Load a skill before its work. `reaper-artifact` comes before any UI change, `verify` drives a
  change end to end, `reaper-review` covers a review and every issue you file, and `ship` covers
  CI, landing, and a release.
- Auto memory holds only what is private to the maintainer or to one machine.
  `docs/README.md`'s *Auto memory is not a substitute* section says where the rest goes.
