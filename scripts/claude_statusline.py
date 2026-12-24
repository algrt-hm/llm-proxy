#!/usr/bin/env python3
"""Forward Claude Code's ``statusLine`` ``rate_limits`` and token buckets to llm-proxy.

Reads Claude Code's statusline JSON from stdin, dispatches sanitized
``rate_limits`` and hourly non-cached token buckets (parsed from the session's
local JSONL transcript in a detached background process so the status bar never
stalls) to ``POST <proxy>/claude-code/statusline``, and either delegates
rendering to a wrapped statusline command (after ``--``) or prints a compact
fallback line.

Example ``~/.claude/settings.json`` entry::

    "statusLine": {
      "type": "command",
      "command": "/path/to/llm-proxy/scripts/claude_statusline.py -- ~/.local/bin/claude-monitor --statusline"
    }

Run ``scripts/claude_statusline.py --backfill`` to idempotently backfill the
last 8 days of non-cached tokens from ``~/.claude/projects/``.

The proxy base URL is taken from ``--url``, ``LLM_PROXY_BASE_URL``, or
``LLM_PROXY_URL`` (a trailing ``/v1`` is stripped automatically).
"""

# Kept for Python 3.9+ compatibility (PEP 604 annotations): Claude Code may invoke
# this script with /usr/bin/python3 on hosts without Python 3.14.
from __future__ import annotations

import argparse
import json
import math
import os
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_MIN_INTERVAL_S = 60.0
DEFAULT_RETRY_COOLDOWN_S = 15.0
DEFAULT_SESSION_MAX_AGE_S = 86400.0
DEFAULT_TIMEOUT_S = 2.0
DEFAULT_BACKFILL_DAYS = 8
MAX_BUCKETS_PER_POST = 150


def default_state_path() -> Path:
    cache_root = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return cache_root / "llmproxy" / "statusline-state.json"


def resolve_endpoint(explicit_url: str | None = None) -> str | None:
    if explicit_url is not None:
        raw = explicit_url.strip()
    else:
        raw = (os.environ.get("LLM_PROXY_BASE_URL") or os.environ.get("LLM_PROXY_URL") or "").strip()
    if not raw:
        return None
    base = raw.rstrip("/")
    if base.endswith("/claude-code/statusline"):
        return base
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    return f"{base}/claude-code/statusline"


