# rex-crew formula: the CLI plus the files its Rex actions and agent plugins load.
# The tap's Formula/rex-crew.rb is rendered from this template by update-tap.sh on every release
# (url and sha256 filled in), so edit it here, never in the tap.
class RexCrew < Formula
  desc "Run a crew of coding agents in one Rex tab per project"
  homepage "https://github.com/Ashon/rex-crew"
  url "https://github.com/Ashon/rex-crew/archive/refs/tags/vREPLACE_VERSION.tar.gz"
  sha256 "REPLACE_SHA256_TARBALL"
  license "MIT"

  # bin/rex-crew is the stub: it runs every command with libexec/rex-crew-native, built here from
  # the tag's rust/ (docs/design/rust-port.md 6.1 and 7). For this release REX_CREW_IMPL=python
  # runs the frozen Python instead, libexec/rex-crew.py, with python3 from PATH (the stdlib
  # only). Bottles come later; this source build stays as their fallback.
  depends_on "rust" => :build
  depends_on arch: :arm64

  def install
    # cargo build --release --locked, then a check that the binary's `version` is bin/rex-crew's
    # VERSION, and libexec/rex-crew-native by rename (rust/install-native).
    system "rust/install-native"
    libexec.install "libexec/rex-crew-native", "libexec/rex-crew.py"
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

      Update with `rex-crew update`: it runs `brew upgrade rex-crew` (which
      builds the native part with cargo, about a minute), then reloads Rex
      and the plugin (after a plain `brew upgrade`, run it once).

      Then, in a project, ask Claude Code to set up a crew, or see
        #{opt_pkgshare}/README.md
    EOS
  end

  test do
    assert_equal "rex-crew #{version}\n", shell_output("#{libexec}/rex-crew-native version")
    # The stub hands `version` to the keg's native build: with no Python to run, it still answers.
    assert_equal "rex-crew #{version}\n",
                 shell_output("REX_CREW_PYTHON=/usr/bin/false #{bin}/rex-crew version")
    # REX_CREW_IMPL=python finds the frozen Python beside it.
    assert_equal "rex-crew #{version}\n",
                 shell_output("REX_CREW_IMPL=python #{bin}/rex-crew version")
  end
end
