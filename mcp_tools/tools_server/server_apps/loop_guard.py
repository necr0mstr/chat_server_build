"""Loop guard: detection, reporting, and enforcement for repeated tool calls."""
from __future__ import annotations

import functools
import hashlib
import inspect
import json
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from typing import get_type_hints

from .core import WORKSPACE_ROOT, mcp

LOOP_GUARD_ENABLED = os.environ.get("LOOP_GUARD", "on").lower() != "off"
LOOP_WINDOW = 30
LOOP_LOOKBACK = 10
LOOP_REPEAT_WARN = 3
LOOP_REPEAT_BLOCK = 5
LOOP_ERROR_STREAK_WARN = 5
LOOP_LOCKOUT_STRIKES = 3
LOOP_IDLE_RESET_SECONDS = 15 * 60
LOOP_REPORT_COOLDOWN_CALLS = 5
LOOP_BLOCK_EXPIRY_CALLS = 20
LOOP_EXEMPT = {"loop_check", "report_loop", "current_time"}

_LOOP_ADVICE = (
    "Stop repeating this approach. The tool may not be able to do what you need. "
    "Call loop_check() to review your recent calls, then call report_loop(summary, "
    "root_cause, suggestion) to record the problem and ask the user for help."
)
_LOOP_LOCK_TEXT = (
    "LOOP BREAKER: tool calls are suspended because you appear to be stuck in a loop ({why}). "
    "Do NOT retry. Call report_loop(summary, root_cause, suggestion) now to record what is "
    "going wrong, then tell the user what is blocking you and stop. loop_check() shows your "
    "recent calls."
)


class _LoopState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.calls: deque[dict[str, object]] = deque(maxlen=LOOP_WINDOW)
        self.reset()

    def reset(self) -> None:
        self.calls.clear()
        self.strikes = 0
        self.locked = False
        self.lock_reason = ""
        self.blocked: dict[str, str] = {}
        self.cooldown = 0


_loop = _LoopState()


def _norm_error(message: str) -> str:
    """Make errors comparable across retries: ignore quoted text, paths, filenames, numbers."""
    text = re.sub(r"(['\"]).*?\1", "Q", message)
    text = re.sub(r"[\w.\-~]*[/\\][\w.\-/\\~]*", "P", text)
    text = re.sub(r"\b[\w\-]+\.[A-Za-z]{1,5}\b", "F", text)
    return re.sub(r"\d+", "N", text)[:120]


def _call_key(fn, args: tuple, kwargs: dict) -> str:
    try:
        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        payload: object = bound.arguments
    except TypeError:
        payload = [args, kwargs]
    raw = json.dumps(payload, sort_keys=True, default=str)
    return f"{fn.__name__}:{hashlib.sha1(raw.encode()).hexdigest()[:12]}"


def _arg_summary(args: tuple, kwargs: dict) -> str:
    text = ", ".join([repr(a) for a in args] + [f"{k}={v!r}" for k, v in kwargs.items()])
    return text[:160]


def _result_fingerprint(result: object, error: str | None) -> str:
    """Same call + same fingerprint = no progress. Ignores volatile fields like timings."""
    if error is not None:
        return "E:" + _norm_error(error)
    if isinstance(result, dict):
        result = {k: v for k, v in result.items() if k not in ("duration_seconds", "loop_warning")}
    raw = json.dumps(result, sort_keys=True, default=str)
    return "R:" + hashlib.sha1(raw.encode()).hexdigest()[:12]


def _failure_text(result: object) -> str | None:
    """Treat failed run_code / validate_code results as failures even though they return normally."""
    if not isinstance(result, dict):
        return None
    code = result.get("exit_code")
    if isinstance(code, int) and code != 0:
        lines = [line for line in str(result.get("output", "")).strip().splitlines() if line.strip()]
        return f"exit_code={code}: {lines[-1] if lines else ''}"[:200]
    if result.get("valid") is False:
        return f"invalid: {result.get('message', '')}"[:200]
    return None


