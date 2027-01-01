#!/usr/bin/env bash
# agent-cli — Admin CLI for the SudoRev cloud agent (Earl).
#
# Wraps sudojira to provide agent-specific operational commands:
# queue management, status dashboards, feedback, approvals, and check-ins.
#
# Usage: agent-cli <command> [args...]
# Run `agent-cli help` for full usage.

set -euo pipefail

# ── Paths ──

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# sudojira next to this script (a Homebrew install links both into one bin folder); otherwise the
# one on PATH, which covers a source checkout of this repo (no bin/sudojira here) and a copy run from
# somewhere else. load_credentials says so if neither is there.
# ebjira is its name before the rename: a Mac that has not reinstalled its tools has only that one.
if [ -x "$SCRIPT_DIR/sudojira" ]; then
    EBJIRA="$SCRIPT_DIR/sudojira"
else
    EBJIRA="$(command -v sudojira || true)"
    if [ -z "$EBJIRA" ] && [ -x "$SCRIPT_DIR/ebjira" ]; then EBJIRA="$SCRIPT_DIR/ebjira"; fi
    if [ -z "$EBJIRA" ]; then EBJIRA="$(command -v ebjira || true)"; fi
    # Only one that uses the account agent-cli picked (tap v1.2.1 and later). An older one reads .env by itself,
    # so it could act as another account than the one agent-cli names.
    case "$EBJIRA" in
        */ebjira) grep -qs EBJIRA_USE_SHELL_SETTINGS "$EBJIRA" || { OLD_EBJIRA="$EBJIRA"; EBJIRA=""; } ;;
    esac
fi
# The settings folder: SUDOREV_CONFIG_DIR, then the variable's old name, then ~/.config/sudorev, or the old
# folder while only that one holds a .env (another tool may have made an empty new folder). The same rule in every tool (rebrand plan, "Names still needed").
CONFIG_DIR="${SUDOREV_CONFIG_DIR:-${EARLBEAR_CONFIG_DIR:-}}"
if [ -z "$CONFIG_DIR" ]; then
    CONFIG_DIR="$HOME/.config/sudorev"
    if [ ! -f "$CONFIG_DIR/.env" ] && [ -f "$HOME/.config/earlbear/.env" ]; then CONFIG_DIR="$HOME/.config/earlbear"; fi
fi
ENV_FILE="$CONFIG_DIR/.env"

# ── Load credentials ──
# The Jira address, email and token are taken together, from one place, so a token is never sent
# to an address set for some other tool:
#   - the shell, when it sets all three (JIRA_BASE_URL, JIRA_USER_EMAIL, JIRA_API_TOKEN);
#   - otherwise .env, with the macOS Keychain filling in the token only when .env has none. A
#     shell that sets some but not all of them is ignored, with a warning.
# .env before the Keychain, so agent-cli uses the same token as a plain `sudojira` run by hand.
# sudojira's Docker wrapper is told (EBJIRA_USE_SHELL_SETTINGS) to pass these exact values into the
# container. Only the wrapper in homebrew-tap v1.2.1 and later (tap PR #8) does that, and only with
# it is what agent-cli checks here what sudojira uses. An older wrapper reads .env alone and needs the
# file to exist, so this change must not reach people before v1.2.1 ships.
# The project key and check-in epic come from the same place as the set: when the shell's set names
# another site than .env, they are not read from .env either (the project then defaults to EARL).
# Non-secret config is read from .env via grep. Never source the whole .env — avoids
# bulk-exporting all vars into the shell.
# Loaded only by commands that talk to Jira, after their arguments are checked, so `help` and a
# usage error work before setup (the Homebrew formula's test runs `agent-cli help` with no settings
# file). scripts/tests/test-agent-cli.sh in the claude-agent-env repo checks both.

