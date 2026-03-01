"""
why.tracer — sys.settrace-based runtime provenance tracer.

Records variable assignments by diffing ``frame.f_locals`` snapshots
between trace events.  The tracer writes into an *injected*
``ProvenanceGraph`` — it never creates its own.

Thread safety
-------------
All mutable state (``_snapshots``, ``_enabled``) is protected by a
``threading.Lock``.  The graph has its own internal lock.

Trace chaining
--------------
On ``enable()`` the current ``sys.gettrace()`` is saved and restored
on ``disable()``, so ``why`` plays nicely with debuggers, coverage.py,
and other tracing tools.

Crash safety
------------
Every trace callback is wrapped in ``try/except`` — tracing never
crashes the host program.

Recursive tracing guard
-----------------------
The tracer checks ``frame.f_code.co_filename`` against the ``why``
package directory to prevent tracing its own code, which would cause
noise events, performance degradation, and possible infinite recursion.
"""

from __future__ import annotations

import os
import sys
import threading
from typing import Any

from .filters import should_trace
from .graph import ProvenanceGraph, ProvenanceNode

# ---------------------------------------------------------------------------
# Module-level state
# ---------------------------------------------------------------------------

_graph: ProvenanceGraph | None = None

_lock = threading.Lock()
_snapshots: dict[int, dict[str, int]] = {}
_enabled: bool = False

# Maximum number of snapshot entries before triggering cleanup.
# Prevents memory leaks from long-lived generators/coroutines
# whose frames never trigger a ``return`` event.
MAX_SNAPSHOTS = 5000
_snapshot_cleanup_counter = 0
_CLEANUP_INTERVAL = 500  # check every N "call" events

# Saved trace functions for chaining
_previous_sys_trace: Any = None




# ---------------------------------------------------------------------------
# Graph injection (called from __init__.py BEFORE enable())
# ---------------------------------------------------------------------------


def set_graph(graph: ProvenanceGraph) -> None:
    """Inject the shared ``ProvenanceGraph`` instance.

    Must be called exactly once, **before** ``enable()``.
    """
    global _graph
    _graph = graph


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------


def is_enabled() -> bool:
    """Return whether tracing is currently active."""
    return _enabled


# ---------------------------------------------------------------------------
# Safe repr
# ---------------------------------------------------------------------------


def safe_repr(obj: Any) -> str:
    """Return ``repr(obj)`` truncated to 200 chars; never raises."""
    try:
        r = repr(obj)
        return r[:200] if len(r) > 200 else r
    except Exception:
        try:
            return f"<repr failed: {type(obj).__name__}>"
        except Exception:
            return "<repr failed>"


# ---------------------------------------------------------------------------
# Snapshot helpers
# ---------------------------------------------------------------------------


def _take_snapshot(f_locals: dict[str, Any]) -> dict[str, int]:
    """Return ``{name: id(value)}`` for all local variables."""
    return {name: id(val) for name, val in f_locals.items()}


# ---------------------------------------------------------------------------
# Trace function
# ---------------------------------------------------------------------------