def _detect_patterns(calls: list[dict[str, object]]) -> list[str]:
    """Patterns involving the MOST RECENT call only, so changing approach clears the alarm."""
    if not calls:
        return []
    found: list[str] = []
    latest = calls[-1]
    recent = calls[-LOOP_LOOKBACK:]

    repeats = sum(1 for c in recent if c["sig"] == latest["sig"])
    if repeats >= LOOP_REPEAT_WARN:
        found.append(
            f"{latest['tool']} was called {repeats} times with the same arguments and "
            f"got the same result (no progress)"
        )

    if latest["error"]:
        same_error = sum(
            1 for c in recent
            if c["error"] and c["tool"] == latest["tool"]
            and _norm_error(str(c["error"])) == _norm_error(str(latest["error"]))
        )
        if same_error >= LOOP_REPEAT_WARN:
            found.append(
                f"{latest['tool']} failed {same_error} times with the same error, "
                f"even with different arguments"
            )

    streak = 0
    for c in reversed(calls):
        if not c["error"]:
            break
        streak += 1
    if streak >= LOOP_ERROR_STREAK_WARN:
        found.append(f"the last {streak} tool calls in a row all failed")

    sigs = [c["sig"] for c in calls]
    for period in (2, 3):
        span = period * 3
        tail = sigs[-span:]
        if len(tail) == span and tail == tail[:period] * 3 and len(set(tail[:period])) == period:
            names = " -> ".join(str(c["tool"]) for c in calls[-period:])
            found.append(f"a repeating cycle of {period} calls ({names}) with identical results")
            break
    return found


def _loop_before(key: str) -> None:
    with _loop.lock:
        now = time.time()
        if _loop.calls and now - float(_loop.calls[-1]["t"]) > LOOP_IDLE_RESET_SECONDS:
            _loop.reset()
        if _loop.cooldown > 0:
            _loop.cooldown -= 1
            raise ValueError(
                "LOOP BREAKER: you just filed a loop report. The cooldown gives you a chance "
                "to step back before retrying anything. Tell the user what was blocking you, "
                "then stop; do not resume the failed approach."
            )
        if _loop.locked:
            raise ValueError(_LOOP_LOCK_TEXT.format(why=_loop.lock_reason))
        if key in _loop.blocked:
            if len(_loop.calls) - _loop.blocked[key] >= LOOP_BLOCK_EXPIRY_CALLS:
                del _loop.blocked[key]
            else:
                raise ValueError(
                    "LOOP BREAKER: this exact call is blocked because it was repeated with no "
                    "progress. Do NOT retry it. Try a different approach, or call "
                    "report_loop(summary, root_cause, suggestion) and ask the user for help."
                )


def _loop_after(name: str, key: str, args: tuple, kwargs: dict, result: object, error: str | None) -> str:
    with _loop.lock:
        _loop.calls.append({
            "t": time.time(),
            "tool": name,
            "key": key,
            "sig": key + _result_fingerprint(result, error),
            "args": _arg_summary(args, kwargs),
            "error": error,
        })
        calls = list(_loop.calls)
        patterns = _detect_patterns(calls)
        if not patterns:
            _loop.strikes = max(0, _loop.strikes - 1)
            return ""
        _loop.strikes += 1
        why = "; ".join(patterns)
        latest_sig = calls[-1]["sig"]
        if sum(1 for c in calls[-LOOP_LOOKBACK:] if c["sig"] == latest_sig) >= LOOP_REPEAT_BLOCK:
            _loop.blocked[key] = len(calls)
        if _loop.strikes >= LOOP_LOCKOUT_STRIKES:
            _loop.locked = True
            _loop.lock_reason = why
            return _LOOP_LOCK_TEXT.format(why=why)
        return f"LOOP WARNING: {why}. {_LOOP_ADVICE}"


def _loop_guard(fn):
    if not LOOP_GUARD_ENABLED or fn.__name__ in LOOP_EXEMPT:
        return fn
    try:
        annotatable = get_type_hints(fn).get("return") == dict[str, object]
    except Exception:
        annotatable = False

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        name = fn.__name__
        key = _call_key(fn, args, kwargs)
        _loop_before(key)
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            warning = _loop_after(name, key, args, kwargs, None, str(exc))
            if warning:
                raise ValueError(f"{exc}\n\n{warning}") from exc
            raise
        warning = _loop_after(name, key, args, kwargs, result, _failure_text(result))
        if warning and annotatable and isinstance(result, dict):
            result = {**result, "loop_warning": warning}
        return result

    # Make the wrapper's own annotations match the wrapped tool, so FastMCP's schema
    # inference produces identical tool signatures whether or not it follows __wrapped__.
    # NOTE: this assumes FastMCP inspects the registered callable (via __wrapped__ or
    # signature/annotation copying) rather than the raw wrapper — smoke-test tool listing
    # against the deployed mcp version before relying on it.
    try:
        wrapper.__annotations__ = dict(get_type_hints(fn))
    except Exception:
        wrapper.__annotations__ = dict(getattr(fn, "__annotations__", {}))
    return wrapper


_original_tool = mcp.tool


def _guarded_tool(*args, **kwargs):
    register = _original_tool(*args, **kwargs)
    return lambda fn: register(_loop_guard(fn))


