#!/bin/sh
# Runs `gittan chat-start`, from the program already installed on this computer.
# Says nothing when Gittan is missing or too old to have it: a chat must start as usual.
# Same places as server/start.sh, and no variables for the same reason.
if command -v gittan >/dev/null 2>&1; then gittan chat-start 2>/dev/null; exit 0; fi
if [ -x ~/.local/bin/gittan ]; then ~/.local/bin/gittan chat-start 2>/dev/null; exit 0; fi
if [ -x /opt/homebrew/bin/gittan ]; then /opt/homebrew/bin/gittan chat-start 2>/dev/null; exit 0; fi
if [ -x /usr/local/bin/gittan ]; then /usr/local/bin/gittan chat-start 2>/dev/null; exit 0; fi
exit 0