def _clean_pct(value: Any) -> float | None:
    """Validate statusline ``used_percentage`` (0..100), guarding Claude Code bug #52326."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # Range check before isfinite so huge ints (e.g. 10**400) don't raise OverflowError.
    if value < 0 or value > 101 or not math.isfinite(value):
        return None
    return round(min(float(value), 100.0), 2)


def _clean_resets_at(value: Any) -> int | str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            if value <= 0 or not math.isfinite(value):
                return None
            return int(value)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        return text if text and len(text) <= 64 else None
    return None


def _parse_iso_utc(raw: Any) -> datetime | None:
    """Parse ISO-8601 UTC timestamp (Python 3.9-compatible, handles trailing 'Z')."""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def extract_session_id(payload: Any) -> str:
    if isinstance(payload, dict):
        raw = payload.get("session_id")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()[:128]
    return "default"


def extract_transcript_path(payload: Any) -> Path | None:
    if isinstance(payload, dict):
        raw = payload.get("transcript_path")
        if isinstance(raw, str) and raw.strip():
            return Path(raw.strip()).expanduser()
    return None


def collect_session_transcript_files(transcript_path: Path | None) -> list[Path]:
    """Return the session transcript JSONL plus any sibling subagent JSONL files."""
    if transcript_path is None:
        return []
    files: list[Path] = []
    if transcript_path.is_file():
        files.append(transcript_path)
    subagents_dir = transcript_path.with_suffix("") / "subagents"
    if subagents_dir.is_dir():
        try:
            for child in sorted(subagents_dir.glob("*.jsonl")):
                if child.is_file():
                    files.append(child)
        except OSError:
            pass
    return files


def transcript_fingerprint(transcript_path: Path | None) -> str | None:
    """Stat-only change detector for the session transcript and its subagents."""
    files = collect_session_transcript_files(transcript_path)
    if not files:
        return None
    parts: list[str] = []
    for path in files:
        try:
            st = path.stat()
            parts.append(f"{path.name}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            continue
    return "|".join(parts) if parts else None


def _clean_tok(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if value > 0 else 0


def extract_transcript_token_buckets(
    files: list[Path],
    *,
    now: datetime | None = None,
    max_age_days: float = DEFAULT_BACKFILL_DAYS,
    skip_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Aggregate deduplicated non-cached tokens (input + cache_write, output) into UTC hourly buckets.

    Claude Code writes multiple streaming lines per assistant message sharing
    ``message.id``; we pin each message to its earliest timestamp (so a message
    straddling an hour boundary stays in one bucket) and keep the highest total
    fresh tokens before summing into hourly buckets.
    """
    if not files:
        return []
    now_dt = now or datetime.now(timezone.utc)
    cutoff = now_dt - timedelta(days=max_age_days)
    messages: dict[str, tuple[datetime, int, int]] = {}
    fallback_idx = 0

    for path in files:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if '"usage"' not in line:
                        continue
                    try:
                        obj = json.loads(line)
                    except (ValueError, RecursionError):
                        continue
                    if not isinstance(obj, dict):
                        continue
                    msg = obj.get("message")
                    if not isinstance(msg, dict):
                        continue
                    usage = msg.get("usage")
                    if not isinstance(usage, dict):
                        continue
                    ts = _parse_iso_utc(obj.get("timestamp"))
                    if ts is None or ts < cutoff:
                        continue
                    # Fresh (non-cache-read) input tokens = input_tokens + cache_creation_input_tokens.
                    tok_in = _clean_tok(usage.get("input_tokens")) + _clean_tok(usage.get("cache_creation_input_tokens"))
                    tok_out = _clean_tok(usage.get("output_tokens"))
                    if tok_in == 0 and tok_out == 0:
                        continue
                    raw_mid = msg.get("id") or obj.get("requestId") or obj.get("uuid")
                    if isinstance(raw_mid, str) and raw_mid:
                        mid = raw_mid
                        if skip_ids is not None and mid in skip_ids:
                            continue
                    else:
                        fallback_idx += 1
                        mid = f"_anon_{fallback_idx}"
                    prev = messages.get(mid)
                    if prev is None:
                        messages[mid] = (ts, tok_in, tok_out)
                    else:
                        first_ts = min(prev[0], ts)
                        if (tok_in + tok_out) >= (prev[1] + prev[2]):
                            messages[mid] = (first_ts, tok_in, tok_out)
                        elif first_ts != prev[0]:
                            messages[mid] = (first_ts, prev[1], prev[2])
        except OSError:
            continue

    if skip_ids is not None:
        skip_ids.update(m for m in messages if not m.startswith("_anon_"))

    hourly: dict[datetime, list[int]] = {}
    for ts, tok_in, tok_out in messages.values():
        bucket = ts.replace(minute=0, second=0, microsecond=0)
        acc = hourly.get(bucket)
        if acc is None:
            hourly[bucket] = [tok_in, tok_out]
        else:
            acc[0] += tok_in
            acc[1] += tok_out

    items = sorted(hourly.items())
    return [{"bucket_start": bucket.isoformat(), "tok_in": ti, "tok_out": to} for bucket, (ti, to) in items if ti > 0 or to > 0]


