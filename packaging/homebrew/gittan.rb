# Homebrew formula for Gittan. Copy to the tap repo (mbjorke/homebrew-tap,
# Formula/gittan.rb) so people can run:  brew install mbjorke/tap/gittan
#
# Update for a new PyPI release:  python scripts/homebrew_formula.py <version>
# Checked on macOS by .github/workflows/homebrew.yml.
class Gittan < Formula
  desc "Local-first time reports from your AI, IDE, browser and mail activity"
  homepage "https://gittan.sh"
  url "https://files.pythonhosted.org/packages/86/74/6c285e7d54bc65761aaefca1928370a5fffa258d942190f4f6140a084692/timelog_extract-0.6.0.tar.gz"
  sha256 "caadc67331982d17e30571f55da37d7706908f309edffb4118b15236d69f76df"
  license "GPL-3.0-or-later"

  depends_on "python@3.13"

  def install
    python = Formula["python@3.13"].opt_bin/"python3.13"
    system python, "-m", "venv", libexec
    # Gittan itself is the checksum-verified sdist above. Its dependencies come
    # from PyPI as wheels, as `pipx install timelog-extract` would fetch them
    # (pydantic-core, via typer, needs Rust to build from source).
    system libexec/"bin/python", "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check", buildpath
    bin.install_symlink libexec/"bin/gittan"
  end

  def caveats
    <<~EOS
      Start Gittan in your browser (this computer only, data stays in ~/.gittan):
        gittan serve
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/gittan -V")
    assert_match "--no-open", shell_output("#{bin}/gittan serve --help")
  end
end
