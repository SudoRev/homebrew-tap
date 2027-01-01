#!/usr/bin/env bash
# sudodocs — wrapper installed by the Homebrew formula.
# Proxies commands into the sudodocs Docker container.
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

# Build image if it doesn't exist
FORMULA_LIBEXEC="$(brew --cellar sudodocs)/$(brew list --versions sudodocs | awk '{print $2}')/libexec/sudodocs"
if ! docker image inspect sudodocs >/dev/null 2>&1; then
    echo '{"status": "building", "message": "Building sudodocs Docker image (first run)..."}' >&2
    docker build -t sudodocs -q "$FORMULA_LIBEXEC" >&2
fi

# Resolve sync/content mount
SUDODOCS_SYNC_DIR_VAL=$(grep -s '^SUDODOCS_SYNC_DIR=' "$ENV_FILE" | cut -d= -f2- || true)
if [ -z "$SUDODOCS_SYNC_DIR_VAL" ]; then  # its old name
    SUDODOCS_SYNC_DIR_VAL=$(grep -s '^EBDOCS_SYNC_DIR=' "$ENV_FILE" | cut -d= -f2- || true)
fi
CONTENT_DIR_VAL=$(grep -s '^CONTENT_DIR=' "$ENV_FILE" | cut -d= -f2- || true)

SYNC_MOUNT=()
if [ -n "$SUDODOCS_SYNC_DIR_VAL" ]; then
    mkdir -p "$SUDODOCS_SYNC_DIR_VAL"
    SYNC_MOUNT+=(-v "$SUDODOCS_SYNC_DIR_VAL:/sync" -e "SUDODOCS_SYNC_DIR=/sync")
fi
if [ -n "$CONTENT_DIR_VAL" ]; then
    mkdir -p "$CONTENT_DIR_VAL/gdocs"
    SYNC_MOUNT+=(-v "$CONTENT_DIR_VAL:/content" -e "CONTENT_DIR=/content")
fi

# Theme file (optional)
THEME_MOUNT=()
THEME_SRC="$CONFIG_DIR/theme.yaml"
if [ -f "$THEME_SRC" ]; then
    THEME_MOUNT=(-v "$THEME_SRC:/etc/sudodocs/theme.yaml:ro" -e "SUDODOCS_THEME_FILE=/etc/sudodocs/theme.yaml")
fi

exec docker run --rm \
    --env-file "$ENV_FILE" \
    "${SYNC_MOUNT[@]+"${SYNC_MOUNT[@]}"}" \
    "${THEME_MOUNT[@]+"${THEME_MOUNT[@]}"}" \
    sudodocs \
    "$@"
