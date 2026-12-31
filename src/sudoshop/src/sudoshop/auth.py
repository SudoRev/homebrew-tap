"""Shopify OAuth credential flow for sudoshop CLI.

Shopify Custom Apps created via the Dev Dashboard use OAuth2 authorization
code grant to obtain an access token. The flow:

1. User runs `sudoshop auth login`
2. CLI opens browser to Shopify authorization URL
3. User approves the app in Shopify Admin
4. Shopify redirects to localhost with an authorization code
5. CLI exchanges the code for an access token
6. User saves the token to .env as SHOPIFY_ACCESS_TOKEN

After that, all CLI calls use the static access token — no refresh needed.
Shopify access tokens for Custom Apps do not expire.
"""

from __future__ import annotations

import hmac
import http.server
import json
import os
import secrets
import sys
import time
import urllib.parse
import webbrowser
from typing import Any

import httpx

from sudoshop.config import get_config

# The OAuth `state` value is a fresh random string for every login. It goes
# out in the authorization URL, and the callback is accepted only when it
# carries the same string back, so a forged callback (which cannot know it) is
# refused before any code is exchanged.
#
# A login that runs as two processes (a host wrapper prints the URL from
# `sudoshop auth url`, then a container runs `sudoshop auth login` to listen) must
# hand the same per-login value to both through this variable. Set it fresh
# for each login; never store it in .env, or it becomes a fixed value again.
# `auth login` reads it only when the wrapper flag below is also set, so a
# value left in .env or the shell cannot pin a plain `sudoshop auth login`.
OAUTH_STATE_ENV = "SUDOSHOP_OAUTH_STATE"
WRAPPER_SHOWS_URL_ENV = "SUDOSHOP_URL_HANDLED_BY_WRAPPER"
_MIN_STATE_LENGTH = 32

# How long the callback listener waits, in total, for this login's callback.
_CALLBACK_TIMEOUT_S = 120


def new_oauth_state() -> str:
    """Return a fresh random state value for one login."""
    return secrets.token_urlsafe(32)


def resolve_oauth_state() -> str:
    """Return the state for this login.

    Uses the value handed over in $SUDOSHOP_OAUTH_STATE when set (it must be at
    least 32 characters), otherwise makes a fresh one.
    """
    handed_over = os.environ.get(OAUTH_STATE_ENV, "")
    if not handed_over:
        return new_oauth_state()
    if len(handed_over) < _MIN_STATE_LENGTH:
        _exit_error(
            "AUTH_STATE_TOO_SHORT",
            f"{OAUTH_STATE_ENV} must be a random value of at least "
            f"{_MIN_STATE_LENGTH} characters, made fresh for each login.",
        )
    return handed_over


def state_matches(expected: str, received: str | None) -> bool:
    """True when the callback's state equals this login's, compared in constant time."""
    if not received:
        return False
    return hmac.compare_digest(expected.encode(), received.encode())


def build_auth_url(state: str) -> tuple[str, str]:
    """Construct the Shopify OAuth authorization URL carrying `state`.

    Returns (auth_url, store_url) or exits with a structured error if
    required config is missing.
    """
    config = get_config()

    if not config.client_id:
        _exit_error(
            "AUTH_MISSING_CLIENT_ID",
            "SHOPIFY_CLIENT_ID is required for OAuth login. "
            "Find it in Dev Dashboard > Settings > Credentials.",
        )
    if not config.client_secret:
        _exit_error(
            "AUTH_MISSING_CLIENT_SECRET",
            "SHOPIFY_CLIENT_SECRET is required for OAuth login. "
            "Find it in Dev Dashboard > Settings > Credentials.",
        )
    if not config.store_url:
        _exit_error(
            "AUTH_MISSING_STORE_URL",
            "SHOPIFY_STORE_URL is required. Set it in .env "
            "(e.g., https://your-store.myshopify.com).",
        )

    scopes = ",".join(_OAUTH_SCOPES)
    redirect_uri = "http://localhost:19456/callback"
    store_url = config.store_url.rstrip("/")
    auth_url = (
        f"{store_url}/admin/oauth/authorize"
        f"?client_id={config.client_id}"
        f"&scope={scopes}"
        f"&redirect_uri={urllib.parse.quote(redirect_uri, safe='')}"
        f"&state={urllib.parse.quote(state, safe='')}"
    )
    return auth_url, store_url


