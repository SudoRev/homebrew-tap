"""Render an allowlisted session to sanitized HTML via claude-code-transcripts.

Flow: read the raw session -> sanitize its full text to a scratch JSONL (raw is never
rendered) -> run `claude-code-transcripts json` on the sanitized copy -> the site's
restyle step themes the output. Allowlist-only: callers must check the allowlist first.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from .scrub import _redact_in_place, scrub_transcript
from .verify import scan_clean

# The full-transcript scrubber now lives in scrub.py (shared with the Drive path). Kept here
# under its historical name so existing render callers/imports are unchanged.
sanitize_session_text = scrub_transcript

__all__ = [
    "sanitize_session_text",
    "scrub_transcript",
    "_redact_in_place",
    "render_session",
    "tool_result_ids",
    "annotate_tool_results",
]

# The renderer gives each tool call a data-tool-id but not the result that answers it, so a page
# reader can only guess which result belongs to which call (#830). The id is in the session file,
# so we add it to each result after the renderer is done.
#
# Matching is per message, keyed on the message's timestamp (the renderer prints the record's
# timestamp verbatim in <time data-timestamp>). Within one message the results are drawn in block
# order. A message is only touched when its timestamp is unique on both sides and the number of
# results agrees. Anything else stays bare, so a renderer change gives no ids, never wrong ones.
_ANCHOR = re.compile(r'<time[^>]*\bdata-timestamp="([^"]*)"|<div class="tool-result(?=[ "])')
_RESULT_OPEN = '<div class="tool-result'


def tool_result_ids(jsonl_text: str) -> dict[str, list[str] | None]:
    """Map each record timestamp to the tool_use_ids of the results it carries, in block order.

    A timestamp shared by two records that both carry results maps to None (can't tell them apart).
    """
    out: dict[str, list[str] | None] = {}
    for line in jsonl_text.splitlines():
        try:
            rec = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(rec, dict) or not isinstance(rec.get("message"), dict):
            continue
        ts = rec.get("timestamp")
        content = rec["message"].get("content")
        if not isinstance(ts, str) or not isinstance(content, list):
            continue
        ids = [
            str(b.get("tool_use_id", ""))
            for b in content
            if isinstance(b, dict) and b.get("type") == "tool_result"
        ]
        if not ids:
            continue
        out[ts] = None if ts in out else ids
    return out


def annotate_tool_results(
    page_html: str, ids_by_ts: dict[str, list[str] | None]
) -> tuple[str, int, int]:
    """Add data-tool-id to each .tool-result whose message can be matched exactly.

    Returns (html, results given an id, results left bare).
    """
    # Walk the page in order: each <time> starts a message, each result div belongs to the last one.
    messages: list[tuple[str | None, list[int]]] = [(None, [])]
    for m in _ANCHOR.finditer(page_html):
        if m.group(1) is not None:
            messages.append((html.unescape(m.group(1)), []))
        else:
            messages[-1][1].append(m.start())
    seen = Counter(ts for ts, _ in messages if ts is not None)

    inserts: list[tuple[int, str]] = []
    bare = 0
    for ts, spots in messages:
        if not spots:
            continue
        ids = ids_by_ts.get(ts) if ts is not None else None
        if ids is None or seen[ts] != 1 or len(ids) != len(spots) or not all(ids):
            bare += len(spots)
            continue
        inserts.extend(zip(spots, ids))

    out = page_html
    for at, tool_id in sorted(inserts, reverse=True):
        attr = f'<div data-tool-id="{html.escape(tool_id, quote=True)}" class="tool-result'
        out = out[:at] + attr + out[at + len(_RESULT_OPEN) :]
    return out, len(inserts), bare


def render_session(
    raw_text: str,
    session_id: str,
    out_dir: Path,
    *,
    redact_emails: bool = True,
    extra_patterns: list[str] | None = None,
    tool_version: str | None = None,
) -> dict:
    """Sanitize then render one session to out_dir/<session_id>/. Returns manifest entry.

    Raises RuntimeError if the sanitized text still trips gitleaks (defense in depth).
    """
    sanitized = sanitize_session_text(
        raw_text, redact_emails=redact_emails, extra_patterns=extra_patterns
    )
    if not scan_clean(sanitized):
        raise RuntimeError(
            f"Sanitized session {session_id} still trips gitleaks; refusing to render."
        )

    session_out = out_dir / session_id
    session_out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as td:
        sanitized_path = Path(td) / f"{session_id}.jsonl"
        sanitized_path.write_text(sanitized)

        pkg = "claude-code-transcripts"
        spec = f"{pkg}=={tool_version}" if tool_version else pkg
        cmd = ["uvx", "--from", spec, pkg, "json", str(sanitized_path), "-o", str(session_out)]
        if shutil.which("uvx") is None:
            # Fall back to a directly-installed console script.
            cmd = [pkg, "json", str(sanitized_path), "-o", str(session_out)]
        subprocess.run(cmd, check=True, capture_output=True, timeout=300)

    # Give each tool result its call's id (#830), from the same sanitized text the renderer read.
    ids_by_ts = tool_result_ids(sanitized)
    matched = unmatched = 0
    pages = sorted(session_out.glob("page-*.html"))
    for page in pages:
        text, got, bare = annotate_tool_results(page.read_text(), ids_by_ts)
        matched += got
        unmatched += bare
        if got:
            page.write_text(text)

    return {
        "session_id": session_id,
        "pages": len(pages),
        "tool_results_matched": matched,
        "tool_results_unmatched": unmatched,
    }
