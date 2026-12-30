---
name: software-development
description: Understand, change, test, debug and review code in a Git repository, from first look to a clean commit or pull request.
tools:
  - name: survey
    description: Read-only first look at a repository - Git state, languages, how to build and test it, contributor instructions, CI files and recent history.
    script: scripts/survey.sh
    parameters: {type: object, required: [path], properties: {path: {type: string, description: Repository folder}}}
---

# Software development

1. **Orient.** Run `software_development__survey`. Read the README and any AGENTS.md, CLAUDE.md or CONTRIBUTING file; their rules win over these.
2. **Baseline.** Run the tests before you change anything, so you know which failures are yours.
3. **Isolate.** If the tree has uncommitted work that is not yours, leave it alone: `git worktree add ../work -b BRANCH`.
4. **Reproduce** a bug with a failing test or command before you fix it. Find the cause; do not guard the symptom.
5. **Change** the least that solves it. Match the surrounding style. Look for an existing helper before you add one, and find every caller
   of anything whose behaviour changes.
6. **Prove it.** Run the affected tests, the linter and type checker the project uses, then the program itself. Paste real output in the report.
7. **Commit** one logical change at a time with a message that says why. Never commit secrets, generated files or unrelated edits.
   Push, open a pull request or force-push only if the objective says so.

## When stuck
- `git log -S 'text' -- path` finds when something changed; `git bisect run ./check.sh` finds which commit broke it.
- Read the first error, not the last. Check versions of the runtime and lock files before you blame the code.
- After two failed fixes, stop and write down what you know. The assumption you have not checked is usually the wrong one.
