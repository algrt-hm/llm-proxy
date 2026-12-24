#!/usr/bin/env python3
"""Forward Claude Code's ``statusLine`` ``rate_limits`` to llm-proxy.

Reads Claude Code's statusline JSON from stdin, dispatches sanitized
``rate_limits`` to ``POST <proxy>/claude-code/statusline`` in a detached
background process (so the status bar never stalls), and either delegates
rendering to a wrapped statusline command (after ``--``) or prints a compact
fallback line.

Example ``~/.claude/settings.json`` entry::

    "statusLine": {
      "type": "command",
      "command": "/path/to/llm-proxy/scripts/claude_statusline.py -- ~/.local/bin/claude-monitor --statusline"
    }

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
from pathlib import Path
from typing import Any

DEFAULT_MIN_INTERVAL_S = 60.0
DEFAULT_RETRY_COOLDOWN_S = 15.0
DEFAULT_SESSION_MAX_AGE_S = 86400.0
DEFAULT_TIMEOUT_S = 2.0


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


def extract_session_id(payload: Any) -> str:
    if isinstance(payload, dict):
        raw = payload.get("session_id")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()[:128]
    return "default"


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


def build_outgoing_payload(payload: dict[str, Any], rate_limits: dict[str, dict[str, Any]], host: str) -> dict[str, Any]:
    """Keep only rate-limit and minimal identity metadata (no cwd, workspace, or transcript paths)."""
    out: dict[str, Any] = {"rate_limits": rate_limits, "host": host}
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


def should_send(
    session_state: dict[str, Any],
    rate_limits: dict[str, dict[str, Any]],
    *,
    now: float,
    min_interval: float,
    retry_cooldown: float,
) -> bool:
    last_sent_at = session_state.get("last_sent_at")
    if (
        isinstance(last_sent_at, (int, float))
        and not isinstance(last_sent_at, bool)
        and session_state.get("last_rate_limits") == rate_limits
        and (now - float(last_sent_at)) < min_interval
    ):
        return False
    last_attempt_at = session_state.get("last_attempt_at")
    if (
        isinstance(last_attempt_at, (int, float))
        and not isinstance(last_attempt_at, bool)
        and session_state.get("last_attempt_rate_limits") == rate_limits
        and (now - float(last_attempt_at)) < retry_cooldown
    ):
        return False
    return True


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
    timeout_s: float,
) -> bool:
    if not post_payload(endpoint, outgoing, timeout_s=timeout_s):
        return False
    now = time.time()
    state = read_state(state_path)
    sessions = prune_sessions(state.get("sessions"), now=now)
    entry = dict(sessions.get(session_id) or {})
    entry["last_sent_at"] = now
    entry["last_rate_limits"] = outgoing.get("rate_limits")
    if "last_attempt_at" not in entry:
        entry["last_attempt_at"] = now
    sessions[session_id] = entry
    write_state(state_path, {"sessions": sessions}, now=now)
    return True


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

    parser = argparse.ArgumentParser(description="Forward Claude Code statusline rate_limits to llm-proxy.")
    parser.add_argument("--url", default=None, help="llm-proxy base URL (default: $LLM_PROXY_BASE_URL or $LLM_PROXY_URL)")
    parser.add_argument("--host", default=None, help="Host label to report (default: short hostname)")
    parser.add_argument("--min-interval", type=float, default=DEFAULT_MIN_INTERVAL_S, help="Seconds before resending identical limits")
    parser.add_argument("--retry-cooldown", type=float, default=DEFAULT_RETRY_COOLDOWN_S, help="Seconds before retrying after an attempt")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_S, help="HTTP POST timeout in seconds")
    parser.add_argument("--state-file", type=Path, default=None, help="Local dedup state file path")
    parser.add_argument("--session", default="default", help=argparse.SUPPRESS)
    parser.add_argument("--sync", action="store_true", help="Send synchronously instead of spawning a background process")
    # Internal flag used by the detached background sender.
    parser.add_argument("--send-json", default=None, help=argparse.SUPPRESS)
    return parser.parse_args(own_argv), wrap_cmd


def main(argv: list[str] | None = None) -> int:
    args, wrap_cmd = parse_args(sys.argv[1:] if argv is None else argv)
    state_path = args.state_file or default_state_path()

    if args.send_json is not None:
        endpoint = resolve_endpoint(args.url)
        if endpoint:
            try:
                outgoing = json.loads(args.send_json)
            except (ValueError, RecursionError):
                return 0
            if isinstance(outgoing, dict):
                send_and_record(endpoint, outgoing, state_path, session_id=args.session, timeout_s=args.timeout)
        return 0

    raw = sys.stdin.buffer.read()
    payload: Any = None
    try:
        payload = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (ValueError, RecursionError):
        payload = None

    rate_limits = extract_rate_limits(payload)
    endpoint = resolve_endpoint(args.url)
    if rate_limits and endpoint:
        now = time.time()
        session_id = extract_session_id(payload)
        state = read_state(state_path)
        session_state = get_session_state(state, session_id)
        if should_send(session_state, rate_limits, now=now, min_interval=args.min_interval, retry_cooldown=args.retry_cooldown):
            host = args.host or socket.gethostname().split(".")[0]
            outgoing = build_outgoing_payload(payload if isinstance(payload, dict) else {}, rate_limits, host)
            sessions = prune_sessions(state.get("sessions"), now=now)
            updated_entry = dict(sessions.get(session_id) or {})
            updated_entry["last_attempt_at"] = now
            updated_entry["last_attempt_rate_limits"] = rate_limits
            sessions[session_id] = updated_entry
            write_state(state_path, {"sessions": sessions}, now=now)
            if args.sync:
                send_and_record(endpoint, outgoing, state_path, session_id=session_id, timeout_s=args.timeout)
            else:
                try:
                    subprocess.Popen(
                        [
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
                        ],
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
