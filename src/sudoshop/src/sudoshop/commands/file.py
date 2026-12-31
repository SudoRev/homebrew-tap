"""File commands — list, view, upload, and delete store files/assets.

Examples:
    sudoshop file list
    sudoshop file list --limit 20
    sudoshop file view 123456
    sudoshop file upload --url "https://example.com/image.png" --alt "Product photo"
    sudoshop file upload-local ./assets/placeholders/800x800-hero.png --alt "Hero"
    sudoshop file delete 123456
"""

from __future__ import annotations

import mimetypes
from pathlib import Path

import typer

from sudoshop.client import ShopifyClient, get_client
from sudoshop.models.file import File
from sudoshop.output import Format, output_result

file_app = typer.Typer(help="File and asset management.")

# ── GraphQL fragments ──

_FILE_FIELDS = """
    id
    alt
    createdAt
    fileStatus
    ... on GenericFile {
        url
        originalFileSize
        mimeType
    }
    ... on MediaImage {
        image {
            url
            width
            height
        }
        mimeType
    }
"""


@file_app.command("list")
def list_files(
    limit: int = typer.Option(10, "--limit", "-l", help="Max results to return."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """List store files and assets."""
    gql = f"""
        query listFiles($first: Int!, $after: String) {{
            files(first: $first, after: $after) {{
                edges {{
                    node {{
                        {_FILE_FIELDS}
                    }}
                }}
                pageInfo {{ hasNextPage endCursor }}
            }}
        }}
    """

    client = get_client()
    nodes = client.graphql_paginated(
        gql,
        variables={"first": min(limit, 50)},
        connection_path=["files"],
        max_results=limit,
    )
    files = [File.from_shopify(n).summary() for n in nodes]
    output_result(
        files,
        format=format,
        json_fields=json_fields,
        columns=["id", "alt", "url", "status", "created_at"],
    )


@file_app.command("view")
def view_file(
    id: str = typer.Argument(..., help="File ID (numeric or GID)."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """View details of a specific file."""
    # File interface — works for both GenericFile and MediaImage
    gid = ShopifyClient.to_gid("MediaImage", id) if "MediaImage" in id else ShopifyClient.to_gid("GenericFile", id)

    gql = f"""
        query getFile($id: ID!) {{
            node(id: $id) {{
                ... on File {{
                    {_FILE_FIELDS}
                }}
            }}
        }}
    """

    client = get_client()
    data = client.graphql(gql, variables={"id": gid})
    node = data.get("node")
    if not node:
        output_result(
            {"error": "NOT_FOUND", "message": f"File {id} not found."},
            format=format,
        )
        raise typer.Exit(code=1)

    file = File.from_shopify(node)
    output_result(file.summary(), format=format, json_fields=json_fields)


@file_app.command("upload")
def upload_file(
    url: str = typer.Option(..., "--url", "-u", help="Public URL of the file to upload."),
    alt: str = typer.Option("", "--alt", "-a", help="Alt text description for the file."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Upload a file by URL."""
    gql = f"""
        mutation fileCreate($files: [FileCreateInput!]!) {{
            fileCreate(files: $files) {{
                files {{
                    {_FILE_FIELDS}
                }}
                userErrors {{ field message }}
            }}
        }}
    """

    client = get_client()
    data = client.graphql(gql, variables={
        "files": [{
            "originalSource": url,
            "alt": alt,
        }],
    })

    files = data.get("fileCreate", {}).get("files", [])
    if not files:
        output_result(
            {"error": "UPLOAD_FAILED", "message": "File upload returned no file."},
            format=format,
        )
        raise typer.Exit(code=1)

    file = File.from_shopify(files[0])
    output_result(file.summary(), format=format, json_fields=json_fields)


@file_app.command("upload-local")
def upload_local_file(
    path: Path = typer.Argument(..., help="Local file path to upload. Must exist and be readable."),
    alt: str = typer.Option("", "--alt", "-a", help="Alt text description for the file."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Upload a LOCAL file via Shopify's staged-uploads pipeline.

    Three-step flow:
      1. stagedUploadsCreate — get a temporary S3-backed URL + form params
      2. POST the file bytes to that URL (multipart/form-data)
      3. fileCreate — turn the staged upload into a permanent Shopify File

    Returns the resulting File node (with the public CDN URL).

    Use this when you have a local PNG/JPG (e.g. from generate-placeholder-images)
    and need a Shopify-hosted URL to reference in product attach-image or theme
    settings, without standing up an intermediate public host (S3, ngrok, etc).
    """
    import httpx

    if not path.exists():
        output_result({"error": "NOT_FOUND", "message": f"File does not exist: {path}"}, format=format)
        raise typer.Exit(code=1)
    if not path.is_file():
        output_result({"error": "NOT_A_FILE", "message": f"Path is not a file: {path}"}, format=format)
        raise typer.Exit(code=1)

    file_size = path.stat().st_size
    mime_type, _ = mimetypes.guess_type(str(path))
    if not mime_type:
        # Default for unknown — covers most binary uploads.
        mime_type = "application/octet-stream"

    # Resource hint tells Shopify what FileContentType to treat this as.
    # IMAGE → MediaImage, FILE → GenericFile, VIDEO → Video (separate flow).
    resource = "IMAGE" if mime_type.startswith("image/") else "FILE"

    client = get_client()

    # Step 1: stagedUploadsCreate
    staged_gql = """
        mutation stagedUploadsCreate($input: [StagedUploadInput!]!) {
            stagedUploadsCreate(input: $input) {
                stagedTargets {
                    url
                    resourceUrl
                    parameters { name value }
                }
                userErrors { field message }
            }
        }
    """
    staged_input = [{
        "filename": path.name,
        "mimeType": mime_type,
        "resource": resource,
        "httpMethod": "POST",
        "fileSize": str(file_size),
    }]
    staged_data = client.graphql(staged_gql, variables={"input": staged_input})
    errors = staged_data.get("stagedUploadsCreate", {}).get("userErrors", [])
    if errors:
        output_result({"error": "STAGED_UPLOAD_FAILED", "userErrors": errors}, format=format)
        raise typer.Exit(code=1)
    targets = staged_data.get("stagedUploadsCreate", {}).get("stagedTargets", [])
    if not targets:
        output_result({"error": "NO_STAGED_TARGETS", "message": "Shopify returned no staged-upload target."}, format=format)
        raise typer.Exit(code=1)
    target = targets[0]
    upload_url = target["url"]
    resource_url = target["resourceUrl"]
    params = target.get("parameters") or []

    # Step 2: POST the file bytes (multipart/form-data). Shopify's staged
    # upload bucket is S3-style — params come first, file last.
    form_data = {p["name"]: p["value"] for p in params}
    with path.open("rb") as fh:
        files_arg = {"file": (path.name, fh, mime_type)}
        resp = httpx.post(upload_url, data=form_data, files=files_arg, timeout=120.0)
    if resp.status_code not in (200, 201, 204):
        output_result(
            {
                "error": "UPLOAD_FAILED",
                "status": resp.status_code,
                "body": resp.text[:500],
            },
            format=format,
        )
        raise typer.Exit(code=1)

    # Step 3: fileCreate with the resourceUrl
    create_gql = f"""
        mutation fileCreate($files: [FileCreateInput!]!) {{
            fileCreate(files: $files) {{
                files {{
                    {_FILE_FIELDS}
                }}
                userErrors {{ field message }}
            }}
        }}
    """
    create_data = client.graphql(create_gql, variables={
        "files": [{
            "originalSource": resource_url,
            "alt": alt,
            "contentType": "IMAGE" if resource == "IMAGE" else "FILE",
        }],
    })
    create_errors = create_data.get("fileCreate", {}).get("userErrors", [])
    if create_errors:
        output_result({"error": "FILE_CREATE_FAILED", "userErrors": create_errors}, format=format)
        raise typer.Exit(code=1)
    created = create_data.get("fileCreate", {}).get("files", [])
    if not created:
        output_result({"error": "NO_FILE_CREATED"}, format=format)
        raise typer.Exit(code=1)

    # Poll for READY — fileCreate returns UPLOADED with empty url; the CDN URL
    # is populated async after Shopify ingests the staged blob. Callers that
    # immediately attach-image need the URL, so wait up to ~15s.
    file_id = created[0].get("id")
    poll_gql = f"""
        query pollFile($id: ID!) {{
            node(id: $id) {{
                ... on File {{
                    {_FILE_FIELDS}
                }}
            }}
        }}
    """
    final = created[0]
    import time
    for _ in range(15):
        time.sleep(1)
        polled = client.graphql(poll_gql, variables={"id": file_id}).get("node")
        if polled and polled.get("fileStatus") == "READY":
            final = polled
            break
        if polled:
            final = polled

    file = File.from_shopify(final)
    output_result(file.summary(), format=format, json_fields=json_fields)


@file_app.command("delete")
def delete_file(
    id: str = typer.Argument(..., help="File ID (numeric or GID)."),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format."),
    json_fields: str | None = typer.Option(
        None, "--json", help="Comma-separated fields to include in JSON output."
    ),
) -> None:
    """Delete a file."""
    gid = ShopifyClient.to_gid("GenericFile", id)

    gql = """
        mutation fileDelete($fileIds: [ID!]!) {
            fileDelete(fileIds: $fileIds) {
                deletedFileIds
                userErrors { field message }
            }
        }
    """

    client = get_client()
    data = client.graphql(gql, variables={"fileIds": [gid]})
    deleted_ids = data.get("fileDelete", {}).get("deletedFileIds", [])

    result = {
        "deleted": True,
        "id": deleted_ids[0] if deleted_ids else gid,
    }
    output_result(result, format=format, json_fields=json_fields)
