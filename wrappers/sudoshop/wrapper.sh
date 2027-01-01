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
    # A machine set up before the company's name changed has its settings only in the old folder.
    if [ ! -f "$CONFIG_DIR/.env" ] && [ -f "$HOME/.config/earlbear/.env" ]; then CONFIG_DIR="$HOME/.config/earlbear"; fi
fi
ENV_FILE="$CONFIG_DIR/.env"

# Ensure .env exists
if [ ! -f "$ENV_FILE" ]; then
    echo '{"error": "CONFIG_MISSING", "message": "~/.config/sudorev/.env not found. Run: sudosetup"}' >&2
    exit 2
fi

# Build the image when it is missing, or older than the lock on real stores
has_lock() { [ "$(docker image inspect -f '{{index .Config.Labels "com.sudorev.store-lock"}}' sudoshop 2>/dev/null)" = 2 ]; }
FORMULA_LIBEXEC="$(brew --cellar sudoshop)/$(brew list --versions sudoshop | awk '{print $2}')/libexec/sudoshop"
if ! has_lock; then
    echo '{"status": "building", "message": "Building sudoshop Docker image (missing or old)..."}' >&2
    docker build -t sudoshop -q "$FORMULA_LIBEXEC" >&2 || echo '{"status": "build_failed", "message": "The image was not rebuilt; Docker says why above."}' >&2
    docker image inspect sudoshop >/dev/null 2>&1 || exit 3
    if [ -n "${CLAUDECODE:-}" ] && ! has_lock; then
        echo '{"error": "IMAGE_OLD", "message": "The sudoshop image has no lock on real stores. Run: brew upgrade sudoshop"}' >&2
        exit 3
    fi
fi

# Mount manifest
MANIFEST_FILE="${MANIFEST_FILE:-$CONFIG_DIR/manifests/shopify/manifest.yaml}"
MOUNT_ARGS=()
if [ -f "$MANIFEST_FILE" ]; then
    MOUNT_ARGS=(-v "$MANIFEST_FILE:/app/assets/manifest.yaml:ro" -e "MANIFEST_FILE=/app/assets/manifest.yaml")
fi

# CLAUDECODE and STORE_YES: when Claude runs this, a change to a real store waits for a person's yes.
# The image counts as Claude unless it is told otherwise, so both are always passed.
exec docker run --rm \
    -e CLAUDECODE="${CLAUDECODE:-}" -e STORE_YES="${STORE_YES:-}" \
    --env-file "$ENV_FILE" \
    "${MOUNT_ARGS[@]+"${MOUNT_ARGS[@]}"}" \
    sudoshop \
    "$@"
