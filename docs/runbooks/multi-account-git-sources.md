# Multiple Git accounts and GitHub API hosts

Gittan’s **GitHub source** reads each login’s events (`/users/{login}/events` with a token, `/users/{login}/events/public` without). This runbook explains how to combine **several GitHub identities** in one report and how to point the client at **GitHub Enterprise Server** instead of github.com.

## Several GitHub logins (same API host)

Use a **comma-separated** list:

- **Environment:** `GITHUB_USER=workuser,personaluser` (or `GITHUB_LOGIN` with the same shape).
- **CLI:** `--github-user workuser,personaluser`

Each login is queried separately; overlapping events are **deduplicated** by GitHub’s event id.

**Private repos** need a token per account: GitHub lists private events only to the user they belong to, so one `GITHUB_TOKEN` covers at most the login that owns it and gives public events for the others. Save each account with its own token in hive (Inställningar, GitHub), stored in `~/.gittan/github.json`. Accounts there are read together with `GITHUB_USER`; `--github-user` still limits a run to the logins you name. A fine-grained token needs the account permission *Events: read*, and the repository permission *Pull requests: read* for the texts below; a customer’s organization may also have to approve the token.

## What you wrote on GitHub

Pull request titles and descriptions, comments and reviews say best what the time went to, so each GitHub event carries them in `text` in the JSON report:

- The description counts on the day the pull request was opened. Later events carry the title.
- Code, quotes, check lists, test plans, links and footers are left out, and the text is cut at 600 characters.
- GitHub’s events hold no pull request titles or descriptions, so Gittan reads the pull request list once per repository. Without a token that covers at most 5 repositories. A repository it could not read is named in `collector_status`.
- The text is attached only when the repository itself decides which project the event belongs to. A title that happens to name another customer does not move the text there.
- `text` stays out of the evidence store, which can be synced between devices through git. It is in the report, and in the report cache of `gittan serve` on the same computer. It leaves the computer only if you ask an AI for invoice text and that AI is not local (see [gittan-serve.md](gittan-serve.md)).

```gherkin
Scenario: One customer's words stay with that customer
  Given a pull request in a repository that belongs to Norrsken
  When invoice text is suggested for Kettu
  Then nothing from that pull request is in the prompt
```

**Limits:** GitHub only retains roughly the **300 most recent** events per user, 30 days back; older ranges stay sparse. When a busy account reaches that limit inside the period, the report keeps the events it got and `collector_status` names the day they begin.

## GitHub Enterprise Server (custom hostname)

If the company uses **`https://git.example.com`** (or similar) instead of `github.com`, set the REST root explicitly:

- **`GITHUB_API_BASE_URL`** — e.g. `https://git.example.com/api/v3` (no trailing slash required; Gittan normalizes it).

Use a **personal access token issued on that instance** in `GITHUB_TOKEN`, not a token from github.com.

**SSO / SAML:** If the org requires SSO authorization for tokens, authorize the PAT in the GitHub (Enterprise) UI the same way you would for github.com SaaS.

## Quick manual UX checks

1. **github.com + multiple users**
 - Set `GITHUB_USER=workuser,personaluser` and run `gittan doctor --github-source auto`.
 - Expected: doctor row says enabled for multiple users (compact list/count), with token status.
2. **Enterprise host sanity warning**
 - Set `GITHUB_API_BASE_URL=https://git.example.com` (without `/api/v3`) and run doctor.
 - Expected: doctor row includes a warning hint that enterprise hosts usually need `/api/v3`.
3. **Enterprise host configured**
 - Set `GITHUB_API_BASE_URL=https://git.example.com/api/v3` and rerun doctor/report.
 - Expected: doctor shows custom API host and no format warning.

## When the Git host is not GitHub at all

GitLab, Azure DevOps, Gitea, etc. are **not** covered by the GitHub collector. Activity there often still appears via **Chrome** (web UI), **IDE logs** (local clones), and **TIMELOG** entries. Use `match_terms` / triage domain mapping in `timelog_projects.json` to classify that traffic.

See [gitlab-self-hosted-future.md](gitlab-self-hosted-future.md) for a planned direction on non-GitHub APIs.

## Related

- [sources-and-flags.md](../sources/sources-and-flags.md) — how sources merge into one timeline.
- [manual-test-matrix-0-2-x.md](manual-test-matrix-0-2-x.md) — GitHub manual checks.
