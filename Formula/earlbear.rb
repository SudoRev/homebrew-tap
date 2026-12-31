class Earlbear < Formula
  desc "Install all EarlBear CLI tools and Claude plugins in one command"
  homepage "https://github.com/SudoRev/homebrew-tap"
  url "https://github.com/SudoRev/homebrew-tap/archive/refs/tags/v1.2.0.tar.gz"
  sha256 "1613bb363d5106328b1837dc6eced11020200b93474baa0015972e99e78d1a74"
  license "MIT"

  depends_on "earlbear/tap/agent-cli"
  depends_on "earlbear/tap/earlbear-plugins"
  depends_on "earlbear/tap/sudodeck"
  depends_on "earlbear/tap/sudodocs"
  depends_on "earlbear/tap/sudojira"
  depends_on "earlbear/tap/sudoshop"
  depends_on "earlbear/tap/sudotranscripts"
  depends_on "gh"
  depends_on "git-lfs"

  def install
    bin.install "scripts/setup-env.sh" => "earlbear-setup"
    (share/"earlbear").install "scripts/env.example" => ".env.example"
  end

  def caveats
    <<~EOS
      EarlBear CLIs are installed. Configure credentials:

        earlbear-setup

      Or manually:
        mkdir -p ~/.config/earlbear
        cp #{share}/earlbear/.env.example ~/.config/earlbear/.env
        # Edit ~/.config/earlbear/.env with your credentials

      All CLIs read from: ~/.config/earlbear/.env
      Override location:  export EARLBEAR_CONFIG_DIR=/path/to/config
    EOS
  end

  test do
    assert_predicate bin/"earlbear-setup", :executable?
  end
end
