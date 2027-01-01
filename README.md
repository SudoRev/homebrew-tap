# homebrew-tap

SudoRev Homebrew tap — install all SudoRev CLI tools on a Mac in one command.

## Quick start

```bash
# If you have this repo cloned locally (works whether repo is public or private):
brew tap sudorev/tap /path/to/homebrew-tap
brew trust sudorev/tap          # Homebrew 7 and later: a tap outside Homebrew's own needs your OK once
brew install sudorev/tap/sudotools
```

`sudotools` installs every tool. For one tool, name it instead, for example `sudorev/tap/sudodeck`.

**Coming from the old names?** The installer app replaces them for you. By hand: take out the
three old tools that are in the way (`brew uninstall --ignore-dependencies agent-cli ebdeck ebtranscripts`, those you
have), then install as above.

## Private repo access

The repo is currently private. Three ways to tap it:

**Option A — Local clone (recommended for team members)**

```bash
# Clone the repo once
git clone git@github.com:SudoRev/homebrew-tap.git ~/homebrew-tap

# Tap from the local path — works without any GitHub auth
brew tap sudorev/tap ~/homebrew-tap
brew install sudorev/tap/sudodeck
```

To update formulas later:
```bash
cd ~/homebrew-tap && git pull
brew upgrade sudorev/tap/sudodeck
```

**Option B — SSH (requires SSH key with repo access)**

```bash
brew tap sudorev/tap git@github.com:SudoRev/homebrew-tap.git
brew install sudorev/tap/sudodeck
```

**Option C — HTTPS with PAT (requires GitHub token with `repo` scope)**

```bash
# Set token in env or embed in URL (never commit the token)
HOMEBREW_GITHUB_API_TOKEN=ghp_... brew tap sudorev/tap \
  https://github.com/SudoRev/homebrew-tap
brew install sudorev/tap/sudodeck
```

> If the repo is ever made public, `brew tap sudorev/tap https://github.com/SudoRev/homebrew-tap` will work without any auth.

## Individual formulas

| Formula | Status | Purpose |
|---|---|---|
| `sudodeck` | ✓ validated | Deck generator (Python + Docker) |
| `sudojira` | ✓ validated | Jira CLI (Docker-wrapped) |
| `sudoplugins` | ✓ validated | Installs the Claude plugins from the GitHub marketplace |
| `sudotranscripts` | ✓ validated | Transcript telemetry (Python venv) |
| `sudodocs` | in progress | Google Docs CLI |
| `sudoshop` | in progress | Shopify CLI |
| `agent-cli` | in progress | Cloud agent admin |

```bash
brew install sudorev/tap/sudodeck
brew install sudorev/tap/sudojira
brew install sudorev/tap/sudoplugins
```

## Credentials

All CLIs read from `~/.config/sudorev/.env`. Copy the example to get started:

```bash
cp $(brew --prefix)/share/sudorev/.env.example ~/.config/sudorev/.env
# edit ~/.config/sudorev/.env with your credentials
```

## Recipe catalog

| Recipe | Location | Platform | Purpose |
|---|---|---|---|
| Homebrew formulas | `Formula/` | macOS | Install CLIs via `brew install` |
| Devcontainer | `devcontainer/` | Linux (Claude cowork) | Claude Code sandbox with SudoRev tooling |
| Validation | `validation/` | Docker / Tart VM | Regression test suite |

## Cowork devcontainer (Claude Code sandbox)

The `devcontainer/` directory provides a pre-built Linux environment with SudoRev tools installed, intended for use as a Claude Code cowork session.

**Requirements:** Apple Silicon, macOS 26+, [apple/container](https://github.com/apple/container/releases)

```bash
# 1. Install apple/container
#    Download the installer from https://github.com/apple/container/releases
#    Run the .pkg installer, then:
container system start

# 2. Build the cowork image (from repo root — takes ~10min first time)
container build -f devcontainer/Dockerfile -t cowork:local .

# 3. Run a cowork session
container run --rm -it \
  --volume ~/.config/sudorev:/home/linuxbrew/.config/sudorev:ro \
  cowork:local \
  bash

# 4. Or run the full regression test
make validate-cowork
```

Inside the container, `sudodeck` and `sudoplugins` are pre-installed. Credentials are mounted read-only from `~/.config/sudorev/.env` on your Mac.

## Development

```bash
# Sync latest source from sibling repos
make sync-sources

# Run validation suite
make validate-wrappers # seconds — the Docker wrappers' own logic, offline
make validate-audit    # ~30s  — brew audit/style in Docker
make validate-docker   # ~5min — brew install in Docker (Linux x86_64)
make validate-smoke    # ~1min — every installed command answers --help with its own name
make validate-cowork   # ~10min — cowork devcontainer (Apple Silicon + macOS 26+)

# Release
make bump-and-release VERSION=1.0.1
```
