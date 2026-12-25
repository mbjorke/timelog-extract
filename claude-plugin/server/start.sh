#!/bin/sh
# Starts `gittan mcp`, the program already installed on this computer.
# Downloads nothing. An app opened from the Dock does not see the terminal's
# PATH, so the usual install folders are tried by name too.
# No variables on purpose: the plugin directory's validator reads this file.
if command -v gittan >/dev/null 2>&1; then exec gittan mcp; fi
if [ -x ~/.local/bin/gittan ]; then exec ~/.local/bin/gittan mcp; fi
if [ -x /opt/homebrew/bin/gittan ]; then exec /opt/homebrew/bin/gittan mcp; fi
if [ -x /usr/local/bin/gittan ]; then exec /usr/local/bin/gittan mcp; fi
echo "Gittan was not found. If it is installed, run: gittan mcp-setup claude-code (or claude-desktop). If it is not installed, see https://gittan.sh" >&2
exit 1
