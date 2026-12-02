# FleetWatch

The full build spec is in `SPEC.md`. Follow it exactly. Don't add features it doesn't list.
Record every unspecified choice under **Decisions** in `README.md`.

## Rules (full text in SPEC.md section 2)

- **Fix root causes, never patch symptoms.** Every bug goes through pstack's Bug fix playbook:
  reproduce on the real surface, narrow to one root cause, fix where the system first went wrong,
  commit the failing test first, re-run everything.
- **Banned, because they hide bugs:** swallowing errors (`except Exception: pass`,
  catch-and-default, clamping bad state); `sleep`/retries/longer timeouts to mask a race;
  `pytest.skip`/`xfail`, loosened assertions, tests edited to expect the bug; special-casing test
  inputs or hard-coding demo values; `# type: ignore`, `# noqa`; monkeypatching production code.
- Retries and error handling exist **only** where SPEC.md designs them (agent network loop, result
  posting, deploy health checks, notifications), and catch **specific** exceptions, never bare ones.
- After 3 failed attempts on one bug, stop and report. If the real fix needs a design change
  outside the spec, stop and explain.
- **Comments ≤10% of lines per Python file.** Only a non-obvious *why* forced by something outside
  our code. No `TODO`/`FIXME`/`HACK`/`XXX`, no "workaround"/"temporary"/"for now", no
  commented-out code. Human explanation belongs in `docs/HOW_IT_WORKS.md`.
- **Milestone quality gate (SPEC.md 2.3):** `pytest -q`; prove it on the real surface;
  `no-comments` on the diff; `interrogate` at M3 and M5 only; check the comment budget; commit
  `type(scope): subject`.
- **$0 total.** No paid service or extra sign-in. Only a Discord webhook and public Docker Hub images.
- Dev machine is a **Mac**; servers are **AWS EC2 Ubuntu 24.04** only. At most 1,400 lines of Python excluding tests, plain functions, no clever abstractions.

## pstack

`<pstack>` is `~/.claude/plugins/cache/cursor-plugins/pstack/0.15.50`. Read
`<pstack>/docs/harness/claude-code.md` once per session for its name mappings. Run a pstack skill by
reading `<pstack>/skills/<name>/SKILL.md` and following it; the `Skill` tool refuses most of them.

Milestones use **poteto-mode** Feature playbook; bugs use its Bug fix playbook plus
**principle-fix-root-causes** and **tdd**; tests use **principle-test-behavior-not-implementation**;
done means **principle-prove-it-works**; **no-comments** before review; **interrogate** at M3 and M5;
**benchmark-checklist** for any measured number; **technical-writing** for docs. Use no other pstack
skill unless a playbook routes to it. Unavailable here, skip with a one-line note: `/deslop`,
`control-ui`, `control-cli`, Bugbot, Automations. No PRs or worktrees: commit straight to `main`.
