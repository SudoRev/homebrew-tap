"""Usage logging for sudojira CLI.

Records every command invocation to Supabase and/or a local JSONL file.
It logs which command and options were used, never what was typed as a value.
Off by default — activated via CLI_LOG_MODE env var.

Modes (comma-separated for multiple):
  CLI_LOG_MODE=supabase       → writes to Supabase agent_logs table
  CLI_LOG_MODE=jsonl          → appends to CLI_LOG_FILE (default: .cli-log.jsonl)
  CLI_LOG_MODE=supabase,jsonl → both (recommended for agent: structured + verbose)
  (unset)                     → logging disabled (default for human developers)

Required env vars for supabase mode:
  SUPABASE_PROJECT_URL, and one of:
  SUPABASE_WATSON_KEY + SUPABASE_ANON_KEY — Watson's own login, which can only add lines
  SUPABASE_SERVICE_ROLE_KEY               — the whole-database key

Optional env vars:
  CLI_RUN_ID   — groups all logs from a single agent run
  CLI_LOG_FILE — path for jsonl mode (default: .cli-log.jsonl)

The agent uploads the JSONL file to Google Drive at check-out via:
  sudodocs export upload --file .cli-log.jsonl --folder <LOGS_FOLDER_ID>
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone

import typer

LOG_MODE = os.environ.get("CLI_LOG_MODE", "")
LOG_URL = os.environ.get("SUPABASE_PROJECT_URL", "")
# A role's token goes in Authorization, beside the project's publishable key. When Watson's token is
# set without that key, nothing is sent: falling back would put Watson back on the full key.
WATSON_KEY = os.environ.get("SUPABASE_WATSON_KEY", "")
LOG_KEY = WATSON_KEY or os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
LOG_APIKEY = os.environ.get("SUPABASE_ANON_KEY", "") if WATSON_KEY else LOG_KEY
RUN_ID = os.environ.get("CLI_RUN_ID", "")
CLI_NAME = "sudodocs"
# Naming convention: <run-id>-<cli>.jsonl (e.g. run-2026-03-29-0800-sudojira.jsonl)
_default_log_file = f"{RUN_ID}-{CLI_NAME}.jsonl" if RUN_ID else f".{CLI_NAME}-log.jsonl"
LOG_FILE = os.environ.get("CLI_LOG_FILE", _default_log_file)


# What a command worked on: an issue, or a Google file (its id starts with 1 and has 33 or 44 characters).
# The only typed values that are logged.
ID = r"(?:EARL-\d+|1[\w-]{32}(?:[\w-]{11})?)"
HIDDEN = "…"


def _modes() -> set[str]:
    return {m.strip() for m in LOG_MODE.split(",") if m.strip()}


def is_enabled() -> bool:
    return bool(_modes())


def log_command(
    args: list[str],
    app: typer.Typer,
    exit_code: int = 0,
    response_size: int = 0,
    duration_ms: int = 0,
    error_message: str | None = None,
) -> None:
    """Log one run of the CLI. `args` are the words as typed (sys.argv[1:]), `app` is the CLI.

    `error_message` is a short code of ours: a service's own error text often repeats what was typed.
    """
    if not is_enabled():
        return

    command, words = known_words(args, app)

    entry = {
        "run_id": RUN_ID or None,
        "cli": CLI_NAME,
        "command": " ".join(command) or "help",
        "args": " ".join(words),
        "exit_code": exit_code,
        "response_size": response_size,
        "duration_ms": duration_ms,
        "error_message": error_message,
        "issue_key": found[0] if (found := re.findall(ID, " ".join(words), re.ASCII)) else None,
    }

    modes = _modes()
    if "supabase" in modes:
        _write_supabase(entry)
    if "jsonl" in modes:
        _write_jsonl(entry)


def _write_supabase(entry: dict) -> None:
    """Write log entry to Supabase agent_logs table."""
    if not LOG_URL or not LOG_KEY or not LOG_APIKEY:
        return
    try:
        import httpx

        httpx.post(
            f"{LOG_URL}/rest/v1/agent_logs",
            headers={
                "apikey": LOG_APIKEY,
                "Authorization": f"Bearer {LOG_KEY}",
                "Content-Type": "application/json",
            },
            json=entry,
            timeout=5.0,
        )
    except Exception:
        pass  # Logging should never crash the CLI


def _write_jsonl(entry: dict) -> None:
    """Append log entry to a JSONL file."""
    try:
        entry["timestamp"] = datetime.now(timezone.utc).isoformat()
        with open(LOG_FILE, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass


def known_words(args: list[str], app: typer.Typer) -> tuple[list[str], list[str]]:
    """The command, and the typed words that may be logged: command names, the command's own options and ids.

    Every other word is a value and is logged as "…", because a secret can be written in any of them.
    """
    at = typer.main.get_command(app)
    options = {"--help"}
    command, words = [], []
    for word in args:
        options.update(o for p in at.params for o in (*p.opts, *p.secondary_opts))
        name, equals, value = word.partition("=")
        if below := getattr(at, "commands", {}).get(word):
            at = below
            command.append(word)
            words.append(word)
        elif name in options:
            words.append(name + (f"={_ids_only(value)}" if equals else ""))
        else:
            words.append(_ids_only(word))
    return command, words


def _ids_only(value: str) -> str:
    return value if re.fullmatch(f"{ID}(?:, ?{ID})*", value, re.ASCII) else HIDDEN