mcp.tool = _guarded_tool  # every @mcp.tool() below now goes through the loop guard


def register_loop_tools():
    """Register loop_check and report_loop via the raw decorator (these tools are loop-exempt)."""

    @_original_tool()
    def loop_check() -> dict[str, object]:
        """Check whether you are stuck in a loop. Call this whenever you have tried the same thing
        more than twice, keep getting the same error, or feel you are not making progress.
        Shows your recent tool calls and any loop patterns detected."""
        with _loop.lock:
            calls = list(_loop.calls)
            patterns = _detect_patterns(calls)
            strikes, locked = _loop.strikes, _loop.locked
        recent = [
            {
                "n": index,
                "tool": call["tool"],
                "args": call["args"],
                "result": f"error: {str(call['error'])[:100]}" if call["error"] else "ok",
            }
            for index, call in enumerate(calls[-15:], start=max(1, len(calls) - 14))
        ]
        if patterns or locked:
            guidance = (
                "You appear to be looping. Stop retrying. Work out what is blocking you (often a "
                "missing capability, a wrong assumption, or a bad path), then call report_loop(summary, "
                "root_cause, suggestion, missing_capability) and tell the user what you need."
            )
        else:
            guidance = (
                "No loop pattern detected. If you still believe you are stuck, change your approach "
                "or call report_loop anyway."
            )
        return {
            "recent_calls": recent,
            "patterns_detected": patterns,
            "warnings_in_a_row": strikes,
            "tools_suspended": locked,
            "guidance": guidance,
        }

    @_original_tool()
    def report_loop(
        summary: str, root_cause: str, suggestion: str, missing_capability: str = ""
    ) -> dict[str, str]:
        """Record a report about being stuck in a loop, and clear the loop breaker.

        summary: what you were trying to do and what kept happening.
        root_cause: your best analysis of WHY it kept failing (be specific).
        suggestion: what the user or a developer should change so this works.
        missing_capability: a tool or ability you needed but do not have (optional).
        After calling this, tell the user what was blocking you and stop; do not repeat the failed approach.
        """
        for label, value in (("summary", summary), ("root_cause", root_cause), ("suggestion", suggestion)):
            if not value.strip() or len(value) > 4000:
                raise ValueError(f"{label} must be between 1 and 4000 characters.")
        if len(missing_capability) > 1000:
            raise ValueError("missing_capability must be 1000 characters or fewer.")

        with _loop.lock:
            trace = list(_loop.calls)[-20:]
            patterns = _detect_patterns(list(_loop.calls))

        directory = WORKSPACE_ROOT / "loop_reports"
        directory.mkdir(exist_ok=True)
        stamp = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
        slug = re.sub(r"[^a-z0-9]+", "-", summary.lower())[:40].strip("-") or "loop"
        trace_lines = [
            f"{index}. `{call['tool']}({call['args']})` -> "
            + (f"ERROR: {str(call['error'])[:150]}" if call["error"] else "ok")
            for index, call in enumerate(trace, start=1)
        ] or ["(no calls recorded)"]
        body = "\n".join([
            f"# Loop report: {summary[:80]}",
            f"Created: {datetime.now().astimezone().isoformat(timespec='seconds')}",
            "",
            "## Model's account (may be wrong; compare with the evidence below)",
            f"**Summary:** {summary}",
            f"**Root cause (model's analysis):** {root_cause}",
            f"**Suggestion:** {suggestion}",
            f"**Missing capability:** {missing_capability or '(none stated)'}",
            "",
            "## Evidence recorded by the loop guard",
            "**Patterns detected:** " + ("; ".join(patterns) if patterns else "none at time of report"),
            "",
            "**Last tool calls (oldest first):**",
            *trace_lines,
            "",
        ])
        for attempt in range(1, 100):
            suffix = "" if attempt == 1 else f"-{attempt}"
            path = directory / f"{stamp}-{slug}{suffix}.md"
            try:
                with path.open("x", encoding="utf-8") as file:
                    file.write(body)
                break
            except FileExistsError:
                continue
        else:
            raise ValueError("Could not create a unique report file.")
        # Only clear the guard once the report is safely on disk, and impose a short
        # cooldown so the breaker cannot be escaped by immediately resuming the loop.
        with _loop.lock:
            _loop.reset()
            _loop.cooldown = LOOP_REPORT_COOLDOWN_CALLS
        return {
            "report": path.relative_to(WORKSPACE_ROOT).as_posix(),
            "next_step": (
                "The loop breaker is cleared (with a short cooldown on tool calls). Tell the user "
                "what was blocking you and what you need, then stop. Do not repeat the failed approach."
            ),
        }