_OAUTH_SCOPES = [
    "read_products", "write_products",
    "read_orders", "write_orders", "read_all_orders",
    "read_customers", "write_customers",
    "read_inventory", "write_inventory",
    "read_content", "write_content",
    "read_themes", "write_themes", "write_theme_code",
    "read_reports", "read_analytics",
    "read_price_rules", "write_price_rules",
    "read_discounts", "write_discounts",
    "read_fulfillments", "write_fulfillments",
    "read_locations", "write_locations",
    "read_metaobjects", "write_metaobjects",
    "read_metaobject_definitions", "write_metaobject_definitions",
    "read_online_store_pages", "write_online_store_pages",
    "read_online_store_navigation", "write_online_store_navigation",
    "read_draft_orders", "write_draft_orders",
    "read_files", "write_files",
    "read_locales", "write_locales",
    "read_publications", "write_publications",
    "read_shipping", "write_shipping",
    "read_returns", "write_returns",
    "read_marketing_events", "write_marketing_events",
    "read_customer_events",
    "read_legal_policies", "write_legal_policies",
    "read_gift_cards", "write_gift_cards",
    "read_channels", "write_channels",
    "read_checkouts", "write_checkouts",
    "read_resource_feedbacks", "write_resource_feedbacks",
    "read_merchant_managed_fulfillment_orders", "write_merchant_managed_fulfillment_orders",
    "read_script_tags", "write_script_tags",
    "read_custom_pixels", "write_custom_pixels",
    "read_pixels", "write_pixels",
    "read_checkout_branding_settings", "write_checkout_branding_settings",
    "read_translations", "write_translations",
    "read_inventory_shipments", "write_inventory_shipments",
    "read_inventory_transfers", "write_inventory_transfers",
    "read_assigned_fulfillment_orders", "write_assigned_fulfillment_orders",
    "read_third_party_fulfillment_orders", "write_third_party_fulfillment_orders",
    "read_product_listings", "write_product_listings",
    "read_product_feeds", "write_product_feeds",
    "read_markets", "write_markets",
    "read_apps", "read_audit_events",
    "read_customer_merge", "write_customer_merge",
    "read_discovery", "write_discovery",
    "read_marketing_integrated_campaigns", "write_marketing_integrated_campaigns",
    "read_cart_transforms", "write_cart_transforms",
    "read_validations", "write_validations",
    "read_purchase_options", "write_purchase_options",
    "read_payment_terms", "write_payment_terms",
    "read_customer_payment_methods",
    # Unauthenticated (Storefront API) scopes — must mirror the deployed
    # earlbear-shopify-app-cli/shopify.app.toml [access_scopes].scopes. The
    # OAuth grant must carry these or the Admin token can't call
    # storefrontAccessTokenCreate (ACCESS_DENIED) nor mint a Storefront token
    # that inherits them. See reference_app_cli_toolchain.
    "unauthenticated_read_product_listings",
    "unauthenticated_read_product_inventory",
    "unauthenticated_read_product_tags",
    "unauthenticated_read_content",
    "unauthenticated_read_checkouts",
    "unauthenticated_write_checkouts",
    "unauthenticated_read_selling_plans",
]


