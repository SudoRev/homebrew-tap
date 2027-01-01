"""Pure helpers for the ``sudodocs sheet`` command group (no I/O).

Conventions shared by every ``sheet`` command:

- Row 1 of a tab is the **schema** (the header). Data starts at row 2.
- Reads return one dict per data row keyed by header, plus ``_row`` (the
  1-based sheet row) so an agent can address a cell precisely afterwards.
- Writes take dicts keyed by header and are mapped to positional rows; an
  unknown key is an error unless the caller opts into ``ignore_unknown``.
"""

from __future__ import annotations

import json
import re
from typing import Any

ROW_KEY = "_row"

_CELL_RE = re.compile(r"^([A-Za-z]{1,3})(\d+)$")


class SheetUtilError(Exception):
    """A user-input problem detected before any API call is made."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


# ── A1 notation ──


def col_letter(index: int) -> str:
    """1-based column index → letter(s): 1 → A, 26 → Z, 27 → AA."""
    if index < 1:
        raise SheetUtilError("SHEET_INVALID_INPUT", f"Column index must be >= 1, got {index}")
    letters = ""
    n = index
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def col_index(letters: str) -> int:
    """Column letter(s) → 1-based index: A → 1, Z → 26, AA → 27."""
    s = letters.strip().upper()
    if not s or not s.isalpha():
        raise SheetUtilError("SHEET_INVALID_INPUT", f"Not a column letter: {letters!r}")
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch) - 64)
    return n


def quote_tab(tab: str) -> str:
    """Quote a worksheet title for A1 notation (``'Story Proposals'``)."""
    return "'" + tab.replace("'", "''") + "'"


def a1(
    tab: str,
    start_col: int | None = None,
    start_row: int | None = None,
    end_col: int | None = None,
    end_row: int | None = None,
) -> str:
    """Build an A1 range like ``'Tab'!B2:D9``.

    With no coordinates the range is the whole tab. ``end_*`` default to the
    matching ``start_*`` so a single cell is ``a1(tab, 2, 7)`` → ``'Tab'!B7``.
    An open-ended column range omits the row (``a1(tab, 2, None, 2, None)`` →
    ``'Tab'!B:B``).
    """
    base = quote_tab(tab)
    if start_col is None and start_row is None:
        return base
    ec = end_col if end_col is not None else start_col
    er = end_row if end_row is not None else start_row
    start = f"{col_letter(start_col) if start_col else ''}{start_row or ''}"
    end = f"{col_letter(ec) if ec else ''}{er or ''}"
    return f"{base}!{start}:{end}" if end != start or (start_col and not start_row) else f"{base}!{start}"


def split_cell(cell: str) -> tuple[int, int]:
    """``'B7'`` → ``(2, 7)`` (1-based column, row)."""
    m = _CELL_RE.match(cell.strip())
    if not m:
        raise SheetUtilError("SHEET_INVALID_INPUT", f"Not a cell reference like B7: {cell!r}")
    return col_index(m.group(1)), int(m.group(2))


# ── Rows ↔ dicts ──


def normalize_header(values: list[list[Any]]) -> list[str]:
    """The header row as strings (row 1 of a values grid), trimmed."""
    if not values:
        return []
    return [str(c).strip() for c in values[0]]


def rows_to_dicts(values: list[list[Any]], first_row: int = 1) -> tuple[list[str], list[dict]]:
    """Map a values grid whose first row is the header to a list of dicts.

    Short rows are padded with ``""`` so every dict has every header key;
    rows are tagged with ``_row`` (the 1-based sheet row). Fully blank rows are
    skipped, but their row numbers are still consumed so ``_row`` stays honest.
    """
    header = normalize_header(values)
    rows: list[dict] = []
    for offset, raw in enumerate(values[1:], start=1):
        cells = list(raw) + [""] * (len(header) - len(raw))
        if all(c in ("", None) for c in cells):
            continue
        row = {h: cells[i] for i, h in enumerate(header) if h}
        row[ROW_KEY] = first_row + offset
        rows.append(row)
    return header, rows


def to_cell_value(value: Any) -> Any:
    """Coerce a JSON value to something the Sheets API accepts in a cell."""
    if value is None:
        return ""
    if isinstance(value, (bool, int, float, str)):
        return value
    return json.dumps(value, default=str)


def dicts_to_rows(
    rows: list[dict], header: list[str], ignore_unknown: bool = False
) -> list[list[Any]]:
    """Map dicts keyed by header → positional rows in header order.

    Keys not in the header raise ``SHEET_UNKNOWN_COLUMN`` unless
    ``ignore_unknown``; ``_row`` is always ignored. Missing keys become ``""``.
    """
    known = set(header)
    out: list[list[Any]] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise SheetUtilError("SHEET_INVALID_INPUT", f"Row {i} is not an object: {row!r}")
        unknown = sorted(k for k in row if k not in known and k != ROW_KEY)
        if unknown and not ignore_unknown:
            raise SheetUtilError(
                "SHEET_UNKNOWN_COLUMN",
                f"Row {i} has columns not in the header: {', '.join(unknown)}. "
                f"Header is: {', '.join(header)}",
            )
        out.append([to_cell_value(row.get(h, "")) for h in header])
    return out


# ── Values ──


def normalize_bool(value: Any) -> bool:
    """Checkbox-aware truthiness: TRUE/true/1/yes → True; ''/FALSE/0/None → False."""
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    return str(value).strip().lower() in ("true", "1", "yes", "y", "x", "✓")


def coerce_value(value: str, type_: str = "auto") -> Any:
    """Turn a CLI string into a typed cell value.

    ``auto`` recognizes booleans (``true``/``false``, any case) and numbers;
    everything else stays a string. ``string`` never converts, so ``"true"``
    and ``"007"`` survive verbatim (pair with ``--input-option raw``).
    """
    if type_ == "string":
        return value
    if type_ == "bool":
        low = value.strip().lower()
        if low in ("true", "false"):
            return low == "true"
        raise SheetUtilError("SHEET_INVALID_INPUT", f"Not a boolean: {value!r} (use true/false)")
    if type_ == "number":
        try:
            return int(value) if re.fullmatch(r"-?\d+", value.strip()) else float(value)
        except ValueError as e:
            raise SheetUtilError("SHEET_INVALID_INPUT", f"Not a number: {value!r}") from e
    if type_ != "auto":
        raise SheetUtilError(
            "SHEET_INVALID_INPUT", f"Unknown --type {type_!r} (auto|string|bool|number)"
        )
    low = value.strip().lower()
    if low in ("true", "false"):
        return low == "true"
    if re.fullmatch(r"-?\d+", value.strip()):
        return int(value)
    if re.fullmatch(r"-?\d+\.\d+", value.strip()):
        return float(value)
    return value


# ── Filtering ──


def parse_where(items: list[str] | None) -> list[tuple[str, str]]:
    """``["approved=true", "status=proposed"]`` → ``[("approved","true"), ...]``."""
    clauses: list[tuple[str, str]] = []
    for item in items or []:
        if "=" not in item:
            raise SheetUtilError(
                "SHEET_INVALID_INPUT", f"--where expects column=value, got {item!r}"
            )
        col, _, val = item.partition("=")
        clauses.append((col.strip(), val))
    return clauses


def matches_where(row: dict, clauses: list[tuple[str, str]]) -> bool:
    """AND of every clause. Booleans compare bool-wise; strings case-insensitively.

    An empty expected value (``jira_key=``) matches an empty cell.
    """
    for col, expected in clauses:
        actual = row.get(col, "")
        exp_low = expected.strip().lower()
        if exp_low in ("true", "false") or isinstance(actual, bool):
            if normalize_bool(actual) != (exp_low == "true"):
                return False
            continue
        if str(actual).strip().lower() != exp_low:
            return False
    return True


# ── Input loading ──


def load_rows_input(json_text: str | None, file_path: str | None) -> list[dict]:
    """Rows from ``--json`` or ``--file`` (one of them, not both).

    Accepts a JSON array of objects, a single object (treated as one row), or
    a JSON-lines file. Rejects anything else with ``SHEET_INVALID_INPUT``.
    """
    if bool(json_text) == bool(file_path):
        raise SheetUtilError("SHEET_INVALID_INPUT", "Provide exactly one of --json or --file")
    if file_path:
        try:
            with open(file_path, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as e:
            raise SheetUtilError("SHEET_INVALID_INPUT", f"Cannot read {file_path}: {e}") from e
    else:
        text = json_text or ""
    text = text.strip()
    if not text:
        raise SheetUtilError("SHEET_INVALID_INPUT", "Input is empty")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # JSON lines: one object per line
        try:
            data = [json.loads(line) for line in text.splitlines() if line.strip()]
        except json.JSONDecodeError as e:
            raise SheetUtilError("SHEET_INVALID_INPUT", f"Input is not JSON: {e}") from e
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        raise SheetUtilError(
            "SHEET_INVALID_INPUT", "Input must be a JSON object or an array of objects"
        )
    return data


def header_column(header: list[str], column: str) -> int:
    """Resolve ``column`` (a header name or a letter like ``K``) to a 1-based index."""
    if column in header:
        return header.index(column) + 1
    if re.fullmatch(r"[A-Za-z]{1,3}", column.strip()):
        return col_index(column)
    raise SheetUtilError(
        "SHEET_COLUMN_NOT_FOUND",
        f"Column {column!r} is neither a header name nor a column letter. "
        f"Header is: {', '.join(header)}",
    )


def contiguous_runs(indices: list[int]) -> list[tuple[int, int]]:
    """``[1,2,3,5,7,8]`` → ``[(1,3),(5,5),(7,8)]`` for batching cell ranges."""
    runs: list[tuple[int, int]] = []
    for i in sorted(set(indices)):
        if runs and runs[-1][1] == i - 1:
            runs[-1] = (runs[-1][0], i)
        else:
            runs.append((i, i))
    return runs


def spreadsheet_url(spreadsheet_id: str, sheet_id: int | None = None) -> str:
    url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
    return f"{url}#gid={sheet_id}" if sheet_id is not None else url


def utf16_len(text: str) -> int:
    """Length the way Google counts it in Docs and Sheets: an emoji is two."""
    return len(text.encode("utf-16-le")) // 2
