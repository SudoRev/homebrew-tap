#!/usr/bin/env bash
# sudoshop — wrapper installed by the Homebrew formula.
# Proxies commands into the sudoshop Docker container.
#
# Credentials: reads from $CONFIG_DIR/.env (default ~/.config/sudorev/.env)
# Run `sudosetup` or create the file manually before first use.

set -euo pipefail

CONFIG_DIR="${SUDOREV_CONFIG_DIR:-${EARLBEAR_CONFIG_DIR:-}}"
if [ -z "$CONFIG_DIR" ]; then
    CONFIG_DIR="$HOME/.config/sudorev"
    # A machine set up before the company's name changed has only the old folder.
    if [ ! -d "$CONFIG_DIR" ] && [ -d "$HOME/.config/earlbear" ]; then CONFIG_DIR="$HOME/.config/earlbear"; fi
fi
ENV_FILE="$CONFIG_DIR/.env"

# Ensure .env exists
if [ ! -f "$ENV_FILE" ]; then
    echo '{"error": "CONFIG_MISSING", "message": "~/.config/sudorev/.env not found. Run: sudosetup"}' >&2
    exit 2
fi

# Build image if it doesn't exist
FORMULA_LIBEXEC="$(brew --cellar sudoshop)/$(brew list --versions sudoshop | awk '{print $2}')/libexec/sudoshop"
if ! docker image inspect sudoshop >/dev/null 2>&1; then
    echo '{"status": "building", "message": "Building sudoshop Docker image (first run)..."}' >&2
    docker build -t sudoshop -q "$FORMULA_LIBEXEC" >&2
fi

# Mount manifest
MANIFEST_FILE="${MANIFEST_FILE:-$CONFIG_DIR/manifests/shopify/manifest.yaml}"
MOUNT_ARGS=()
if [ -f "$MANIFEST_FILE" ]; then
    MOUNT_ARGS=(-v "$MANIFEST_FILE:/app/assets/manifest.yaml:ro" -e "MANIFEST_FILE=/app/assets/manifest.yaml")
fi

exec docker run --rm \
    --env-file "$ENV_FILE" \
    "${MOUNT_ARGS[@]+"${MOUNT_ARGS[@]}"}" \
    sudoshop \
    "$@"
