class Sudotools < Formula
  desc "Install all SudoRev CLI tools and Claude plugins in one command"
  homepage "https://github.com/SudoRev/homebrew-tap"
  url "https://github.com/SudoRev/homebrew-tap/archive/refs/tags/v1.2.0.tar.gz"
  sha256 "1613bb363d5106328b1837dc6eced11020200b93474baa0015972e99e78d1a74"
  license "MIT"

  depends_on "gh"
  depends_on "git-lfs"
  depends_on "sudorev/tap/agent-cli"
  depends_on "sudorev/tap/sudodeck"
  depends_on "sudorev/tap/sudodocs"
  depends_on "sudorev/tap/sudojira"
  depends_on "sudorev/tap/sudoplugins"
  depends_on "sudorev/tap/sudoshop"
  depends_on "sudorev/tap/sudotranscripts"

  def install
    bin.install "scripts/setup-env.sh" => "sudosetup"
    (share/"sudorev").install "scripts/env.example" => ".env.example"
  end

  def caveats
    <<~EOS
      SudoRev CLIs are installed. Configure credentials:

        sudosetup

      Or manually:
        mkdir -p ~/.config/sudorev
        cp #{share}/sudorev/.env.example ~/.config/sudorev/.env
        # Edit ~/.config/sudorev/.env with your credentials

      All CLIs read from: ~/.config/sudorev/.env
      Override location:  export SUDOREV_CONFIG_DIR=/path/to/config
    EOS
  end

  test do
    assert_predicate bin/"sudosetup", :executable?
  end
end
