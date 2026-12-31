class Sudodocs < Formula
  desc "SudoRev Google Docs CLI - Docker-wrapped sudodocs"
  homepage "https://github.com/SudoRev/homebrew-tap"
  url "https://github.com/SudoRev/homebrew-tap/archive/refs/tags/v1.2.0.tar.gz"
  sha256 "1613bb363d5106328b1837dc6eced11020200b93474baa0015972e99e78d1a74"
  license "MIT"

  depends_on "docker"

  def install
    (libexec/"sudodocs").install Dir["src/sudodocs/*"]
    (libexec/"sudodocs").install "wrappers/sudodocs/wrapper.sh"
    bin.install_symlink libexec/"sudodocs/wrapper.sh" => "sudodocs"
  end

  # No post_install: Homebrew runs it in a sandbox that cannot reach Docker, so
  # the wrapper builds the image itself on first run.
  def caveats
    <<~EOS
      The first sudodocs command builds its Docker image (Docker must be running).
      After an upgrade, rebuild the image so it picks up the new version:
        docker build -t sudodocs #{opt_libexec}/sudodocs
    EOS
  end

  test do
    assert_predicate bin/"sudodocs", :executable?
    output = shell_output("#{bin}/sudodocs doc list 2>&1", 2)
    assert_match "CONFIG_MISSING", output
  end
end