def run_oauth_login_flow() -> str:
    """Run the Shopify OAuth authorization code flow.

    Opens a browser for the user to authorize the app, captures the
    authorization code via a local HTTP server, exchanges it for an
    access token, and returns the token.

    The state is made fresh here and used for both the URL and the callback
    check. Only when a wrapper shows the URL itself
    ($SUDOSHOP_URL_HANDLED_BY_WRAPPER) and hands over its state
    ($SUDOSHOP_OAUTH_STATE) is that handed-over value used instead.
    """
    wrapper_shows_url = bool(os.environ.get(WRAPPER_SHOWS_URL_ENV))
    state_handed_over = wrapper_shows_url and bool(os.environ.get(OAUTH_STATE_ENV))
    state = resolve_oauth_state() if state_handed_over else new_oauth_state()
    auth_url, store_url = build_auth_url(state)
    config = get_config()

    # Capture the authorization code via local HTTP server. A callback without
    # this login's state is answered 400 and otherwise ignored: the listener
    # keeps waiting, so a stray request, a forged one, or a stale URL opened by
    # mistake cannot end the login before the real callback arrives.
    auth_code: dict[str, str | None] = {"code": None, "error": None}
    refused: list[int] = []

    class CallbackHandler(http.server.BaseHTTPRequestHandler):
        # A connection that sends nothing must not hold the one-at-a-time
        # listener past its deadline.
        timeout = 10

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)

            received_state = params.get("state", [None])[0]
            if not state_matches(state, received_state):
                # Never echo either value: the expected one is the secret.
                refused.append(1)
                print(
                    "Refused a callback that did not carry this login's state; "
                    "still waiting for the right one.",
                    file=sys.stderr,
                    flush=True,
                )
                self.send_response(400)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<h1>Error: State mismatch</h1>")
                return

            code = params.get("code", [None])[0]
            if code:
                auth_code["code"] = code
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(
                    b"<h1>Authorization successful!</h1>"
                    b"<p>You can close this tab and return to the terminal.</p>"
                )
            else:
                error = params.get("error", ["unknown"])[0]
                auth_code["error"] = f"Authorization denied: {error}"
                self.send_response(400)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(f"<h1>Error: {error}</h1>".encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass  # Suppress HTTP server logs

    # Bind to 0.0.0.0 when running under the Docker wrapper (which publishes :19456
    # to the host); otherwise loopback-only. The wrapper sets OAUTH_BIND_HOST=0.0.0.0
    # exclusively for `sudoshop auth` invocations.
    bind_host = os.environ.get("OAUTH_BIND_HOST", "localhost")
    server = http.server.HTTPServer((bind_host, 19456), CallbackHandler)

    # Open browser. When running under Docker, the wrapper publishes :19456 to the
    # host but webbrowser.open inside the container can't actually open the host's
    # browser — so we print the URL prominently and rely on the user to click it.
    # The wrapper (host-side) is responsible for showing the URL and the
    # copy/open prompt — it has clipboard access we don't. We only print
    # a quiet status line so the user sees the container is listening.
    #
    # The wrapper's URL only works when it handed this process the same state
    # through $SUDOSHOP_OAUTH_STATE. If it did not, its URL carries another
    # state and the callback would be refused, so print the right URL here.
    if not state_handed_over:
        if wrapper_shows_url:
            print(
                f"\nThe wrapper did not pass {OAUTH_STATE_ENV}, so the URL it "
                "printed will be refused. Use this one instead.",
                file=sys.stderr,
            )
        # Standalone invocation (no wrapper): print URL here as a fallback.
        print(f"\nOpen this URL in your browser to authorize:\n\n  {auth_url}\n", file=sys.stderr)
        try:
            webbrowser.open(auth_url)
        except Exception:
            pass
    print(
        "Listening for callback on http://localhost:19456/callback (120s timeout)...",
        file=sys.stderr,
        flush=True,
    )

    deadline = time.monotonic() + _CALLBACK_TIMEOUT_S
    try:
        while auth_code["code"] is None and auth_code["error"] is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            server.timeout = remaining
            server.handle_request()
    finally:
        server.server_close()

    if auth_code["error"]:
        _exit_error("AUTH_DENIED", str(auth_code["error"]))

    if not auth_code["code"]:
        if refused:
            _exit_error(
                "AUTH_STATE_MISMATCH",
                "State mismatch: no callback carried this login's state, so "
                "none was accepted. Start the login again and open the URL it "
                "prints.",
            )
        _exit_error("AUTH_NO_CODE", "No authorization code received. Try again.")

    # Exchange the authorization code for an access token
    token_url = f"{store_url}/admin/oauth/access_token"
    resp = httpx.post(
        token_url,
        json={
            "client_id": config.client_id,
            "client_secret": config.client_secret,
            "code": auth_code["code"],
        },
        timeout=30.0,
    )

    if not resp.is_success:
        _exit_error(
            "AUTH_TOKEN_EXCHANGE_FAILED",
            f"Token exchange failed ({resp.status_code}): {resp.text}",
        )

    token_data = resp.json()
    access_token = token_data.get("access_token", "")

    if not access_token:
        _exit_error("AUTH_NO_TOKEN", f"No access_token in response: {token_data}")

    return access_token


def _exit_error(code: str, message: str) -> None:
    """Print structured error and exit."""
    print(json.dumps({"error": code, "message": message}), file=sys.stderr)
    sys.exit(2)
