"""Google API credential loading for sudodocs CLI.

Supports two auth modes (auto-detected from env vars):

Mode 1 — OAuth Refresh Token (RECOMMENDED for agents):
  Set GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, GOOGLE_OAUTH_REFRESH_TOKEN.
  A human runs `sudodocs auth login` once to get the refresh token.
  After that, the CLI uses the refresh token headlessly forever.
  Docs appear as the human user (e.g., omar@earlbear.com).

Mode 2 — Service Account:
  Set GOOGLE_SERVICE_ACCOUNT_KEY (file path) or GOOGLE_SERVICE_ACCOUNT_KEY_JSON (inline).
  Fully headless, no one-time consent needed.
  Docs are owned by the service account (must be shared via Drive API).

Setup (one-time, for OAuth mode):
  1. Go to https://console.cloud.google.com/apis/credentials
  2. Create OAuth 2.0 Client ID (type: Desktop app)
  3. Download the client secret JSON
  4. Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env
  5. Run: sudodocs auth login
     → Opens browser for consent (or prints URL for headless)
     → Saves refresh token to .env
  6. Set GOOGLE_OAUTH_REFRESH_TOKEN in .env (printed by the login command)
  7. All future runs are headless — the refresh token auto-renews access tokens.
"""

from __future__ import annotations

import json
import sys

from google.oauth2.credentials import Credentials as OAuthCredentials
from google.oauth2.service_account import Credentials as SACredentials

from sudodocs.config import get_config

# Scopes consented at ``sudodocs auth login`` and granted to service accounts.
# ``BASE_SCOPES`` are what every pre-Sheets refresh token was granted; the
# Sheets scope was added 2026-09-01 for the ``sudodocs sheet`` group.
BASE_SCOPES = [
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/drive",
]
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
SCOPES = BASE_SCOPES + [SHEETS_SCOPE]

TOKEN_URI = "https://oauth2.googleapis.com/token"


def load_credentials() -> OAuthCredentials | SACredentials:
    """Load credentials based on configured auth mode.

    Priority: OAuth refresh token > Service Account key JSON > SA key file.
    """
    config = get_config()

    # Mode 1: OAuth Refresh Token (recommended)
    if config.auth_mode == "oauth":
        return _load_oauth_credentials()

    # Mode 2: Service Account
    if config.auth_mode == "service_account":
        return _load_sa_credentials()

    # No credentials configured
    _exit_error(
        "AUTH_MISSING",
        "No Google credentials configured. Options:\n"
        "  1. (Recommended) Set GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET, "
        "GOOGLE_OAUTH_REFRESH_TOKEN\n"
        "     Run 'sudodocs auth login' to get the refresh token.\n"
        "  2. Set GOOGLE_SERVICE_ACCOUNT_KEY (path) or GOOGLE_SERVICE_ACCOUNT_KEY_JSON (inline)",
    )


def _load_oauth_credentials() -> OAuthCredentials:
    """Load OAuth2 credentials from refresh token."""
    config = get_config()

    if not config.oauth_client_secret:
        _exit_error(
            "AUTH_MISSING_SECRET",
            "GOOGLE_OAUTH_CLIENT_ID is set but GOOGLE_OAUTH_CLIENT_SECRET is missing.",
        )

    # scopes=None on purpose. A refresh grant that names scopes (a) raises
    # RefreshError("Not all requested scopes were granted") on a token consented
    # before the Sheets scope existed, and (b) DOWN-SCOPES the access token to
    # the named subset, so asking for BASE_SCOPES would break Sheets even after
    # re-consent. With no scopes named, Google returns a token carrying every
    # scope the refresh token was consented with; ``creds.granted_scopes`` (set
    # after refresh) reports what that is. See ``sudodocs auth status``.
    return OAuthCredentials(
        token=None,  # Will be refreshed automatically on first API call
        refresh_token=config.oauth_refresh_token,
        token_uri=TOKEN_URI,
        client_id=config.oauth_client_id,
        client_secret=config.oauth_client_secret,
        scopes=None,
    )


