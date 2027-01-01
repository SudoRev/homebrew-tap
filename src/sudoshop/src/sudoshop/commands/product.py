"""Product commands — list, view, create, update, delete, variants, images.

Examples:
    sudoshop product list
    sudoshop product list --status active --vendor "SudoRev"
    sudoshop product view 123456
    sudoshop product view my-product-handle
    sudoshop product create --title "New Product"
    sudoshop product update 123456 --title "Updated"
    sudoshop product delete 123456
    sudoshop product variants 123456
    sudoshop product images 123456
"""

from __future__ import annotations

import typer

from sudoshop.client import ShopifyClient, get_client
from sudoshop.models.product import Product, ProductVariant
from sudoshop.output import Format, output_result

product_app = typer.Typer(help="Product management.")

# ── GraphQL fragments ──

_PRODUCT_FIELDS = """
    id
    title
    handle
    status
    vendor
    productType
    tags
    totalInventory
    descriptionHtml
    createdAt
    updatedAt
    featuredImage { url altText width height }
    images(first: 5) { edges { node { url altText width height } } }
    totalVariants
    priceRangeV2 {
        minVariantPrice { amount currencyCode }
        maxVariantPrice { amount currencyCode }
    }
"""

_PRODUCT_LIST_FIELDS = """
    id
    title
    handle
    status
    vendor
    productType
    tags
    totalInventory
    featuredImage { url altText }
    totalVariants
    priceRangeV2 {
        minVariantPrice { amount currencyCode }
        maxVariantPrice { amount currencyCode }
    }
"""

_VARIANT_FIELDS = """
    id
    title
    sku
    price
    compareAtPrice
    inventoryQuantity
    inventoryItem {
        measurement {
            weight { value unit }
        }
    }
    barcode
    position
    availableForSale
"""

_IMAGE_FIELDS = """
    url
    altText
    width
    height
"""


# ── Commands ──


