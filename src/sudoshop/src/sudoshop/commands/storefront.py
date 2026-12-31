"""Storefront-side checks — password gate verification.

These commands hit the public storefront (not the Admin API). The only one
right now is `verify-password`, used by the test-shopify-theme smoke harness
and by `shop doctor` to confirm STOREFRONT_PASSWORD in .env actually unlocks
the store. See earlbear-operating-model "Auth-verification traps" for why
inspecting the storefront_digest cookie (now obsolete) doesn't work.

Examples:
    sudoshop storefront verify-password
"""

from __future__ import annotations

import os
import re

import httpx
import typer

from sudoshop.output import Format, output_result

storefront_app = typer.Typer(help="Storefront-side checks (password gate, etc).")


_PASSWORD_FORM_MARKERS = re.compile(
    r'form_type=["\']storefront_password|name=["\']password["\'][^>]*type=["\']password',
    re.IGNORECASE,
)


@storefront_app.command("verify-password")
def verify_password(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Verify STOREFRONT_PASSWORD in .env unlocks the storefront password gate.

    Shopify retired the storefront_digest cookie in favor of an opaque,
    undocumented _shopify_essential cookie. POST /password returns 302 on
    both success and failure, so the redirect target alone is not diagnostic.
    The only reliable canary is: POST password, fetch /, assert the response
    does not bounce to /password or render the password form.
    """
    password = os.environ.get("STOREFRONT_PASSWORD", "")
    store_url = os.environ.get("SHOPIFY_STORE_URL", "").rstrip("/")

    if not store_url:
        result = {"check": "storefront-password", "status": "fail", "message": "SHOPIFY_STORE_URL not set in .env."}
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    shop_domain = store_url.replace("https://", "").replace("http://", "")

    if not password:
        result = {
            "check": "storefront-password",
            "status": "fail",
            "message": (
                f"STOREFRONT_PASSWORD not set in .env. Find it at "
                f"https://admin.shopify.com/store/{shop_domain.replace('.myshopify.com','')}/online_store/preferences"
            ),
        }
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    with httpx.Client(timeout=15.0, follow_redirects=True) as client:
        try:
            # POST the password — sets cookies regardless of outcome.
            client.post(
                f"https://{shop_domain}/password",
                data={"form_type": "storefront_password", "utf8": "✓", "password": password},
            )
            # Fetch / and inspect — the actual canary.
            verify = client.get(f"https://{shop_domain}/")
        except httpx.HTTPError as exc:
            result = {"check": "storefront-password", "status": "fail", "message": f"Network error: {exc}"}
            output_result(result, format=format, json_fields=json_fields)
            raise typer.Exit(code=1)

    final_url = str(verify.url)
    still_gated = final_url.endswith("/password") or bool(_PASSWORD_FORM_MARKERS.search(verify.text))

    if still_gated:
        result = {
            "check": "storefront-password",
            "status": "fail",
            "message": (
                f"Password did not unlock the store (final url: {final_url}). "
                f"Re-check the value in .env against Admin → Online Store → Preferences → Password protection."
            ),
        }
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    result = {
        "check": "storefront-password",
        "status": "ok",
        "message": f"Storefront gate opens — fetched / without redirect to /password (final url: {final_url})",
    }
    output_result(result, format=format, json_fields=json_fields)
