class Sudoshop < Formula
  desc "SudoRev Shopify CLI - Docker-wrapped sudoshop"
  homepage "https://github.com/SudoRev/homebrew-tap"
  url "https://github.com/SudoRev/homebrew-tap/archive/refs/tags/v2.0.0.tar.gz"
  sha256 "4a8bdd98451c94061aa863a3a003d6409a53fd17b1757fac204db98ab182a30f"
  license "MIT"

  depends_on "docker"

  def install
    (libexec/"sudoshop").install Dir["src/sudoshop/*"]
    (libexec/"sudoshop").install "wrappers/sudoshop/wrapper.sh"
    bin.install_symlink libexec/"sudoshop/wrapper.sh" => "sudoshop"
  end

  # No post_install: Homebrew runs it in a sandbox that cannot reach Docker, so
  # the wrapper builds the image itself on first run.
  def caveats
    <<~EOS
      The first sudoshop command builds its Docker image (Docker must be running).
      After an upgrade, rebuild the image so it picks up the new version:
        docker build -t sudoshop #{opt_libexec}/sudoshop
    EOS
  end

  test do
    assert_predicate bin/"sudoshop", :executable?
    output = shell_output("#{bin}/sudoshop shop info 2>&1", 2)
    assert_match "CONFIG_MISSING", output
  end
end