@product_app.command("list")
def list_products(
    status: str | None = typer.Option(None, "--status", "-s", help="Filter by status: active, draft, archived."),
    vendor: str | None = typer.Option(None, "--vendor", help="Filter by vendor name."),
    collection_id: str | None = typer.Option(None, "--collection-id", help="Filter by collection ID."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max products to return."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """List products with optional filters."""
    # Build query string for Shopify search syntax
    query_parts: list[str] = []
    if status:
        query_parts.append(f"status:{status}")
    if vendor:
        query_parts.append(f'vendor:"{vendor}"')
    if collection_id:
        gid = ShopifyClient.to_gid("Collection", collection_id)
        query_parts.append(f'collection_id:"{gid}"')

    query_str = " AND ".join(query_parts) if query_parts else None

    variables: dict = {"first": min(limit, 250)}
    if query_str:
        variables["query"] = query_str

    gql = f"""
        query listProducts($first: Int!, $after: String, $query: String) {{
            products(first: $first, after: $after, query: $query) {{
                edges {{
                    node {{
                        {_PRODUCT_LIST_FIELDS}
                    }}
                }}
                pageInfo {{ hasNextPage endCursor }}
            }}
        }}
    """

    client = get_client()
    nodes = client.graphql_paginated(
        gql, variables=variables, connection_path=["products"], max_results=limit,
    )
    products = [Product.from_shopify(n).summary() for n in nodes]
    output_result(
        products, format=format, json_fields=json_fields,
        columns=["id", "title", "handle", "status", "vendor", "price", "total_inventory"],
    )


@product_app.command("view")
def view_product(
    id_or_handle: str = typer.Argument(..., help="Product ID (numeric or GID) or handle."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """View detailed product information."""
    client = get_client()

    # Detect handle vs ID: handles are non-numeric and don't start with gid://
    is_handle = not id_or_handle.isdigit() and not id_or_handle.startswith("gid://")

    if is_handle:
        gql = f"""
            query productByHandle($handle: String!) {{
                productByHandle(handle: $handle) {{
                    {_PRODUCT_FIELDS}
                }}
            }}
        """
        data = client.graphql(gql, variables={"handle": id_or_handle})
        node = data.get("productByHandle")
    else:
        gid = ShopifyClient.to_gid("Product", id_or_handle)
        gql = f"""
            query getProduct($id: ID!) {{
                product(id: $id) {{
                    {_PRODUCT_FIELDS}
                }}
            }}
        """
        data = client.graphql(gql, variables={"id": gid})
        node = data.get("product")

    if not node:
        output_result({"error": "NOT_FOUND", "message": f"Product '{id_or_handle}' not found."}, format=format)
        raise typer.Exit(code=1)

    product = Product.from_shopify(node)
    output_result(product.detail(), format=format, json_fields=json_fields)


@product_app.command("create")
def create_product(
    title: str = typer.Option(..., "--title", "-t", help="Product title."),
    description: str | None = typer.Option(None, "--description", "-d", help="Product description (HTML)."),
    vendor: str | None = typer.Option(None, "--vendor", help="Vendor name."),
    product_type: str | None = typer.Option(None, "--product-type", help="Product type."),
    tags: str | None = typer.Option(None, "--tags", help="Comma-separated tags."),
    status: str | None = typer.Option(None, "--status", "-s", help="Status: active or draft."),
    price: str | None = typer.Option(None, "--price", help="Price for the default variant (e.g. '38.00')."),
    sku: str | None = typer.Option(None, "--sku", help="SKU for the default variant."),
    inventory: int | None = typer.Option(None, "--inventory", help="Initial on-hand quantity for the default variant. Requires inventory tracking + a location."),
    location: str | None = typer.Option(None, "--location", help="Location GID or numeric ID for inventory. Defaults to the first active location."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """Create a new product, optionally with price/sku/inventory on the default variant."""
    product_input: dict = {"title": title}
    if description is not None:
        product_input["descriptionHtml"] = description
    if vendor is not None:
        product_input["vendor"] = vendor
    if product_type is not None:
        product_input["productType"] = product_type
    if tags is not None:
        product_input["tags"] = [t.strip() for t in tags.split(",")]
    if status is not None:
        product_input["status"] = status.upper()

    gql = f"""
        mutation productCreate($product: ProductCreateInput!) {{
            productCreate(product: $product) {{
                product {{
                    {_PRODUCT_FIELDS}
                    variants(first: 1) {{
                        edges {{
                            node {{
                                id
                                inventoryItem {{ id }}
                            }}
                        }}
                    }}
                }}
                userErrors {{ field message }}
            }}
        }}
    """

    client = get_client()
    loc_gid = None
    if inventory is not None:
        # Before anything is made: a product left tracked with no count set can't be bought.
        loc_gid = _active_location_gid(client, location)
        if not loc_gid:
            why = f"Location {location} is not an active location of this store" if location else "No active location found"
            output_result(
                {"error": "NO_LOCATION", "message": f"{why}, so no product was created. Pass --location <id>."},
                format=format,
            )
            raise typer.Exit(code=1)
    data = client.graphql(gql, variables={"product": product_input})
    node = data.get("productCreate", {}).get("product")
    if not node:
        output_result({"error": "CREATE_FAILED", "message": "Product creation returned no product."}, format=format)
        raise typer.Exit(code=1)

    # If any variant-level fields were requested, patch the default variant + inventory.
    needs_variant_patch = price is not None or sku is not None or inventory is not None  # a count needs tracking on
    needs_inventory = inventory is not None
    variant_edges = (node.get("variants") or {}).get("edges") or []
    default_variant = variant_edges[0]["node"] if variant_edges else None

    if (needs_variant_patch or needs_inventory) and not default_variant:
        output_result(
            {"error": "NO_DEFAULT_VARIANT", "message": "Product created but no default variant returned — skipping price/inventory."},
            format=format,
        )
        raise typer.Exit(code=1)

    if needs_variant_patch and default_variant:
        variant_patch: dict = {"id": default_variant["id"]}
        if price is not None:
            variant_patch["price"] = price
        if sku is not None:
            # inventoryItem.sku is where SKU lives in 2026-01.
            variant_patch["inventoryItem"] = {"sku": sku, "tracked": True}
        elif needs_inventory:
            # Track inventory even if SKU wasn't provided, so inventory set works.
            variant_patch["inventoryItem"] = {"tracked": True}

        gql_v = """
            mutation productVariantsBulkUpdate($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
                productVariantsBulkUpdate(productId: $productId, variants: $variants) {
                    productVariants { id price sku inventoryItem { id tracked } }
                    userErrors { field message }
                }
            }
        """
        v_data = client.graphql(gql_v, variables={"productId": node["id"], "variants": [variant_patch]})
        v_errs = (v_data.get("productVariantsBulkUpdate") or {}).get("userErrors") or []
        if v_errs:
            output_result({"error": "VARIANT_UPDATE_FAILED", "userErrors": v_errs}, format=format)
            raise typer.Exit(code=1)

    if needs_inventory and default_variant:
        inv_item_gid = (default_variant.get("inventoryItem") or {}).get("id")
        if not inv_item_gid:
            output_result(
                {"error": "NO_INVENTORY_ITEM", "message": "Default variant has no inventoryItem — cannot set quantity."},
                format=format,
            )
            raise typer.Exit(code=1)

        # Inventory items default to not stocked at every location; activate first, then set.
        gql_act = """
            mutation inventoryActivate($inventoryItemId: ID!, $locationId: ID!) {
                inventoryActivate(inventoryItemId: $inventoryItemId, locationId: $locationId) {
                    inventoryLevel { id }
                    userErrors { field message }
                }
            }
        """
        client.graphql(gql_act, variables={"inventoryItemId": inv_item_gid, "locationId": loc_gid})

        gql_inv = """
            mutation inventorySetQuantities($input: InventorySetQuantitiesInput!) {
                inventorySetQuantities(input: $input) {
                    inventoryAdjustmentGroup { reason }
                    userErrors { field message }
                }
            }
        """
        inv_input = {
            "name": "available",
            "reason": "correction",
            "ignoreCompareQuantity": True,
            "quantities": [
                {"inventoryItemId": inv_item_gid, "locationId": loc_gid, "quantity": inventory},
            ],
        }
        inv_data = client.graphql(gql_inv, variables={"input": inv_input})
        inv_errs = (inv_data.get("inventorySetQuantities") or {}).get("userErrors") or []
        if inv_errs:
            output_result({"error": "INVENTORY_SET_FAILED", "userErrors": inv_errs}, format=format)
            raise typer.Exit(code=1)

    product = Product.from_shopify(node)
    output_result(product.detail(), format=format, json_fields=json_fields)


def _active_location_gid(client: ShopifyClient, location: str | None) -> str | None:
    """Return the GID of this location, or of the first active one; None when there is none, or it is not active."""
    if location:
        data = client.graphql(
            "query oneLocation($id: ID!) { location(id: $id) { id isActive } }",
            variables={"id": ShopifyClient.to_gid("Location", location)},
        )
        nodes = [data.get("location") or {}]
    else:
        data = client.graphql("query firstLocation { locations(first: 5) { edges { node { id isActive } } } }")
        nodes = [edge.get("node") or {} for edge in data.get("locations", {}).get("edges", [])]
    return next((node.get("id") for node in nodes if node.get("isActive")), None)


@product_app.command("update")
def update_product(
    id: str = typer.Argument(..., help="Product ID (numeric or GID)."),
    title: str | None = typer.Option(None, "--title", "-t", help="New title."),
    description: str | None = typer.Option(None, "--description", "-d", help="New description (HTML)."),
    vendor: str | None = typer.Option(None, "--vendor", help="New vendor."),
    product_type: str | None = typer.Option(None, "--product-type", help="New product type."),
    tags: str | None = typer.Option(None, "--tags", help="Comma-separated tags (replaces all)."),
    status: str | None = typer.Option(None, "--status", "-s", help="New status: active, draft, archived."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """Update an existing product."""
    gid = ShopifyClient.to_gid("Product", id)
    product_input: dict = {"id": gid}
    if title is not None:
        product_input["title"] = title
    if description is not None:
        product_input["descriptionHtml"] = description
    if vendor is not None:
        product_input["vendor"] = vendor
    if product_type is not None:
        product_input["productType"] = product_type
    if tags is not None:
        product_input["tags"] = [t.strip() for t in tags.split(",")]
    if status is not None:
        product_input["status"] = status.upper()

    gql = f"""
        mutation productUpdate($product: ProductUpdateInput!) {{
            productUpdate(product: $product) {{
                product {{
                    {_PRODUCT_FIELDS}
                }}
                userErrors {{ field message }}
            }}
        }}
    """

    client = get_client()
    data = client.graphql(gql, variables={"product": product_input})
    node = data.get("productUpdate", {}).get("product")
    if not node:
        output_result({"error": "UPDATE_FAILED", "message": "Product update returned no product."}, format=format)
        raise typer.Exit(code=1)

    product = Product.from_shopify(node)
    output_result(product.detail(), format=format, json_fields=json_fields)


@product_app.command("delete")
def delete_product(
    id: str = typer.Argument(..., help="Product ID (numeric or GID)."),
) -> None:
    """Delete a product."""
    gid = ShopifyClient.to_gid("Product", id)
    gql = """
        mutation productDelete($input: ProductDeleteInput!) {
            productDelete(input: $input) {
                deletedProductId
                userErrors { field message }
            }
        }
    """
    client = get_client()
    data = client.graphql(gql, variables={"input": {"id": gid}})
    deleted_id = data.get("productDelete", {}).get("deletedProductId", "")
    output_result({"deleted": True, "id": deleted_id})


@product_app.command("variants")
def list_variants(
    id: str = typer.Argument(..., help="Product ID (numeric or GID)."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max variants to return."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """List variants for a product."""
    gid = ShopifyClient.to_gid("Product", id)
    gql = f"""
        query productVariants($id: ID!, $first: Int!) {{
            product(id: $id) {{
                variants(first: $first) {{
                    edges {{
                        node {{
                            {_VARIANT_FIELDS}
                        }}
                    }}
                }}
            }}
        }}
    """

    client = get_client()
    data = client.graphql(gql, variables={"id": gid, "first": min(limit, 250)})
    product_data = data.get("product") or {}
    edges = product_data.get("variants", {}).get("edges", [])
    variants = [ProductVariant.from_shopify(e["node"]).summary() for e in edges]
    output_result(
        variants, format=format, json_fields=json_fields,
        columns=["id", "title", "sku", "price", "inventory_quantity"],
    )


@product_app.command("images")
def list_images(
    id: str = typer.Argument(..., help="Product ID (numeric or GID)."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max images to return."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """List images for a product.

    Queries the product's `media` connection (filtered to MediaImage) rather
    than the legacy `images` connection, so each row carries the MediaImage
    `media_id` GID — the handle `detach-image` needs to remove a specific image.
    """
    gid = ShopifyClient.to_gid("Product", id)
    gql = f"""
        query productImages($id: ID!, $first: Int!) {{
            product(id: $id) {{
                media(first: $first) {{
                    edges {{
                        node {{
                            ... on MediaImage {{
                                id
                                image {{
                                    {_IMAGE_FIELDS}
                                }}
                            }}
                        }}
                    }}
                }}
            }}
        }}
    """

    client = get_client()
    data = client.graphql(gql, variables={"id": gid, "first": min(limit, 250)})
    product_data = data.get("product") or {}
    edges = product_data.get("media", {}).get("edges", [])
    images = []
    for e in edges:
        node = e.get("node") or {}
        # Non-image media (video, 3d) come back as empty dicts after the inline
        # fragment — skip anything without an image payload.
        img = node.get("image")
        if not node.get("id") and not img:
            continue
        img = img or {}
        images.append({
            "media_id": node.get("id", ""),
            "url": img.get("url", ""),
            "alt_text": img.get("altText", ""),
            "width": img.get("width"),
            "height": img.get("height"),
        })
    output_result(
        images, format=format, json_fields=json_fields,
        columns=["media_id", "url", "alt_text", "width", "height"],
    )


@product_app.command("attach-image")
def attach_image(
    id: str = typer.Argument(..., help="Product ID (numeric or GID)."),
    url: str = typer.Option(..., "--url", help="Public image URL to attach."),
    alt: str | None = typer.Option(None, "--alt", help="Alt text for the image."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """Attach an image to a product from a public URL.

    Uses productCreateMedia to add the image as product media.
    The URL must be publicly accessible (e.g., Google Drive link).

    Examples:
        sudoshop product attach-image 123 --url "https://drive.google.com/uc?id=X&export=download"
        sudoshop product attach-image 123 --url "https://cdn.example.com/img.jpg" --alt "Product photo"
    """
    gid = ShopifyClient.to_gid("Product", id)
    client = get_client()

    media_input = {
        "originalSource": url,
        "mediaContentType": "IMAGE",
    }
    if alt:
        media_input["alt"] = alt

    gql = """
        mutation productCreateMedia($productId: ID!, $media: [CreateMediaInput!]!) {
            productCreateMedia(productId: $productId, media: $media) {
                media {
                    alt
                    mediaContentType
                    status
                    ... on MediaImage {
                        id
                        image { url width height }
                    }
                }
                mediaUserErrors { field message }
                product { id title }
            }
        }
    """

    data = client.graphql(gql, variables={"productId": gid, "media": [media_input]})
    result = data.get("productCreateMedia", {})
    media = result.get("media", [])
    product = result.get("product", {})

    if media:
        output_result({
            "status": "attached",
            "product_id": product.get("id", ""),
            "product_title": product.get("title", ""),
            "media_count": len(media),
            "media": [{"alt": m.get("alt", ""), "status": m.get("status", "")} for m in media],
        }, format=format, json_fields=json_fields)
    else:
        errors = result.get("mediaUserErrors", [])
        output_result({
            "status": "failed",
            "errors": [e.get("message", "") for e in errors],
        }, format=format)


def _list_image_media_ids(client: ShopifyClient, product_gid: str, limit: int = 250) -> list[str]:
    """Return the MediaImage GIDs attached to a product, in display order."""
    gql = """
        query productMediaIds($id: ID!, $first: Int!) {
            product(id: $id) {
                media(first: $first) {
                    edges { node { ... on MediaImage { id } } }
                }
            }
        }
    """
    data = client.graphql(gql, variables={"id": product_gid, "first": min(limit, 250)})
    edges = ((data.get("product") or {}).get("media") or {}).get("edges", [])
    return [n["id"] for e in edges if (n := e.get("node")) and n.get("id")]


@product_app.command("detach-image")
def detach_image(
    id: str = typer.Argument(..., help="Product ID (numeric or GID)."),
    media_id: list[str] = typer.Option([], "--media-id", help="MediaImage GID to remove (repeatable). Get these from `product images --json media_id`."),
    all_images: bool = typer.Option(False, "--all", help="Remove ALL images on the product. Mutually exclusive with --media-id."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(None, "--json", help="Comma-separated fields to include in JSON output."),
) -> None:
    """Detach (delete) one or more images from a product via productDeleteMedia.

    This is the inverse of attach-image — needed to reconcile a product's gallery
    (attach is additive, so without detach a re-seed can only ever stack images).
    Deleting product media also deletes the underlying MediaImage.

    Examples:
        sudoshop product detach-image 123 --media-id "gid://shopify/MediaImage/456"
        sudoshop product detach-image 123 --all      # clear the whole gallery
    """
    gid = ShopifyClient.to_gid("Product", id)
    client = get_client()

    if all_images and media_id:
        output_result({"status": "failed", "errors": ["--all and --media-id are mutually exclusive"]}, format=format)
        raise typer.Exit(2)

    target_ids = list(media_id)
    if all_images:
        target_ids = _list_image_media_ids(client, gid)

    if not target_ids:
        output_result({
            "status": "noop",
            "product_id": gid,
            "deleted_count": 0,
            "message": "no images to detach" if all_images else "no --media-id given",
        }, format=format, json_fields=json_fields)
        return

    gql = """
        mutation productDeleteMedia($productId: ID!, $mediaIds: [ID!]!) {
            productDeleteMedia(productId: $productId, mediaIds: $mediaIds) {
                deletedMediaIds
                mediaUserErrors { field message }
                product { id title }
            }
        }
    """

    data = client.graphql(gql, variables={"productId": gid, "mediaIds": target_ids})
    res = data.get("productDeleteMedia", {})
    deleted = res.get("deletedMediaIds", []) or []
    errors = res.get("mediaUserErrors", []) or []

    if errors and not deleted:
        output_result({
            "status": "failed",
            "errors": [e.get("message", "") for e in errors],
        }, format=format)
        raise typer.Exit(1)

    product = res.get("product", {}) or {}
    output_result({
        "status": "detached",
        "product_id": product.get("id", gid),
        "product_title": product.get("title", ""),
        "deleted_count": len(deleted),
        "deleted_media_ids": deleted,
        "errors": [e.get("message", "") for e in errors],
    }, format=format, json_fields=json_fields)
