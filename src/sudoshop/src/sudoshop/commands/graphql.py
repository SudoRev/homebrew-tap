"""Direct GraphQL query passthrough.

Examples:
    sudoshop graphql query --query '{ shop { name } }'
    sudoshop graphql query --query @./tmp/my-query.graphql
    sudoshop graphql query --query @./tmp/q.graphql --variables '{"id":"gid://shopify/Product/1"}'
    cat query.graphql | sudoshop graphql query --query @-

This is the escape hatch when a workflow needs a query the typed CLI doesn't
cover yet. Returns the raw `data` field from the response as JSON.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from sudoshop.client import get_client

graphql_app = typer.Typer(help="Direct GraphQL query passthrough.")


def _resolve_query(arg: str) -> str:
    """Resolve --query: literal string, or @path / @- for stdin."""
    if arg.startswith("@"):
        path = arg[1:]
        if path == "-" or path == "":
            return sys.stdin.read()
        return Path(path).read_text()
    return arg


def _resolve_variables(arg: str | None) -> dict | None:
    if not arg:
        return None
    if arg.startswith("@"):
        path = arg[1:]
        if path == "-" or path == "":
            raw = sys.stdin.read()
        else:
            raw = Path(path).read_text()
    else:
        raw = arg
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise typer.BadParameter(f"--variables is not valid JSON: {e}")


@graphql_app.command()
def query(
    query: str = typer.Option(
        ...,
        "--query",
        "-q",
        help="GraphQL query string, or @path-to-file, or @- for stdin.",
    ),
    variables: str | None = typer.Option(
        None,
        "--variables",
        "-v",
        help="JSON object of variables, or @path-to-file, or @- for stdin.",
    ),
) -> None:
    """Execute a raw GraphQL query/mutation and print the `data` payload as JSON."""
    q = _resolve_query(query)
    vars_dict = _resolve_variables(variables)
    client = get_client()
    data = client.graphql(q, vars_dict)
    typer.echo(json.dumps(data, indent=2, default=str))