def _trace_function(frame: Any, event: str, arg: Any) -> Any:
    """Global + local trace callback installed via ``sys.settrace``.

    This function is called for *every* traced frame event.  It must
    return itself so CPython keeps calling it for local events.
    """
    try:
        # Read ``_enabled`` without the lock — deliberate trade-off.
        # On CPython (with GIL) bool reads are atomic.
        if not _enabled or _graph is None:
            return None

        filename = frame.f_code.co_filename

        # should_trace() already excludes the why package dir,
        # stdlib, site-packages, frozen modules, etc.
        if not should_trace(filename):
            return None  # don't trace; also skips local events

        frame_id = id(frame)
        func_name = frame.f_code.co_name

        if event == "call":
            snapshot = _take_snapshot(frame.f_locals)
            with _lock:
                _snapshots[frame_id] = snapshot

                # Periodic cleanup: purge snapshot entries for frames
                # that no longer exist (e.g. dead generators/coroutines)
                global _snapshot_cleanup_counter
                _snapshot_cleanup_counter += 1
                if (_snapshot_cleanup_counter >= _CLEANUP_INTERVAL
                        and len(_snapshots) > MAX_SNAPSHOTS):
                    _snapshot_cleanup_counter = 0
                    # ctypes.pythonapi.Py_IsInitialized would be ideal,
                    # but a simpler heuristic: keep only the most recent
                    # MAX_SNAPSHOTS // 2 entries.  Older frame ids from
                    # dead generators will naturally be discarded.
                    if len(_snapshots) > MAX_SNAPSHOTS:
                        # Keep the newest entries (dict preserves insertion
                        # order in Python 3.7+)
                        excess = len(_snapshots) - MAX_SNAPSHOTS // 2
                        keys = list(_snapshots.keys())
                        for k in keys[:excess]:
                            del _snapshots[k]

            return _trace_function  # request local tracing

        elif event == "line":
            with _lock:
                old_snapshot = _snapshots.get(frame_id)
            if old_snapshot is None:
                # Possibly a frame we started tracing mid-way
                with _lock:
                    _snapshots[frame_id] = _take_snapshot(frame.f_locals)
                return _trace_function

            current_locals = frame.f_locals
            batch: list[ProvenanceNode] = []

            for name, val in current_locals.items():
                val_id = id(val)
                old_id = old_snapshot.get(name)

                if old_id is None or old_id != val_id:
                    # New variable or rebound variable
                    batch.append(ProvenanceNode(
                        var_name=name,
                        object_id=val_id,
                        repr_value=safe_repr(val),
                        file=filename,
                        line=frame.f_lineno,
                        func=func_name,
                        prev_object_id=old_id,
                    ))

            if batch:
                _graph.record_batch(batch)

            new_snapshot = _take_snapshot(current_locals)
            with _lock:
                _snapshots[frame_id] = new_snapshot

            return _trace_function

        elif event == "return":
            # Record the return value (including None — all returns matter)
            ret_name = f"<return:{func_name}>"
            node = ProvenanceNode(
                var_name=ret_name,
                object_id=id(arg),
                repr_value=safe_repr(arg),
                file=filename,
                line=frame.f_lineno,
                func=func_name,
            )
            _graph.record(node)

            # Cleanup snapshot
            with _lock:
                _snapshots.pop(frame_id, None)

            return None  # no more local tracing for this frame

        elif event == "exception":
            # Record exception events for causal chain tracking.
            # This captures try/except flows:
            #   try: x = risky()
            #   except: x = fallback()
            if arg is not None:
                exc_type = arg[0] if isinstance(arg, tuple) and len(arg) > 0 else None
                exc_name = getattr(exc_type, "__name__", "Exception")
                exc_val = arg[1] if isinstance(arg, tuple) and len(arg) > 1 else None
                node = ProvenanceNode(
                    var_name=f"<exception:{exc_name}>",
                    object_id=id(exc_val) if exc_val is not None else 0,
                    repr_value=safe_repr(exc_val) if exc_val is not None else exc_name,
                    file=filename,
                    line=frame.f_lineno,
                    func=func_name,
                )
                _graph.record(node)

            # Do NOT pop the snapshot — Python fires 'exception'
            # events for caught exceptions too (inside try/except).
            # Cleanup happens in the 'return' handler above.
            return _trace_function

    except Exception:
        # Tracing must never crash the host program
        pass

    return _trace_function


# ---------------------------------------------------------------------------
# Enable / disable
# ---------------------------------------------------------------------------


def enable() -> None:
    """Activate provenance tracing in the main thread and future threads.

    Saves any existing trace function so it can be restored on
    ``disable()``.  This allows ``why`` to coexist with debuggers,
    coverage.py, and other ``sys.settrace`` users.

    Safe to call multiple times — if already enabled, this is a no-op.
    """
    global _enabled, _previous_sys_trace
    if _graph is None:
        raise RuntimeError(
            "why.tracer: graph not injected. Call set_graph() before enable()."
        )
    with _lock:
        if _enabled:
            return  # Already active — don't overwrite saved trace
        _enabled = True
        # Save whatever trace function was active before us (inside lock
        # to prevent race with concurrent enable/disable calls).
        _previous_sys_trace = sys.gettrace()
    sys.settrace(_trace_function)
    threading.settrace(_trace_function)


def disable() -> None:
    """Deactivate provenance tracing.

    Restores the trace function that was active before ``enable()``
    was called, so debuggers and coverage tools keep working.
    """
    global _enabled, _previous_sys_trace
    with _lock:
        if not _enabled:
            return  # Already inactive — nothing to do
        _enabled = False
        _snapshots.clear()
        saved = _previous_sys_trace
        _previous_sys_trace = None
    # Restore previous trace function (may be None)
    sys.settrace(saved)
    # threading.settrace(None) clears tracing for new threads
    threading.settrace(None)  # type: ignore[arg-type]
