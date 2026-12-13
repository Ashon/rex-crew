# rex-crew formula: the CLI plus the files its Rex actions and agent plugins load.
# The tap's Formula/rex-crew.rb is rendered from this template by update-tap.sh on every release
# (url and sha256 filled in), so edit it here, never in the tap.
class RexCrew < Formula
  desc "Run a crew of coding agents in one Rex tab per project"
  homepage "https://github.com/Ashon/rex-crew"
  url "https://github.com/Ashon/rex-crew/archive/refs/tags/vREPLACE_VERSION.tar.gz"
  sha256 "REPLACE_SHA256_TARBALL"
  license "MIT"

  # Nothing to build and no dependencies: bin/rex-crew is a single Python 3.8+ script that uses
  # only the standard library; its launcher runs python3 from PATH.

  def install
    bin.install "bin/rex-crew"
    # What `rex-crew install-rex` wires into Rex and what the agents load as plugins.
    pkgshare.install "rex", "skills", ".claude-plugin", ".codex-plugin", ".agents",
                     "rex-plugin.toml", "install.sh", "README.md"
  end

  def caveats
    <<~EOS
      Add the Crew: actions and keys to Rex (then `rex config reload`):
        rex-crew install-rex

      Add the skills to Claude Code:
        claude plugin marketplace add #{opt_pkgshare}
        claude plugin install rex-crew@rex-crew

      Update with `rex-crew update`: it runs `brew upgrade rex-crew`, then
      reloads Rex and the plugin (after a plain `brew upgrade`, run it once).

      Then, in a project, ask Claude Code to set up a crew, or see
        #{opt_pkgshare}/README.md
    EOS
  end

  test do
    assert_match "rex-crew #{version}", shell_output("#{bin}/rex-crew version")
  end
end
