"""Write derived telemetry + an event append-log to a shared Google Drive mount — fail-closed.

This is the single most load-bearing security control in the Drive-consolidation feature:
Google Drive becomes a new exfiltration path, so NOTHING reaches it that has not been built from
a safe-field allowlist and independently verified. We do NOT ship the full transcript — the
artifacts are derived.json (metrics) and events.ndjson (an allowlist-built event append-log),
both serialized from already-safe derived records, so no raw body is ever copied. The flow
(docs/drive-consolidation-design.md):

    ~/.claude/projects/<slug>/<id>.jsonl   READ-ONLY source (never modified here)
          │  read only
          ▼
    temp reconcile dir  (config.RECONCILE_DIR/<drive_user_id>/projects/<slug>/sessions/<id>/)
          │  1. build derived.json + events.ndjson (both from the ExtractResult — allowlist)
          │  2. FAIL-CLOSED GATE, in order:
          │       a. run_self_test()          — planted-secret fixture gate
          │       b. gitleaks MUST be present  — else refuse (brew install gitleaks)
          │       c. scan_clean_strict() == True on BOTH files (0 findings)
          ▼
    Google Drive mount  (drive_dir/<drive_user_id>/projects/<slug>/sessions/<id>/)
          │  3. copy the verified files up; write .sync.json completion marker LAST

If ANY gate step fails, DriveGateError is raised and nothing is copied to Drive. The reconcile
dir holds only allowlist-built output; raw content is never written anywhere but its original
read-only home under ~/.claude. events.ndjson is append-only (NDJSON), so it fits the byte-offset
delta-sync model; we deliberately do NOT gzip it (gzip breaks true append + human-readability;
files are KB-scale). See docs/decisions.md (2026-07-08).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from .config import RECONCILE_DIR, Config
from .events import plan_incremental_append
from .identity import drive_user_id, machine_identity
from .models import ExtractResult
from .selftest import run_self_test
from .verify import ScanError, gitleaks_available, scan_text


class DriveGateError(RuntimeError):
    """Raised when the fail-closed write-to-Drive gate refuses. Nothing was copied."""


def _pid_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        # Gone, or a number too big to be a pid (a stray file name): not running.
        return False
    except PermissionError:
        return True
    return True


def _drop_stale_pending(recon_dir: Path) -> None:
    """Delete pending files left by a sync that was hard-killed (its process is gone)."""
    for p in recon_dir.glob("*.pending.*"):
        suffix = p.name.rsplit(".", 1)[-1]
        if suffix.isdigit() and not _pid_running(int(suffix)):
            p.unlink(missing_ok=True)


@dataclass
class DriveWriteResult:
    project_dir: Path          # the Drive dir the files landed in
    wrote_events: bool         # whether an events.ndjson append-log was written
    files: list[str]           # basenames written
    events_appended: int = 0   # new event lines appended this sync (0 on a rewrite)
    events_rewritten: bool = False  # True if the log was fully recomputed (rewind/first write)
    derived_hash: str = ""     # sha256 of derived.json (the refresh watermark)


def _session_rel(drive_uid: str, project_slug: str, session_id: str) -> Path:
    """One folder per session, so several sessions in one project don't overwrite each other.

    Older versions wrote one folder per project (`projects/<slug>/`); refresh_from_drive still
    reads those, before the per-session ones.
    """
    if not session_id or "/" in session_id or "\\" in session_id or session_id in (".", ".."):
        raise DriveGateError(f"session id can't be used as a folder name: {session_id!r}")
    return Path(drive_uid) / "projects" / project_slug / "sessions" / session_id


def write_to_drive(
    result: ExtractResult,
    raw_text: str,
    cfg: Config,
    *,
    identity: tuple[str, str] | None = None,
    write_events: bool = True,
    reconcile_root: Path | None = None,
) -> DriveWriteResult:
    """Build the clean artifacts, gate (fail-closed), and copy them to the Drive mount.

    The artifacts are derived.json (session metrics) and events.ndjson (an allowlist-built
    event append-log — tool calls, subagent/skill runs, a metrics snapshot). Both are
    CONSTRUCTED from already-safe derived records; we do NOT ship the full transcript, so no raw
    body is ever copied. `raw_text` (the RAW ~/.claude JSONL) is accepted for interface
    stability but is not written anywhere — the event log comes from `result`. Raises
    DriveGateError if the Drive dir is unset/absent, gitleaks is missing, the self-test fails,
    or any artifact still trips gitleaks.
    """
    if not cfg.drive_dir:
        raise DriveGateError("no drive_dir configured (set [drive].dir or SUDOTRANSCRIPTS_DRIVE_DIR).")
    drive_root = Path(cfg.drive_dir).expanduser()
    if not drive_root.exists():
        raise DriveGateError(f"drive_dir does not exist / not mounted: {drive_root}")

    ident = identity if identity is not None else machine_identity()
    drive_uid = drive_user_id(ident)
    slug = result.session.project_slug

    # ---- Build the clean files in the temp reconcile dir (never Drive directly) ----
    recon_root = (reconcile_root or RECONCILE_DIR).expanduser()
    rel = _session_rel(drive_uid, slug, result.session.session_id)
    recon_dir = recon_root / rel
    recon_dir.mkdir(parents=True, exist_ok=True)
    _drop_stale_pending(recon_dir)

    # Both files are written under this process's own name (the pid suffix), so a second sync
    # running at once can't swap either one between the scan and the copy up to Drive. The
    # scan, the copy and the hash all use these same bytes.
    pid = os.getpid()
    derived_text = result.model_dump_json(indent=2)
    derived_path = recon_dir / "derived.json"
    derived_pending = recon_dir / f"derived.json.pending.{pid}"

    # Incremental event log: the reconcile dir's existing events.ndjson IS the watermark. On a
    # growing session we APPEND only the new body lines (and rewrite the moving snapshot footer);
    # a /rewind that rewrote earlier events forces a full recompute. See plan_incremental_append.
    events_path = recon_dir / "events.ndjson"
    # The new log is written beside the watermark and only replaces it once it has been scanned
    # and copied up, so a refusal, an error or Ctrl-C never leaves unscanned lines in it. A hard
    # kill can leave a pending file behind; nothing reads pending files, and the next sync
    # deletes any whose process is gone (_drop_stale_pending).
    pending_path = recon_dir / f"events.ndjson.pending.{pid}"
    wrote_events = False
    events_appended = 0
    events_rewritten = False
    new_log = ""
    if write_events:
        existing = events_path.read_text() if events_path.exists() else None
        plan = plan_incremental_append(result, existing)
        if plan.rewrite:
            new_log = plan.full_text
            events_rewritten = True
        else:
            # Append the new body tail, then rewrite the moving footer (snapshot totals).
            body = "\n".join(ln for ln in existing.splitlines()
                             if ln.strip() and json.loads(ln).get("kind") != "metrics_snapshot")
            new_body = "\n".join([body, *plan.append_lines]) if plan.append_lines else body
            new_log = new_body + "\n" + plan.footer_line + "\n"
            events_appended = len(plan.append_lines)
        wrote_events = True

    # ---- FAIL-CLOSED GATE (order matters) ----
    try:
        # Both pending files are written inside the try, after the log is built in memory, so
        # any failure from here on removes them in the except below.
        derived_pending.write_text(derived_text)
        if wrote_events:
            pending_path.write_text(new_log)
        # (a) planted-secret self-test.
        if not run_self_test():
            raise DriveGateError("sanitizer self-test failed — refusing to write to Drive.")
        # (b) gitleaks is REQUIRED on this boundary (unlike the best-effort render path).
        if not gitleaks_available():
            raise DriveGateError(
                "gitleaks is required for Drive writes but is not installed. "
                "Install it (`brew install gitleaks`) and retry."
            )
        # (c) independent strict scan of both files, whole. The whole event log is scanned, not
        #     only the lines new this sync, so a log left by an older version that never
        #     scanned it is caught too; the whole log is what gets copied to Drive.
        #     Cost, measured 2026-11-19 on a Mac: about 0.33 s per MB. verify.scan_text's
        #     timeout grows with the text (3 s per MB, at least 60 s), so a long session's log
        #     doesn't time out on every run. strict=True: a missing gitleaks is a refusal here,
        #     never a clean scan, even if it vanishes after check (b).
        to_verify = [("derived.json", derived_text)]
        if wrote_events:
            to_verify.append(("events.ndjson", new_log))
        for name, content in to_verify:
            if not content.strip():
                continue
            try:
                findings = scan_text(content, strict=True)
            except ScanError as e:
                # Still fail closed, but say so plainly: a slow or crashed scan is not a leak.
                raise DriveGateError(
                    f"{name}: the gitleaks scan did not finish ({e}); refusing to write to "
                    "Drive. Nothing was found; the session is retried on the next sync."
                ) from e
            if findings:
                raise DriveGateError(
                    f"{name} still trips gitleaks; refusing to write to Drive."
                )

        # ---- Copy verified files UP to Drive; .sync.json marker LAST ----
        drive_dir = drive_root / rel
        drive_dir.mkdir(parents=True, exist_ok=True)
        # Drop the last sync's marker first, so a copy that fails partway leaves a folder that
        # refresh_from_drive skips rather than one that looks complete with mixed files.
        (drive_dir / ".sync.json").unlink(missing_ok=True)
        written: list[str] = []
        shutil.copy2(derived_pending, drive_dir / "derived.json")
        written.append("derived.json")
        if wrote_events:
            shutil.copy2(pending_path, drive_dir / "events.ndjson")
            written.append("events.ndjson")
    except BaseException:
        # The watermark was never touched; drop this run's unscanned or uncopied files.
        pending_path.unlink(missing_ok=True)
        derived_pending.unlink(missing_ok=True)
        raise
    os.replace(derived_pending, derived_path)
    if wrote_events:
        os.replace(pending_path, events_path)

    # The completion marker is written LAST so a partially-synced dir (Drive copying files up in
    # the background) is distinguishable from a complete one — refresh_from_drive only reads dirs
    # that have it. It records identity + versions + a derived_hash (the refresh watermark uses
    # it to skip sessions whose derived record is unchanged) + append/rewrite bookkeeping. No
    # secrets.
    derived_hash = hashlib.sha256(derived_text.encode()).hexdigest()
    marker = {
        "session_id": result.session.session_id,
        "project_slug": slug,
        "machine_id": ident[0],
        "machine": ident[1],
        "drive_user_id": drive_uid,
        "sanitizer_version": result.session.sanitizer_version,
        "extractor_version": result.session.extractor_version,
        "has_events": wrote_events,
        "events_appended": events_appended,
        "events_rewritten": events_rewritten,
        "derived_hash": derived_hash,
        "files": written,
    }
    (drive_dir / ".sync.json").write_text(json.dumps(marker, indent=2))
    written.append(".sync.json")

    return DriveWriteResult(
        project_dir=drive_dir, wrote_events=wrote_events, files=written,
        events_appended=events_appended, events_rewritten=events_rewritten,
        derived_hash=derived_hash,
    )