def _load_sa_credentials() -> SACredentials:
    """Load service account credentials from key file or inline JSON."""
    config = get_config()

    # Inline JSON first
    if config.service_account_key_json:
        try:
            info = json.loads(config.service_account_key_json)
            return SACredentials.from_service_account_info(info, scopes=SCOPES)
        except (json.JSONDecodeError, ValueError) as e:
            _exit_error(
                "AUTH_INVALID_JSON",
                f"GOOGLE_SERVICE_ACCOUNT_KEY_JSON is not valid JSON: {e}",
            )

    # File path
    if config.service_account_key:
        try:
            return SACredentials.from_service_account_file(
                config.service_account_key, scopes=SCOPES
            )
        except FileNotFoundError:
            _exit_error(
                "AUTH_FILE_NOT_FOUND",
                f"Service account key file not found: {config.service_account_key}",
            )
        except (ValueError, Exception) as e:
            _exit_error("AUTH_FILE_INVALID", f"Failed to load key file: {e}")

    _exit_error("AUTH_MISSING", "No service account credentials found.")


def run_oauth_login_flow() -> tuple[str, list[str]]:
    """Run the one-time OAuth consent flow. Returns (refresh_token, granted_scopes).

    This is called by `sudodocs auth login`. It opens a browser (or prints a URL)
    for the user to consent to ``SCOPES``. After consent, the refresh token is
    returned. The user saves it to .env as GOOGLE_OAUTH_REFRESH_TOKEN.

    Runs on the HOST, not in Docker: the loopback redirect must be reachable by
    the browser. ``SUDODOCS_OAUTH_PORT`` pins the loopback port (default: random).
    If the local server cannot be started, falls back to a manual flow: print the
    consent URL, the user approves and pastes back the full redirected URL.
    """
    import os

    from google_auth_oauthlib.flow import InstalledAppFlow

    config = get_config()

    if not config.oauth_client_id or not config.oauth_client_secret:
        _exit_error(
            "AUTH_LOGIN_MISSING",
            "Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env first.",
        )

    client_config = {
        "installed": {
            "client_id": config.oauth_client_id,
            "client_secret": config.oauth_client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URI,
            "redirect_uris": ["http://localhost"],
        }
    }

    flow = InstalledAppFlow.from_client_config(client_config, scopes=SCOPES)
    port = int(os.environ.get("SUDODOCS_OAUTH_PORT", "0") or 0)

    try:
        # Local server flow (opens browser). prompt=consent forces Google to
        # issue a NEW refresh token even when the app was consented before —
        # required when adding a scope such as Sheets.
        creds = flow.run_local_server(
            port=port, open_browser=True, prompt="consent", access_type="offline"
        )
    except Exception as e:  # noqa: BLE001 — any local-server failure → manual flow
        # Manual fallback (google-auth-oauthlib >= 1.0 removed run_console):
        # print the URL, user approves, browser lands on an unreachable
        # localhost URL, user pastes that URL back here.
        print(f"[sudodocs] local server flow unavailable ({e}); using manual flow", file=sys.stderr)
        os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
        flow.redirect_uri = f"http://localhost:{port or 8765}/"
        auth_url, _ = flow.authorization_url(prompt="consent", access_type="offline")
        print(
            "\nOpen this URL in a browser and approve access:\n\n"
            f"  {auth_url}\n\n"
            "After approving, the browser will try to load a localhost URL that fails. "
            "Copy that FULL URL from the address bar and paste it here.",
            file=sys.stderr,
        )
        redirected = input("Redirected URL: ").strip()
        flow.fetch_token(authorization_response=redirected)
        creds = flow.credentials

    granted = list(getattr(creds, "granted_scopes", None) or creds.scopes or [])
    return creds.refresh_token, granted


def _exit_error(code: str, message: str) -> None:
    """Print structured error and exit."""
    print(json.dumps({"error": code, "message": message}), file=sys.stderr)
    sys.exit(2)
