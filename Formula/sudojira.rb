class Sudojira < Formula
  desc "SudoRev Jira CLI - Docker-wrapped sudojira"
  homepage "https://github.com/SudoRev/homebrew-tap"
  url "https://github.com/SudoRev/homebrew-tap/archive/refs/tags/v2.0.0.tar.gz"
  sha256 "4a8bdd98451c94061aa863a3a003d6409a53fd17b1757fac204db98ab182a30f"
  license "MIT"

  depends_on "docker"

  def install
    (libexec/"sudojira").install Dir["src/sudojira/*"]
    (libexec/"sudojira").install "wrappers/sudojira/wrapper.sh"
    bin.install_symlink libexec/"sudojira/wrapper.sh" => "sudojira"
  end

  # No post_install: Homebrew runs it in a sandbox that cannot reach Docker, so
  # the wrapper builds the image itself on first run.
  def caveats
    <<~EOS
      The first sudojira command builds its Docker image (Docker must be running).
      After an upgrade, rebuild the image so it picks up the new version:
        docker build -t sudojira #{opt_libexec}/sudojira
    EOS
  end

  test do
    assert_predicate bin/"sudojira", :executable?
    output = shell_output("#{bin}/sudojira issue list 2>&1", 2)
    assert_match "CONFIG_MISSING", output
  end
end
