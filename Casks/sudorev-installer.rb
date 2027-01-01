cask "sudorev-installer" do
  version "2.0.0"
  sha256 "90bbd2dcd8816b39d45844b562403751574849dffe0d187ccfe9a1c03b97a99a"

  url "https://github.com/SudoRev/apps/releases/download/installer-v#{version}/SudoRev-Installer-#{version}.dmg"
  name "SudoRev Installer"
  desc "One-click setup wizard for SudoRev developer tooling on macOS"
  homepage "https://github.com/SudoRev/apps"

  # Minimum macOS 12 (Monterey) — enforced in install.sh too
  depends_on macos: ">= :monterey"

  app "SudoRev Installer.app"

  # Strip Gatekeeper quarantine flag so macOS doesn't show "unidentified developer" warning.
  # This is safe for internal team tooling; notarization (Apple Dev account) not required.
  postflight do
    system_command "/usr/bin/xattr",
                   args: ["-d", "-r", "com.apple.quarantine",
                          "#{appdir}/SudoRev Installer.app"],
                   sudo: false
  end

  # Remove app and any generated logs
  zap trash: [
    "~/Library/Logs/SudoRev",
    "~/.config/sudorev",
  ]
end
