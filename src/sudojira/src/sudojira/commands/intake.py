"""Intake sync command — syncs images between Supabase intake rows and Jira attachments.

Flow:
  1. Fetch the Jira issue and its current attachments.
  2. Fetch the Supabase intake row for this Jira key.
  3. Extract image references from both sides.
  4. Upload Supabase images that are missing from Jira.
  5. Download Jira attachments that are missing locally (for Watson to read).

Usage:
  sudojira intake sync EARL-42
  sudojira intake sync EARL-42 --supabase-url https://... --supabase-key ...
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import httpx
import typer

from sudojira.client import get_client
from sudojira.output import Format, output_result

intake_app = typer.Typer(no_args_is_help=True, help="Intake image sync between Supabase and Jira.")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".svg", ".avif"}


def _is_image(filename: str) -> bool:
    return Path(filename).suffix.lower() in IMAGE_EXTS


def _attachments_dir(issue_key: str) -> Optional[Path]:
    content_dir = os.environ.get("CONTENT_DIR")
    if not content_dir:
        return None
    return Path(content_dir) / "jira" / "attachments" / issue_key


def _fetch_supabase_intake(jira_key: str, supabase_url: str, supabase_key: str) -> Optional[dict]:
    """Fetch the intake row from Supabase by jira_key."""
    url = f"{supabase_url.rstrip('/')}/rest/v1/intakes?jira_key=eq.{jira_key}&select=*&limit=1"
    resp = httpx.get(url, headers={
        "apikey": supabase_key,
        "Authorization": f"Bearer {supabase_key}",
    }, timeout=30)
    resp.raise_for_status()
    rows = resp.json()
    return rows[0] if rows else None


def _extract_image_urls_from_assets(brand_assets: dict) -> list[dict]:
    """Walk brand_assets JSONB and collect all image entries.

    Supports shapes:
      { "logo": { "url": "...", "filename": "logo.png" } }
      { "hero": [ { "url": "...", "filename": "hero1.jpg" }, ... ] }
      { "products": [ "https://..." ] }
      { "logo": { "count": 1, "filenames": ["logo.svg"], "urls": ["https://..."] } }  ← artifact v2
    """
    results = []
    for category, value in brand_assets.items():
        # Artifact v2 shape: { count, filenames, urls }
        if isinstance(value, dict) and "urls" in value:
            urls = value.get("urls") or []
            filenames = value.get("filenames") or []
            for i, url in enumerate(urls):
                if not url:
                    continue
                filename = filenames[i] if i < len(filenames) else Path(urlparse(url).path).name or f"{category}_{i}.jpg"
                if _is_image(filename) or _is_image(url):
                    results.append({"category": category, "url": url, "filename": filename})
            continue

        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, str):
                url = item
                filename = Path(urlparse(url).path).name or f"{category}.jpg"
                if _is_image(filename) or _is_image(url):
                    results.append({"category": category, "url": url, "filename": filename})
            elif isinstance(item, dict):
                url = item.get("url") or item.get("image_url") or item.get("src") or ""
                filename = (
                    item.get("filename")
                    or item.get("name")
                    or Path(urlparse(url).path).name
                    or f"{category}.jpg"
                )
                if url and (_is_image(filename) or _is_image(url)):
                    results.append({"category": category, "url": url, "filename": filename})
    return results


def _download_url(url: str, headers: Optional[dict] = None) -> bytes:
    """Download bytes from a URL, following redirects."""
    resp = httpx.get(url, headers=headers or {}, timeout=60, follow_redirects=True)
    resp.raise_for_status()
    return resp.content


@intake_app.command()
def sync(
    issue_key: str = typer.Argument(help="Jira issue key, e.g. EARL-42"),
    supabase_url: Optional[str] = typer.Option(
        None, "--supabase-url", envvar="SUPABASE_INTAKE_PROJECT_URL",
        help="Supabase project URL (or set SUPABASE_INTAKE_PROJECT_URL).",
    ),
    supabase_key: Optional[str] = typer.Option(
        None, "--supabase-key", envvar="SUPABASE_INTAKE_SERVICE_ROLE_KEY",
        help="Supabase service role key (or set SUPABASE_INTAKE_SERVICE_ROLE_KEY).",
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report what would change without uploading/downloading."),
    format: Format = typer.Option(Format.json, "--format", "-f"),
) -> None:
    """Sync images between a Supabase intake row and its Jira issue.

    - Images in Supabase but missing from Jira → uploaded to Jira as attachments.
    - Images attached to Jira but missing locally → downloaded to $CONTENT_DIR.
    - Idempotent: skips files already present on both sides.
    """
    client = get_client()

    # ── 1. Fetch Jira issue + current attachments ─────────────────────────────
    issue_data = client.get(client.platform(f"/issue/{issue_key}?fields=attachment,description,labels,summary"))
    fields = issue_data.get("fields") or {}
    raw_attachments = fields.get("attachment") or []

    jira_images = {
        a["filename"]: a
        for a in raw_attachments
        if _is_image(a.get("filename", ""))
    }

    # ── 2. Fetch Supabase intake row ──────────────────────────────────────────
    supabase_assets: list[dict] = []
    intake_row: Optional[dict] = None

    if not supabase_url or not supabase_key:
        typer.echo("WARNING: Supabase env vars not set — skipping Supabase→Jira upload step.", err=True)
    else:
        intake_row = _fetch_supabase_intake(issue_key, supabase_url, supabase_key)
        if not intake_row:
            typer.echo(f"No Supabase intake row found for jira_key={issue_key}", err=True)
        else:
            brand_assets = intake_row.get("brand_assets") or {}
            if isinstance(brand_assets, str):
                brand_assets = json.loads(brand_assets)
            supabase_assets = _extract_image_urls_from_assets(brand_assets)

    # ── 3. Diff: what Supabase has that Jira is missing ───────────────────────
    supabase_filenames = {a["filename"] for a in supabase_assets}
    missing_from_jira = [a for a in supabase_assets if a["filename"] not in jira_images]

    # ── 4. Upload missing images to Jira ─────────────────────────────────────
    uploaded: list[dict] = []
    upload_errors: list[dict] = []

    for asset in missing_from_jira:
        url = asset["url"]
        filename = asset["filename"]
        category = asset["category"]

        if dry_run:
            uploaded.append({"filename": filename, "category": category, "action": "would_upload", "source": url})
            continue

        try:
            content = _download_url(url)
            client.upload_attachment(issue_key, filename, content)
            uploaded.append({"filename": filename, "category": category, "action": "uploaded", "source": url})
            typer.echo(f"  ↑ Uploaded {filename} ({len(content):,} bytes) from Supabase → Jira")
        except Exception as e:
            upload_errors.append({"filename": filename, "error": str(e)})
            typer.echo(f"  ✗ Failed to upload {filename}: {e}", err=True)

    # ── 5. Download Jira attachments missing locally ──────────────────────────
    conv_dir = _attachments_dir(issue_key)
    downloaded: list[dict] = []
    download_errors: list[dict] = []

    if conv_dir is None:
        typer.echo("NOTE: CONTENT_DIR not set — skipping local download step.", err=True)
    else:
        conv_dir.mkdir(parents=True, exist_ok=True)
        # Re-fetch attachments after upload so we catch newly added ones
        if not dry_run and uploaded:
            refreshed = client.get(client.platform(f"/issue/{issue_key}?fields=attachment"))
            raw_attachments = (refreshed.get("fields") or {}).get("attachment") or []
            jira_images = {
                a["filename"]: a
                for a in raw_attachments
                if _is_image(a.get("filename", ""))
            }

        for filename, att in jira_images.items():
            local_path = conv_dir / filename
            if local_path.exists():
                continue  # already present

            if dry_run:
                downloaded.append({"filename": filename, "action": "would_download", "id": att["id"]})
                continue

            try:
                att_id = att["id"]
                content_url = att.get("content", "")
                # Use Jira client session for auth
                raw = client.get(content_url)
                if isinstance(raw, (dict, list)):
                    content_bytes = json.dumps(raw).encode()
                elif isinstance(raw, str):
                    content_bytes = raw.encode()
                else:
                    content_bytes = raw
                local_path.write_bytes(content_bytes)
                downloaded.append({"filename": filename, "action": "downloaded", "saved_to": str(local_path)})
                typer.echo(f"  ↓ Downloaded {filename} → {local_path}")
            except Exception as e:
                download_errors.append({"filename": filename, "error": str(e)})
                typer.echo(f"  ✗ Failed to download {filename}: {e}", err=True)

    # ── 6. Report ─────────────────────────────────────────────────────────────
    result = {
        "issue_key": issue_key,
        "dry_run": dry_run,
        "jira_images_before": list(jira_images.keys()),
        "supabase_images": [a["filename"] for a in supabase_assets],
        "uploaded_to_jira": uploaded,
        "upload_errors": upload_errors,
        "downloaded_locally": downloaded,
        "download_errors": download_errors,
        "summary": {
            "uploaded": len(uploaded),
            "downloaded": len(downloaded),
            "errors": len(upload_errors) + len(download_errors),
        },
    }
    output_result(result, format=format)
