# Runbook: count messages to Grok Bot

The Grok Bot app keeps the newest 200 messages of each bot on this computer. Gittan
reads them with every report; there is nothing to connect. If you seldom run
reports, old messages can roll out of the app before Gittan has seen them.

## What is read and stored

- Read only: `~/Library/Application Support/Grok Bot/sand-client-persistence/*.blob`.
- `~/.gittan/grok-bot/history.json` (mode 0600) keeps each bot's name, when you sent
  each message and which GitHub repositories it linked to. What it says is never kept.

## Source role

Direct work evidence, attended. Without a project a message says that you were at
work, not for whom, so it never changes the hours of a project
(`OPEN_CHAT_SOURCES` in `core/sources.py`).

## Behavior Contract

```gherkin
Feature: Messages to Grok Bot reach the report
  Scenario: Only the person's own messages count
    When I write to a bot and an agent writes to the same bot
    Then the report has an event for my message and none for the agent's

  Scenario: Messages the app has dropped are kept
    Given a report has seen a message
    When the app no longer has it
    Then later reports still count it

  Scenario: The history file cannot be trusted
    Given the history file is readable by others
    When I run a report
    Then the file is left as it is, and the report and doctor say why
    And messages still in the app count without a project, and are not listed for sorting

  Scenario: A bot's day belongs to one project
    When all repository links in a bot's messages that day lead to one project
    Then all my messages to that bot that day belong to it

  Scenario: A mixed day waits for the person
    When the links lead to different projects, or one to a repository without a project
    Then the day has no project and is listed once for sorting

  Scenario: Unsorted messages beside customer work
    Given I worked for a customer
    When I also wrote to a bot without a project
    Then the customer's hours are the same as without those messages
```

Tests: `tests/test_grok_bot.py`, `tests/test_project_hours.py`.
