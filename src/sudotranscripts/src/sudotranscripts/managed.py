"""Managed Agents runs: pack a pulled run into one file, and extract usage records from it.

A Managed Agents run keeps no Claude Code transcript. The platform keeps the run as events, and
`run_log.py` (claude-agent-env, local-dev) pulls them to the operator's machine as a folder:

    <run dir>/session.json        the session: agent, model, usage totals, stats
    <run dir>/events.jsonl        the main thread's events, one per line
    <run dir>/threads/<id>.jsonl  one file per sub-agent thread (often none)

`pack_run_dir()` turns that folder into ONE JSONL file: a header line built from an allowlist of
`session.json` fields (never a copy of the whole record), then every event line, then every thread
line tagged with its thread id. On the way it blanks inline base64 (screenshots, PDFs), cuts
`session.updated` events down to their ids (they repeat the session record the header leaves
out), and refuses a partial pull: any line that is not a JSON object, an empty or missing
events file, or a session with no id stops the pack. `sanitize-file` then scrubs the packed text
exactly like a Claude Code transcript (every string value redacted) and runs the strict gitleaks
scan (no gitleaks, or a gitleaks that fails, refuses the write).
`extract_managed()` reads the packed (sanitized) file back into the same `ExtractResult`
that a Claude Code transcript gives, so `push` and the cc_* marts need no change.

Session ids. `cc_sessions.session_id` is a uuid column, and a Managed id looks like `sesn_01…`.
`managed_session_uuid()` turns it into a fixed uuid5, so the same run always gets the same row:
uuid5(uuid5(NAMESPACE_URL, "https://earlbear.com/managed-agents/session"), "<sesn_ id>"). Any
other reader (the gtm import mapping a Drive folder name) must use exactly this. It is new for
Managed runs; a Claude Code session id is already a uuid and passes through unchanged.
The `sesn_` id itself stays in the header line and in the Drive folder name.

Sub-agents. A Managed sub-agent runs as its own thread, so each `threads/<id>.jsonl` becomes one
sub-agent run record. Tool calls are counted across all three tool event types (built-in, MCP
and custom), each paired with its result by that type's id field.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import (
    ExtractResult,
    SessionRecord,
    SkillUseRecord,
    SubagentRunRecord,
    TokenCheckpoint,
    ToolCallRecord,
)
from .pricing import estimate_cost
from .sanitizer import redact
from .stages import resolve_stage

HEADER_TYPE = "managed.session"
FORMAT_VERSION = 1

# Fixed namespace for Managed session ids → cc_sessions uuids. Never change it: every row already
# pushed was keyed with it.
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://earlbear.com/managed-agents/session")

# The only usage fields the header keeps, all numbers or the billed-cost pair.
_USAGE_NUMBERS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "active_seconds",
)

EXCERPT_MAX = 280
SUMMARY_MAX = 200


def managed_session_uuid(session_id: str) -> str:
    """The cc_sessions uuid for a Managed session id. Already a uuid → returned as is."""
    try:
        return str(uuid.UUID(session_id))
    except ValueError:
        return str(uuid.uuid5(_NAMESPACE, session_id))


def _num(val: Any) -> int | float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return val
    if isinstance(val, str):
        try:
            return float(val) if "." in val else int(val)
        except ValueError:
            return None
    return None


def _str_or_none(val: Any) -> str | None:
    return val if isinstance(val, str) else None


def build_header(session: dict[str, Any]) -> dict[str, Any]:
    """The header line, built field by field from session.json. Unknown fields never pass."""
    agent = session.get("agent") if isinstance(session.get("agent"), dict) else {}
    model = agent.get("model") if isinstance(agent.get("model"), dict) else {}
    usage = session.get("usage") if isinstance(session.get("usage"), dict) else {}
    stats = session.get("stats") if isinstance(session.get("stats"), dict) else {}

    out_usage: dict[str, Any] = {}
    for key in _USAGE_NUMBERS:
        n = _num(usage.get(key))
        if n is not None:
            out_usage[key] = n
    cache_creation = usage.get("cache_creation")
    if isinstance(cache_creation, dict):
        total = sum(n for n in (_num(v) for v in cache_creation.values()) if n is not None)
        out_usage["cache_creation_input_tokens"] = int(total)
    else:
        n = _num(cache_creation)
        if n is not None:
            out_usage["cache_creation_input_tokens"] = int(n)
    cost = usage.get("list_cost")
    if isinstance(cost, dict):
        cents = _num(cost.get("amount"))
        currency = _str_or_none(cost.get("currency"))
        if cents is not None and currency and currency.isalpha() and len(currency) == 3:
            out_usage["list_cost_cents"] = cents
            out_usage["list_cost_currency"] = currency.upper()

    out_stats: dict[str, Any] = {}
    for key in ("active_seconds", "duration_seconds"):
        n = _num(stats.get(key))
        if n is not None:
            out_stats[key] = n

    return {
        "type": HEADER_TYPE,
        "format_version": FORMAT_VERSION,
        "session_id": _str_or_none(session.get("id")),
        "agent_name": _str_or_none(agent.get("name")),
        "model": _str_or_none(model.get("id")),
        "status": _str_or_none(session.get("status")),
        "created_at": _str_or_none(session.get("created_at")),
        "updated_at": _str_or_none(session.get("updated_at")),
        "usage": out_usage,
        "stats": out_stats,
    }


def _jsonl_objects(path: Path) -> list[dict[str, Any]]:
    """Every line of a pulled events file, as objects. Any bad line stops the pack.

    A line that is not a JSON object means the pull was cut short or the file is not what
    run_log.py writes. Skipping it would ship a run that looks whole but is not, so it raises
    instead (the message names the file and line, never the line's text).
    """
    out: list[dict[str, Any]] = []
    for n, raw in enumerate(path.read_text().splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"{path.name} line {n} is not JSON (a partial pull?)") from e
        if not isinstance(obj, dict):
            raise ValueError(f"{path.name} line {n} is not a JSON object")
        out.append(_strip_event(obj))
    return out


# Events that repeat the session record. They keep only these keys, so the fields the header
# leaves out (title, metadata, resources, vault ids) can't come back through an event.
_SESSION_RECORD_EVENTS = frozenset({"session.updated"})
_SESSION_RECORD_KEEP = ("type", "id", "processed_at", "session_thread_id")
_BASE64_MARK = "[REDACTED:base64]"


def _strip_event(obj: dict[str, Any]) -> dict[str, Any]:
    if obj.get("type") in _SESSION_RECORD_EVENTS:
        return {k: obj[k] for k in _SESSION_RECORD_KEEP if k in obj}
    _drop_base64(obj)
    return obj


def _drop_base64(node: Any) -> None:
    """Blank inline base64 payloads (screenshots, PDFs) in image/document blocks.

    The regex scrub can't read inside base64, and it only blanks the long runs between `+` and
    `/`, leaving pieces of the encoded bytes. A screenshot of a store page can show anything,
    so the bytes are dropped whole; the block's type and media type stay.
    """
    if isinstance(node, dict):
        if node.get("type") == "base64" and isinstance(node.get("data"), str):
            node["data"] = _BASE64_MARK
        for val in node.values():
            _drop_base64(val)
    elif isinstance(node, list):
        for val in node:
            _drop_base64(val)


def is_run_dir(path: Path) -> bool:
    return path.is_dir() and (path / "session.json").is_file() and (path / "events.jsonl").is_file()


def pack_run_dir(path: Path) -> str:
    """One JSONL text: the allowlisted header, the main events, then each thread's events.

    Raw text — it MUST go through the sanitize-file gate before it is written anywhere shared.
    Raises ValueError on a missing events file, an empty one, or any line that is not a JSON
    object, so a partial pull never ships.
    """
    events_path = path / "events.jsonl"
    if not events_path.is_file():
        raise ValueError("events.jsonl is missing (pull the run with run_log.py first)")
    session = json.loads((path / "session.json").read_text())
    if not isinstance(session, dict):
        raise ValueError("session.json is not a JSON object")
    if not isinstance(session.get("id"), str) or not session["id"]:
        raise ValueError("session.json has no session id")
    events = _jsonl_objects(events_path)
    if not events:
        raise ValueError("events.jsonl has no events")
    lines = [build_header(session), *events]
    threads = path / "threads"
    if threads.is_dir():
        for tf in sorted(threads.glob("*.jsonl")):
            for obj in _jsonl_objects(tf):
                obj["thread"] = tf.stem
                lines.append(obj)
    return "\n".join(json.dumps(o) for o in lines) + "\n"


def _first_object(text: str) -> dict[str, Any] | None:
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return obj if isinstance(obj, dict) else None
    return None


def is_managed(text: str) -> bool:
    """True when the text is a packed Managed run (its first line is the header)."""
    first = _first_object(text)
    return bool(first) and first.get("type") == HEADER_TYPE


def strip_packed(text: str) -> str:
    """Apply pack_run_dir()'s per-event rules to an already-packed file.

    sanitize-file can be handed a packed file instead of a run folder; this gives it the same
    treatment (base64 dropped, session-record events cut down, bad lines refused).
    """
    out: list[str] = []
    seen_header = False
    for n, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            raise ValueError(f"line {n} is not JSON") from e
        if not isinstance(obj, dict):
            raise ValueError(f"line {n} is not a JSON object")
        if seen_header:
            obj = _strip_event(obj)
        seen_header = True
        out.append(json.dumps(obj))
    return "\n".join(out) + "\n"


def enforce_header(text: str) -> str:
    """Rebuild the header line through the allowlist again, after scrubbing.

    pack_run_dir() already allowlists it; this makes sanitize-file hold the rule for any packed
    file it is handed, including one packed by an older or hand-written tool.
    """
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        if not raw.strip():
            continue
        obj = json.loads(raw)
        header = _rebuild_from_header(obj)
        lines[i] = json.dumps(header)
        break
    return "\n".join(lines) + ("\n" if text.endswith("\n") else "")


def _rebuild_from_header(h: dict[str, Any]) -> dict[str, Any]:
    usage = h.get("usage") if isinstance(h.get("usage"), dict) else {}
    stats = h.get("stats") if isinstance(h.get("stats"), dict) else {}
    out_usage = {}
    for key in (*_USAGE_NUMBERS, "cache_creation_input_tokens", "list_cost_cents"):
        n = _num(usage.get(key))
        if n is not None:
            out_usage[key] = n
    cur = _str_or_none(usage.get("list_cost_currency"))
    if cur and cur.isalpha() and len(cur) == 3:
        out_usage["list_cost_currency"] = cur
    out_stats = {}
    for key in ("active_seconds", "duration_seconds"):
        n = _num(stats.get(key))
        if n is not None:
            out_stats[key] = n
    return {
        "type": HEADER_TYPE,
        "format_version": FORMAT_VERSION,
        "session_id": _str_or_none(h.get("session_id")),
        "agent_name": _str_or_none(h.get("agent_name")),
        "model": _str_or_none(h.get("model")),
        "status": _str_or_none(h.get("status")),
        "created_at": _str_or_none(h.get("created_at")),
        "updated_at": _str_or_none(h.get("updated_at")),
        "usage": out_usage,
        "stats": out_stats,
    }


# ---- extract ---------------------------------------------------------------------------------


def _dt(ts: Any) -> datetime | None:
    if not isinstance(ts, str) or not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _int(val: Any) -> int:
    n = _num(val)
    return int(n) if n is not None else 0


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    return ""


def _bytes(val: Any) -> int:
    if val is None:
        return 0
    try:
        return len(val if isinstance(val, str) else json.dumps(val))
    except (TypeError, ValueError):
        return 0


def _summary(name: str, tool_input: Any) -> str:
    """Command word, file basename, or sub-agent/skill name only — never the payload."""
    if not isinstance(tool_input, dict):
        return redact(name)[:SUMMARY_MAX]
    parts: list[str] = []
    command = tool_input.get("command")
    if isinstance(command, str) and command.strip():
        parts.append(command.strip().split()[0])
    for key in ("file_path", "path"):
        val = tool_input.get(key)
        if isinstance(val, str) and val:
            parts.append(val.rstrip("/").rsplit("/", 1)[-1])
            break
    if isinstance(tool_input.get("url"), str):
        parts.append("url")
    for key in ("subagent_type", "skill"):
        if key in tool_input:
            parts.append(str(tool_input[key]))
    return redact(" ".join(p for p in parts if p) or name)[:SUMMARY_MAX]


# Tool calls come as three event types, each with its own result type and id field.
_TOOL_USE_TYPES = ("agent.tool_use", "agent.mcp_tool_use", "agent.custom_tool_use")
_TOOL_RESULT_IDS = {
    "agent.tool_result": "tool_use_id",
    "user.tool_result": "tool_use_id",
    "agent.mcp_tool_result": "mcp_tool_use_id",
    "user.custom_tool_result": "custom_tool_use_id",
}


def _tool_name(e: dict[str, Any]) -> str:
    name = e.get("name") if isinstance(e.get("name"), str) else "unknown"
    server = e.get("mcp_server_name")
    if e.get("type") == "agent.mcp_tool_use" and isinstance(server, str) and server:
        # The name Claude Code gives the same tool, so the marts group them together.
        return f"mcp__{server}__{name}"
    return name


def _ts(e: dict[str, Any]) -> str | None:
    return e.get("processed_at") if isinstance(e.get("processed_at"), str) else None


def extract_managed(
    text: str,
    project_slug: str,
    stages: dict[str, str],
    overrides: dict[str, str],
    pricing: dict[str, dict[str, float]],
    *,
    redact_emails: bool = True,
    extra_patterns: list[str] | None = None,
    identity: tuple[str, str] | None = None,
) -> ExtractResult | None:
    """Records for one packed Managed run, in the same shape extract_session() returns."""
    objs: list[dict[str, Any]] = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            objs.append(obj)
    if not objs or objs[0].get("type") != HEADER_TYPE:
        return None
    header, events = objs[0], objs[1:]
    raw_id = header.get("session_id")
    # A blanked id would send every such run to the same uuid5 row, so it is not a session.
    if not isinstance(raw_id, str) or not raw_id or "[REDACTED" in raw_id:
        return None
    session_id = managed_session_uuid(raw_id)
    stage = resolve_stage(project_slug, session_id, stages, overrides)
    model = header.get("model") if isinstance(header.get("model"), str) else None

    times = [t for t in (_dt(e.get("processed_at")) for e in events) if t]
    started = min(times) if times else _dt(header.get("created_at"))
    ended = max(times) if times else _dt(header.get("updated_at"))
    duration = int((ended - started).total_seconds()) if started and ended else None

    # Per-request usage → the token timeline. Thread events are packed after the main thread's,
    # so the requests are put back in time order before the running totals are taken.
    spans = [e for e in events if e.get("type") == "span.model_request_end"]
    spans.sort(key=lambda e: (_dt(e.get("processed_at")) is None, _ts(e) or ""))
    in_tok = out_tok = cache_r = cache_c = 0
    timeline: list[TokenCheckpoint] = []
    for e in spans:
        mu = e.get("model_usage") if isinstance(e.get("model_usage"), dict) else {}
        in_tok += _int(mu.get("input_tokens"))
        out_tok += _int(mu.get("output_tokens"))
        cache_r += _int(mu.get("cache_read_input_tokens"))
        cache_c += _int(mu.get("cache_creation_input_tokens"))
        timeline.append(TokenCheckpoint(
            ts=_ts(e),
            cum_input_tokens=in_tok,
            cum_output_tokens=out_tok,
            cum_cost_usd=estimate_cost(model, in_tok, out_tok, cache_r, cache_c, pricing),
        ))
    num_user = sum(1 for e in events if e.get("type") == "user.message")
    num_agent = sum(1 for e in events if e.get("type") == "agent.message")

    # Totals prefer the session's own count, field by field; a field the session lacks keeps
    # the sum of its requests.
    usage = header.get("usage") if isinstance(header.get("usage"), dict) else {}
    if "input_tokens" in usage:
        in_tok = _int(usage["input_tokens"])
    if "output_tokens" in usage:
        out_tok = _int(usage["output_tokens"])
    if "cache_read_input_tokens" in usage:
        cache_r = _int(usage["cache_read_input_tokens"])
    if "cache_creation_input_tokens" in usage:
        cache_c = _int(usage["cache_creation_input_tokens"])

    # The billed amount (whole US cents) is the real cost; the price table is only a fallback.
    cents = _num(usage.get("list_cost_cents"))
    if cents is not None and usage.get("list_cost_currency") == "USD":
        est_cost = round(float(cents) / 100.0, 6)
    else:
        est_cost = estimate_cost(model, in_tok, out_tok, cache_r, cache_c, pricing)

    first_prompt = ""
    for e in events:
        if e.get("type") == "user.message":
            txt = _text_of(e.get("content"))
            if txt:
                first_prompt = redact(txt, redact_emails=redact_emails,
                                      extra=extra_patterns)[:EXCERPT_MAX]
                break

    results: dict[str, dict[str, Any]] = {}
    for e in events:
        id_key = _TOOL_RESULT_IDS.get(str(e.get("type")))
        if id_key and isinstance(e.get(id_key), str):
            results[e[id_key]] = {
                "is_error": bool(e.get("is_error", False)),
                "bytes": _bytes(e.get("content")),
                "ts": _dt(e.get("processed_at")),
            }

    tool_calls: list[ToolCallRecord] = []
    subagent_runs: list[SubagentRunRecord] = []
    skill_uses: list[SkillUseRecord] = []
    error_count = 0
    for e in events:
        if e.get("type") not in _TOOL_USE_TYPES:
            continue
        tid = e.get("id") if isinstance(e.get("id"), str) else ""
        name = _tool_name(e)
        tool_input = e.get("input")
        ts = _ts(e)
        ts_dt = _dt(ts)
        result = results.get(tid, {})
        if result.get("is_error"):
            error_count += 1
        duration_ms = None
        if ts_dt and result.get("ts"):
            duration_ms = int((result["ts"] - ts_dt).total_seconds() * 1000)
        tool_calls.append(ToolCallRecord(
            session_id=session_id,
            tool_use_id=tid,
            msg_uuid=tid or None,
            ts=ts,
            tool_name=name,
            is_sidechain=bool(e.get("thread")),
            input_summary=_summary(name, tool_input),
            input_bytes=_bytes(tool_input),
            result_bytes=int(result.get("bytes", 0)),
            is_error=bool(result.get("is_error", False)),
            duration_ms=duration_ms,
        ))
        ti = tool_input if isinstance(tool_input, dict) else {}
        if name in ("Agent", "Task"):
            subagent_runs.append(SubagentRunRecord(
                session_id=session_id,
                task_tool_use_id=tid,
                agent_name=str(ti.get("subagent_type", "")) or None,
                description_excerpt=redact(str(ti.get("description", "")),
                                           redact_emails=redact_emails,
                                           extra=extra_patterns)[:EXCERPT_MAX],
                started_at=ts,
                success=None if not result else (not result.get("is_error", False)),
            ))
        elif name == "Skill":
            skill_uses.append(SkillUseRecord(
                session_id=session_id,
                msg_uuid=tid,
                ts=ts,
                skill_name=str(ti.get("skill", "unknown")),
                source="skill-tool",
            ))

    # A Managed sub-agent runs as its own thread (threads/<id>.jsonl, tagged `thread` when
    # packed), not as an Agent tool call, so each thread is one sub-agent run.
    by_thread: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        th = e.get("thread")
        if isinstance(th, str) and th:
            by_thread.setdefault(th, []).append(e)
    for th, tev in by_thread.items():
        tt = [t for t in (_dt(e.get("processed_at")) for e in tev) if t]
        t_start, t_end = (min(tt), max(tt)) if tt else (None, None)
        t_usage = [e.get("model_usage") for e in tev
                   if e.get("type") == "span.model_request_end"
                   and isinstance(e.get("model_usage"), dict)]
        agent_name = next((e["agent_name"] for e in tev
                           if isinstance(e.get("agent_name"), str) and e["agent_name"]), None)
        subagent_runs.append(SubagentRunRecord(
            session_id=session_id,
            task_tool_use_id=th,
            agent_name=agent_name,
            started_at=t_start.isoformat() if t_start else None,
            ended_at=t_end.isoformat() if t_end else None,
            duration_seconds=int((t_end - t_start).total_seconds()) if t_start and t_end else None,
            input_tokens=sum(_int(u.get("input_tokens")) for u in t_usage),
            output_tokens=sum(_int(u.get("output_tokens")) for u in t_usage),
            tool_call_count=sum(1 for e in tev if e.get("type") in _TOOL_USE_TYPES),
        ))

    machine_id, machine = identity if identity is not None else (None, None)
    session = SessionRecord(
        session_id=session_id,
        project_slug=project_slug,
        machine_id=machine_id,
        machine=machine,
        stage=stage,
        started_at=started.isoformat() if started else None,
        ended_at=ended.isoformat() if ended else None,
        duration_seconds=duration,
        model=model,
        claude_version="managed-agents",
        num_turns=num_user + num_agent,
        num_user_msgs=num_user,
        num_assistant_msgs=num_agent,
        input_tokens=in_tok,
        output_tokens=out_tok,
        cache_read_tokens=cache_r,
        cache_creation_tokens=cache_c,
        est_cost_usd=est_cost,
        tool_call_count=len(tool_calls),
        subagent_count=len(subagent_runs),
        skill_use_count=len(skill_uses),
        error_count=error_count,
        first_prompt_excerpt=first_prompt,
    )
    return ExtractResult(
        session=session,
        tool_calls=tool_calls,
        subagent_runs=subagent_runs,
        skill_uses=skill_uses,
        token_timeline=timeline,
    )
