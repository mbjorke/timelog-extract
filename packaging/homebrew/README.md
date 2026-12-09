# Homebrew formula for Gittan

[`gittan.rb`](gittan.rb) is the formula. It lives here so CI can check it on a
real Mac (`.github/workflows/homebrew.yml`); people install it from a tap repo.

Pilot install (once the tap repo exists):

```bash
brew install mbjorke/tap/gittan
gittan serve          # downloads the web view on first run, opens the browser
```

- Tap repo: `mbjorke/homebrew-tap` (public), file `Formula/gittan.rb`. Homebrew drops the `homebrew-` prefix, so the tap is `mbjorke/tap`.
- New release: after PyPI has `timelog-extract X.Y.Z`, run `python scripts/homebrew_formula.py X.Y.Z`, let the Homebrew CI job pass, copy `gittan.rb` to the tap repo.
- Gittan itself is the checksum-pinned PyPI sdist; its dependencies are installed from PyPI as wheels (typer pulls pydantic-core, which needs Rust to build from source). That is fine for our own tap, not for homebrew-core.

Background and the older notes: [`docs/runbooks/homebrew-tap.md`](../../docs/runbooks/homebrew-tap.md).
