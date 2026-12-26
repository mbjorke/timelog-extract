# Git commits

Your own commits in the git repositories on this computer, as evidence of work. Nothing
is sent anywhere, and Gittan never changes a repository.

- **Where:** the usual code folders in your home folder (`Projects`, `Code`, `dev`, `repos`
  and so on), repositories directly in your home folder, folders where Claude Code has
  worked, and any `git_repo` a project names.
- **Which commits:** local branches, no merges, written by the repository's `user.email`.
  A repository without an email is skipped. Copies in worktrees and after a rebase count once.
- **How much time:** a commit shows that work was done, not how long it took. One alone gives
  the passive minimum (5 minutes); commits close together become one session.
- **Which project:** the repository decides, by its GitHub address or folder name. The commit
  message does not, since it can mention another customer.

## On or off

`"git_commits": "on"` or `"off"` at the top level of `timelog_projects.json`. It is on when
there is no config yet, and in every new config. A config from before this source existed
keeps it off until you add the line, because commits would add time to weeks you have
already counted. `gittan doctor` shows which one applies.

`gittan report --git` is something else: a comparison column with hours from commits alone.
