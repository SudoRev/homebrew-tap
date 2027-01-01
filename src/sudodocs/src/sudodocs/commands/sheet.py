"""Google Sheets commands — a table-shaped surface for agents.

Conventions (see sheets_util):
- ``SHEET_ID`` is the spreadsheet id (the long token in its URL).
- ``--tab`` names a worksheet; omitted → the first tab.
- Row 1 is the schema. Reads return dicts keyed by header plus ``_row``.
- Writes take JSON objects keyed by header; every write reports what it touched.
- Default ``--input-option raw`` so ``2026-09-01`` stays a string, not a date serial.
"""

from __future__ import annotations

import json
from typing import Any, Optional

import typer

from sudodocs.client import DocsError, get_client
from sudodocs.config import get_config
from sudodocs.output import Format, output_error, output_result
from sudodocs.sheets_util import (
    ROW_KEY,
    SheetUtilError,
    a1,
    coerce_value,
    col_letter,
    contiguous_runs,
    dicts_to_rows,
    header_column,
    load_rows_input,
    matches_where,
    parse_where,
    quote_tab,
    rows_to_dicts,
    split_cell,
    spreadsheet_url,
    to_cell_value,
    utf16_len,
)

sheet_app = typer.Typer(no_args_is_help=True)

SPREADSHEET_MIME = "application/vnd.google-apps.spreadsheet"
_INPUT_OPTIONS = {"raw": "RAW", "user-entered": "USER_ENTERED"}


# ── helpers ──


def _fail(e: DocsError) -> None:
    output_error(error=e.code or f"GOOGLE_{e.status_code}", message=e.message, status=1)


def _fail_util(e: SheetUtilError) -> None:
    output_error(error=e.code, message=e.message, status=1)


def _input_option(value: str) -> str:
    try:
        return _INPUT_OPTIONS[value]
    except KeyError:
        output_error(
            error="SHEET_INVALID_INPUT",
            message=f"--input-option must be raw or user-entered, got {value!r}",
        )
        return "RAW"  # unreachable


def _tab_meta(raw: dict) -> dict:
    props = raw.get("properties", raw)
    grid = props.get("gridProperties", {})
    return {
        "sheet_id": props.get("sheetId"),
        "title": props.get("title"),
        "index": props.get("index"),
        "rows": grid.get("rowCount"),
        "cols": grid.get("columnCount"),
        "frozen_rows": grid.get("frozenRowCount", 0),
    }


def _meta(client: Any, sheet_id: str) -> dict:
    raw = client.get_spreadsheet(sheet_id)
    sid = raw.get("spreadsheetId", sheet_id)
    return {
        "id": sid,
        "title": raw.get("properties", {}).get("title"),
        "url": raw.get("spreadsheetUrl") or spreadsheet_url(sid),
        "tabs": [_tab_meta(s) for s in raw.get("sheets", [])],
    }


def _resolve_tab(meta: dict, tab: str | None) -> dict:
    """The tab dict for ``tab`` (or the first tab); exits SHEET_TAB_NOT_FOUND."""
    tabs = meta.get("tabs", [])
    if tab is None:
        if not tabs:
            output_error(error="SHEET_TAB_NOT_FOUND", message="Spreadsheet has no tabs")
        return tabs[0]
    for t in tabs:
        if t["title"] == tab:
            return t
    output_error(
        error="SHEET_TAB_NOT_FOUND",
        message=f"No tab named {tab!r}. Tabs: {', '.join(t['title'] for t in tabs)}",
    )
    return {}  # unreachable


def _read_table(client: Any, sheet_id: str, tab: str) -> tuple[list[str], list[dict]]:
    values = client.get_values(sheet_id, quote_tab(tab))
    return rows_to_dicts(values)


def _parse_header(header: str | None) -> list[str]:
    if not header:
        return []
    cols = [c.strip() for c in header.split(",")]
    if any(not c for c in cols):
        output_error(error="SHEET_INVALID_INPUT", message=f"Empty column name in header: {header!r}")
    return cols


