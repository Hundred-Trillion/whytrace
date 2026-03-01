"""
whytrace — Runtime provenance tracking.

Answers: "Why does this variable have this value?"

Importing this module automatically activates tracing (unless the
``WHY_DISABLE`` environment variable is set).  Use the public API
without any setup::

    import whytrace as why

    x = 42
    why.did(x)         # print causal chain
    result = why.explain(x)  # get structured data
    why.watch("x")
    why.last()         # recent events timeline
    why.status()       # tracing dashboard
    why.clear()

Architecture
------------
A single ``ProvenanceGraph`` is created here and injected into the
tracer *before* tracing is enabled.  This guarantees every component
shares one graph instance.
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from typing import Any, Callable, Generator

from .graph import ProvenanceGraph, ProvenanceResult, current_seq
from .renderer import render, render_diff, render_status, render_timeline
from .tracer import disable as _tracer_disable
from .tracer import enable as _tracer_enable
from .tracer import is_enabled as _tracer_is_enabled
from .tracer import set_graph as _tracer_set_graph

# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------

try:
    from importlib.metadata import version as _meta_version
    __version__ = _meta_version("whytrace")
except Exception:
    __version__ = "0.3.0"

__all__ = [
    "did",
    "did_if",
    "explain",
    "explain_json",
    "watch",
    "clear",
    "enable",
    "disable",
    "trace",
    "diff",
    "last",
    "status",
    "checkpoint",
]

# ---------------------------------------------------------------------------
# 1. Create the single shared graph instance
# ---------------------------------------------------------------------------

_graph = ProvenanceGraph()

# ---------------------------------------------------------------------------
# 2. Inject graph into tracer (MUST happen before enable)
# ---------------------------------------------------------------------------

_tracer_set_graph(_graph)

# ---------------------------------------------------------------------------
# 3. Watched names
# ---------------------------------------------------------------------------

_watched_names: set[str] = set()
_watch_conditions: dict[str, Callable[[Any], bool]] = {}

# ---------------------------------------------------------------------------
# 4. Auto-enable tracing (unless WHY_DISABLE is set)
# ---------------------------------------------------------------------------

_WHY_DISABLED = os.environ.get("WHY_DISABLE", "").lower() in (
    "1", "true", "yes",
)

if not _WHY_DISABLED:
    _tracer_enable()


# ═══════════════════════════════════════════════════════════════════════════
# Public API
# ═══════════════════════════════════════════════════════════════════════════


def did(obj: Any, *, since: int | None = None, depth: int = 1) -> None:
    """Print the provenance (causal history) for *obj*.

    Looks up the caller's frame to find the variable name that
    references *obj*, then queries the graph and renders the full
    causal chain.

    Parameters
    ----------
    since:
        Optional checkpoint sequence number.  If given, only events
        with ``seq > since`` are shown.
    depth:
        Frame depth for name resolution.  Default ``1`` (direct caller).
        If you wrap ``did()`` in a helper function, pass ``depth=2``
        so the name lookup searches the *actual* caller's frame.
    """
    caller = sys._getframe(depth)
    result = _explain_impl(obj, caller, since=since)
    render(result.nodes, result.label, result.watched, watch_conditions=_watch_conditions)


def did_if(obj: Any, condition: Callable[[Any], bool], *, since: int | None = None, depth: int = 1) -> None:
    """Print provenance for *obj* only if *condition(obj)* is True.

    Useful for conditional breakpoint-style debugging::

        why.did_if(x, lambda v: v > 100)

    Parameters
    ----------
    condition:
        A callable that receives *obj* and returns True/False.
    since:
        Optional checkpoint seq.  See ``did()``.
    depth:
        Frame depth for name resolution.  See ``did()``.
    """
    try:
        if not condition(obj):
            return
    except Exception:
        return  # Condition evaluation failed — skip silently
    caller = sys._getframe(depth)
    result = _explain_impl(obj, caller, since=since)
    render(result.nodes, result.label, result.watched, watch_conditions=_watch_conditions)


def explain(obj: Any, *, since: int | None = None, depth: int = 1) -> ProvenanceResult:
    """Return structured provenance data for *obj*.

    Unlike ``did()``, this does not print anything — it returns a
    ``ProvenanceResult`` that you can inspect programmatically::

        result = why.explain(x)
        print(result.label)       # variable name
        print(len(result))        # number of events
        for node in result:       # iterate chronologically
            print(node.var_name, node.repr_value)

    Parameters
    ----------
    since:
        Optional checkpoint seq.  See ``did()``.
    depth:
        Frame depth for name resolution.  See ``did()``.
    """
    caller = sys._getframe(depth)
    return _explain_impl(obj, caller, since=since)


def explain_json(obj: Any, *, since: int | None = None, depth: int = 1) -> str:
    """Return provenance data for *obj* as a JSON string.

    Useful for integrations, logging, and export::

        data = why.explain_json(x)
        print(data)  # valid JSON
    """
    caller = sys._getframe(depth)
    result = _explain_impl(obj, caller, since=since)
    return json.dumps(result.to_json(), indent=2, default=str)


def watch(name: str, *, when: Callable[[Any], bool] | None = None) -> None:
    """Mark *name* as a watched variable.

    Watched names are highlighted (★) in provenance output.
    This does **not** filter — all events are still recorded.

    Parameters
    ----------
    when:
        Optional callback.  If provided, the ★ marker only appears
        when ``when(value)`` returns True for the recorded repr.
        Without this, all events for *name* are highlighted.
    """
    _watched_names.add(name)
    if when is not None:
        _watch_conditions[name] = when


def clear() -> None:
    """Clear all recorded provenance data and watched names."""
    _graph.clear()
    _watched_names.clear()
    _watch_conditions.clear()


def enable() -> None:
    """Activate tracing.

    Called automatically on ``import whytrace`` unless ``WHY_DISABLE=1``
    is set.  Use this to re-enable after ``disable()`` or when using
    the ``WHY_DISABLE`` env var with manual control.

    Safe to call multiple times — duplicate calls are no-ops.
    """
    _tracer_enable()


def disable() -> None:
    """Deactivate tracing.

    Restores any trace function that was active before ``whytrace`` was
    imported, so debuggers and coverage tools keep working.
    """
    _tracer_disable()


@contextmanager
def trace() -> Generator[None, None, None]:
    """Context manager for scoped tracing.

    Useful when auto-tracing is disabled (``WHY_DISABLE=1``) or when
    you want to limit tracing to a specific block::

        import os; os.environ["WHY_DISABLE"] = "1"
        import whytrace as why

        with why.trace():
            x = compute_something()

        why.did(x)

    Also works as an async context manager (basic support)::

        async with why.trace():
            result = await some_coroutine()
    """
    _tracer_enable()
    try:
        yield
    finally:
        _tracer_disable()


def diff(a: Any, b: Any) -> None:
    """Print a side-by-side provenance comparison of two values.

    Shows the causal chain for each value and highlights shared
    object IDs::

        why.diff(x, y)
    """
    was_enabled = _tracer_is_enabled()
    if was_enabled:
        _tracer_disable()
    try:
        frame = sys._getframe(1)
        name_a = _find_name_in_frame(a, frame)
        name_b = _find_name_in_frame(b, frame)

        result_a = _build_result(a, name_a)
        result_b = _build_result(b, name_b)

        render_diff(result_a, result_b)
    finally:
        if was_enabled:
            _tracer_enable()


def last(n: int = 10) -> None:
    """Print the *n* most recent recorded events as a timeline.

    Useful for getting a quick overview of what just happened::

        why.last()       # last 10 events
        why.last(25)     # last 25 events
    """
    was_enabled = _tracer_is_enabled()
    if was_enabled:
        _tracer_disable()
    try:
        nodes = _graph.last_n(n)
        render_timeline(nodes)
    finally:
        if was_enabled:
            _tracer_enable()


def status() -> None:
    """Print the current tracing status and statistics.

    Shows whether tracing is active, buffer usage, and watched names.
    """
    render_status(
        enabled=_tracer_is_enabled(),
        graph_size=_graph.size,
        watched_names=frozenset(_watched_names),
        max_nodes=_graph._max_nodes,
    )


def checkpoint() -> int:
    """Return a sequence number marking the current point in time.

    Use with the ``since=`` parameter to filter provenance::

        cp = why.checkpoint()
        # ... do work ...
        why.did(x, since=cp)       # only events after checkpoint
        result = why.explain(x, since=cp)
    """
    return current_seq()


# ═══════════════════════════════════════════════════════════════════════════
# Internal helpers
# ═══════════════════════════════════════════════════════════════════════════

# Maximum depth for causal chain traversal — prevents infinite loops
# if graph corruption or id() reuse creates cycles.
_MAX_CHAIN_DEPTH = 1000


def _explain_impl(
    obj: Any,
    caller_frame: object,
    *,
    since: int | None = None,
) -> ProvenanceResult:
    """Shared implementation for ``did()`` and ``explain()``."""
    was_enabled = _tracer_is_enabled()
    if was_enabled:
        _tracer_disable()
    try:
        label = _find_name_in_frame(obj, caller_frame)
        history = _build_causal_chain(id(obj))

        # Supplement with name-based matches
        if label:
            name_nodes = _graph.lookup_by_name(label)
            seen_keys = {(n.var_name, n.object_id, n.seq) for n in history}
            for n in name_nodes:
                key = (n.var_name, n.object_id, n.seq)
                if key not in seen_keys:
                    history.append(n)
                    seen_keys.add(key)

        # Fallback: pure name lookup
        if not history and label:
            history = _graph.lookup_by_name(label)

        # Apply checkpoint filter
        if since is not None:
            history = [n for n in history if n.seq > since]

        return ProvenanceResult(
            label=label or "<unknown>",
            nodes=history,
            watched=frozenset(_watched_names),
        )
    finally:
        if was_enabled:
            _tracer_enable()


def _find_name_in_frame(obj: Any, frame: object) -> str | None:
    """Find the variable name for *obj* in a specific *frame*.

    When multiple names share the same ``id()``, consults the
    provenance graph to prefer the most recently assigned name.
    """
    target_id = id(obj)
    candidates: list[str] = []

    for name, val in frame.f_locals.items():  # type: ignore[attr-defined]
        if val is obj:
            candidates.append(name)

    if len(candidates) == 1:
        return candidates[0]

    if len(candidates) > 1:
        # Disambiguate using the provenance graph — prefer the name
        # that was most recently recorded.
        best = candidates[0]
        best_seq = -1
        for name in candidates:
            nodes = _graph.lookup_by_name(name)
            if nodes:
                last_seq = nodes[-1].seq
                if last_seq > best_seq:
                    best_seq = last_seq
                    best = name
        return best

    # Fall back to globals
    for name, val in frame.f_globals.items():  # type: ignore[attr-defined]
        if val is obj:
            return name

    return None


def _build_causal_chain(object_id: int) -> list:
    """Follow ``prev_object_id`` links to build the full causal chain.

    Starts with all nodes matching *object_id*, then recursively
    follows ``prev_object_id`` references backward to find earlier
    events in the lineage.  Deduplicates by a value-based key
    ``(var_name, object_id, seq)`` rather than Python ``id()``.

    **id() reuse mitigation**: Only follows ``prev_object_id`` links
    when the target node's ``seq`` is strictly lower than the referring
    node's ``seq``.  This prevents ghost lineages from recycled memory
    addresses.

    **Max depth**: Limits traversal to ``_MAX_CHAIN_DEPTH`` to prevent
    infinite loops from possible graph corruption.
    """
    from .graph import ProvenanceNode

    collected: list[ProvenanceNode] = []
    seen_keys: set[tuple[str, int, int]] = set()
    # Queue entries: (object_id, max_seq_allowed)
    # max_seq_allowed is the seq of the node that referenced this id.
    queue: list[tuple[int, int]] = [(object_id, sys.maxsize)]
    visited_obj_ids: set[int] = set()
    depth = 0

    while queue and depth < _MAX_CHAIN_DEPTH:
        oid, max_seq = queue.pop()
        if oid in visited_obj_ids:
            continue
        visited_obj_ids.add(oid)
        depth += 1

        nodes = _graph.lookup_by_id(oid)
        for node in nodes:
            # id() reuse mitigation: only accept nodes with seq < max_seq
            if node.seq >= max_seq:
                continue

            key = (node.var_name, node.object_id, node.seq)
            if key not in seen_keys:
                seen_keys.add(key)
                collected.append(node)
                if node.prev_object_id is not None:
                    queue.append((node.prev_object_id, node.seq))

    return collected


def _build_result(obj: Any, label: str | None) -> ProvenanceResult:
    """Build a ``ProvenanceResult`` for *obj* with the given *label*."""
    history = _build_causal_chain(id(obj))

    if label:
        name_nodes = _graph.lookup_by_name(label)
        seen_keys = {(n.var_name, n.object_id, n.seq) for n in history}
        for n in name_nodes:
            key = (n.var_name, n.object_id, n.seq)
            if key not in seen_keys:
                history.append(n)
                seen_keys.add(key)

    if not history and label:
        history = _graph.lookup_by_name(label)

    return ProvenanceResult(
        label=label or "<unknown>",
        nodes=history,
        watched=frozenset(_watched_names),
    )