def extract_rate_limits(payload: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    raw_limits = payload.get("rate_limits")
    if not isinstance(raw_limits, dict):
        return {}
    cleaned: dict[str, dict[str, Any]] = {}
    for name, window in raw_limits.items():
        if not isinstance(name, str) or not name or not isinstance(window, dict):
            continue
        pct = _clean_pct(window.get("used_percentage"))
        if pct is None:
            continue
        entry: dict[str, Any] = {"used_percentage": pct}
        resets_at = _clean_resets_at(window.get("resets_at"))
        if resets_at is not None:
            entry["resets_at"] = resets_at
        cleaned[name] = entry
    return cleaned


def build_outgoing_payload(
    payload: dict[str, Any],
    rate_limits: dict[str, dict[str, Any]],
    host: str,
    *,
    session_id: str | None = None,
    token_buckets: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Keep only rate-limit, hourly token bucket, and minimal identity metadata (never paths or cwd)."""
    out: dict[str, Any] = {"host": host}
    if rate_limits:
        out["rate_limits"] = rate_limits
    if session_id:
        out["session_id"] = session_id
    if token_buckets:
        out["token_buckets"] = token_buckets
    version = payload.get("version") or payload.get("claude_code_version")
    if isinstance(version, str) and version.strip():
        out["version"] = version.strip()
    model = payload.get("model")
    if isinstance(model, dict):
        slim_model = {k: v for k, v in model.items() if k in ("id", "display_name") and isinstance(v, str) and v.strip()}
        if slim_model:
            out["model"] = slim_model
    elif isinstance(model, str) and model.strip():
        out["model"] = model.strip()
    return out


def read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def prune_sessions(sessions: Any, *, now: float, max_age_s: float = DEFAULT_SESSION_MAX_AGE_S) -> dict[str, dict[str, Any]]:
    if not isinstance(sessions, dict):
        return {}
    kept: dict[str, dict[str, Any]] = {}
    for session_id, entry in sessions.items():
        if not isinstance(session_id, str) or not isinstance(entry, dict):
            continue
        ts = entry.get("last_attempt_at")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            ts = entry.get("last_sent_at")
        if not isinstance(ts, (int, float)) or isinstance(ts, bool):
            continue
        if (now - float(ts)) <= max_age_s:
            kept[session_id] = entry
    return kept


def get_session_state(state: dict[str, Any], session_id: str) -> dict[str, Any]:
    sessions = state.get("sessions")
    if isinstance(sessions, dict):
        entry = sessions.get(session_id)
        if isinstance(entry, dict):
            return entry
    return {}


def write_state(path: Path, state: dict[str, Any], *, now: float | None = None) -> None:
    try:
        pruned_state = {"sessions": prune_sessions(state.get("sessions"), now=time.time() if now is None else now)}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(pruned_state), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _recent(ts: Any, now: float, window: float) -> bool:
    return isinstance(ts, (int, float)) and not isinstance(ts, bool) and (now - float(ts)) < window


def should_send(
    session_state: dict[str, Any],
    rate_limits: dict[str, dict[str, Any]],
    *,
    now: float,
    min_interval: float,
    retry_cooldown: float,
    transcript_fp: str | None = None,
) -> bool:
    # Never start a new attempt within the cooldown, whatever changed.
    if _recent(session_state.get("last_attempt_at"), now, retry_cooldown):
        return False
    limits_changed = session_state.get("last_rate_limits") != rate_limits
    if limits_changed and rate_limits:
        return True
    # Same limits: a transcript change (or heartbeat) waits for min_interval.
    if _recent(session_state.get("last_sent_at"), now, min_interval):
        return False
    return bool(rate_limits) or session_state.get("last_transcript_fp") != transcript_fp


def post_payload(endpoint: str, outgoing: dict[str, Any], *, timeout_s: float) -> bool:
    data = json.dumps(outgoing).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def send_and_record(
    endpoint: str,
    outgoing: dict[str, Any],
    state_path: Path,
    *,
    session_id: str = "default",
    transcript_path: Path | None = None,
    transcript_fp: str | None = None,
    timeout_s: float,
) -> bool:
    if transcript_path is not None:
        buckets = extract_transcript_token_buckets(collect_session_transcript_files(transcript_path))[-MAX_BUCKETS_PER_POST:]
        if buckets:
            outgoing = dict(outgoing)
            outgoing["session_id"] = session_id
            outgoing["token_buckets"] = buckets
    if not outgoing.get("rate_limits") and not outgoing.get("token_buckets"):
        return False
    if not post_payload(endpoint, outgoing, timeout_s=timeout_s):
        return False
    now = time.time()
    state = read_state(state_path)
    sessions = prune_sessions(state.get("sessions"), now=now)
    entry = dict(sessions.get(session_id) or {})
    entry["last_sent_at"] = now
    entry["last_rate_limits"] = outgoing.get("rate_limits") or {}
    entry["last_transcript_fp"] = transcript_fp
    if "last_attempt_at" not in entry:
        entry["last_attempt_at"] = now
    sessions[session_id] = entry
    write_state(state_path, {"sessions": sessions}, now=now)
    return True


def run_backfill(
    endpoint: str,
    *,
    host: str,
    projects_dir: Path,
    days: int = DEFAULT_BACKFILL_DAYS,
    timeout_s: float = 10.0,
) -> tuple[int, int, int]:
    """Scan local Claude Code JSONL transcripts and idempotently POST hourly token buckets."""
    now = datetime.now(timezone.utc)
    mtime_cutoff = time.time() - (days + 1) * 86400
    session_files: dict[str, list[Path]] = {}
    session_oldest_mtime: dict[str, float] = {}

    if projects_dir.is_dir():
        for path in sorted(projects_dir.rglob("*.jsonl")):
            try:
                if not path.is_file():
                    continue
                mtime = path.stat().st_mtime
                if mtime < mtime_cutoff:
                    continue
            except OSError:
                continue
            if path.parent.name == "subagents":
                sid = path.parent.parent.name
            else:
                sid = path.stem
            sid = sid[:128]
            session_files.setdefault(sid, []).append(path)
            prev_mtime = session_oldest_mtime.get(sid)
            if prev_mtime is None or mtime < prev_mtime:
                session_oldest_mtime[sid] = mtime

    sessions_sent = 0
    buckets_sent = 0
    tokens_total = 0
    seen_ids: set[str] = set()
    # Process oldest sessions first so the original session claims any shared message ids before forks.
    ordered_sessions = sorted(session_files.items(), key=lambda item: (session_oldest_mtime.get(item[0], 0.0), item[0]))
    for sid, files in ordered_sessions:
        buckets = extract_transcript_token_buckets(files, now=now, max_age_days=days, skip_ids=seen_ids)
        if not buckets:
            continue
        ok_all = True
        for idx in range(0, len(buckets), MAX_BUCKETS_PER_POST):
            chunk = buckets[idx : idx + MAX_BUCKETS_PER_POST]
            outgoing = {"host": host, "session_id": sid, "token_buckets": chunk}
            if not post_payload(endpoint, outgoing, timeout_s=timeout_s):
                ok_all = False
                break
        if ok_all:
            sessions_sent += 1
            buckets_sent += len(buckets)
            tokens_total += sum(int(b["tok_in"]) + int(b["tok_out"]) for b in buckets)
    return sessions_sent, buckets_sent, tokens_total


def format_fallback(payload: Any, rate_limits: dict[str, dict[str, Any]]) -> str:
    parts: list[str] = []
    if isinstance(payload, dict):
        model = payload.get("model")
        name = model.get("display_name") if isinstance(model, dict) else (model if isinstance(model, str) else None)
        if name:
            parts.append(str(name))
    for label, key in (("5h", "five_hour"), ("7d", "seven_day")):
        window = rate_limits.get(key)
        if window and isinstance(window.get("used_percentage"), (int, float)):
            parts.append(f"{label} {window['used_percentage']:.0f}%")
    return " · ".join(parts) if parts else "claude"


def parse_args(argv: list[str]) -> tuple[argparse.Namespace, list[str]]:
    if "--" in argv:
        split = argv.index("--")
        own_argv, wrap_cmd = argv[:split], argv[split + 1 :]
    else:
        own_argv, wrap_cmd = argv, []

    parser = argparse.ArgumentParser(description="Forward Claude Code statusline rate_limits and token buckets to llm-proxy.")
    parser.add_argument("--url", default=None, help="llm-proxy base URL (default: $LLM_PROXY_BASE_URL or $LLM_PROXY_URL)")
    parser.add_argument("--host", default=None, help="Host label to report (default: short hostname)")
    parser.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL_S, help="Seconds before resending identical limits")
    parser.add_argument("--retry-cooldown", type=float, default=DEFAULT_RETRY_COOLDOWN_S, help="Seconds before retrying after an attempt")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="HTTP POST timeout in seconds")
    parser.add_argument("--state-file", type=Path, default=None, help="Local dedup state file path")
    parser.add_argument("--backfill", action="store_true", help="Backfill hourly token usage from local ~/.claude/projects/ JSONL files")
    parser.add_argument("--days", type=int, default=DEFAULT_BACKFILL_DAYS, help="Days of transcripts to include in --backfill (default: 8)")
    parser.add_argument("--projects-dir", type=Path, default=Path.home() / ".claude" / "projects", help="Claude projects dir for --backfill")
    parser.add_argument("--session", default="default", help=argparse.SUPPRESS)
    parser.add_argument("--transcript-path", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--transcript-fp", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--sync", action="store_true", help="Send synchronously instead of spawning a background process")
    # Internal flag used by the detached background sender.
    parser.add_argument("--send-json", default=None, help=argparse.SUPPRESS)
    return parser.parse_args(own_argv), wrap_cmd


def main(argv: list[str] | None = None) -> int:
    args, wrap_cmd = parse_args(sys.argv[1:] if argv is None else argv)
    state_path = args.state_file or default_state_path()

    if args.backfill:
        endpoint = resolve_endpoint(args.url)
        if not endpoint:
            print("No proxy URL configured (set LLM_PROXY_URL or pass --url).", file=sys.stderr)
            return 1
        host = args.host or socket.gethostname().split(".")[0]
        sessions_sent, buckets_sent, tokens_total = run_backfill(
            endpoint,
            host=host,
            projects_dir=args.projects_dir.expanduser(),
            days=max(1, args.days),
            timeout_s=max(args.timeout, 10.0),
        )
        print(f"Backfilled {sessions_sent} sessions ({buckets_sent} hourly buckets, {tokens_total:,} fresh tokens) to {endpoint}")
        return 0

    if args.send_json is not None:
        endpoint = resolve_endpoint(args.url)
        if endpoint:
            try:
                outgoing = json.loads(args.send_json)
            except (ValueError, RecursionError):
                return 0
            if isinstance(outgoing, dict):
                send_and_record(
                    endpoint,
                    outgoing,
                    state_path,
                    session_id=args.session,
                    transcript_path=args.transcript_path,
                    transcript_fp=args.transcript_fp,
                    timeout_s=args.timeout,
                )
        return 0

    raw = sys.stdin.buffer.read()
    payload: Any = None
    try:
        payload = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (ValueError, RecursionError):
        payload = None

    rate_limits = extract_rate_limits(payload)
    transcript_path = extract_transcript_path(payload)
    fp = transcript_fingerprint(transcript_path)
    endpoint = resolve_endpoint(args.url)
    if (rate_limits or fp) and endpoint:
        now = time.time()
        session_id = extract_session_id(payload)
        state = read_state(state_path)
        session_state = get_session_state(state, session_id)
        if should_send(
            session_state,
            rate_limits,
            now=now,
            min_interval=args.min_interval,
            retry_cooldown=args.retry_cooldown,
            transcript_fp=fp,
        ):
            host = args.host or socket.gethostname().split(".")[0]
            outgoing = build_outgoing_payload(
                payload if isinstance(payload, dict) else {},
                rate_limits,
                host,
                session_id=session_id,
            )
            sessions = prune_sessions(state.get("sessions"), now=now)
            updated_entry = dict(sessions.get(session_id) or {})
            updated_entry["last_attempt_at"] = now
            sessions[session_id] = updated_entry
            write_state(state_path, {"sessions": sessions}, now=now)
            if args.sync:
                send_and_record(
                    endpoint,
                    outgoing,
                    state_path,
                    session_id=session_id,
                    transcript_path=transcript_path,
                    transcript_fp=fp,
                    timeout_s=args.timeout,
                )
            else:
                bg_cmd = [
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--url",
                    endpoint,
                    "--timeout",
                    str(args.timeout),
                    "--state-file",
                    str(state_path),
                    "--session",
                    session_id,
                    "--send-json",
                    json.dumps(outgoing, separators=(",", ":")),
                ]
                if transcript_path is not None:
                    bg_cmd.extend(["--transcript-path", str(transcript_path)])
                if fp is not None:
                    bg_cmd.extend(["--transcript-fp", fp])
                try:
                    subprocess.Popen(
                        bg_cmd,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        close_fds=True,
                        start_new_session=True,
                    )
                except OSError:
                    pass

    if wrap_cmd:
        try:
            proc = subprocess.run(wrap_cmd, input=raw, check=False)
            return proc.returncode
        except OSError:
            pass

    print(format_fallback(payload, rate_limits))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