_keychain_get() {
    security find-generic-password -a "${USER:-$(id -un)}" -s "earlbear.$1" -w 2>/dev/null || true
}
# The last line for the key wins, as when a shell reads the file; an `export ` in front is allowed,
# and Windows line endings are dropped. A quoted value ends at its closing quote; an unquoted one at
# a ` #` comment, with trailing spaces dropped. A key missing from .env is an empty answer, not a
# failure: under `set -euo pipefail` grep's "no match" would otherwise end the script silently.
_env_get() {
    local v
    v="$(grep -sE "^(export[[:space:]]+)?$1=" "$ENV_FILE" | tail -n1 | cut -d= -f2- | tr -d '\r' || true)"
    case "$v" in
        \"*\"*) v="${v#\"}"; v="${v%%\"*}" ;;
        \'*\'*) v="${v#\'}"; v="${v%%\'*}" ;;
        *)
            v="${v%%[[:space:]]#*}"
            v="${v%"${v##*[![:space:]]}"}"
            ;;
    esac
    printf '%s' "$v"
}

load_credentials() {
    # Whether the project key and check-in epic may fall back to .env.
    local from_file=1
    if [ -n "${JIRA_BASE_URL:-}" ] && [ -n "${JIRA_USER_EMAIL:-}" ] && [ -n "${JIRA_API_TOKEN:-}" ]; then
        # The shell's set, whole. Say so when .env names another site or account, so a set exported
        # for some other tool (or an agent's own account) never acts here unnoticed.
        local file_url file_email
        file_url="$(_env_get JIRA_BASE_URL)"
        file_email="$(_env_get JIRA_USER_EMAIL)"
        # A trailing slash names the same site.
        if [ -n "$file_url" ] && [ "${file_url%/}" != "${JIRA_BASE_URL%/}" ]; then
            # .env is for another site, so its project and epic would be that site's too.
            from_file=0
            echo "Note: using the shell's JIRA_BASE_URL, JIRA_USER_EMAIL and JIRA_API_TOKEN ($JIRA_USER_EMAIL on $JIRA_BASE_URL), not the ones in $ENV_FILE. JIRA_PROJECT and CHECKIN_EPIC_KEY are not read from that file either: set them in the shell (the project defaults to EARL)." >&2
        elif [ -n "$file_email" ] && [ "$file_email" != "$JIRA_USER_EMAIL" ]; then
            echo "Note: using the shell's JIRA_BASE_URL, JIRA_USER_EMAIL and JIRA_API_TOKEN ($JIRA_USER_EMAIL on $JIRA_BASE_URL), not the ones in $ENV_FILE." >&2
        else
            # Same account as .env, or no .env at all: still say whose account acts, so a command run
            # in an agent's session (prime-agent-env exports its set) is never quietly the agent's.
            echo "Using Jira as $JIRA_USER_EMAIL on $JIRA_BASE_URL (from the shell)." >&2
        fi
    else
        local partial=""
        [ -z "${JIRA_BASE_URL:-}" ] || partial="$partial JIRA_BASE_URL"
        [ -z "${JIRA_USER_EMAIL:-}" ] || partial="$partial JIRA_USER_EMAIL"
        [ -z "${JIRA_API_TOKEN:-}" ] || partial="$partial JIRA_API_TOKEN"
        if [ -n "$partial" ]; then
            echo "Warning: the shell sets only$partial, not all of JIRA_BASE_URL, JIRA_USER_EMAIL and JIRA_API_TOKEN, so the shell's are ignored and $ENV_FILE is used (with the token from the Keychain when the file has none)." >&2
        fi
        JIRA_BASE_URL="$(_env_get JIRA_BASE_URL)"
        JIRA_USER_EMAIL="$(_env_get JIRA_USER_EMAIL)"
        JIRA_API_TOKEN="$(_env_get JIRA_API_TOKEN)"
        JIRA_API_TOKEN="${JIRA_API_TOKEN:-$(_keychain_get JIRA_API_TOKEN)}"
    fi
    # The project key and epic name no host and hold no secret, so the shell may set them on their
    # own; .env fills in the rest only when it is for the same site as the set in use.
    if [ "$from_file" = 1 ]; then
        JIRA_PROJECT="${JIRA_PROJECT:-$(_env_get JIRA_PROJECT)}"
        CHECKIN_EPIC_KEY="${CHECKIN_EPIC_KEY:-$(_env_get CHECKIN_EPIC_KEY)}"
    fi
    JIRA_PROJECT="${JIRA_PROJECT:-EARL}"
    CHECKIN_EPIC_KEY="${CHECKIN_EPIC_KEY:-}"

    local missing=""
    [ -n "$JIRA_BASE_URL" ] || missing="$missing JIRA_BASE_URL"
    [ -n "$JIRA_USER_EMAIL" ] || missing="$missing JIRA_USER_EMAIL"
    [ -n "$JIRA_API_TOKEN" ] || missing="$missing JIRA_API_TOKEN"
    if [ -n "$missing" ]; then
        if [ ! -f "$ENV_FILE" ]; then
            echo "Error: $ENV_FILE not found. Run 'sudosetup' (from 'brew install sudorev/tap/sudotools') or the SudoRev Installer to write it." >&2
        else
            echo "Error: not set in $ENV_FILE (or, for the token, the Keychain):$missing" >&2
        fi
        exit 1
    fi
    if [ -z "$EBJIRA" ] && [ -n "${OLD_EBJIRA:-}" ]; then
        echo "Error: sudojira not found, and $OLD_EBJIRA is too old: it would not use the Jira account chosen here. Install the new one with 'brew install sudorev/tap/sudojira'." >&2
        exit 1
    fi
    if [ -z "$EBJIRA" ]; then
        echo "Error: sudojira not found next to $SCRIPT_DIR/agent-cli or on PATH. Install it with 'brew install sudorev/tap/sudojira'." >&2
        exit 1
    fi

    EBJIRA_USE_SHELL_SETTINGS=1
    export JIRA_BASE_URL JIRA_USER_EMAIL JIRA_PROJECT JIRA_API_TOKEN EBJIRA_USE_SHELL_SETTINGS
}

# ── Colors ──

if command -v tput >/dev/null 2>&1 && [ -t 1 ]; then
    BOLD="$(tput bold)"
    RED="$(tput setaf 1)"
    GREEN="$(tput setaf 2)"
    YELLOW="$(tput setaf 3)"
    CYAN="$(tput setaf 6)"
    RESET="$(tput sgr0)"
else
    BOLD="" RED="" GREEN="" YELLOW="" CYAN="" RESET=""
fi

# ── Helpers ──

die() { echo "${RED}Error:${RESET} $*" >&2; exit 1; }
usage_error() { echo "${RED}Usage error:${RESET} $*" >&2; echo "Run '$(basename "$0") help' for usage." >&2; exit 2; }
header() { echo "${BOLD}${CYAN}── $* ──${RESET}"; }

require_arg() {
    if [ -z "${1:-}" ]; then
        usage_error "$2"
    fi
}

# ── Commands ──

cmd_help() {
    cat <<EOF
${BOLD}agent-cli${RESET} — Admin CLI for the SudoRev cloud agent

${BOLD}QUEUE MANAGEMENT${RESET}
  assign ISSUE_KEY          Add ai-eligible label to an issue
  assign --jql "..."        Bulk-assign ai-eligible label via JQL
  queue                     Show issues queued for agent (Prioritized + ai-eligible)

${BOLD}STATUS${RESET}
  status                    Dashboard: queued, drafting, in-review, rework, paused
  history ISSUE_KEY         Show full issue details with all comments

${BOLD}CHECK-INS${RESET}
  checkins                  List check-in subtasks (requires CHECKIN_EPIC_KEY in the shell or .env)
  checkin ISSUE_KEY         View a specific check-in

${BOLD}ACTIONS${RESET}
  feedback ISSUE_KEY "msg"  Transition to In Progress + add comment
  approve ISSUE_KEY         Transition to Done
  pause ISSUE_KEY "reason"  Transition to Blocked + add comment

${BOLD}HELP${RESET}
  help                      Show this message

${BOLD}ENVIRONMENT${RESET}
  JIRA_BASE_URL, JIRA_USER_EMAIL and JIRA_API_TOKEN come as one set: from the shell when it sets
  all three, otherwise from .env (the token from the Keychain when .env has none).
  JIRA_PROJECT              Jira project key (default: EARL)
  CHECKIN_EPIC_KEY          Epic key for check-in subtasks (required for 'checkins')

${BOLD}EXIT CODES${RESET}
  0  Success
  1  Error
  2  Usage error
EOF
}

cmd_assign() {
    # Bulk mode: --jql "..."
    if [ "${1:-}" = "--jql" ]; then
        require_arg "${2:-}" "assign --jql requires a JQL string"
        load_credentials
        local jql="$2"
        header "Searching issues"
        # Get keys from JQL search
        local keys
        keys=$("$EBJIRA" issue list --jql "$jql" --format json --json "key,type,labels") || die "JQL search failed"

        # Parse JSON array — extract keys
        local issue_keys
        issue_keys=$(echo "$keys" | python3 -c "
import sys, json
data = json.load(sys.stdin)
if isinstance(data, list):
    for item in data:
        print(json.dumps(item))
" 2>/dev/null) || die "Failed to parse search results"

        if [ -z "$issue_keys" ]; then
            echo "${YELLOW}No issues matched the JQL query.${RESET}"
            return 0
        fi

        local count=0 done_n=0 failed=0
        while IFS= read -r line; do
            local key type labels
            key=$(echo "$line" | python3 -c "import sys,json; print(json.load(sys.stdin).get('key',''))")
            type=$(echo "$line" | python3 -c "import sys,json; print(json.load(sys.stdin).get('type',''))")
            labels=$(echo "$line" | python3 -c "import sys,json; print(' '.join(json.load(sys.stdin).get('labels',[])))")

            # Validate Deliverable has kind:* label (a label that starts with kind:, not one that
            # merely contains it)
            if [ "$type" = "Deliverable" ]; then
                if [[ " $labels" != *" kind:"* ]]; then
                    echo "${YELLOW}SKIP${RESET} $key — Deliverable missing kind:* label"
                    continue
                fi
            fi

            # Check if already has ai-eligible (the whole label, not e.g. not-ai-eligible)
            if [[ " $labels " == *" ai-eligible "* ]]; then
                echo "${YELLOW}SKIP${RESET} $key — already has ai-eligible"
                continue
            fi

            # Add ai-eligible to existing labels
            local new_labels="$labels ai-eligible"
            local label_args=""
            for lbl in $new_labels; do
                label_args="$label_args --labels $lbl"
            done
            # shellcheck disable=SC2086
            if "$EBJIRA" issue update "$key" $label_args --format json >/dev/null; then
                echo "${GREEN}OK${RESET}    $key — ai-eligible added"
                done_n=$((done_n + 1))
            else
                echo "${RED}FAIL${RESET}  $key — update failed"
                failed=$((failed + 1))
            fi
            count=$((count + 1))
        done <<< "$issue_keys"

        echo ""
        echo "${BOLD}Processed $count issue(s): $done_n updated, $failed failed.${RESET}"
        # A failed update is an error, so a script running this sees it.
        [ "$failed" -eq 0 ] || exit 1
        return 0
    fi

    # Single-issue mode
    require_arg "${1:-}" "assign requires an issue key (e.g. EARL-42)"
    load_credentials
    local key="$1"

    header "Fetching $key"
    local issue_json
    issue_json=$("$EBJIRA" issue view "$key" --format json) || die "Could not fetch $key"

    local type labels
    type=$(echo "$issue_json" | python3 -c "import sys,json; print(json.load(sys.stdin).get('type',''))")
    labels=$(echo "$issue_json" | python3 -c "import sys,json; print(' '.join(json.load(sys.stdin).get('labels',[])))")

    # Validate: Deliverable must have kind:* label (one that starts with kind:)
    if [ "$type" = "Deliverable" ]; then
        if [[ " $labels" != *" kind:"* ]]; then
            die "$key is a Deliverable but has no kind:* label. Add one before assigning."
        fi
    fi

    # Check if already has ai-eligible (the whole label, not e.g. not-ai-eligible)
    if [[ " $labels " == *" ai-eligible "* ]]; then
        echo "${YELLOW}$key already has ai-eligible label.${RESET}"
        return 0
    fi

    # Build label list: existing + ai-eligible
    local new_labels="$labels ai-eligible"
    local label_args=""
    for lbl in $new_labels; do
        label_args="$label_args --labels $lbl"
    done

    # shellcheck disable=SC2086
    "$EBJIRA" issue update "$key" $label_args --format json >/dev/null \
        || die "Failed to update labels on $key"

    echo "${GREEN}OK${RESET} Added ai-eligible label to $key"
    echo "  Type:   $type"
    echo "  Labels: $new_labels"
}

cmd_queue() {
    load_credentials
    header "Agent Queue (Prioritized + ai-eligible)"
    "$EBJIRA" issue list \
        --jql "project = $JIRA_PROJECT AND labels = ai-eligible AND status = 'Prioritized' ORDER BY priority DESC, created ASC" \
        --format table
}

cmd_status() {
    load_credentials
    header "Queued (Prioritized + ai-eligible)"
    "$EBJIRA" issue list \
        --jql "project = $JIRA_PROJECT AND labels = ai-eligible AND status = 'Prioritized' ORDER BY priority DESC" \
        --format table --limit 10
    echo ""

    header "Ready For Review"
    "$EBJIRA" issue list \
        --jql "project = $JIRA_PROJECT AND status = 'Ready For Review' ORDER BY updated DESC" \
        --format table --limit 10
    echo ""

    header "Rework (In Progress + ai-drafted)"
    "$EBJIRA" issue list \
        --jql "project = $JIRA_PROJECT AND status = 'In Progress' AND labels = ai-drafted ORDER BY updated DESC" \
        --format table --limit 10
    echo ""

    header "Blocked"
    "$EBJIRA" issue list \
        --jql "project = $JIRA_PROJECT AND status = 'Blocked' ORDER BY updated DESC" \
        --format table --limit 10
}

cmd_checkins() {
    load_credentials
    if [ -z "$CHECKIN_EPIC_KEY" ]; then
        die "CHECKIN_EPIC_KEY not set in the shell or .env. Set it to the check-in epic key (e.g. EARL-31)."
    fi
    header "Check-In Subtasks ($CHECKIN_EPIC_KEY)"
    "$EBJIRA" epic children "$CHECKIN_EPIC_KEY" --format table
}

cmd_checkin() {
    require_arg "${1:-}" "checkin requires an issue key (e.g. EARL-100)"
    load_credentials
    header "Check-In: $1"
    "$EBJIRA" issue view "$1" --format table
}

cmd_feedback() {
    require_arg "${1:-}" "feedback requires an issue key"
    require_arg "${2:-}" "feedback requires a message (e.g. feedback EARL-42 \"Please fix the header\")"
    load_credentials
    local key="$1"
    local message="$2"

    header "Sending feedback on $key"
    "$EBJIRA" issue transition "$key" "In Progress" --comment "$message" \
        || die "Failed to transition $key to In Progress"
    echo "${GREEN}OK${RESET} $key -> In Progress with feedback comment"
}

cmd_approve() {
    require_arg "${1:-}" "approve requires an issue key"
    load_credentials
    local key="$1"

    header "Approving $key"
    "$EBJIRA" issue transition "$key" "Done" \
        || die "Failed to transition $key to Done"
    echo "${GREEN}OK${RESET} $key -> Done"
}

cmd_pause() {
    require_arg "${1:-}" "pause requires an issue key"
    require_arg "${2:-}" "pause requires a reason (e.g. pause EARL-42 \"Missing AC\")"
    load_credentials
    local key="$1"
    local reason="$2"

    header "Pausing $key"
    "$EBJIRA" issue transition "$key" "Blocked" --comment "$reason" \
        || die "Failed to transition $key to Blocked"
    echo "${GREEN}OK${RESET} $key -> Blocked with reason: $reason"
}

cmd_history() {
    require_arg "${1:-}" "history requires an issue key"
    load_credentials
    header "History: $1"
    "$EBJIRA" issue view "$1" --format table
}

# ── Main dispatch ──

command="${1:-help}"
shift || true

# Each Jira command loads the credentials itself, after checking its arguments, so a missing
# argument is a usage error (exit 2) even before setup.
case "$command" in
    assign)    cmd_assign "$@" ;;
    queue)     cmd_queue ;;
    status)    cmd_status ;;
    checkins)  cmd_checkins ;;
    checkin)   cmd_checkin "$@" ;;
    feedback)  cmd_feedback "$@" ;;
    approve)   cmd_approve "$@" ;;
    pause)     cmd_pause "$@" ;;
    history)   cmd_history "$@" ;;
    help|--help|-h)  cmd_help ;;
    *)         usage_error "Unknown command: $command" ;;
esac
