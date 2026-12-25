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
  when each run started and how long it took. Prompts and answers are never stored.

## Behavior contract

```gherkin
Feature: Work in cloud agents reaches the report
  Scenario: A prompt becomes work
    When I send a prompt to a cloud agent
    Then the report has an event at that time with the agent's name and repository

  Scenario: The agent works while I am away
    When the agent works for two hours after my prompt
    Then those hours are not counted as mine

  Scenario: A program starts the agents
    When three or more agents start seconds after one another, such as reviewers of a pull request
    Then their start is not counted in my hours
    But the web view lists them per project, with the time the agents worked
    And what I write to one of them afterwards is

  Scenario: The repository belongs to a customer
    Then the repository decides the project, never a word in the agent's name

  Scenario: One agent has repositories of several customers
    Then a prompt that led to a pushed branch goes to that repository's project
    And the others wait without a project until I sort them

  Scenario: The service does not answer
    Then the hours already read stay in the report
    And the source status says why nothing new came
```

## Known limits

- The API does not say how a run was started. Batches are recognised by their
  timing, so an automation that starts one or two agents at a time still looks
  like prompts you typed. `gittan doctor` says how many runs were kept apart.
- The documentation says the list holds the signed-in user's agents, but not
  whether that includes every agent started from the phone, Slack or GitHub.
- The service lists agents slowly (several seconds per hundred), so the whole list
  is asked for at most every six hours. A follow-up to an agent that is not among
  the newest hundred can show up that much later. `gittan cloud-agents sync` asks
  for the whole list at once.
- Agents that run locally in Grok Build's command line tool are not read.
