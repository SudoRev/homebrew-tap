"""Shopify GraphQL Admin API client using httpx.

Primary interface is graphql() for queries/mutations and graphql_paginated()
for cursor-based connection traversal. REST fallback methods are available
for endpoints not yet in GraphQL.

All methods return raw dicts — Pydantic parsing happens at the command layer.
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from typing import Any

import httpx

from sudoshop.config import get_config


class ShopifyError(Exception):
    """Raised when the Shopify API returns an error."""

    def __init__(self, status_code: int, message: str, errors: list | None = None):
        self.status_code = status_code
        self.message = message
        self.errors = errors or []
        super().__init__(f"[{status_code}] {message}")


# When Claude runs this tool, a change to a store that sells to real people waits for a person's yes to it: STORE_YES.
# A person at the keyboard is not held up. The same words open conform-store's scripts (EarlBear plugins).
_YES = re.compile(r"\s*(\d{4}-\d{2}-\d{2})\s+(\S+?):\s+(?!<[^>]*>\s*$)\S")


def good_yes(said: str, store: str, now: datetime.datetime | None = None) -> bool:
    """"<date> <store>: <words>", for this very store. It opens every change to that store, that day and the next, in any time zone."""
    def handle(s: str) -> str:
        return re.sub(r"^https?://|(\.myshopify\.com)?/*$", "", s.strip().lower())
    if not (m := _YES.match(said)) or handle(m[2]) != handle(store):
        return False
    try:
        day = datetime.date.fromisoformat(m[1])
        now = now or datetime.datetime.now(datetime.timezone.utc)  # a container's clock is UTC, the words carry a local date
        west, east = ((now + datetime.timedelta(hours=h)).date() for h in (-12, 14))
        return day <= east and west <= day + datetime.timedelta(days=1)
    except ValueError:
        return False


def is_write(query: str) -> bool:
    """True when the word `mutation` is anywhere, a comment or a string included: better one yes too many than a change unseen."""
    return bool(re.search(r"\bmutation\b", query, re.ASCII))


class ShopifyClient:
    """HTTP client for the Shopify Admin API (GraphQL + REST)."""

    def __init__(self) -> None:
        config = get_config()
        missing = config.validate()
        if missing:
            print(
                f'{{"error": "CONFIG_MISSING", "message": "Missing required config: {", ".join(missing)}"}}',
                file=sys.stderr,
            )
            sys.exit(2)

        self.store_url = config.store_url.rstrip("/")
        self.api_version = config.api_version
        self._client = httpx.Client(
            headers={
                "X-Shopify-Access-Token": config.access_token,
                "Content-Type": "application/json",
                # Explicit UA — CDNs 503 on httpx's default User-Agent.
                "User-Agent": "sudoshop/0.1.0",
            },
            timeout=30.0,
            follow_redirects=True,
            http2=True,
        )
        self._available_points: float = 1000.0
        self._restore_rate: float = 50.0
        self._may_write = False

    def close(self) -> None:
        self._client.close()

    def _stop_unless_test_store(self) -> None:
        """Shopify says which stores are for development; no clear answer stops the change too, and says why."""
        if self._may_write or not os.environ.get("CLAUDECODE"):
            return
        said = os.environ.get("STORE_YES", "")
        if good_yes(said, self.store_url):
            print(json.dumps({"status": "going_ahead", "message": f"Changing a real store on this yes: {said}"}), file=sys.stderr)
            self._may_write = True
            return
        status, why = 502, ""
        try:
            asked = self._client.post(self.graphql_url, json={"query": "{ shop { plan { partnerDevelopment } } }"})
            if not asked.is_success:
                status, why = asked.status_code, f"HTTP {asked.status_code}"
            else:
                self._may_write = asked.json()["data"]["shop"]["plan"]["partnerDevelopment"] is True
        except httpx.HTTPError as e:
            why = type(e).__name__
        except (ValueError, KeyError, TypeError):
            why = f"an answer without the store's plan: {asked.text[:200]}"
        if why:
            raise ShopifyError(status, (
                f"Could not ask Shopify whether {self.store_url} is a development store ({why}), so nothing was changed. "
                "This is not about a yes: fix the login or the connection, then run it again."))
        if not self._may_write:
            raise ShopifyError(403, (
                f"{self.store_url} is not a development store as far as Shopify says, so nothing was changed. A change to a "
                "real store waits for the owner's yes. Put it on the waiting list: what changes, who sees it, how to undo it. "
                'After the yes, run this again with STORE_YES="<date> <store>: <the words>", the date as YYYY-MM-DD. It counts for that day and the next.'))

    # ── GraphQL ──

    @property
    def graphql_url(self) -> str:
        return f"{self.store_url}/admin/api/{self.api_version}/graphql.json"

    def graphql(self, query: str, variables: dict | None = None) -> dict:
        """Execute a GraphQL query/mutation. Returns the 'data' dict.

        Raises ShopifyError on GraphQL user errors or HTTP failures.
        Tracks rate limit budget from extensions.cost.throttleStatus.
        """
        if is_write(query):
            self._stop_unless_test_store()
        body: dict[str, Any] = {"query": query}
        if variables:
            body["variables"] = variables

        resp = self._client.post(self.graphql_url, json=body)

        if not resp.is_success:
            raise ShopifyError(resp.status_code, resp.text)

        result = resp.json()

        # Track rate limit from extensions
        extensions = result.get("extensions", {})
        cost = extensions.get("cost", {})
        throttle = cost.get("throttleStatus", {})
        if throttle:
            self._available_points = throttle.get("currentlyAvailable", 1000.0)
            self._restore_rate = throttle.get("restoreRate", 50.0)

        # GraphQL errors are in the response body, not HTTP status
        if "errors" in result and result["errors"]:
            messages = [e.get("message", "") for e in result["errors"]]
            raise ShopifyError(200, "; ".join(messages), result["errors"])

        # userErrors inside mutations
        data = result.get("data", {})
        if data:
            for key, value in data.items():
                if isinstance(value, dict) and "userErrors" in value:
                    user_errors = value["userErrors"]
                    if user_errors:
                        messages = [e.get("message", "") for e in user_errors]
                        raise ShopifyError(422, "; ".join(messages))

        return data

    def graphql_paginated(
        self,
        query: str,
        variables: dict | None = None,
        connection_path: list[str] | None = None,
        max_results: int = 50,
    ) -> list[dict]:
        """Auto-paginate a GraphQL connection using cursor-based pagination.

        Args:
            query: GraphQL query with $first and $after variables.
            variables: Query variables (must include 'first', may include 'after').
            connection_path: Path to the connection in the response data,
                e.g. ["products"] to reach data.products.edges.
            max_results: Maximum total results to fetch.

        Returns:
            List of node dicts from the connection edges.
        """
        variables = dict(variables or {})
        connection_path = connection_path or []
        all_nodes: list[dict] = []
        cursor: str | None = None

        while True:
            if cursor:
                variables["after"] = cursor
            elif "after" in variables:
                del variables["after"]

            data = self.graphql(query, variables)

            # Navigate to the connection
            connection = data
            for key in connection_path:
                connection = connection.get(key, {})

            edges = connection.get("edges", [])
            for edge in edges:
                all_nodes.append(edge["node"])

            page_info = connection.get("pageInfo", {})
            if not page_info.get("hasNextPage") or len(all_nodes) >= max_results:
                break

            cursor = page_info.get("endCursor")
            if not cursor:
                break

        return all_nodes[:max_results]

    # ── REST fallback ──

    def _rest_url(self, path: str) -> str:
        """Build a REST Admin API URL."""
        return f"{self.store_url}/admin/api/{self.api_version}{path}"

    def _handle_rest_response(self, resp: httpx.Response) -> Any:
        """Parse REST response, raise ShopifyError on non-2xx."""
        if resp.status_code == 204:
            return None
        if resp.is_success:
            if resp.headers.get("content-type", "").startswith("application/json"):
                return resp.json()
            return resp.content
        try:
            body = resp.json()
            message = body.get("errors", resp.text)
            if isinstance(message, dict):
                parts = [f"{k}: {v}" for k, v in message.items()]
                message = "; ".join(parts)
            elif isinstance(message, list):
                message = "; ".join(str(e) for e in message)
        except Exception:
            message = resp.text or f"HTTP {resp.status_code}"
        raise ShopifyError(resp.status_code, str(message))

    def rest_get(self, path: str, params: dict | None = None) -> Any:
        resp = self._client.get(self._rest_url(path), params=params)
        return self._handle_rest_response(resp)

    def rest_post(self, path: str, json: Any = None) -> Any:
        self._stop_unless_test_store()
        resp = self._client.post(self._rest_url(path), json=json)
        return self._handle_rest_response(resp)

    def rest_put(self, path: str, json: Any = None) -> Any:
        self._stop_unless_test_store()
        resp = self._client.put(self._rest_url(path), json=json)
        return self._handle_rest_response(resp)

    def rest_delete(self, path: str) -> Any:
        self._stop_unless_test_store()
        resp = self._client.delete(self._rest_url(path))
        return self._handle_rest_response(resp)

    # ── Helpers ──

    @staticmethod
    def to_gid(resource_type: str, id_or_gid: str) -> str:
        """Normalize an ID to a Shopify global ID.

        Accepts either a numeric ID or a full GID string.
        """
        id_str = str(id_or_gid)
        if id_str.startswith("gid://"):
            return id_str
        return f"gid://shopify/{resource_type}/{id_str}"

    @staticmethod
    def from_gid(gid: str) -> str:
        """Extract the numeric ID from a Shopify global ID."""
        if gid.startswith("gid://"):
            return gid.rsplit("/", 1)[-1]
        return gid


# Singleton
_client: ShopifyClient | None = None


def get_client() -> ShopifyClient:
    """Get the global client singleton."""
    global _client
    if _client is None:
        _client = ShopifyClient()
    return _client


def reset_client() -> None:
    """Reset the client singleton (for testing)."""
    global _client
    if _client is not None:
        _client.close()
    _client = None
