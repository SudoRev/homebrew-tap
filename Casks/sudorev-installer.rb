cask "sudorev-installer" do
  version "2.0.0"
  sha256 "58ef5b5c68028b39827aa9e2bdf67a0e87dea7ad3499b317f2d43a472e4a3966"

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
