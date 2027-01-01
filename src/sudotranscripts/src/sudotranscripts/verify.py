"""Defense-in-depth secret verification, independent of our own redaction.

Our `sanitizer.redact()` is the primary control (a Gitleaks-style named-pattern + entropy
pass, applied at extraction). This module adds a SECOND, independent detector over the
already-sanitized output — reusing Gitleaks' battle-tested rule library — so a gap in our
patterns is caught before anything is pushed or published. This mirrors the 2026 best
practice of pairing a fast rule scanner with a separate verification layer.

Gitleaks is optional: if it is not installed, `scan_clean()` returns True (our own
redaction still ran). Where it matters most — the publish path — the caller should treat
a missing scanner as a reason to warn, not to silently ship.

For the Google Drive consolidation boundary (drive.py) that best-effort posture is NOT
acceptable: Drive is a new exfiltration path carrying a *full* scrubbed transcript (a weaker,
regex-only guarantee). `scan_clean_strict()` therefore treats a missing gitleaks as a HARD
FAILURE — no clean verdict without the second detector actually having run. This is a distinct
function so the existing best-effort callers (render, self-test) are unaffected.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

# Claude Code transcript metadata fields whose value is a record UUID, not a credential.
# gitleaks' generic-api-key rule fires on them because the key name contains "key" and is
# followed by an assignment (e.g. `"turnAttributionKey": "<uuid>"`, added to transcripts in
# late 2026). The allowlist is deliberately narrow: an exact field name from this list AND a
# canonical lowercase UUID value. The allowlist targets the finding's MATCH, not the line, so a
# real secret elsewhere in the same JSONL record is still flagged, as is any non-UUID value.
_TRANSCRIPT_ID_FIELDS = ("turnAttributionKey",)
_UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
_GITLEAKS_CONFIG = f"""
[extend]
useDefault = true

[[allowlists]]
description = "Claude Code transcript id fields (UUID values, not secrets)"
regexTarget = "match"
regexes = ['''^"?(?:{"|".join(_TRANSCRIPT_ID_FIELDS)})"?\\s*:\\s*"?{_UUID_RE}"?$''']
"""


class ScanError(RuntimeError):
    """gitleaks was present but did not produce a usable verdict (crash, timeout, bad report)."""


def gitleaks_available() -> bool:
    return shutil.which("gitleaks") is not None


_SCAN_TIMEOUT_MIN_S = 60
# Measured 2026-11-19 on a Mac: about 0.33 s per MB. Allowing 3 s per MB keeps a long session's
# log well inside the limit however big it grows, instead of timing out on every run.
_SCAN_TIMEOUT_S_PER_MB = 3


def _scan_timeout(text: str) -> float:
    return max(_SCAN_TIMEOUT_MIN_S, len(text.encode()) / 1_000_000 * _SCAN_TIMEOUT_S_PER_MB)


def scan_text(text: str, *, strict: bool = False) -> list[dict]:
    """Run gitleaks over `text`; return the list of findings (empty if clean/unavailable).

    Raises ScanError when gitleaks is installed but the scan itself fails, so no caller can
    read a crashed or timed-out scan as "no findings". With `strict=True` a missing gitleaks
    raises ScanError too, rather than reading as clean: the Drive gate uses that.

    The candidate text is piped to `gitleaks stdin` — it is NEVER written to disk, so no
    secret-bearing temp file exists even briefly. Only the redacted findings *report* is
    written to a temp path (findings carry no raw secret; gitleaks redacts them), then read
    back and deleted with the TemporaryDirectory.
    """
    if not gitleaks_available():
        if strict:
            raise ScanError("gitleaks is not installed")
        return []
    with tempfile.TemporaryDirectory() as td:
        report = Path(td) / "report.json"
        config = Path(td) / "gitleaks.toml"
        config.write_text(_GITLEAKS_CONFIG)
        ignore_dir = Path(td) / "no-ignore"
        ignore_dir.mkdir()
        # `gitleaks stdin` scans piped content with no file on disk and no git history.
        #
        # The scanned text comes from the outside world (page text, tool output), so nothing in
        # it or around the run may switch the scan off (#660 review):
        # - a line containing "gitleaks:allow" is skipped by default; `--ignore-gitleaks-allow`
        #   scans it anyway;
        # - a `.gitleaksignore` in the current folder is read by default; the scan runs from the
        #   temp folder and points `--gitleaks-ignore-path` at an empty folder inside it;
        # - GITLEAKS_* variables (GITLEAKS_CONFIG and the like) are dropped from its environment.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GITLEAKS_")}
        try:
            proc = subprocess.run(
                [
                    "gitleaks",
                    "stdin",
                    "--ignore-gitleaks-allow",
                    "--gitleaks-ignore-path",
                    str(ignore_dir),
                    "--config",
                    str(config),
                    "--report-format",
                    "json",
                    "--report-path",
                    str(report),
                    "--redact",
                    "--no-banner",
                    "--exit-code",
                    "0",
                ],
                input=text.encode(),
                capture_output=True,
                timeout=_scan_timeout(text),
                cwd=td,
                env=env,
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ScanError(f"gitleaks did not finish: {type(e).__name__}") from e
        # `--exit-code 0` makes findings exit 0, so any other code is gitleaks itself failing
        # (bad config, crash). A failed scan is never a clean scan: no report, an unreadable
        # report or a non-list report all mean "we don't know", which the gates treat as dirty.
        if proc.returncode != 0:
            raise ScanError(f"gitleaks exited {proc.returncode}")
        if not report.exists():
            raise ScanError("gitleaks wrote no report")
        try:
            data = json.loads(report.read_text() or "[]")
        except json.JSONDecodeError as e:
            raise ScanError("gitleaks report is not JSON") from e
        if not isinstance(data, list):
            raise ScanError("gitleaks report is not a list")
        return data


def scan_clean(text: str) -> bool:
    """True if gitleaks finds no secrets in `text` (or gitleaks is unavailable).

    Best-effort: a missing gitleaks yields True. Use for render/self-test, NOT the Drive gate.
    A gitleaks that is installed but fails to scan yields False: a broken scan is not clean.
    """
    try:
        return len(scan_text(text)) == 0
    except ScanError:
        return False


def scan_clean_strict(text: str) -> bool:
    """True only if gitleaks IS installed AND finds no secrets in `text`.

    Fail-closed: a missing gitleaks yields False (unlike `scan_clean`). This is the required
    gate for the Google Drive write boundary — nothing reaches Drive without a real, passing
    second-detector scan. Callers should tell the user to `brew install gitleaks` on a False
    caused by absence; check `gitleaks_available()` to distinguish "absent" from "found secrets".
    """
    try:
        return len(scan_text(text, strict=True)) == 0
    except ScanError:
        return False
