class AgentCli < Formula
  desc "SudoRev cloud agent admin CLI - wraps sudojira with agent-specific commands"
  homepage "https://github.com/SudoRev/homebrew-tap"
  url "https://github.com/SudoRev/homebrew-tap/archive/refs/tags/v2.0.0.tar.gz"
  sha256 "4a8bdd98451c94061aa863a3a003d6409a53fd17b1757fac204db98ab182a30f"
  license "MIT"

  depends_on "sudorev/tap/sudojira"

  def install
    bin.install "src/agent-cli/agent-cli.sh" => "agent-cli"
  end

  test do
    assert_predicate bin/"agent-cli", :executable?
    assert_match "agent-cli", shell_output("#{bin}/agent-cli help 2>&1")
  end
end
