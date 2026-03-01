"""
why.graph — Bounded provenance graph with thread-safe indexed storage.

Stores ``ProvenanceNode`` records and maintains two lookup indexes:
  - by ``object_id``  (primary — Python ``id()`` of the value)
  - by ``var_name``    (secondary — human-readable name)

Storage is bounded to ``MAX_NODES``.  When the limit is reached the
oldest node is evicted and its index entries are cleaned up.

Each node receives a globally unique, monotonically increasing sequence
number (``seq``) so events can be ordered reliably even when
``time.monotonic`` resolution is insufficient.
"""

from __future__ import annotations

import itertools
import os
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_NODES: int = 10_000

# Global sequence counter — ``next()`` on a ``count`` object is atomic
# under CPython's GIL, so no extra lock is needed.
_seq_counter: itertools.count[int] = itertools.count(1)

# Tracks the most recently assigned seq number.  Updated in
# ProvenanceGraph._append() so checkpoint() can read it without
# consuming a number from the counter.
_last_seq: int = 0


def current_seq() -> int:
    """Return the most recent sequence number assigned to any node.

    Used by ``checkpoint()`` to mark a point in time.  Does **not**
    consume a sequence number — so calling it repeatedly is safe and
    will not create gaps in the sequence.
    """
    return _last_seq


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProvenanceNode:
    """A single recorded assignment / rebinding event."""

    var_name: str
    object_id: int
    repr_value: str
    file: str
    line: int
    func: str
    timestamp: float = field(default_factory=time.monotonic)
    prev_object_id: Optional[int] = None
    seq: int = field(default_factory=lambda: next(_seq_counter))
    thread_id: int = field(default_factory=threading.get_ident)
    pid: int = field(default_factory=os.getpid)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dict representation."""
        return {
            "var_name": self.var_name,
            "object_id": self.object_id,
            "repr_value": self.repr_value,
            "file": self.file,
            "line": self.line,
            "func": self.func,
            "timestamp": self.timestamp,
            "prev_object_id": self.prev_object_id,
            "seq": self.seq,
            "thread_id": self.thread_id,
            "pid": self.pid,
        }


@dataclass
class ProvenanceResult:
    """Structured result returned by ``why.explain()``."""

    label: str
    nodes: list[ProvenanceNode]
    watched: frozenset[str] = field(default_factory=frozenset)

    # -- derived views ------------------------------------------------------

    @property
    def timeline(self) -> list[ProvenanceNode]:
        """Nodes sorted by sequence number (chronological)."""
        return sorted(self.nodes, key=lambda n: n.seq)

    @property
    def variables(self) -> set[str]:
        """Set of all variable names involved."""
        return {n.var_name for n in self.nodes}

    @property
    def first(self) -> ProvenanceNode | None:
        t = self.timeline
        return t[0] if t else None

    @property
    def last(self) -> ProvenanceNode | None:
        t = self.timeline
        return t[-1] if t else None

    # -- dunder helpers -----------------------------------------------------

    def __len__(self) -> int:
        return len(self.nodes)

    def __bool__(self) -> bool:
        return bool(self.nodes)

    def __iter__(self) -> Iterator[ProvenanceNode]:
        return iter(self.timeline)

    def __repr__(self) -> str:
        return f"ProvenanceResult('{self.label}', {len(self.nodes)} events)"

    def to_json(self) -> dict[str, Any]:
        """Return a JSON-serializable dict of the full result."""
        return {
            "label": self.label,
            "watched": sorted(self.watched),
            "events": [n.to_dict() for n in self.timeline],
        }


# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------


class ProvenanceGraph:
    """Thread-safe bounded provenance store.

    Maintains a deque of nodes and two dict-of-list indexes.  When the
    deque is full the oldest node is popped and removed from the indexes
    before appending the new one.
    """

    def __init__(self, max_nodes: int = MAX_NODES) -> None:
        self._max_nodes = max_nodes
        self._lock = threading.Lock()
        self._nodes: deque[ProvenanceNode] = deque()
        self._by_object_id: dict[int, list[ProvenanceNode]] = {}
        self._by_name: dict[str, list[ProvenanceNode]] = {}

    # -- mutations ----------------------------------------------------------

    def record(self, node: ProvenanceNode) -> None:
        """Append *node*, evicting the oldest if at capacity."""
        with self._lock:
            self._evict_if_full()
            self._append(node)

    def record_batch(self, nodes: list[ProvenanceNode]) -> None:
        """Append multiple nodes with a single lock acquisition."""
        with self._lock:
            for node in nodes:
                self._evict_if_full()
                self._append(node)

    def clear(self) -> None:
        """Remove all nodes and indexes."""
        with self._lock:
            self._nodes.clear()
            self._by_object_id.clear()
            self._by_name.clear()

    # -- queries ------------------------------------------------------------

    def lookup_by_id(self, object_id: int) -> list[ProvenanceNode]:
        """Return all nodes whose ``object_id`` matches (chronological)."""
        with self._lock:
            return list(self._by_object_id.get(object_id, []))

    def lookup_by_name(self, name: str) -> list[ProvenanceNode]:
        """Return all nodes with the given variable *name* (chronological)."""
        with self._lock:
            return list(self._by_name.get(name, []))

    def last_n(self, n: int) -> list[ProvenanceNode]:
        """Return the *n* most recent nodes (efficiently, no full copy)."""
        with self._lock:
            length = len(self._nodes)
            if length <= n:
                return list(self._nodes)
            # Slice from the right without copying the whole deque
            start = length - n
            return [self._nodes[i] for i in range(start, length)]

    def events_since(self, seq: int) -> list[ProvenanceNode]:
        """Return all nodes with ``seq > seq`` (for checkpoint filtering)."""
        with self._lock:
            return [n for n in self._nodes if n.seq > seq]

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._nodes)

    # -- internals ----------------------------------------------------------

    def _evict_if_full(self) -> None:
        """Pop the oldest node and clean indexes (caller holds lock)."""
        if len(self._nodes) >= self._max_nodes:
            evicted = self._nodes.popleft()
            self._remove_from_index(self._by_object_id, evicted.object_id, evicted)
            self._remove_from_index(self._by_name, evicted.var_name, evicted)

    def _append(self, node: ProvenanceNode) -> None:
        """Append node and update indexes (caller holds lock)."""
        global _last_seq
        self._nodes.append(node)
        self._by_object_id.setdefault(node.object_id, []).append(node)
        self._by_name.setdefault(node.var_name, []).append(node)
        _last_seq = node.seq

    @staticmethod
    def _remove_from_index(
        index: dict[int | str, list[ProvenanceNode]],
        key: int | str,
        node: ProvenanceNode,
    ) -> None:
        """Remove *node* from *index[key]* by seq, deleting the key if empty."""
        entries = index.get(key)
        if entries is None:
            return
        # Use seq-based identity instead of == to avoid frozen dataclass
        # equality edge cases.
        target_seq = node.seq
        for i, entry in enumerate(entries):
            if entry.seq == target_seq:
                entries.pop(i)
                break
        if not entries:
            index.pop(key, None)
"""
    Note: `timestamp` already exists on ProvenanceNode (time.monotonic).
    We've added `thread_id` and `pid` for multithread/multiprocess clarity.
"""
