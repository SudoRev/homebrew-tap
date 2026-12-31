"""Theme commands — list, view, assets, get/update individual assets, and publish.

Examples:
    sudoshop theme list
    sudoshop theme view 123456789
    sudoshop theme assets 123456789
    sudoshop theme get-asset 123456789 config/settings_data.json
    sudoshop theme update-asset 123456789 config/settings_data.json --value '...'
    sudoshop theme update-asset 123456789 config/settings_data.json --file settings.json
    sudoshop theme publish 123456789
"""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import typer

from sudoshop.client import get_client
from sudoshop.models.theme import Theme, ThemeAsset
from sudoshop.output import Format, output_result

theme_app = typer.Typer(help="Theme management — list, view, assets, publish.")


@theme_app.command("list")
def list_themes(
    limit: int = typer.Option(50, "--limit", "-l", help="Max themes to return."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """List all themes in the store."""
    client = get_client()
    data = client.graphql("""
        {
            themes(first: 50) {
                nodes {
                    id
                    name
                    role
                    createdAt
                    updatedAt
                }
            }
        }
    """)
    nodes = data.get("themes", {}).get("nodes", [])
    # Map GraphQL camelCase to snake_case for model
    themes = []
    for node in nodes[:limit]:
        themes.append(Theme.from_shopify({
            "id": int(client.from_gid(node.get("id", "0"))),
            "name": node.get("name", ""),
            "role": node.get("role", "").lower(),
            "created_at": node.get("createdAt", ""),
            "updated_at": node.get("updatedAt", ""),
        }))
    result = [t.summary() for t in themes]
    output_result(result, format=format, json_fields=json_fields,
                  columns=["id", "name", "role", "created_at", "updated_at"])


@theme_app.command()
def view(
    theme_id: str = typer.Argument(..., help="Theme ID (numeric)."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """View details of a single theme (via REST)."""
    client = get_client()
    data = client.rest_get(f"/themes/{theme_id}.json")
    raw = data.get("theme", {})
    theme = Theme.from_shopify(raw)
    output_result(theme.summary(), format=format, json_fields=json_fields)


@theme_app.command()
def assets(
    theme_id: str = typer.Argument(..., help="Theme ID (numeric)."),
    limit: int = typer.Option(250, "--limit", "-l", help="Max assets to return."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """List assets for a theme (via REST)."""
    client = get_client()
    data = client.rest_get(f"/themes/{theme_id}/assets.json")
    raw_assets = data.get("assets", [])
    assets_list = [ThemeAsset.from_shopify(a).summary() for a in raw_assets[:limit]]
    output_result(assets_list, format=format, json_fields=json_fields,
                  columns=["key", "content_type", "size", "updated_at"])


@theme_app.command("get-asset")
def get_asset(
    theme_id: str = typer.Argument(..., help="Theme ID (numeric)."),
    asset_key: str = typer.Argument(..., help="Asset key, e.g. 'config/settings_data.json'."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Get a single theme asset's content (via REST)."""
    client = get_client()
    data = client.rest_get(
        f"/themes/{theme_id}/assets.json",
        params={"asset[key]": asset_key},
    )
    raw = data.get("asset", {})
    result = {
        "key": raw.get("key", ""),
        "value": raw.get("value", ""),
        "content_type": raw.get("content_type", ""),
        "size": raw.get("size"),
        "updated_at": raw.get("updated_at", ""),
    }
    output_result(result, format=format, json_fields=json_fields)


@theme_app.command("update-asset")
def update_asset(
    theme_id: str = typer.Argument(..., help="Theme ID (numeric)."),
    asset_key: str = typer.Argument(..., help="Asset key, e.g. 'config/settings_data.json'."),
    value: str | None = typer.Option(
        None, "--value", "-v", help="Asset value as a string (for small payloads)."
    ),
    file: Path | None = typer.Option(
        None, "--file", help="Path to a file whose content will be used as the asset value."
    ),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Update (upload) a single theme asset (via REST PUT).

    Provide either --value with inline content or --file with a path to read from.
    """
    if not value and not file:
        raise typer.BadParameter("Provide either --value or --file.")
    if value and file:
        raise typer.BadParameter("Provide either --value or --file, not both.")

    if file:
        value = file.read_text(encoding="utf-8")

    client = get_client()
    data = client.rest_put(
        f"/themes/{theme_id}/assets.json",
        json={"asset": {"key": asset_key, "value": value}},
    )
    raw = data.get("asset", {})
    result = {
        "key": raw.get("key", ""),
        "content_type": raw.get("content_type", ""),
        "size": raw.get("size"),
        "updated_at": raw.get("updated_at", ""),
        "message": f"Asset '{asset_key}' updated successfully.",
    }
    output_result(result, format=format, json_fields=json_fields)


@theme_app.command()
def publish(
    theme_id: str = typer.Argument(..., help="Theme ID (numeric) to publish."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Publish a theme (make it the live theme via REST PUT)."""
    client = get_client()
    data = client.rest_put(
        f"/themes/{theme_id}.json",
        json={"theme": {"role": "main"}},
    )
    raw = data.get("theme", {})
    theme = Theme.from_shopify(raw)
    result = theme.summary()
    result["published"] = True
    output_result(result, format=format, json_fields=json_fields)


# theme-kit-access proxy: Theme Access app shptka_* tokens are NOT valid
# against <store>.myshopify.com/admin/api/...; the Shopify CLI routes them
# through https://theme-kit-access.shopifyapps.com/cli/admin/api/<version>/graphql.json
# (the X-Shopify-Shop header carries the store domain). See Shopify CLI issue #6168.
_THEME_KIT_PROXY = "https://theme-kit-access.shopifyapps.com/cli/admin/api"


@theme_app.command("verify-access")
def verify_access(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Verify SHOPIFY_THEME_ACCESS_PASSWORD (shptka_*) authenticates against the store.

    Theme Access tokens cannot be verified by hitting the Admin API directly
    (a curl against <store>.myshopify.com always 401s, even for valid tokens).
    This command runs the only valid canary: a themes() GraphQL query through
    the theme-kit-access proxy, which is exactly what `shopify theme list` uses.
    """
    password = os.environ.get("SHOPIFY_THEME_ACCESS_PASSWORD", "")
    store_url = os.environ.get("SHOPIFY_STORE_URL", "").rstrip("/")
    api_version = os.environ.get("SHOPIFY_API_VERSION", "2026-01")

    if not password:
        result = {
            "check": "theme-access",
            "status": "fail",
            "message": (
                "SHOPIFY_THEME_ACCESS_PASSWORD not set in .env. "
                "Install https://apps.shopify.com/theme-access on the store, "
                "send yourself an invite, and paste the shptka_* into .env."
            ),
        }
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    if not store_url:
        result = {"check": "theme-access", "status": "fail", "message": "SHOPIFY_STORE_URL not set in .env."}
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    shop_domain = store_url.replace("https://", "").replace("http://", "")
    url = f"{_THEME_KIT_PROXY}/{api_version}/graphql.json"
    headers = {
        "X-Shopify-Shop": shop_domain,
        "X-Shopify-Access-Token": password,
        "Content-Type": "application/json",
    }
    query = "{ themes(first: 5) { nodes { id name role } } }"

    try:
        resp = httpx.post(url, headers=headers, json={"query": query}, timeout=15.0)
    except httpx.HTTPError as exc:
        result = {"check": "theme-access", "status": "fail", "message": f"Network error contacting theme-kit-access proxy: {exc}"}
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    if resp.status_code != 200:
        result = {
            "check": "theme-access",
            "status": "fail",
            "message": (
                f"HTTP {resp.status_code} from theme-kit-access proxy. "
                "The shptka_* password is invalid, expired (7-day TTL unless renewed), "
                "or was generated against a different store. Re-issue from the "
                f"Theme Access app on https://admin.shopify.com/store/{shop_domain.replace('.myshopify.com','')}/apps."
            ),
        }
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    body = resp.json()
    if "errors" in body and body["errors"]:
        result = {
            "check": "theme-access",
            "status": "fail",
            "message": "; ".join(e.get("message", "") for e in body["errors"]),
        }
        output_result(result, format=format, json_fields=json_fields)
        raise typer.Exit(code=1)

    nodes = body.get("data", {}).get("themes", {}).get("nodes", [])
    result = {
        "check": "theme-access",
        "status": "ok",
        "message": f"shptka_* valid — listed {len(nodes)} theme(s) on {shop_domain}",
        "themes": [{"id": client_id_from_gid(n.get("id", "")), "name": n.get("name", ""), "role": n.get("role", "").lower()} for n in nodes],
    }
    output_result(result, format=format, json_fields=json_fields)


def client_id_from_gid(gid: str) -> str:
    """Strip the GID prefix to get a numeric id (e.g. gid://shopify/OnlineStoreTheme/123 → 123)."""
    if "/" in gid:
        return gid.rsplit("/", 1)[-1]
    return gid