def _checkbox_request(sheet_gid: int, col_idx: int, start_row: int, end_row: int | None) -> dict:
    rng: dict = {
        "sheetId": sheet_gid,
        "startRowIndex": start_row - 1,
        "startColumnIndex": col_idx - 1,
        "endColumnIndex": col_idx,
    }
    if end_row is not None:
        rng["endRowIndex"] = end_row
    return {
        "setDataValidation": {
            "range": rng,
            "rule": {"condition": {"type": "BOOLEAN"}, "strict": True, "showCustomUi": True},
        }
    }


def _freeze_request(sheet_gid: int, rows: int = 1) -> dict:
    return {
        "updateSheetProperties": {
            "properties": {"sheetId": sheet_gid, "gridProperties": {"frozenRowCount": rows}},
            "fields": "gridProperties.frozenRowCount",
        }
    }


# ── format / relink helpers ──

# House defaults (dark header, faint zebra band, Jira-blue links). Overridable per call.
_HEADER_BG = {"red": 0.16, "green": 0.23, "blue": 0.31}
_HEADER_FG = {"red": 1.0, "green": 1.0, "blue": 1.0}
_BAND_BG = {"red": 0.95, "green": 0.96, "blue": 0.98}
_LINK_COLOR = {"red": 0.05, "green": 0.4, "blue": 0.75}
_WHITE = {"red": 1.0, "green": 1.0, "blue": 1.0}
# The SudoRev-ecosystem default for `relink`; both flags are overridable for any token scheme.
_DEFAULT_LINK_PATTERN = r"EARL-\d+"
_DEFAULT_URL_TEMPLATE = "https://earlbear.atlassian.net/browse/{match}"


def _hex_rgb(value: str) -> dict:
    """`#RRGGBB` / `RRGGBB` -> a Sheets rgbColor (0..1 floats)."""
    s = value.strip().lstrip("#")
    if len(s) != 6 or any(c not in "0123456789abcdefABCDEF" for c in s):
        raise SheetUtilError("SHEET_INVALID_INPUT", f"--*-color must be a 6-digit hex, got {value!r}")
    return {k: int(s[i : i + 2], 16) / 255 for k, i in (("red", 0), ("green", 2), ("blue", 4))}


def _resolve_col(header: list[str], token: str) -> int:
    """0-based column index for a header name or a column letter (via header_column)."""
    return header_column(header, token) - 1


def _link_runs(text: str, rx: Any, template: str, color: dict, underline: bool) -> Optional[list]:
    """textFormatRuns hyperlinking every match of ``rx`` in ``text`` (or None if none).

    Runs must start at index 0 and strictly increase; a run's format holds until the next
    run, so we reset to plain format after each match unless it ends the string."""
    matches = list(rx.finditer(text))
    if not matches:
        return None
    runs: dict[int, dict] = {}
    at = lambda i: utf16_len(text[:i])  # noqa: E731
    if matches[0].start() != 0:
        runs[0] = {"startIndex": 0, "format": {}}
    for m in matches:
        uri = template.replace("{match}", m.group(0)).replace("{0}", m.group(0))
        fmt: dict = {"link": {"uri": uri}, "foregroundColorStyle": {"rgbColor": color}}
        if underline:
            fmt["underline"] = True
        runs[m.start()] = {"startIndex": at(m.start()), "format": fmt}
        if m.end() < len(text):
            runs.setdefault(m.end(), {"startIndex": at(m.end()), "format": {}})
    return [runs[k] for k in sorted(runs)]


def _sheet_bandings(client: Any, sheet_id: str, gid: int) -> list[int]:
    """bandedRangeIds already present on ``gid`` (so a re-format can clear them first)."""
    return client.get_banded_ranges(sheet_id).get(gid, [])


