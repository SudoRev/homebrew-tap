"""Authentication commands — login and status check.

Examples:
    sudoshop auth login      # OAuth flow to get access token
    sudoshop auth status     # Check current credentials and API connectivity
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import typer

from sudoshop.config import get_config
from sudoshop.output import Format, output_error, output_result

auth_app = typer.Typer(help="Authentication — login and credential status.")


def _write_token_to_env(env_path: Path, token: str) -> tuple[bool, str]:
    """Write SHOPIFY_ACCESS_TOKEN=<token> into env_path.

    Replaces the existing line if present; otherwise appends.
    Returns (ok, action) where action is 'updated' | 'appended' | 'created'.
    """
    line = f"SHOPIFY_ACCESS_TOKEN={token}\n"
    if not env_path.exists():
        env_path.write_text(line)
        return True, "created"

    text = env_path.read_text()
    lines = text.splitlines(keepends=True)
    found = False
    for i, ln in enumerate(lines):
        if ln.strip().startswith("SHOPIFY_ACCESS_TOKEN="):
            lines[i] = line
            found = True
            break

    if found:
        env_path.write_text("".join(lines))
        return True, "updated"

    if text and not text.endswith("\n"):
        text += "\n"
    env_path.write_text(text + line)
    return True, "appended"


@auth_app.command("url")
def auth_url() -> None:
    """Print the Shopify OAuth authorization URL on stdout (no server).

    Used by the bin/sudoshop wrapper to show the URL on the host before
    launching the in-container login flow, so the host can offer
    clipboard/open shortcuts the container can't.

    The URL carries a per-login state. For the later `auth login` process to
    accept the callback, set $SUDOSHOP_OAUTH_STATE to the same fresh random
    value (32+ characters) for both commands. Without it this prints a URL
    with a one-off state that no other process will accept.
    """
    from sudoshop.auth import build_auth_url, resolve_oauth_state

    url, _ = build_auth_url(resolve_oauth_state())
    print(url)


@auth_app.command("login")
def auth_login(
    env_file: str | None = typer.Option(
        None,
        "--env-file",
        help="Path to .env file to update with SHOPIFY_ACCESS_TOKEN. "
             "Defaults to $SUDOSHOP_ENV_FILE if set, else just prints the token.",
    ),
) -> None:
    """Run the Shopify OAuth flow to get an access token.

    Opens a browser to authorize the app on your store. After approval,
    the token is captured via the local callback server. If --env-file
    (or $SUDOSHOP_ENV_FILE) is provided, the token is written directly
    into that .env file — no copy/paste needed.

    Requires SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, and
    SHOPIFY_STORE_URL to be set in .env.
    """
    from sudoshop.auth import run_oauth_login_flow

    try:
        access_token = run_oauth_login_flow()
    except SystemExit:
        raise
    except Exception as e:
        output_error(
            error="AUTH_LOGIN_FAILED",
            message=f"OAuth login flow failed: {e}",
        )
        return

    target = env_file or os.environ.get("SUDOSHOP_ENV_FILE")
    write_result: dict[str, str] | None = None
    if target:
        try:
            ok, action = _write_token_to_env(Path(target), access_token)
            write_result = {"path": target, "action": action}
            print(
                f"\n  ✓ {action.capitalize()} SHOPIFY_ACCESS_TOKEN in {target}",
                file=sys.stderr,
            )
        except Exception as e:
            write_result = {"path": target, "error": str(e)}
            print(
                f"\n  ✗ Failed to write {target}: {e}\n"
                f"  Add manually: SHOPIFY_ACCESS_TOKEN={access_token}",
                file=sys.stderr,
            )

    payload: dict = {"status": "success", "access_token": access_token}
    if write_result:
        payload["env_file"] = write_result
    print(json.dumps(payload))

    if not target:
        print(
            f"\nAdd this to your .env:\n\n"
            f"  SHOPIFY_ACCESS_TOKEN={access_token}\n"
            f"\n(Tip: pass --env-file=/app/.env or set SUDOSHOP_ENV_FILE to auto-write.)\n",
            file=sys.stderr,
        )


@auth_app.command("status")
def auth_status(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Show current authentication status and verify API access.

    Checks whether credentials are configured, tests connectivity
    to the Shopify Admin API, and shows store info if connected.
    """
    config = get_config()

    result: dict = {
        "store_url": config.store_url or "(not set)",
        "access_token_set": bool(config.access_token),
        "client_id_set": bool(config.client_id),
        "client_secret_set": bool(config.client_secret),
        "api_version": config.api_version,
        "api_access": False,
        "store_name": None,
    }

    if not config.store_url or not config.access_token:
        result["message"] = (
            "Credentials incomplete. Set SHOPIFY_STORE_URL and "
            "SHOPIFY_ACCESS_TOKEN in .env. Run 'sudoshop auth login' to get a token."
        )
        output_result(result, format=format, json_fields=json_fields)
        return

    # Test API connectivity
    try:
        from sudoshop.client import get_client
        client = get_client()
        data = client.graphql("{ shop { name myshopifyDomain plan { displayName } } }")
        shop = data.get("shop", {})
        result["api_access"] = True
        result["store_name"] = shop.get("name", "")
        result["domain"] = shop.get("myshopifyDomain", "")
        result["plan"] = shop.get("plan", {}).get("displayName", "")
    except SystemExit:
        result["api_access"] = False
        result["message"] = "Failed to connect — check credentials"
    except Exception as e:
        result["api_access"] = False
        result["api_error"] = str(e)

    output_result(result, format=format, json_fields=json_fields)
