"""Google Docs and Drive API client.

Wraps google-api-python-client with a singleton pattern.
All methods return raw dicts — Pydantic parsing happens at the command layer.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

import httplib2
from google_auth_httplib2 import AuthorizedHttp
from googleapiclient.discovery import build

# SUDODOCS_DEBUG=1 enables verbose logging from httplib2, google-auth, urllib3
if os.environ.get("SUDODOCS_DEBUG", "").lower() in ("1", "true"):
    logging.basicConfig(level=logging.DEBUG, stream=sys.stderr)
    for name in ("httplib2", "google.auth", "google_auth_httplib2", "googleapiclient", "urllib3"):
        logging.getLogger(name).setLevel(logging.DEBUG)
from googleapiclient.errors import HttpError

from sudodocs.auth import load_credentials
from sudodocs.config import get_config

_SYSTEM_CA = "/etc/ssl/certs/ca-certificates.crt"


def _resolve_ca_bundle(configured: str | None) -> str | None:
    """Return a CA file that UNIONS the configured bundle with the system roots.

    httplib2 takes a single ``cafile`` and — unlike ``curl`` — has no CApath
    fallback, so its trust is only as good as that one file. In the cloud that is
    a real hazard: two different bundles are each incomplete on their own.

    - The proxy bundle (``$HTTPLIB2_CA_CERTS`` → ``/root/.ccr/ca-bundle.crt``) is
      needed for MITM'd hosts, but is filled LAZILY and is incomplete early in a
      boot — cold it lacks the public GTS roots that TUNNELLED Google hosts
      (``oauth2.googleapis.com``) present, so the OAuth token refresh fails
      ``CERTIFICATE_VERIFY_FAILED`` even though ``curl`` to the same host works.
    - The system bundle (``/etc/ssl/certs/ca-certificates.crt``) has the public
      roots but not the proxy CA, so it fails on MITM'd hosts.

    Concatenating both into one bundle gives httplib2 the same resilience curl
    gets from CAfile+CApath: a gap in either file is covered, and verification is
    never disabled. The merged file is cached (keyed by the input paths+mtimes)
    and written atomically so concurrent sudodocs processes can't read a partial
    file. See earlbear-claude-agent docs/issues/2026-07-16-ca-bundle-cold-start-race.md.
    """
    parts = [p for p in (configured, _SYSTEM_CA) if p and os.path.exists(p)]
    # 0 or 1 usable file → nothing to merge; hand back what we have (or None).
    if len(parts) <= 1:
        return parts[0] if parts else None
    # Dedupe while preserving order (configured first) in case both point at the
    # same file — a self-concatenation is harmless but pointless.
    seen: set[str] = set()
    uniq = [p for p in parts if not (p in seen or seen.add(p))]
    if len(uniq) <= 1:
        return uniq[0]

    import hashlib
    import tempfile

    # Key the cache on paths AND mtimes so a warmed proxy bundle (its cert count
    # grows as the proxy fills it) produces a fresh merge rather than a stale one.
    h = hashlib.sha256()
    for p in uniq:
        try:
            h.update(f"{p}:{os.path.getmtime(p)}\n".encode())
        except OSError:
            h.update(f"{p}:?\n".encode())
    merged = os.path.join(tempfile.gettempdir(), f"sudodocs-ca-{h.hexdigest()[:16]}.pem")
    if os.path.exists(merged) and os.path.getsize(merged) > 0:
        return merged

    # Atomic write: build in a temp file, then rename into place — a concurrent
    # reader sees either the old file or the complete new one, never a partial.
    try:
        fd, tmp = tempfile.mkstemp(prefix="sudodocs-ca-", suffix=".pem.tmp")
        try:
            with os.fdopen(fd, "wb") as out:
                for p in uniq:
                    with open(p, "rb") as fh:
                        out.write(fh.read())
                    out.write(b"\n")
            os.replace(tmp, merged)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return merged
    except OSError:
        # Merge failed (read-only tmp, disk full, unreadable part) — fall back to
        # the configured file so behaviour is no worse than before this helper.
        return uniq[0]


def _make_http():
    """Create an httplib2.Http with proxy and CA certs configured.

    google-api-python-client always uses httplib2 internally. In cloud
    environments (Anthropic cloud), DNS is unavailable — all traffic must
    go through the egress proxy.

    This function:
    1. Auto-sets HTTPLIB2_CA_CERTS if not set (proxy does TLS interception)
    2. Eagerly parses HTTPS_PROXY into a ProxyInfo with proxy_rdns=True
    3. Forces proxy via bypass_host=False (ignores NO_PROXY without clearing it)

    We do NOT clear NO_PROXY — httpx-based CLIs (sudojira, sudoshop) work fine
    with it set. Instead, we override httplib2's bypass logic directly.
    """
    debug = os.environ.get("SUDODOCS_DEBUG", "").lower() in ("1", "true")
    kwargs = {}

    if debug and (os.environ.get("NO_PROXY") or os.environ.get("no_proxy")):
        print(f"[sudodocs] NO_PROXY={os.environ.get('NO_PROXY', '')} (ignored — bypass_host overridden)", file=sys.stderr)

    # Set HTTPLIB2_CA_CERTS if not set — proxy does TLS interception with self-signed CA
    ca_certs = os.environ.get("HTTPLIB2_CA_CERTS")
    if not ca_certs and os.path.exists(_SYSTEM_CA):
        ca_certs = _SYSTEM_CA
        os.environ["HTTPLIB2_CA_CERTS"] = ca_certs
        if debug:
            print(f"[sudodocs] Auto-set HTTPLIB2_CA_CERTS={ca_certs}", file=sys.stderr)
    # Trust a UNION of the configured bundle + the system roots. httplib2 has no
    # CApath fallback, so a single incomplete file (a cold proxy bundle missing
    # public GTS roots, or the system store missing the proxy CA) hard-fails TLS
    # where curl (CAfile+CApath) succeeds. Merging closes that gap — the cloud
    # CA-bundle cold-start race. Never disables verification.
    resolved_ca = _resolve_ca_bundle(ca_certs)
    if resolved_ca:
        kwargs["ca_certs"] = resolved_ca

    # Check PySocks availability — httplib2 silently ignores proxy without it
    try:
        import socks  # noqa: F401
        has_pysocks = True
    except ImportError:
        has_pysocks = False
        if debug:
            print("[sudodocs] WARNING: PySocks not installed — httplib2 proxy will be ignored", file=sys.stderr)

    proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy_url and has_pysocks:
        from urllib.parse import urlparse
        parsed = urlparse(proxy_url)
        proxy_info = httplib2.ProxyInfo(
            proxy_type=3,  # PROXY_TYPE_HTTP
            proxy_host=parsed.hostname,
            proxy_port=parsed.port or 8080,
            proxy_rdns=True,  # Proxy handles DNS — no local resolution
            proxy_user=parsed.username,
            proxy_pass=parsed.password,
        )
        # Force proxy even if NO_PROXY includes googleapis.com.
        proxy_info.bypass_host = lambda host: False
        kwargs["proxy_info"] = proxy_info
        if debug:
            print(f"[sudodocs] proxy: {parsed.hostname}:{parsed.port} rdns=True bypass=disabled", file=sys.stderr)
    elif proxy_url and not has_pysocks:
        print(f"[sudodocs] ERROR: HTTPS_PROXY={proxy_url} but PySocks missing — proxy WILL NOT WORK", file=sys.stderr)
    elif debug:
        print("[sudodocs] No HTTPS_PROXY set — direct connection", file=sys.stderr)

    if debug:
        print(f"[sudodocs] httplib2={httplib2.__file__}", file=sys.stderr)
        print(
            f"[sudodocs] ca_certs={resolved_ca or 'default'} (configured={ca_certs or 'unset'})",
            file=sys.stderr,
        )
        print(f"[sudodocs] NO_PROXY={os.environ.get('NO_PROXY', '<not set>')}", file=sys.stderr)

    return httplib2.Http(**kwargs)


class DocsError(Exception):
    """Raised when a Google API call fails."""

    def __init__(
        self,
        status_code: int,
        message: str,
        errors: list[dict] | None = None,
        code: str | None = None,
    ):
        self.status_code = status_code
        self.message = message
        self.errors = errors or []
        # Optional semantic code (e.g. SHEETS_SCOPE_MISSING). When set, the CLI
        # surfaces it instead of the generic GOOGLE_<status>.
        self.code = code
        super().__init__(f"[{status_code}] {message}")


def _wrap_http_error(e: HttpError) -> DocsError:
    """Convert a googleapiclient HttpError to DocsError."""
    status = e.resp.status if e.resp else 500
    try:
        body = json.loads(e.content)
        error_info = body.get("error", {})
        message = error_info.get("message", str(e))
        errors = error_info.get("errors", [])
    except (json.JSONDecodeError, AttributeError):
        message = str(e)
        errors = []
    return DocsError(status_code=status, message=message, errors=errors)


def _wrap_sheets_error(e: HttpError, what: str) -> DocsError:
    """Map a Sheets API HttpError to a DocsError with an actionable semantic code.

    403 is ambiguous on Sheets, so split it three ways:
    - the OAuth token lacks the ``spreadsheets`` scope → ``SHEETS_SCOPE_MISSING``
      (fix: re-consent via ``sudodocs auth login`` on the host, then update
      GOOGLE_OAUTH_REFRESH_TOKEN; see docs/product-manager/followups-2026-09-01.md)
    - the Sheets API is not enabled on the OAuth client's GCP project →
      ``SHEETS_API_DISABLED``
    - anything else → ``SHEETS_FORBIDDEN`` (the identity has no access to the file)
    404 → ``SHEET_NOT_FOUND``. Everything else keeps the generic GOOGLE_<status>.
    """
    err = _wrap_http_error(e)
    text = err.message.lower()
    reasons = " ".join(str(x.get("reason", "")) for x in err.errors).lower()
    try:
        details = json.dumps(json.loads(e.content).get("error", {}).get("details", [])).lower()
    except Exception:  # noqa: BLE001
        details = ""
    if err.status_code == 403:
        if (
            "insufficient" in text and "scope" in text
        ) or "access_token_scope_insufficient" in (reasons + details):
            err.code = "SHEETS_SCOPE_MISSING"
            err.message = (
                f"Sheets {what} failed: the OAuth token was not consented for the "
                "spreadsheets scope. Re-run 'sudodocs auth login' on the host (adds the scope), "
                "then set the new GOOGLE_OAUTH_REFRESH_TOKEN. Check with "
                f"'sudodocs auth status'. Google said: {err.message}"
            )
        elif "has not been used" in text or "is disabled" in text or "not enabled" in text or "service_disabled" in (reasons + details):
            err.code = "SHEETS_API_DISABLED"
            err.message = (
                f"Sheets {what} failed: the Google Sheets API is not enabled for this OAuth "
                f"client's GCP project. Enable it in the Cloud console. Google said: {err.message}"
            )
        else:
            err.code = "SHEETS_FORBIDDEN"
            err.message = f"Sheets {what} forbidden for this identity: {err.message}"
    elif err.status_code == 404:
        err.code = "SHEET_NOT_FOUND"
        err.message = f"Spreadsheet not found (or not shared with this identity): {err.message}"
    return err


def _is_cert_verify_error(e: BaseException) -> bool:
    """True if ``e`` is (or wraps) a TLS ``CERTIFICATE_VERIFY_FAILED``.

    httplib2 has no CApath fallback, so a single incomplete ``cafile`` (a cold
    proxy bundle missing the public GTS roots, or a system store missing the
    proxy CA) makes an OAuth/token refresh or a tunnelled Google call raise
    ``ssl.SSLCertVerificationError`` — NOT an ``HttpError``. The ``_resolve_ca_bundle``
    union closes that gap for the httplib2 path, but if the merge is momentarily
    incomplete the call still hard-fails; the httpx-based MCP Worker uses an
    ENTIRELY SEPARATE TLS stack, so it's a live fallback. Detect the failure both
    by exception type (``ssl.SSLError`` / ``SSLCertVerificationError``) and by the
    signature substring in case a lower layer stringified it. See
    earlbear-claude-agent docs/issues/2026-07-16-ca-bundle-cold-start-race.md.
    """
    import ssl

    seen: set[int] = set()
    cur: BaseException | None = e
    # Walk the __cause__/__context__ chain — googleapiclient/httplib2 may re-raise.
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLError):
            return True
        text = str(cur)
        if "CERTIFICATE_VERIFY_FAILED" in text or "certificate verify failed" in text:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _ca_diag() -> str:
    """A one-line diagnostic of the CA bundle httplib2 is actually trusting.

    Names the resolved bundle (the merged union when both parts exist) and the
    configured input, so a cert-verify failure's message points the reader at
    the exact file that must chain BOTH the proxy CA and the public GTS roots —
    rather than leaving them to guess which of ~10 CA env vars is in play.
    """
    configured = os.environ.get("HTTPLIB2_CA_CERTS") or "<unset>"
    _sys = _SYSTEM_CA if os.path.exists(_SYSTEM_CA) else None
    try:
        resolved = _resolve_ca_bundle(os.environ.get("HTTPLIB2_CA_CERTS") or _sys)
    except Exception:  # noqa: BLE001 — diagnostics must never mask the real error
        resolved = None
    return f"CA bundle in use: resolved={resolved or '<default>'} (HTTPLIB2_CA_CERTS={configured})"


def _cert_error(e: BaseException) -> DocsError:
    """Wrap a TLS cert-verify failure in a DocsError with ACTIONABLE text.

    Tier-3 UX for the CA cold-start race: instead of an opaque
    ``[SSL: CERTIFICATE_VERIFY_FAILED]``, tell the operator exactly what failed,
    which bundle is trusted, and what that bundle must contain — the proxy's
    interception CA (``/root/.ccr/ca-bundle.crt``, filled lazily) UNIONed with the
    public roots (``/etc/ssl/certs/ca-certificates.crt``). On a cold boot the
    proxy bundle is often still incomplete; retrying after it warms, or ensuring
    the session-start merged bundle is in place, resolves it.
    """
    return DocsError(
        status_code=495,  # nginx's "SSL Certificate Error" — no std HTTP code fits
        message=(
            "TLS certificate verification failed (CERTIFICATE_VERIFY_FAILED) talking to a "
            "Google/OAuth host. httplib2 trusts a SINGLE CA file with no CApath fallback, so an "
            "incomplete bundle hard-fails where curl succeeds. "
            f"{_ca_diag()}. That bundle must chain BOTH the proxy interception CA "
            "(/root/.ccr/ca-bundle.crt — filled lazily, often incomplete on a cold boot) AND "
            "the public roots (/etc/ssl/certs/ca-certificates.crt). Fix: ensure the "
            "session-start merged bundle exists and HTTPLIB2_CA_CERTS points at it, or retry "
            f"once the proxy bundle has warmed. Underlying error: {e}"
        ),
    )


def _debug(msg: str, *args: Any) -> None:
    """Print debug message if SUDODOCS_DEBUG is set."""
    if os.environ.get("SUDODOCS_DEBUG", "").lower() in ("1", "true"):
        print(f"[sudodocs] {msg % args}" if args else f"[sudodocs] {msg}", file=sys.stderr)


class DocsClient:
    """Client for Google Docs and Drive APIs.

    Supports automatic fallback to MCP Worker REST API when the proxy
    blocks direct Google API calls (403). Set MCP_OAUTH_CLIENT_ID and
    MCP_OAUTH_CLIENT_SECRET to enable the fallback.
    """

    def __init__(self) -> None:
        config = get_config()
        missing = config.validate()
        if missing:
            print(
                json.dumps({
                    "error": "CONFIG_MISSING",
                    "message": f"Missing required config: {', '.join(missing)}",
                }),
                file=sys.stderr,
            )
            sys.exit(2)

        creds = load_credentials()
        http = AuthorizedHttp(creds, http=_make_http())
        self._docs = build("docs", "v1", http=http, cache_discovery=False)
        self._drive = build("drive", "v3", http=http, cache_discovery=False)
        self._sheets = build("sheets", "v4", http=http, cache_discovery=False)
        self._folder_id = config.drive_folder_id

        # MCP Worker REST API fallback
        self._mcp_api_url = os.environ.get(
            "GDOCS_MCP_API_URL",
            "https://gdocs-mcp.omar-aed.workers.dev/api",
        )
        self._mcp_auth = self._load_mcp_auth()
        if self._mcp_auth:
            _debug("MCP fallback available: %s", self._mcp_api_url)

    def _load_mcp_auth(self) -> tuple[str, str] | None:
        """Load MCP OAuth credentials for REST API fallback."""
        client_id = os.environ.get("MCP_OAUTH_CLIENT_ID")
        client_secret = os.environ.get("MCP_OAUTH_CLIENT_SECRET")
        if client_id and client_secret:
            return (client_id, client_secret)
        return None

    def _mcp_request(
        self,
        endpoint: str,
        method: str = "POST",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        """Call MCP Worker REST API as fallback when proxy blocks Google APIs."""
        if not self._mcp_auth:
            raise DocsError(403, "MCP fallback unavailable — MCP_OAUTH_CLIENT_ID/SECRET not set")

        import httpx

        url = f"{self._mcp_api_url}/{endpoint}"
        if params:
            qs = "&".join(f"{k}={v}" for k, v in params.items() if v is not None)
            if qs:
                url += "?" + qs

        _debug("MCP fallback: %s %s", method, url)

        try:
            # http2=True: the MCP Worker sits behind a CDN that 503s on HTTP/1.1
            # from httpx's default client (same failure class as the Atlassian CDN).
            with httpx.Client(http2=True) as _h2c:
                resp = _h2c.request(
                    method,
                    url,
                    auth=httpx.BasicAuth(*self._mcp_auth),
                    json=json_body if method in ("POST", "PATCH") else None,
                    timeout=30.0,
                )
            if resp.status_code != 200:
                raise DocsError(resp.status_code, f"MCP API error: {resp.text}")
            return resp.json()
        except httpx.HTTPError as e:
            raise DocsError(502, f"MCP API connection error: {e}")

    def close(self) -> None:
        """Close underlying HTTP connections."""
        self._docs.close()
        self._drive.close()
        sheets = getattr(self, "_sheets", None)
        if sheets is not None:
            sheets.close()

    # ── Document CRUD ──

    def create_document(self, title: str) -> dict:
        """Create a new Google Doc and move it to the shared folder.

        Returns the document resource dict.
        """
        try:
            doc = self._docs.documents().create(body={"title": title}).execute()
            doc_id = doc["documentId"]
            if self._folder_id:
                self.move_to_folder(doc_id, self._folder_id)
            return doc
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/create", json_body={"title": title})
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    return self._mcp_request("docs/create", json_body={"title": title})
                raise _cert_error(e) from e
            raise

    def get_document(self, document_id: str) -> dict:
        """Get full document resource including body content."""
        try:
            return self._docs.documents().get(documentId=document_id).execute()
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/read", method="GET", params={"document_id": document_id, "format": "text"})
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    return self._mcp_request(
                        "docs/read", method="GET",
                        params={"document_id": document_id, "format": "text"},
                    )
                raise _cert_error(e) from e
            raise

    def batch_update(self, document_id: str, requests: list[dict]) -> dict:
        """Apply a list of batchUpdate requests to a document.

        Args:
            document_id: The document ID.
            requests: List of request dicts per the Docs API batchUpdate spec.

        Returns:
            The batchUpdate response.
        """
        try:
            return (
                self._docs.documents()
                .batchUpdate(documentId=document_id, body={"requests": requests})
                .execute()
            )
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                result = self._batch_update_via_mcp(document_id, requests)
                if result is not None:
                    return result
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    result = self._batch_update_via_mcp(document_id, requests)
                    if result is not None:
                        return result
                raise _cert_error(e) from e
            raise

    def _batch_update_via_mcp(self, document_id: str, requests: list[dict]) -> dict | None:
        """Route a batchUpdate through the MCP Worker (simple insertText writes only).

        Returns the worker response, or None when the requests carry no plain
        ``insertText`` the Worker's ``docs/write`` can represent — in which case
        the caller re-raises the original error rather than silently dropping the
        structured edits.
        """
        text_parts = [
            req["insertText"].get("text", "") for req in requests if "insertText" in req
        ]
        if not text_parts:
            return None
        return self._mcp_request("docs/write", json_body={
            "document_id": document_id,
            "content": "".join(text_parts),
        })

    def write_markdown(self, document_id: str, markdown: str, replace: bool = True) -> dict:
        """Write markdown to a Google Doc with formatting via MCP Worker.

        The MCP Worker converts markdown to Google Docs formatting:
        headings, bold, italic, links, lists, tables, named ranges.

        Args:
            document_id: The document ID.
            markdown: Markdown content to write.
            replace: Replace existing content (True) or append (False).

        Returns:
            Status dict with document URL and block counts.
        """
        return self._mcp_request("docs/write-markdown", json_body={
            "document_id": document_id,
            "markdown": markdown,
            "replace": replace,
        })

    # ── Drive operations ──

    def move_to_folder(self, file_id: str, folder_id: str) -> dict:
        """Move a file to a specific Drive folder (supports Shared Drives)."""
        try:
            # Get current parents to remove
            file = self._drive.files().get(
                fileId=file_id, fields="parents",
                supportsAllDrives=True,
            ).execute()
            previous_parents = ",".join(file.get("parents", []))
            return (
                self._drive.files()
                .update(
                    fileId=file_id,
                    addParents=folder_id,
                    removeParents=previous_parents,
                    fields="id, parents",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except HttpError as e:
            raise _wrap_http_error(e)

    def share(
        self, file_id: str, email: str, role: str = "writer", send_notification: bool = False
    ) -> dict:
        """Share a file with a user by email.

        Args:
            file_id: The file ID.
            email: Email address to share with.
            role: Permission role (reader, commenter, writer, owner).
            send_notification: Whether to send an email notification.

        Returns:
            The permission resource dict.
        """
        try:
            return (
                self._drive.permissions()
                .create(
                    fileId=file_id,
                    body={"type": "user", "role": role, "emailAddress": email},
                    sendNotificationEmail=send_notification,
                    fields="id, emailAddress, role, type",
                )
                .execute()
            )
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/share", json_body={
                    "document_id": file_id, "email": email, "role": role,
                })
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    return self._mcp_request("docs/share", json_body={
                        "document_id": file_id, "email": email, "role": role,
                    })
                raise _cert_error(e) from e
            raise

    def list_permissions(self, file_id: str) -> list[dict]:
        """List all permissions on a file."""
        try:
            result = (
                self._drive.permissions()
                .list(
                    fileId=file_id,
                    fields="permissions(id, emailAddress, role, type, displayName)",
                )
                .execute()
            )
            return result.get("permissions", [])
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/share/list", method="GET", params={"document_id": file_id})
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    return self._mcp_request(
                        "docs/share/list", method="GET", params={"document_id": file_id}
                    )
                raise _cert_error(e) from e
            raise

    def remove_permission(self, file_id: str, permission_id: str) -> None:
        """Remove a permission from a file."""
        try:
            self._drive.permissions().delete(
                fileId=file_id, permissionId=permission_id
            ).execute()
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                self._mcp_request("docs/share/remove", method="DELETE", params={
                    "document_id": file_id, "permission_id": permission_id,
                })
                return
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    self._mcp_request("docs/share/remove", method="DELETE", params={
                        "document_id": file_id, "permission_id": permission_id,
                    })
                    return
                raise _cert_error(e) from e
            raise

    # ── Folder operations ──

    FOLDER_MIME = "application/vnd.google-apps.folder"

    def list_folders(self, parent_id: str | None = None, max_results: int = 200) -> list[dict]:
        """List subfolders of a given folder.

        Returns list of folder dicts with id, name, parents, createdTime, modifiedTime.
        """
        parent = parent_id or self._folder_id
        query = f"'{parent}' in parents and trashed = false and mimeType = '{self.FOLDER_MIME}'"
        try:
            all_folders: list[dict] = []
            page_token: str | None = None
            while True:
                result = (
                    self._drive.files()
                    .list(
                        q=query,
                        fields="nextPageToken, files(id, name, parents, createdTime, modifiedTime)",
                        pageSize=min(max_results - len(all_folders), 100),
                        pageToken=page_token,
                        orderBy="name",
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                    .execute()
                )
                all_folders.extend(result.get("files", []))
                page_token = result.get("nextPageToken")
                if not page_token or len(all_folders) >= max_results:
                    break
            return all_folders[:max_results]
        except HttpError as e:
            raise _wrap_http_error(e)

    def find_folder_by_name(self, name: str, parent_id: str | None = None) -> dict | None:
        """Find a folder by name under a parent (first match)."""
        parent = parent_id or self._folder_id
        # Escape single quotes in name for query
        safe_name = name.replace("'", "\\'")
        query = (
            f"'{parent}' in parents and trashed = false "
            f"and mimeType = '{self.FOLDER_MIME}' and name = '{safe_name}'"
        )
        try:
            result = (
                self._drive.files()
                .list(
                    q=query,
                    fields="files(id, name, parents, createdTime, modifiedTime)",
                    pageSize=10,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            files = result.get("files", [])
            return files[0] if files else None
        except HttpError as e:
            raise _wrap_http_error(e)

    def create_folder(self, name: str, parent_id: str | None = None) -> dict:
        """Create a new Drive folder under a parent.

        Returns the created folder dict with id, name, parents.
        """
        parent = parent_id or self._folder_id
        body = {
            "name": name,
            "mimeType": self.FOLDER_MIME,
            "parents": [parent] if parent else [],
        }
        try:
            return (
                self._drive.files()
                .create(
                    body=body,
                    fields="id, name, parents, createdTime, modifiedTime, webViewLink",
                    supportsAllDrives=True,
                )
                .execute()
            )
        except HttpError as e:
            raise _wrap_http_error(e)

    def find_file_by_name(
        self, name: str, parent_id: str | None = None
    ) -> dict | None:
        """Find a non-trashed, non-folder file by exact name under a parent (first match).

        Drive permits several files to share a name in one folder, so an idempotent
        upload must *look* for an existing object rather than assume there is none.
        Returns the file dict (id, name, …) or None.
        """
        parent = parent_id or self._folder_id
        if not parent:
            return None
        safe_name = name.replace("'", "\\'")
        query = (
            f"'{parent}' in parents and trashed = false "
            f"and mimeType != '{self.FOLDER_MIME}' and name = '{safe_name}'"
        )
        try:
            result = (
                self._drive.files()
                .list(
                    q=query,
                    fields="files(id, name, parents, modifiedTime)",
                    pageSize=10,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            files = result.get("files", [])
            return files[0] if files else None
        except HttpError as e:
            raise _wrap_http_error(e)

    def upload_file(
        self,
        file_path: str,
        filename: str | None = None,
        mime_type: str = "application/octet-stream",
        folder_id: str | None = None,
        overwrite: bool = True,
    ) -> dict:
        """Upload a local file directly to Drive via files().create()/update().

        This is a GENUINE direct upload on the client's own authenticated Drive
        service — NOT a call back to the MCP Worker. It passes
        ``supportsAllDrives=True`` so the target may be a Shared Drive (the
        ``agent-workspace`` root ``GOOGLE_DRIVE_FOLDER_ID`` is a ``0A``-prefixed
        Shared Drive root). Verified 2026-07-15: the MCP Worker path 404s on that
        Shared Drive root ("File not found: <root-id>"), while this direct create
        with the same credentials succeeds and returns a ``webViewLink``.

        If ``filename`` contains ``/`` (e.g. ``agents/watson/logs/x.tgz``), the
        leading path segments are resolved to REAL nested Drive subfolders under
        ``folder_id`` (create-or-reuse, via ``ensure_folder_path``) and only the
        basename is used as the object's name. Drive has no notion of a path in a
        file name — without this, a slashed ``--filename`` produces one flat file
        literally named ``agents/watson/logs/x.tgz`` instead of a nested tree.

        Idempotent by default (``overwrite=True``): if a non-trashed file with the
        same resolved name already exists in the target folder, its content is
        UPDATED in place (same file id) instead of creating a second copy. Drive
        allows duplicate names in one folder, so create-always makes every re-run
        (e.g. re-exporting a session transcript to the same path) pile up copies.
        Pass ``overwrite=False`` for the old create-always behavior (versioning).

        Returns the created/updated file dict with id, name, webViewLink, parents, driveId.
        """
        from pathlib import Path

        from googleapiclient.http import MediaFileUpload

        path = Path(file_path)
        parent = folder_id or self._folder_id

        # Resolve a slash-separated filename into real nested folders + basename.
        name = filename or path.name
        if "/" in name.strip("/"):
            dir_path, _, base = name.strip("/").rpartition("/")
            if dir_path:
                leaf = self.ensure_folder_path(dir_path, root_id=parent)
                parent = leaf["id"]
            name = base or path.name

        body: dict[str, Any] = {"name": name}
        if parent:
            body["parents"] = [parent]
        media = MediaFileUpload(str(path), mimetype=mime_type, resumable=False)
        fields = "id, name, webViewLink, parents, driveId"
        try:
            # Idempotent upsert: update an existing same-name file in place, else create.
            existing = self.find_file_by_name(name, parent) if overwrite else None
            if existing:
                return (
                    self._drive.files()
                    .update(
                        fileId=existing["id"],
                        media_body=media,
                        fields=fields,
                        supportsAllDrives=True,
                    )
                    .execute()
                )
            return (
                self._drive.files()
                .create(
                    body=body,
                    media_body=media,
                    fields=fields,
                    supportsAllDrives=True,
                )
                .execute()
            )
        except HttpError as e:
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            # Deliberately NO MCP-Worker fallback here: the Worker's upload path
            # 404s on the agent-workspace Shared Drive root (verified 2026-07-15),
            # so a retry would only trade an opaque TLS error for an opaque 404.
            # On a cert-verify failure, surface the ACTIONABLE cert message instead.
            if _is_cert_verify_error(e):
                raise _cert_error(e) from e
            raise

    def ensure_folder(self, name: str, parent_id: str | None = None) -> dict:
        """Find or create a folder by name under a parent."""
        existing = self.find_folder_by_name(name, parent_id)
        if existing:
            return existing
        return self.create_folder(name, parent_id)

    def ensure_folder_path(self, path: str, root_id: str | None = None) -> dict:
        """Ensure a nested folder path exists under a root, creating as needed.

        Example: ensure_folder_path("knowledge-base/ecommerce-fundamentals", root)
        returns the leaf folder dict.
        """
        parent_id = root_id or self._folder_id
        current = {"id": parent_id}
        for segment in path.strip("/").split("/"):
            if not segment:
                continue
            current = self.ensure_folder(segment, current["id"])
        return current

    def walk_folder_tree(self, folder_id: str | None = None) -> list[tuple[str, dict]]:
        """BFS walk a Drive folder tree, yielding (relative_path, file_dict) for every Google Doc.

        Relative path is the folder path from the root (e.g. "subfolder/nested").
        The file_dict has id, name, createdTime, modifiedTime, webViewLink, parents.
        """
        root = folder_id or self._folder_id
        results: list[tuple[str, dict]] = []
        # Queue: list of (folder_id, relative_path)
        queue: list[tuple[str, str]] = [(root, "")]
        while queue:
            current_id, rel_path = queue.pop(0)
            # Files (Google Docs) in this folder
            files = self.list_files(folder_id=current_id, max_results=500)
            for f in files:
                results.append((rel_path, f))
            # Subfolders
            folders = self.list_folders(parent_id=current_id, max_results=500)
            for sub in folders:
                sub_path = f"{rel_path}/{sub['name']}" if rel_path else sub["name"]
                queue.append((sub["id"], sub_path))
        return results

    def list_files(
        self,
        folder_id: str | None = None,
        mime_type: str = "application/vnd.google-apps.document",
        max_results: int = 100,
    ) -> list[dict]:
        """List files in a folder (defaults to the configured shared folder).

        Args:
            folder_id: Drive folder ID. Defaults to GOOGLE_DRIVE_FOLDER_ID.
            mime_type: Filter by MIME type. Defaults to Google Docs.
            max_results: Maximum number of results.

        Returns:
            List of file resource dicts.
        """
        folder = folder_id or self._folder_id
        query_parts = [f"'{folder}' in parents", "trashed = false"]
        if mime_type:
            query_parts.append(f"mimeType = '{mime_type}'")
        query = " and ".join(query_parts)

        try:
            all_files: list[dict] = []
            page_token: str | None = None

            while True:
                result = (
                    self._drive.files()
                    .list(
                        q=query,
                        fields="nextPageToken, files(id, name, parents, createdTime, modifiedTime, webViewLink)",
                        pageSize=min(max_results - len(all_files), 100),
                        pageToken=page_token,
                        orderBy="modifiedTime desc",
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                    .execute()
                )
                all_files.extend(result.get("files", []))
                page_token = result.get("nextPageToken")
                if not page_token or len(all_files) >= max_results:
                    break

            return all_files[:max_results]
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/list", method="GET", params={
                    "folder_id": folder, "max_results": str(max_results),
                })
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    return self._mcp_request("docs/list", method="GET", params={
                        "folder_id": folder, "max_results": str(max_results),
                    })
                raise _cert_error(e) from e
            raise

    def export_file(
        self, file_id: str, mime_type: str = "text/plain"
    ) -> bytes:
        """Export a Google Doc to a specified format.

        Args:
            file_id: The document ID.
            mime_type: Export MIME type. Common values:
                - text/plain
                - text/markdown
                - application/pdf
                - application/vnd.openxmlformats-officedocument.wordprocessingml.document

        Returns:
            The exported content as bytes.
        """
        try:
            return (
                self._drive.files()
                .export(fileId=file_id, mimeType=mime_type)
                .execute()
            )
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._export_via_mcp(file_id, mime_type)
            raise _wrap_http_error(e)
        except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
            if _is_cert_verify_error(e):
                if self._mcp_auth:
                    _debug("cert-verify failure on Google API — falling back to MCP Worker")
                    return self._export_via_mcp(file_id, mime_type)
                raise _cert_error(e) from e
            raise

    def _export_via_mcp(self, file_id: str, mime_type: str) -> bytes:
        """Export a Google Doc through the MCP Worker, returning bytes for callers."""
        fmt_map = {
            "application/pdf": "pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
            "text/html": "html",
            "text/plain": "txt",
            "text/markdown": "txt",
        }
        fmt = fmt_map.get(mime_type, "txt")
        result = self._mcp_request("docs/export", method="GET", params={
            "document_id": file_id, "format": fmt,
        })
        # REST API returns text or base64 — convert to bytes for callers
        if isinstance(result, dict) and result.get("encoding") == "base64":
            import base64
            return base64.b64decode(result["data"])
        if isinstance(result, str):
            return result.encode("utf-8")
        return json.dumps(result).encode("utf-8")

    def copy_file(self, file_id: str, title: str | None = None) -> dict:
        """Copy a file, optionally renaming the copy.

        Args:
            file_id: The file to copy.
            title: Optional new title for the copy.

        Returns:
            The new file resource dict.
        """
        body: dict[str, Any] = {}
        if title:
            body["name"] = title
        if self._folder_id:
            body["parents"] = [self._folder_id]

        try:
            return (
                self._drive.files()
                .copy(fileId=file_id, body=body, fields="id, name, webViewLink",
                      supportsAllDrives=True)
                .execute()
            )
        except HttpError as e:
            raise _wrap_http_error(e)

    # ── Comments ──

    def add_comment(self, file_id: str, content: str) -> dict:
        """Add a comment to a file.

        Args:
            file_id: The file ID.
            content: The comment text.

        Returns:
            The comment resource dict.
        """
        try:
            return (
                self._drive.comments()
                .create(
                    fileId=file_id,
                    body={"content": content},
                    fields="id, content, author, createdTime, resolved",
                )
                .execute()
            )
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/comments", json_body={
                    "document_id": file_id, "content": content,
                })
            raise _wrap_http_error(e)

    def list_comments(self, file_id: str, include_resolved: bool = False) -> list[dict]:
        """List comments on a file.

        Args:
            file_id: The file ID.
            include_resolved: Whether to include resolved comments.

        Returns:
            List of comment resource dicts.
        """
        try:
            result = (
                self._drive.comments()
                .list(
                    fileId=file_id,
                    fields="comments(id, content, author, createdTime, resolved)",
                    includeDeleted=False,
                )
                .execute()
            )
            comments = result.get("comments", [])
            if not include_resolved:
                comments = [c for c in comments if not c.get("resolved")]
            return comments
        except HttpError as e:
            if e.resp.status == 403 and self._mcp_auth:
                _debug("403 from Google API — falling back to MCP Worker")
                return self._mcp_request("docs/comments", method="GET", params={
                    "document_id": file_id,
                    "include_resolved": str(include_resolved).lower(),
                })
            raise _wrap_http_error(e)

    def resolve_comment(self, file_id: str, comment_id: str) -> dict:
        """Mark a comment as resolved.

        Args:
            file_id: The file ID.
            comment_id: The comment ID.

        Returns:
            The updated comment resource dict.
        """
        try:
            return (
                self._drive.comments()
                .update(
                    fileId=file_id,
                    commentId=comment_id,
                    body={"resolved": True},
                    fields="id, content, author, createdTime, resolved",
                )
                .execute()
            )
        except HttpError as e:
            raise _wrap_http_error(e)

    # ── Sheets operations (Sheets API v4) ──
    #
    # Deliberately NO MCP-Worker fallback: the Worker has no Sheets surface, so a
    # 403 here is a real auth problem (missing scope, API disabled, no access) and
    # must fail loudly with an actionable code rather than a phantom retry.

    def _sheets_exec(self, request: Any, what: str) -> dict:
        """Execute a Sheets API request with retry on 429/503 and error mapping."""
        import time as _time

        delays = (1.0, 2.0, 4.0)
        attempt = 0
        while True:
            try:
                return request.execute()
            except HttpError as e:
                status = e.resp.status if e.resp else 500
                if status in (429, 503) and attempt < len(delays):
                    _debug("Sheets %s: HTTP %s, retrying in %ss", what, status, delays[attempt])
                    _time.sleep(delays[attempt])
                    attempt += 1
                    continue
                raise _wrap_sheets_error(e, what)
            except Exception as e:  # noqa: BLE001 — narrowed to cert-verify below
                if _is_cert_verify_error(e):
                    raise _cert_error(e) from e
                raise

    def create_spreadsheet(self, title: str, sheet_titles: list[str] | None = None) -> dict:
        """Create a spreadsheet (in My Drive; caller moves it with move_to_folder)."""
        body: dict = {"properties": {"title": title}}
        if sheet_titles:
            body["sheets"] = [{"properties": {"title": t, "index": i}} for i, t in enumerate(sheet_titles)]
        return self._sheets_exec(
            self._sheets.spreadsheets().create(
                body=body,
                fields="spreadsheetId,spreadsheetUrl,properties.title,sheets.properties",
            ),
            "create",
        )

    def get_spreadsheet(self, spreadsheet_id: str) -> dict:
        """Spreadsheet metadata: title, url, and per-tab properties (no cell data)."""
        return self._sheets_exec(
            self._sheets.spreadsheets().get(
                spreadsheetId=spreadsheet_id,
                fields="spreadsheetId,spreadsheetUrl,properties.title,sheets.properties",
            ),
            "get",
        )

    def get_banded_ranges(self, spreadsheet_id: str) -> dict[int, list[int]]:
        """Map each tab's sheetId -> its bandedRangeIds. `get_spreadsheet` masks these out,
        so `sheet format` reads them here to clear old banding before re-banding."""
        raw = self._sheets_exec(
            self._sheets.spreadsheets().get(
                spreadsheetId=spreadsheet_id,
                fields="sheets(properties.sheetId,bandedRanges.bandedRangeId)",
            ),
            "get",
        )
        out: dict[int, list[int]] = {}
        for s in raw.get("sheets", []):
            gid = s.get("properties", {}).get("sheetId")
            out[gid] = [b["bandedRangeId"] for b in s.get("bandedRanges", [])]
        return out

    def get_values(
        self,
        spreadsheet_id: str,
        range_a1: str,
        value_render: str = "UNFORMATTED_VALUE",
    ) -> list[list[Any]]:
        """Read a range. UNFORMATTED_VALUE so checkboxes come back as JSON booleans;
        FORMATTED_STRING for dates so they do not turn into serial numbers."""
        result = self._sheets_exec(
            self._sheets.spreadsheets().values().get(
                spreadsheetId=spreadsheet_id,
                range=range_a1,
                valueRenderOption=value_render,
                dateTimeRenderOption="FORMATTED_STRING",
            ),
            "values.get",
        )
        return result.get("values", [])

    def get_typed_text(self, spreadsheet_id: str, range_a1: str, sheet_id: int) -> list[list[str | None]]:
        """The text a person typed in each cell, or None for anything else. A formula's own cell holds a
        formula, and a cell that an array formula fills holds nothing typed, so both come back as None.
        Rows and columns count from A1. An answer for another tab or another start cell is an error."""
        raw = self._sheets_exec(
            self._sheets.spreadsheets().get(
                spreadsheetId=spreadsheet_id,
                ranges=[range_a1],
                fields="sheets(properties.sheetId,data(startRow,startColumn,rowData.values.userEnteredValue))",
            ),
            "get",
        )
        tab = next((s for s in raw.get("sheets", []) if s["properties"].get("sheetId", 0) == sheet_id), None)
        data = (tab or {}).get("data") or []
        if len(data) != 1 or data[0].get("startRow") or data[0].get("startColumn"):
            raise DocsError(502, f"Google did not answer with the cells of {range_a1} from A1 on, so nothing was changed")
        return [
            [(cell.get("userEnteredValue") or {}).get("stringValue") for cell in row.get("values", [])]
            for row in data[0].get("rowData", [])
        ]

    def append_values(
        self,
        spreadsheet_id: str,
        range_a1: str,
        values: list[list[Any]],
        input_option: str = "RAW",
    ) -> dict:
        """Append rows after the last data row of the table at ``range_a1``."""
        return self._sheets_exec(
            self._sheets.spreadsheets().values().append(
                spreadsheetId=spreadsheet_id,
                range=range_a1,
                valueInputOption=input_option,
                insertDataOption="INSERT_ROWS",
                body={"values": values},
            ),
            "values.append",
        )

    def update_values(
        self,
        spreadsheet_id: str,
        range_a1: str,
        values: list[list[Any]],
        input_option: str = "RAW",
    ) -> dict:
        """Overwrite a single range."""
        return self._sheets_exec(
            self._sheets.spreadsheets().values().update(
                spreadsheetId=spreadsheet_id,
                range=range_a1,
                valueInputOption=input_option,
                body={"values": values},
            ),
            "values.update",
        )

    def batch_update_values(
        self, spreadsheet_id: str, data: list[dict], input_option: str = "RAW"
    ) -> dict:
        """Overwrite many ranges in ONE request: ``data = [{"range": .., "values": ..}]``."""
        if not data:
            return {"totalUpdatedCells": 0, "responses": []}
        return self._sheets_exec(
            self._sheets.spreadsheets().values().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"valueInputOption": input_option, "data": data},
            ),
            "values.batchUpdate",
        )

    def sheets_batch_update(self, spreadsheet_id: str, requests: list[dict]) -> dict:
        """Structural batchUpdate (addSheet, updateSheetProperties, setDataValidation...)."""
        if not requests:
            return {"replies": []}
        return self._sheets_exec(
            self._sheets.spreadsheets().batchUpdate(
                spreadsheetId=spreadsheet_id, body={"requests": requests}
            ),
            "batchUpdate",
        )


# Singleton
_client: DocsClient | None = None



def get_client() -> DocsClient:
    """Get the global client singleton."""
    global _client
    if _client is None:
        _client = DocsClient()
    return _client


def reset_client() -> None:
    """Reset the client singleton (for testing)."""
    global _client
    if _client is not None:
        _client.close()
    _client = None