def _format_requests(
    gid: int, ncols: int, nrows: int, wrap_idx: list[int], widths: dict[int, int],
    band: bool, freeze_rows: int, freeze_cols: int,
    header_bg: dict, header_fg: dict, band_bg: dict,
) -> list[dict]:
    """Header styling + freeze + wrapped prose columns + column widths (+ optional banding)."""
    reqs: list[dict] = [
        {"repeatCell": {
            "range": {"sheetId": gid, "startRowIndex": 0, "endRowIndex": 1,
                      "startColumnIndex": 0, "endColumnIndex": ncols},
            "cell": {"userEnteredFormat": {
                "backgroundColorStyle": {"rgbColor": header_bg},
                "textFormat": {"bold": True, "foregroundColorStyle": {"rgbColor": header_fg}},
                "verticalAlignment": "MIDDLE", "wrapStrategy": "CLIP"}},
            "fields": "userEnteredFormat(backgroundColorStyle,textFormat,verticalAlignment,wrapStrategy)"}},
        {"updateSheetProperties": {
            "properties": {"sheetId": gid,
                           "gridProperties": {"frozenRowCount": freeze_rows, "frozenColumnCount": freeze_cols}},
            "fields": "gridProperties(frozenRowCount,frozenColumnCount)"}},
    ]
    for c in wrap_idx:
        reqs.append({"repeatCell": {
            "range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": nrows,
                      "startColumnIndex": c, "endColumnIndex": c + 1},
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
            "fields": "userEnteredFormat(wrapStrategy,verticalAlignment)"}})
    for c, w in widths.items():
        reqs.append({"updateDimensionProperties": {
            "range": {"sheetId": gid, "dimension": "COLUMNS", "startIndex": c, "endIndex": c + 1},
            "properties": {"pixelSize": w}, "fields": "pixelSize"}})
    if band and nrows > 1:
        # addBanding needs the LEGACY firstBandColor/secondBandColor rgb fields, not the
        # *ColorStyle variants — the API rejects the request otherwise.
        reqs.append({"addBanding": {"bandedRange": {
            "range": {"sheetId": gid, "startRowIndex": 1, "endRowIndex": nrows,
                      "startColumnIndex": 0, "endColumnIndex": ncols},
            "rowProperties": {"firstBandColor": _WHITE, "secondBandColor": band_bg}}}})
    return reqs


def _relink_requests(
    gid: int, typed: list[list[str | None]], rx: Any, template: str, skip_idx: set[int],
    color: dict, underline: bool,
) -> list[dict]:
    """One updateCells per data cell whose text contains a match (value re-sent + link runs).

    ``typed`` holds only text a person typed (None for the rest): sending a formula's result back would
    replace the formula, or block the cells an array formula fills."""
    reqs: list[dict] = []
    for r, row in enumerate(typed):
        if r == 0:
            continue  # header row
        for c, val in enumerate(row):
            if c in skip_idx or val is None:
                continue
            runs = _link_runs(val, rx, template, color, underline)
            if not runs:
                continue
            reqs.append({"updateCells": {
                "start": {"sheetId": gid, "rowIndex": r, "columnIndex": c},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": val}, "textFormatRuns": runs}]}],
                "fields": "userEnteredValue,textFormatRuns"}})
    return reqs


def _commit_batched(client: Any, sheet_id: str, reqs: list[dict], size: int = 300) -> int:
    """Apply ``reqs`` in chunks so no single batchUpdate blows past the request cap."""
    for i in range(0, len(reqs), size):
        client.sheets_batch_update(sheet_id, reqs[i : i + size])
    return len(reqs)


# ── commands ──


