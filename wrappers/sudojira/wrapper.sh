#!/usr/bin/env bash
# sudojira — wrapper installed by the Homebrew formula.
# Proxies commands into the sudojira Docker container.
#
# Credentials: reads from $CONFIG_DIR/.env (default ~/.config/sudorev/.env)
# Run `sudosetup` or create the file manually before first use. Run from agent-cli with a whole
# set in the shell (SUDOJIRA_USE_SHELL_SETTINGS=1), the file may be missing.

set -euo pipefail

CONFIG_DIR="${SUDOREV_CONFIG_DIR:-${EARLBEAR_CONFIG_DIR:-}}"
if [ -z "$CONFIG_DIR" ]; then
    CONFIG_DIR="$HOME/.config/sudorev"
    # A machine set up before the company's name changed has its settings only in the old folder.
    if [ ! -f "$CONFIG_DIR/.env" ] && [ -f "$HOME/.config/earlbear/.env" ]; then CONFIG_DIR="$HOME/.config/earlbear"; fi
fi
ENV_FILE="$CONFIG_DIR/.env"

# Ensure .env exists. agent-cli (SUDOJIRA_USE_SHELL_SETTINGS=1, below) may have taken the whole
# address, email and token set from the shell, which needs no .env: then the file is left out.
ENV_FILE_ARGS=(--env-file "$ENV_FILE")
if [ ! -f "$ENV_FILE" ]; then
    if [ "${SUDOJIRA_USE_SHELL_SETTINGS:-${EBJIRA_USE_SHELL_SETTINGS:-}}" = 1 ]; then
        ENV_FILE_ARGS=()
    else
        echo '{"error": "CONFIG_MISSING", "message": "~/.config/sudorev/.env not found. Run: sudosetup"}' >&2
        exit 2
    fi
fi

# Build image if it doesn't exist — Dockerfile is in the formula libexec
FORMULA_LIBEXEC="$(brew --cellar sudojira)/$(brew list --versions sudojira | awk '{print $2}')/libexec/sudojira"
if ! docker image inspect sudojira >/dev/null 2>&1; then
    echo '{"status": "building", "message": "Building sudojira Docker image (first run)..."}' >&2
    docker build -t sudojira -q "$FORMULA_LIBEXEC" >&2
fi

# Resolve sync/content mount
JIRA_SYNC_DIR_VAL=$(grep -s '^JIRA_SYNC_DIR=' "$ENV_FILE" | cut -d= -f2- || true)
CONTENT_DIR_VAL=$(grep -s '^CONTENT_DIR=' "$ENV_FILE" | cut -d= -f2- || true)

SYNC_MOUNT=()
if [ -n "$JIRA_SYNC_DIR_VAL" ]; then
    mkdir -p "$JIRA_SYNC_DIR_VAL"
    SYNC_MOUNT+=(-v "$JIRA_SYNC_DIR_VAL:/sync" -e "JIRA_SYNC_DIR=/sync")
fi
if [ -n "$CONTENT_DIR_VAL" ]; then
    mkdir -p "$CONTENT_DIR_VAL/jira"
    SYNC_MOUNT+=(-v "$CONTENT_DIR_VAL:/content" -e "CONTENT_DIR=/content")
fi
if [ ${#SYNC_MOUNT[@]} -eq 0 ]; then
    DIST_DIR="$CONFIG_DIR/dist"
    mkdir -p "$DIST_DIR"
    SYNC_MOUNT=(-v "$DIST_DIR:/app/dist")
fi

# agent-cli picks the Jira address, email and token as one set: the shell's when it sets all three,
# otherwise .env's, with the Keychain filling in a token .env lacks. It exports the whole set and
# sets SUDOJIRA_USE_SHELL_SETTINGS=1, and only then are they passed in, so the container uses exactly
# what agent-cli checked. Without this a token kept only in the Keychain never reached the container.
# A plain `sudojira` run by hand reads only .env, so a JIRA_* exported for some other tool can't
# point it at a different Jira. `-e NAME` with no value makes Docker copy it from this
# environment, so the token is not on the command line where `ps` would show it, and an -e value
# wins over --env-file.
PASS_ENV=()
if [ "${SUDOJIRA_USE_SHELL_SETTINGS:-${EBJIRA_USE_SHELL_SETTINGS:-}}" = 1 ]; then
    for var in JIRA_BASE_URL JIRA_USER_EMAIL JIRA_PROJECT JIRA_API_TOKEN; do
        if [ -n "${!var:-}" ]; then
            PASS_ENV+=(-e "$var")
        fi
    done
    # An encoded login in .env wins over the email and token, so it would quietly use another account.
    PASS_ENV+=(-e JIRA_BASIC_AUTH=)
fi

exec docker run --rm \
    ${ENV_FILE_ARGS[@]+"${ENV_FILE_ARGS[@]}"} \
    ${PASS_ENV[@]+"${PASS_ENV[@]}"} \
    "${SYNC_MOUNT[@]}" \
    sudojira \
    "$@"
