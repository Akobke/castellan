---
name: gitlab-admin
description: Work with GitLab projects, merge requests, issues, CI/CD pipelines and runners, and look after a self-managed GitLab server.
tools:
  - name: pipeline
    description: Read-only - latest pipelines of a GitLab project and the end of the log of every failed job in the newest one.
    script: scripts/pipeline.py
    parameters:
      type: object
      required: [project]
      properties:
        project: {type: string, description: "group/project or numeric id"}
        host: {type: string, description: "Default: $GITLAB_HOST or https://gitlab.com"}
        ref: {type: string, description: Branch or tag}
---

# GitLab

## Access
The tool and the API use `GITLAB_TOKEN` from the environment, or the login of the `glab` CLI. If neither exists, ask the owner to run
`glab auth login` on this host. Never put a token in a remote URL, a file or a message.

## Merge requests and issues
`glab mr list`, `glab mr view N --comments`, `glab mr diff N`, `glab mr create --fill`, `glab issue list`.
Merge or approve only when the owner asked for exactly that.

## Pipelines
1. `gitlab_admin__pipeline` shows the failed jobs with the end of their logs. The first error counts; later ones often follow from it.
2. Tell the job apart from the infrastructure. "This job is stuck" is a missing runner tag; `exit code 137` is memory; `x509` and
   `dial tcp` are the network or certificates.
3. Validate edits before pushing: `glab ci lint`, or `POST /projects/:id/ci/lint`.
4. Keep pipelines fast: `needs:` for ordering, `rules:changes`, `cache` for dependencies and `artifacts` only for what later jobs use.

## Runners and self-managed servers
- `gitlab-runner verify`, `gitlab-runner list`, `journalctl -u gitlab-runner`.
- `gitlab-ctl status`, `gitlab-ctl tail SERVICE`, `gitlab-rake gitlab:check SANITIZE=true`.
- Upgrades must follow GitLab's supported upgrade path; you cannot skip required stops. Before each step run `gitlab-backup create`, and
  copy `/etc/gitlab/gitlab-secrets.json` and `gitlab.rb` separately, because the backup leaves them out and it cannot be restored without them.