@sheet_app.command("create")
def sheet_create(
    title: str = typer.Option(..., "--title", help="Spreadsheet title"),
    folder_id: Optional[str] = typer.Option(
        None, "--folder-id", help="Drive folder to place it in (default: GOOGLE_DRIVE_FOLDER_ID)"
    ),
    tab: Optional[list[str]] = typer.Option(
        None, "--tab", help="Worksheet title (repeatable; default: one tab named Sheet1)"
    ),
    header: Optional[str] = typer.Option(
        None, "--header", help='Comma-separated header written to row 1 of every tab, e.g. "key,summary,status"'
    ),
    freeze_header: bool = typer.Option(False, "--freeze-header", help="Freeze row 1"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Create a spreadsheet in a Drive folder, optionally with tabs and a header row.

    Examples:
        sudodocs sheet create --title "EARL Proposals" --tab Proposals --header "id,summary,approved" --freeze-header
    """
    client = get_client()
    folder = folder_id or get_config().drive_folder_id
    cols = _parse_header(header)
    try:
        raw = client.create_spreadsheet(title, sheet_titles=tab or None)
        sid = raw["spreadsheetId"]
        if folder:
            client.move_to_folder(sid, folder)
        tabs = [_tab_meta(s) for s in raw.get("sheets", [])]
        if cols:
            data = [{"range": a1(t["title"], 1, 1, len(cols), 1), "values": [cols]} for t in tabs]
            client.batch_update_values(sid, data, "RAW")
        if freeze_header:
            client.sheets_batch_update(sid, [_freeze_request(t["sheet_id"]) for t in tabs])
            for t in tabs:
                t["frozen_rows"] = 1
        result = {
            "id": sid,
            "title": raw.get("properties", {}).get("title", title),
            "url": raw.get("spreadsheetUrl") or spreadsheet_url(sid),
            "folder_id": folder or None,
            "header": cols or None,
            "tabs": tabs,
        }
        output_result(result, format=format)
    except DocsError as e:
        _fail(e)


@sheet_app.command("list")
def sheet_list(
    folder_id: Optional[str] = typer.Option(
        None, "--folder-id", help="Drive folder to list (default: GOOGLE_DRIVE_FOLDER_ID)"
    ),
    limit: int = typer.Option(100, "--limit", help="Maximum spreadsheets to return"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """List spreadsheets in a Drive folder (newest modified first)."""
    client = get_client()
    try:
        files = client.list_files(folder_id=folder_id, mime_type=SPREADSHEET_MIME, max_results=limit)
        data = [
            {
                "id": f.get("id"),
                "name": f.get("name"),
                "modified": f.get("modifiedTime"),
                "url": f.get("webViewLink") or spreadsheet_url(f.get("id", "")),
            }
            for f in files
        ]
        output_result(data, format=format, columns=["id", "name", "modified", "url"])
    except DocsError as e:
        _fail(e)


@sheet_app.command("get")
def sheet_get(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Show a spreadsheet's title, URL and tabs (sheet_id, size, frozen rows)."""
    client = get_client()
    try:
        output_result(_meta(client, sheet_id), format=format)
    except DocsError as e:
        _fail(e)


@sheet_app.command("read")
def sheet_read(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    range_: Optional[str] = typer.Option(
        None, "--range", help="Explicit A1 range (e.g. A1:C10); returns raw rows, no header mapping"
    ),
    raw: bool = typer.Option(False, "--raw", help="Return raw rows (lists) instead of header-keyed dicts"),
    where: Optional[list[str]] = typer.Option(
        None, "--where", help="Filter column=value (repeatable, AND). Booleans: approved=true"
    ),
    limit: Optional[int] = typer.Option(None, "--limit", help="Maximum rows to return"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Read a tab as a list of objects keyed by its header row (plus _row).

    Checkbox cells come back as true/false; dates as the displayed string.

    Examples:
        sudodocs sheet read $ID --tab Proposals --where approved=true --where jira_key=
    """
    client = get_client()
    try:
        clauses = parse_where(where)
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        if range_:
            rng = range_ if "!" in range_ else f"{quote_tab(t['title'])}!{range_}"
            rows: Any = client.get_values(sheet_id, rng)
            output_result(rows[:limit] if limit else rows, format=format)
            return
        values = client.get_values(sheet_id, quote_tab(t["title"]))
        if raw:
            output_result(values[:limit] if limit else values, format=format)
            return
        header, rows = rows_to_dicts(values)
        if clauses:
            rows = [r for r in rows if matches_where(r, clauses)]
        if limit:
            rows = rows[:limit]
        output_result(rows, format=format, columns=[ROW_KEY] + header if rows else None)
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("append")
def sheet_append(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    json_: Optional[str] = typer.Option(None, "--json", help="JSON object or array of objects keyed by header"),
    file: Optional[str] = typer.Option(None, "--file", help="Path to a JSON (array) or JSON-lines file"),
    input_option: str = typer.Option("raw", "--input-option", help="raw (default) or user-entered"),
    ignore_unknown: bool = typer.Option(False, "--ignore-unknown", help="Drop keys not in the header instead of failing"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Append rows (objects keyed by header) below the last data row.

    Examples:
        sudodocs sheet append $ID --tab Proposals --json '[{"proposal_id":"P-1","summary":"..."}]'
    """
    client = get_client()
    opt = _input_option(input_option)
    try:
        rows = load_rows_input(json_, file)
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        header, _ = _read_table(client, sheet_id, t["title"])
        if not header:
            output_error(
                error="SHEET_HEADER_MISMATCH",
                message=f"Tab {t['title']!r} has no header row; run 'sheet ensure-tab --header' first",
            )
        values = dicts_to_rows(rows, header, ignore_unknown=ignore_unknown)
        resp = client.append_values(sheet_id, quote_tab(t["title"]), values, opt)
        updates = resp.get("updates", {})
        output_result(
            {
                "tab": t["title"],
                "appended": updates.get("updatedRows", len(values)),
                "updated_range": updates.get("updatedRange"),
                "updated_cells": updates.get("updatedCells"),
            },
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("upsert")
def sheet_upsert(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    key_column: str = typer.Option(..., "--key-column", help="Header column that identifies a row (e.g. key)"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    json_: Optional[str] = typer.Option(None, "--json", help="JSON object or array of objects keyed by header"),
    file: Optional[str] = typer.Option(None, "--file", help="Path to a JSON (array) or JSON-lines file"),
    input_option: str = typer.Option("raw", "--input-option", help="raw (default) or user-entered"),
    ignore_unknown: bool = typer.Option(False, "--ignore-unknown", help="Drop keys not in the header instead of failing"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Update rows matched on --key-column, append the rest. Partial: only the
    columns you supply are written, so human-owned columns are never clobbered.

    Costs one values.batchUpdate (updates) plus one append (inserts), whatever the row count.

    Examples:
        sudodocs sheet upsert $ID --tab Register --key-column key --file /tmp/rows.json
    """
    client = get_client()
    opt = _input_option(input_option)
    try:
        rows = load_rows_input(json_, file)
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        tab_title = t["title"]
        header, existing = _read_table(client, sheet_id, tab_title)
        if key_column not in header:
            output_error(
                error="SHEET_KEY_COLUMN_MISSING",
                message=f"Key column {key_column!r} not in header of {tab_title!r}: {', '.join(header)}",
            )
        # index existing rows by key (first occurrence wins; the rest are reported)
        index: dict[str, int] = {}
        duplicates: list[str] = []
        for r in existing:
            k = str(r.get(key_column, "")).strip()
            if not k:
                continue
            if k in index:
                duplicates.append(k)
            else:
                index[k] = r[ROW_KEY]

        known = set(header)
        updates: list[dict] = []
        updated_keys: list[str] = []
        to_insert: list[dict] = []
        seen_input: set[str] = set()
        for i, row in enumerate(rows):
            if not isinstance(row, dict) or key_column not in row or str(row[key_column]).strip() == "":
                raise SheetUtilError(
                    "SHEET_INVALID_INPUT", f"Input row {i} is missing the key column {key_column!r}"
                )
            k = str(row[key_column]).strip()
            unknown = sorted(c for c in row if c not in known and c != ROW_KEY)
            if unknown and not ignore_unknown:
                raise SheetUtilError(
                    "SHEET_UNKNOWN_COLUMN",
                    f"Input row {i} has columns not in the header: {', '.join(unknown)}",
                )
            if k in seen_input:
                raise SheetUtilError("SHEET_INVALID_INPUT", f"Input contains key {k!r} more than once")
            seen_input.add(k)
            if k in index:
                sheet_row = index[k]
                cols = [header.index(c) + 1 for c in row if c in known and c != key_column]
                for start, end in contiguous_runs(cols):
                    vals = [to_cell_value(row[header[ci - 1]]) for ci in range(start, end + 1)]
                    updates.append(
                        {"range": a1(tab_title, start, sheet_row, end, sheet_row), "values": [vals]}
                    )
                updated_keys.append(k)
            else:
                to_insert.append(row)

        updated_cells = 0
        if updates:
            resp = client.batch_update_values(sheet_id, updates, opt)
            updated_cells = resp.get("totalUpdatedCells", 0)
        appended_range = None
        if to_insert:
            values = dicts_to_rows(to_insert, header, ignore_unknown=True)
            resp = client.append_values(sheet_id, quote_tab(tab_title), values, opt)
            appended_range = resp.get("updates", {}).get("updatedRange")
        output_result(
            {
                "tab": tab_title,
                "key_column": key_column,
                "updated": updated_keys,
                "inserted": [str(r[key_column]).strip() for r in to_insert],
                "duplicates": sorted(set(duplicates)),
                "updated_cells": updated_cells,
                "appended_range": appended_range,
            },
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("set")
def sheet_set(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    cell: str = typer.Option(..., "--cell", help="Cell reference, e.g. K2"),
    value: str = typer.Option(..., "--value", help="Value to write"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    type_: str = typer.Option("auto", "--type", help="auto (default) | string | bool | number"),
    input_option: str = typer.Option("raw", "--input-option", help="raw (default) or user-entered"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Write one cell. --type auto turns true/false into a checkbox value and digits into numbers.

    Examples:
        sudodocs sheet set $ID --tab Proposals --cell K2 --value true
        sudodocs sheet set $ID --tab Proposals --cell L2 --value "approved, prioritize" --type string
    """
    client = get_client()
    opt = _input_option(input_option)
    try:
        col, row = split_cell(cell)
        typed = coerce_value(value, type_)
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        rng = a1(t["title"], col, row)
        resp = client.update_values(sheet_id, rng, [[typed]], opt)
        output_result(
            {
                "tab": t["title"],
                "cell": f"{col_letter(col)}{row}",
                "value": typed,
                "updated_cells": resp.get("updatedCells", 1),
            },
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("ensure-tab")
def sheet_ensure_tab(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    tab: str = typer.Option(..., "--tab", help="Worksheet title to ensure"),
    header: Optional[str] = typer.Option(None, "--header", help="Comma-separated header expected in row 1"),
    checkbox_column: Optional[list[str]] = typer.Option(
        None, "--checkbox-column", help="Header name (or letter) to give BOOLEAN checkbox validation from row 2 down (repeatable)"
    ),
    freeze_header: bool = typer.Option(False, "--freeze-header", help="Freeze row 1"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Idempotently make sure a tab exists with the given header.

    Creates the tab if missing, writes the header if row 1 is empty, and fails
    with SHEET_HEADER_MISMATCH if row 1 differs from --header. Safe to run every cycle.

    Examples:
        sudodocs sheet ensure-tab $ID --tab Proposals --header "proposal_id,summary,approved" --checkbox-column approved --freeze-header
    """
    client = get_client()
    cols = _parse_header(header)
    try:
        meta = _meta(client, sheet_id)
        existing = next((t for t in meta["tabs"] if t["title"] == tab), None)
        created = False
        if existing is None:
            client.sheets_batch_update(sheet_id, [{"addSheet": {"properties": {"title": tab}}}])
            meta = _meta(client, sheet_id)
            existing = _resolve_tab(meta, tab)
            created = True
        gid = existing["sheet_id"]

        row1 = client.get_values(sheet_id, a1(tab, 1, 1, max(len(cols), 1) + 50, 1))
        current = [str(c).strip() for c in (row1[0] if row1 else [])]
        while current and current[-1] == "":
            current.pop()
        header_written = False
        if cols:
            if not current:
                client.update_values(sheet_id, a1(tab, 1, 1, len(cols), 1), [cols], "RAW")
                header_written = True
                current = cols
            elif current != cols:
                output_error(
                    error="SHEET_HEADER_MISMATCH",
                    message=(
                        f"Tab {tab!r} header differs from --header.\n"
                        f"  sheet: {', '.join(current)}\n  expected: {', '.join(cols)}"
                    ),
                )

        requests: list[dict] = []
        applied: list[str] = []
        for c in checkbox_column or []:
            idx = header_column(current, c)
            requests.append(_checkbox_request(gid, idx, 2, None))
            applied.append(current[idx - 1] if idx <= len(current) else col_letter(idx))
        if freeze_header and existing.get("frozen_rows", 0) < 1:
            requests.append(_freeze_request(gid))
        if requests:
            client.sheets_batch_update(sheet_id, requests)

        output_result(
            {
                "tab": tab,
                "sheet_id": gid,
                "created": created,
                "header_written": header_written,
                "header": current,
                "checkbox_columns": applied,
                "frozen": bool(freeze_header or existing.get("frozen_rows", 0) >= 1),
                "url": spreadsheet_url(meta["id"], gid),
            },
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("add-checkbox")
def sheet_add_checkbox(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    column: str = typer.Option(..., "--column", help="Header name or column letter"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    start_row: int = typer.Option(2, "--start-row", help="First row to validate (default 2, below the header)"),
    end_row: Optional[int] = typer.Option(None, "--end-row", help="Last row (default: open-ended to the sheet bottom)"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Apply BOOLEAN (checkbox) data validation to a column.

    Examples:
        sudodocs sheet add-checkbox $ID --tab Proposals --column approved
    """
    client = get_client()
    try:
        if start_row < 1:
            raise SheetUtilError("SHEET_INVALID_INPUT", "--start-row must be >= 1")
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        header, _ = _read_table(client, sheet_id, t["title"])
        idx = header_column(header, column)
        client.sheets_batch_update(sheet_id, [_checkbox_request(t["sheet_id"], idx, start_row, end_row)])
        letter = col_letter(idx)
        rng = f"{letter}{start_row}:{letter}{end_row}" if end_row else f"{letter}{start_row}:{letter}"
        output_result(
            {"tab": t["title"], "column": letter, "header": header[idx - 1] if idx <= len(header) else None,
             "range": rng, "applied": True},
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("url")
def sheet_url(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title to deep-link (#gid=)"),
) -> None:
    """Print the spreadsheet URL (plain text), optionally deep-linked to a tab."""
    if tab is None:
        print(spreadsheet_url(sheet_id))
        return
    client = get_client()
    try:
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        print(spreadsheet_url(sheet_id, t["sheet_id"]))
    except DocsError as e:
        _fail(e)


@sheet_app.command("format")
def sheet_format(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    wrap_col: list[str] = typer.Option(
        [], "--wrap-col", help="Header name or letter to wrap + top-align (repeatable)"),
    width: list[str] = typer.Option(
        [], "--width", help="COL:PIXELS, e.g. summary:300 or C:300 (repeatable)"),
    band: bool = typer.Option(True, "--band/--no-band", help="Zebra-band the data rows"),
    freeze_rows: int = typer.Option(1, "--freeze-rows", help="Frozen header rows"),
    freeze_cols: int = typer.Option(0, "--freeze-cols", help="Frozen leading columns"),
    header_color: Optional[str] = typer.Option(None, "--header-color", help="Header background hex"),
    header_text_color: Optional[str] = typer.Option(None, "--header-text-color", help="Header text hex"),
    band_color: Optional[str] = typer.Option(None, "--band-color", help="Zebra band hex"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Apply Mycroft's house look to a tab: bold banded header, frozen rows, wrapped prose
    columns, and column widths. Idempotent — re-running re-asserts the same formatting.

    Examples:
        sudodocs sheet format $ID --tab Register --wrap-col summary --wrap-col notes \\
            --width summary:300 --width notes:200 --freeze-cols 1
    """
    client = get_client()
    try:
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        gid = t["sheet_id"]
        header, rows = _read_table(client, sheet_id, t["title"])
        ncols = max(len(header), 1)
        nrows = len(rows) + 1  # header + data
        wrap_idx = [_resolve_col(header, c) for c in wrap_col]
        widths: dict[int, int] = {}
        for spec in width:
            if ":" not in spec:
                raise SheetUtilError("SHEET_INVALID_INPUT", f"--width must be COL:PIXELS, got {spec!r}")
            col, px = spec.rsplit(":", 1)
            if not px.isdigit():
                raise SheetUtilError("SHEET_INVALID_INPUT", f"--width pixels must be an integer, got {spec!r}")
            widths[_resolve_col(header, col.strip())] = int(px)
        reqs: list[dict] = []
        if band:
            reqs += [{"deleteBanding": {"bandedRangeId": b}}
                     for b in _sheet_bandings(client, sheet_id, gid)]
        reqs += _format_requests(
            gid, ncols, nrows, wrap_idx, widths, band, freeze_rows, freeze_cols,
            _hex_rgb(header_color) if header_color else _HEADER_BG,
            _hex_rgb(header_text_color) if header_text_color else _HEADER_FG,
            _hex_rgb(band_color) if band_color else _BAND_BG)
        applied = _commit_batched(client, sheet_id, reqs)
        output_result(
            {"tab": t["title"], "gid": gid, "rows": nrows, "cols": ncols,
             "wrap_cols": [col_letter(i + 1) for i in wrap_idx], "banded": band,
             "requests_applied": applied},
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


@sheet_app.command("relink")
def sheet_relink(
    sheet_id: str = typer.Argument(..., help="Spreadsheet ID"),
    tab: Optional[str] = typer.Option(None, "--tab", help="Worksheet title (default: first tab)"),
    pattern: str = typer.Option(
        _DEFAULT_LINK_PATTERN, "--pattern", help="Regex whose matches become links (default: EARL-\\d+)"),
    url_template: str = typer.Option(
        _DEFAULT_URL_TEMPLATE, "--url-template",
        help="URL per match; {match}/{0} is the matched text (default: Jira browse)"),
    skip_col: list[str] = typer.Option(
        [], "--skip-col", help="Header name or letter to leave untouched, e.g. a checkbox (repeatable)"),
    link_color: Optional[str] = typer.Option(None, "--link-color", help="Link text hex"),
    underline: bool = typer.Option(True, "--underline/--no-underline", help="Underline links"),
    format: Format = typer.Option(Format.json, "--format", "-f", help="Output format"),
) -> None:
    """Hyperlink every token matching --pattern in a tab, in place — including tokens embedded
    in prose cells (rich-text runs). Idempotent — re-running re-asserts the same links.
    A cell that holds a formula, or is filled by one, is left as it is.

    Examples:
        sudodocs sheet relink $ID --tab Register
        sudodocs sheet relink $ID --tab Proposals --skip-col approved
    """
    client = get_client()
    try:
        import re

        rx = re.compile(pattern)
        meta = _meta(client, sheet_id)
        t = _resolve_tab(meta, tab)
        header, _ = _read_table(client, sheet_id, t["title"])
        skip_idx = {_resolve_col(header, c) for c in skip_col}
        typed = client.get_typed_text(sheet_id, quote_tab(t["title"]), t["sheet_id"])
        reqs = _relink_requests(
            t["sheet_id"], typed, rx, url_template, skip_idx,
            _hex_rgb(link_color) if link_color else _LINK_COLOR, underline)
        applied = _commit_batched(client, sheet_id, reqs)
        output_result(
            {"tab": t["title"], "gid": t["sheet_id"], "pattern": pattern,
             "cells_linked": applied},
            format=format,
        )
    except SheetUtilError as e:
        _fail_util(e)
    except DocsError as e:
        _fail(e)


__all__ = ["sheet_app", "json"]
