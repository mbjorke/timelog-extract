# Runbook: count work in Lovable

`gittan lovable connect` opens Lovable in the browser, signs in to your own
account and reads the last 90 days. After that every report asks Lovable for
what is new, at most every ten minutes.

| Command | What it does |
| --- | --- |
| `gittan lovable connect` | Sign in and read. |
| `gittan lovable projects` | List your projects and which of them count. |
| `gittan lovable include "Name"` | Count a project someone else owns. |
| `gittan lovable exclude "Name"` | Stop counting a project. |
| `gittan lovable sync --days 365` | Read further back now. |
| `gittan lovable disconnect` | Forget the sign-in. Hours already read stay. |

## Why the account and not the other traces

| Source | When | What was done | Which project | Limits |
| --- | --- | --- | --- | --- |
| Lovable account (MCP server) | every prompt, to the second | Lovable's own short title per change | project name and id | needs one sign-in; no author on a prompt |
| GitHub repo a project syncs to | when Lovable commits | same title | repo | only projects with GitHub connected; the commit is a bot's, the person only a co-author |
| Chrome history | page visits | page title | address | this browser only; an open tab is not work |
| Lovable desktop app files | file times | nothing | id only | this computer only; presence, not work |

The account is the only source that also sees the phone and other computers. It
works on every Lovable plan: a program on your own computer may sign in through
[Lovable's MCP server](https://docs.lovable.dev/integrations/lovable-mcp-server)
without an API key.

## What is read, stored and sent

- Gittan asks for the read scopes only (`projects:read`, `workspaces:read`).
  Reading costs no Lovable credits.
- `~/.gittan/lovable.json` (mode 0600) holds the sign-in and your choice of
  projects. `~/.gittan/lovable/history.json` holds project names, the time of
  each prompt and Lovable's title per change.
- The prompt text and Lovable's answers pass through memory while the times are
  read. They are never stored or shown.

## Behavior contract

```gherkin
Feature: Work in Lovable reaches the report
  Scenario: A prompt becomes work
    Given my Lovable account is connected
    When I send a prompt and Lovable makes a change titled "Added booking form"
    Then the report has an event at the time of the prompt
    And it names the project and "Added booking form"

  Scenario: Lovable builds while I am away
    When Lovable works for an hour after my prompt
    Then that hour is not counted as mine

  Scenario: Someone else owns the project
    Given a project in a customer's workspace
    Then its prompts do not count until I include the project

  Scenario: The project has no customer yet
    When I bind it once with "gittan intent"
    Then its earlier and later work goes to the project I chose

  Scenario: Lovable does not answer
    Then the hours already read stay in the report
    And the source status says why nothing new came
```

## Known limits

- A prompt an AI assistant sent through Lovable's MCP server on your behalf
  looks the same as one you typed.
- A project you own but share with others counts everyone's prompts. Exclude it
  if the others prompt a lot.
- Lovable sends whole answers along with the times, so a first read of a busy
  project takes a while. A report waits at most 20 seconds and continues next
  time; `gittan lovable sync` reads everything at once.
