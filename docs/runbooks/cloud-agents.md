# Runbook: count work in Cursor and Grok cloud agents

A cloud agent runs on the provider's machine, so Gittan cannot see it on your
computer. Cursor's app became Grok Build in November 2026, and both use the same
[Cloud Agents API](https://docs.grok.com/build/agents-window/cloud-agent/api/endpoints).
One key covers both.

1. Create a user API key at <https://grok.com/dashboard/api-keys>. Cloud agents
   need a paid plan.
2. Run `gittan cloud-agents connect` and paste it, or save it in the web view
   under Inställningar.

| Command | What it does |
| --- | --- |
| `gittan cloud-agents connect` | Test and save the key, read the last 90 days. |
| `gittan cloud-agents sync --days 365` | Read further back now. |
| `gittan cloud-agents disconnect` | Forget the key. Hours already read stay. |

## What is read, stored and sent

- Gittan only sends `GET` requests. The key itself can do more: the service has
  no read-only user key, so keep it as safe as a password.
- `~/.gittan/integrations.json` (mode 0600) holds the key.
  `~/.gittan/cloud-agents/history.json` holds each agent's name, repository and
  the time each run started. Prompts and answers are never stored.

## Behavior contract

```gherkin
Feature: Work in cloud agents reaches the report
  Scenario: A prompt becomes work
    When I send a prompt to a cloud agent
    Then the report has an event at that time with the agent's name and repository

  Scenario: The agent works while I am away
    When the agent works for two hours after my prompt
    Then those hours are not counted as mine

  Scenario: The repository belongs to a customer
    Then the repository decides the project, never a word in the agent's name

  Scenario: The service does not answer
    Then the hours already read stay in the report
    And the source status says why nothing new came
```

## Known limits

- Built from the public documentation and tested against a pretend service. It
  has not yet been run against a real account.
- The API does not say how a run was started. A scheduled automation looks the
  same as a prompt you typed.
- The documentation says the list holds the signed-in user's agents, but not
  whether that includes every agent started from the phone, Slack or GitHub.
- Agents that run locally in Grok Build's command line tool are not read.
