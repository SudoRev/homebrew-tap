"""Shop commands — store info, health check, and policies.

Examples:
    sudoshop shop info
    sudoshop shop health
    sudoshop shop policies
"""

from __future__ import annotations

import typer

from sudoshop.client import get_client
from sudoshop.output import Format, output_result

shop_app = typer.Typer(help="Store info and health check.")


@shop_app.command()
def info(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Show store information (name, plan, domain, email, currency)."""
    client = get_client()
    data = client.graphql("""
        {
            shop {
                name
                email
                myshopifyDomain
                primaryDomain { url host }
                plan { displayName partnerDevelopment shopifyPlus }
                currencyCode
                timezoneAbbreviation
                ianaTimezone
                weightUnit
                billingAddress { country countryCodeV2 province city }
            }
        }
    """)
    shop = data.get("shop", {})
    result = {
        "name": shop.get("name", ""),
        "email": shop.get("email", ""),
        "myshopify_domain": shop.get("myshopifyDomain", ""),
        "primary_domain": shop.get("primaryDomain", {}).get("url", ""),
        "plan": shop.get("plan", {}).get("displayName", ""),
        "partner_development": shop.get("plan", {}).get("partnerDevelopment", False),
        "shopify_plus": shop.get("plan", {}).get("shopifyPlus", False),
        "currency": shop.get("currencyCode", ""),
        "timezone": shop.get("ianaTimezone", ""),
        "timezone_abbr": shop.get("timezoneAbbreviation", ""),
        "weight_unit": shop.get("weightUnit", ""),
        "country": shop.get("billingAddress", {}).get("country", ""),
    }
    output_result(result, format=format, json_fields=json_fields)


@shop_app.command()
def health(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Quick connectivity check against the Shopify store."""
    client = get_client()
    data = client.graphql("{ shop { name myshopifyDomain plan { displayName } } }")
    shop = data.get("shop", {})
    result = {
        "status": "ok",
        "store": shop.get("name", ""),
        "domain": shop.get("myshopifyDomain", ""),
        "plan": shop.get("plan", {}).get("displayName", ""),
        "api_version": client.api_version,
    }
    output_result(result, format=format, json_fields=json_fields)


@shop_app.command()
def policies(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """List store policies (privacy, terms of service, refund, shipping)."""
    client = get_client()
    data = client.rest_get("/policies.json")
    raw_policies = data.get("policies", [])
    policies_list = []
    for policy in raw_policies:
        policies_list.append({
            "type": policy.get("title", ""),
            "title": policy.get("title", ""),
            "url": policy.get("url", ""),
        })
    output_result(policies_list, format=format, json_fields=json_fields,
                  columns=["type", "title", "url"])


@shop_app.command()
def doctor(
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
) -> None:
    """Run all auth canaries: OAuth (shop health), Theme Access, storefront password.

    Each check runs independently; one failure does not abort the others. Exit
    code is the count of failed checks (0 = all green). Use to diagnose .env
    state before kicking off deploy or smoke runs.
    """
    from sudoshop.client import ShopifyError

    checks: list[dict] = []

    # 1. OAuth — same query as `shop health`. Failure here means
    #    SHOPIFY_ACCESS_TOKEN is missing, expired, or wrong store.
    try:
        client = get_client()
        data = client.graphql("{ shop { name myshopifyDomain plan { displayName } } }")
        shop = data.get("shop", {})
        checks.append({
            "check": "oauth",
            "status": "ok",
            "message": f"OAuth token valid — store '{shop.get('name','')}' on plan '{shop.get('plan',{}).get('displayName','')}'",
        })
    except ShopifyError as exc:
        checks.append({
            "check": "oauth",
            "status": "fail",
            "message": (
                f"Admin API rejected token (HTTP {exc.status_code}): {exc.message}. "
                "Run `./bin/sudoshop auth login` to refresh, or check SHOPIFY_ACCESS_TOKEN in .env."
            ),
        })
    except SystemExit:
        # get_client() exits when config is missing. Convert to a soft check failure
        # so the other doctor checks still run.
        checks.append({
            "check": "oauth",
            "status": "fail",
            "message": "Required Shopify config missing in .env. See `sudoshop --help` and .env.example.",
        })

    # 2. Theme Access — proxy GraphQL call, same canary as `theme verify-access`.
    #    Pulled in lazily so the import doesn't trigger if just running doctor.
    import os as _os
    import httpx as _httpx
    from sudoshop.commands.theme import _THEME_KIT_PROXY  # type: ignore[attr-defined]

    pw = _os.environ.get("SHOPIFY_THEME_ACCESS_PASSWORD", "")
    store_url = _os.environ.get("SHOPIFY_STORE_URL", "").rstrip("/")
    api_version = _os.environ.get("SHOPIFY_API_VERSION", "2026-01")
    shop_domain = store_url.replace("https://", "").replace("http://", "")

    if not pw:
        checks.append({
            "check": "theme-access",
            "status": "fail",
            "message": "SHOPIFY_THEME_ACCESS_PASSWORD not set. Install https://apps.shopify.com/theme-access and paste shptka_* into .env.",
        })
    elif not shop_domain:
        checks.append({"check": "theme-access", "status": "fail", "message": "SHOPIFY_STORE_URL not set in .env."})
    else:
        try:
            r = _httpx.post(
                f"{_THEME_KIT_PROXY}/{api_version}/graphql.json",
                headers={
                    "X-Shopify-Shop": shop_domain,
                    "X-Shopify-Access-Token": pw,
                    "Content-Type": "application/json",
                },
                json={"query": "{ themes(first: 1) { nodes { id } } }"},
                timeout=15.0,
            )
            if r.status_code == 200 and "errors" not in r.json():
                checks.append({"check": "theme-access", "status": "ok", "message": f"shptka_* valid on {shop_domain}"})
            else:
                checks.append({
                    "check": "theme-access",
                    "status": "fail",
                    "message": f"theme-kit-access proxy returned HTTP {r.status_code} — re-issue shptka_* (7-day TTL).",
                })
        except _httpx.HTTPError as exc:
            checks.append({"check": "theme-access", "status": "fail", "message": f"Network error: {exc}"})

    # 3. Storefront password — POST /password then fetch / and inspect.
    import re as _re
    sp = _os.environ.get("STOREFRONT_PASSWORD", "")
    password_form_re = _re.compile(
        r'form_type=["\']storefront_password|name=["\']password["\'][^>]*type=["\']password',
        _re.IGNORECASE,
    )
    if not sp:
        checks.append({
            "check": "storefront-password",
            "status": "fail",
            "message": "STOREFRONT_PASSWORD not set. Find it at Admin → Online Store → Preferences → Password protection.",
        })
    elif not shop_domain:
        checks.append({"check": "storefront-password", "status": "fail", "message": "SHOPIFY_STORE_URL not set in .env."})
    else:
        try:
            with _httpx.Client(timeout=15.0, follow_redirects=True) as c:
                c.post(
                    f"https://{shop_domain}/password",
                    data={"form_type": "storefront_password", "utf8": "✓", "password": sp},
                )
                verify = c.get(f"https://{shop_domain}/")
            final_url = str(verify.url)
            still_gated = final_url.endswith("/password") or bool(password_form_re.search(verify.text))
            if still_gated:
                checks.append({
                    "check": "storefront-password",
                    "status": "fail",
                    "message": f"Password did not unlock the store (final url: {final_url}).",
                })
            else:
                checks.append({"check": "storefront-password", "status": "ok", "message": f"Gate opens on {shop_domain}"})
        except _httpx.HTTPError as exc:
            checks.append({"check": "storefront-password", "status": "fail", "message": f"Network error: {exc}"})

    failures = sum(1 for c in checks if c["status"] != "ok")
    summary = {
        "doctor": "ok" if failures == 0 else "fail",
        "passed": len(checks) - failures,
        "failed": failures,
        "checks": checks,
    }
    output_result(summary, format=format)
    if failures:
        raise typer.Exit(code=failures)
