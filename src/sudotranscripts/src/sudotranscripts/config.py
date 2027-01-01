"""Configuration: ~/.config/sudorev/.env (credentials) + transcripts.toml (policy).

Credentials reuse the existing company convention (SUPABASE_PROJECT_URL,
SUPABASE_SERVICE_ROLE_KEY). Policy lives in transcripts.toml: consent gate, project-slug
-> stage mapping (deny-by-default), per-session overrides, publish allowlist, redaction
extras, and per-model pricing.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# Each setting's name before the company and the tools were renamed. Still read, so a shell or a
# settings .env from before keeps working; the new name wins.
_OLD_NAMES = {
    "SUDOREV_CONFIG_DIR": "EARLBEAR_CONFIG_DIR",
    "SUDOTRANSCRIPTS_TOML": "EBTRANSCRIPTS_TOML",
    "SUDOTRANSCRIPTS_STATE": "EBTRANSCRIPTS_STATE",
    "SUDOTRANSCRIPTS_STAGING": "EBTRANSCRIPTS_STAGING",
    "SUDOTRANSCRIPTS_RECONCILE": "EBTRANSCRIPTS_RECONCILE",
    "SUDOTRANSCRIPTS_DRIVE_DIR": "EBT_DRIVE_DIR",
    "SUDOTRANSCRIPTS_LOCAL_DB_URL": "EBT_LOCAL_DB_URL",
}


def _setting(name: str) -> str:
    return os.environ.get(name) or os.environ.get(_OLD_NAMES[name], "")


def _config_folder() -> Path:
    """~/.config/sudorev, or the folder from before the rename while our settings are still there.

    transcripts.toml is this tool's own file, so it decides; `.env` may be another tool's and only
    settles it when neither folder has the first. An empty new folder never hides the old one.
    """
    new, old = Path.home() / ".config" / "sudorev", Path.home() / ".config" / "earlbear"

    for name in ("transcripts.toml", ".env"):
        for folder in (new, old):
            if (folder / name).is_file():
                return folder
    return old if old.is_dir() and not new.is_dir() else new


def _saved_folder() -> Path:
    """Where state and staged records are. Both the company's and the tool's folder had an old name."""
    share = Path.home() / ".local" / "share"
    new, old = share / "sudorev" / "sudotranscripts", share / "earlbear" / "ebtranscripts"
    if new.is_dir() and any(new.iterdir()):
        return new
    return old if old.is_dir() else new


CONFIG_DIR = Path(_setting("SUDOREV_CONFIG_DIR") or _config_folder())
TOML_PATH = Path(_setting("SUDOTRANSCRIPTS_TOML") or CONFIG_DIR / "transcripts.toml")
_SAVED = _saved_folder()
STATE_PATH = Path(_setting("SUDOTRANSCRIPTS_STATE") or _SAVED / "state.json")
STAGING_DIR = Path(_setting("SUDOTRANSCRIPTS_STAGING") or _SAVED / "staging")

# The temp reconciliation dir for the Google Drive path: raw ~/.claude is scrubbed INTO here,
# the fail-closed gate runs HERE, and only then are verified files rsync'd to the Drive mount.
# Never a target for raw content; scrubbed output only. See drive.py + drive-consolidation-design.
RECONCILE_DIR = Path(_setting("SUDOTRANSCRIPTS_RECONCILE") or _SAVED / "reconcile")

DEFAULT_PROJECTS_ROOT = Path.home() / ".claude" / "projects"

# Fallback pricing (USD per million tokens). Zeroed by default — real numbers come from
# transcripts.toml [pricing]. Kept here so cost columns are always populated, never crash.
DEFAULT_PRICING: dict[str, dict[str, float]] = {}


@dataclass
class Config:
    consent: bool = False
    projects_root: Path = DEFAULT_PROJECTS_ROOT
    stages: dict[str, str] = field(default_factory=dict)
    stage_overrides: dict[str, str] = field(default_factory=dict)
    allowlist: dict[str, str] = field(default_factory=dict)
    redact_emails: bool = True
    extra_patterns: list[str] = field(default_factory=list)
    pricing: dict[str, dict[str, float]] = field(default_factory=dict)

    # Credentials (from env). Push targets Supabase when supabase_url/key are set;
    # otherwise, if local_db_url is set, it targets a local Postgres (docker-compose) —
    # the "local mode" for dev/demo without cloud creds. See docs/database-design.md.
    supabase_url: str = ""
    supabase_key: str = ""
    local_db_url: str = ""

    # Google Drive consolidation ([drive] toml table / SUDOTRANSCRIPTS_DRIVE_DIR). drive_dir points at the
    # local mount root (e.g. ".../Shared drives/agent-workspace/abacus"); the write path
    # partitions it by employee:machine. drive_enabled turns the Drive write on for every `sync`
    # (including the hourly service); `sync --drive` / `--no-drive` overrides it for one run.
    # Only [drive].enabled turns it on: SUDOTRANSCRIPTS_DRIVE_DIR sets the folder alone, so pointing
    # refresh-from-drive at a mount never starts hourly Drive writes. No new credentials
    # — Drive membership is the access boundary. See docs/drive-consolidation-design.md.
    drive_dir: str = ""
    drive_enabled: bool = False


def _load_env_file(path: Path) -> None:
    """Minimal .env loader — only sets vars not already in the environment."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _env_file() -> Path:
    """The one settings .env that is read, whole: a key is never filled in from the other folder's file.

    A named folder decides. Otherwise the new folder's file, and the old folder's only while the new one has
    none (a Mac halfway through the rename can have transcripts.toml in one folder and .env in the other)."""
    if _setting("SUDOREV_CONFIG_DIR"):
        return CONFIG_DIR / ".env"
    new, old = (Path.home() / ".config" / name / ".env" for name in ("sudorev", "earlbear"))
    return old if old.is_file() and not new.is_file() else new


def load_config() -> Config:
    _load_env_file(_env_file())

    cfg = Config()
    cfg.supabase_url = os.environ.get("SUPABASE_PROJECT_URL", "")
    cfg.supabase_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    cfg.local_db_url = _setting("SUDOTRANSCRIPTS_LOCAL_DB_URL")

    if TOML_PATH.exists():
        data = tomllib.loads(TOML_PATH.read_text())
        collection = data.get("collection", {})
        cfg.consent = bool(collection.get("consent", False))
        if collection.get("projects_root"):
            cfg.projects_root = Path(collection["projects_root"]).expanduser()
        cfg.stages = dict(data.get("stages", {}))
        cfg.stage_overrides = dict(data.get("stage_overrides", {}))
        cfg.allowlist = dict(data.get("allowlist", {}))
        redaction = data.get("redaction", {})
        cfg.redact_emails = bool(redaction.get("redact_emails", True))
        cfg.extra_patterns = list(redaction.get("extra_patterns", []))
        cfg.pricing = dict(data.get("pricing", DEFAULT_PRICING))

        drive = data.get("drive", {})
        cfg.drive_dir = str(drive.get("dir", ""))
        # Only a real TOML boolean turns Drive on: bool("false") would be True and start
        # hourly Drive writes.
        cfg.drive_enabled = drive.get("enabled", False) is True

    # SUDOTRANSCRIPTS_DRIVE_DIR env wins over the toml (used by the clean-setup sim + tests to point at a
    # throwaway mock mount). It sets the folder only; it does not turn Drive writes on.
    env_drive = _setting("SUDOTRANSCRIPTS_DRIVE_DIR")
    if env_drive:
        cfg.drive_dir = env_drive

    return cfg
