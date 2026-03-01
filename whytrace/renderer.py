"""
why.renderer — Rich terminal renderer for provenance data.

Supports ANSI colors with automatic terminal detection.  Respects
the ``NO_COLOR`` convention (https://no-color.org/) and the
``WHY_COLOR`` override.

Provides four render modes:
  - ``render()``           — full provenance chain
  - ``render_timeline()``  — compact recent-events view
  - ``render_diff()``      — side-by-side comparison
  - ``render_status()``    — tracing status dashboard
"""

from __future__ import annotations

import linecache
import os
import re
import sys
from typing import Callable, Sequence

from .graph import ProvenanceNode, ProvenanceResult

# ---------------------------------------------------------------------------
# Color support
# ---------------------------------------------------------------------------


def _supports_color() -> bool:
    """Detect whether stdout supports ANSI escape codes."""
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("WHY_COLOR", "").lower() in ("1", "true", "yes"):
        return True
    if not hasattr(sys.stdout, "isatty") or not sys.stdout.isatty():
        return False
    if sys.platform == "win32":
        # Windows Terminal, VS Code, and modern cmd all set these
        return bool(
            os.environ.get("WT_SESSION")
            or os.environ.get("TERM_PROGRAM")
            or os.environ.get("ANSICON")
        )
    return True


class _Style:
    """Thin wrapper around ANSI escape codes."""

    __slots__ = ("_on",)

    def __init__(self, enabled: bool = True) -> None:
        self._on = enabled

    def _esc(self, code: str) -> str:
        return f"\033[{code}m" if self._on else ""

    @property
    def reset(self) -> str: return self._esc("0")
    @property
    def bold(self) -> str: return self._esc("1")
    @property
    def dim(self) -> str: return self._esc("2")
    @property
    def red(self) -> str: return self._esc("31")
    @property
    def green(self) -> str: return self._esc("32")
    @property
    def yellow(self) -> str: return self._esc("33")
    @property
    def blue(self) -> str: return self._esc("34")
    @property
    def magenta(self) -> str: return self._esc("35")
    @property
    def cyan(self) -> str: return self._esc("36")


def _visible_len(text: str) -> int:
    """Length of *text* ignoring ANSI escape sequences."""
    return len(re.sub(r"\033\[[0-9;]*m", "", text))


def _get_source_line(filename: str, lineno: int) -> str | None:
    """Return the source line at *filename:lineno*, stripped.

    Uses ``linecache`` so files are only read once.  Returns ``None``
    for built-in/frozen modules or if the line can't be found.
    """
    if filename.startswith("<"):
        return None
    try:
        line = linecache.getline(filename, lineno)
        return line.strip() if line else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Public renderers
# ---------------------------------------------------------------------------

_W = 60  # visual width


def render(
    history: Sequence[ProvenanceNode],
    label: str,
    watched_names: frozenset[str] | set[str] = frozenset(),
    *,
    watch_conditions: dict[str, Callable] | None = None,
    file: object | None = None,
) -> None:
    """Print the causal chain for *label*.

    Parameters
    ----------
    history:
        Provenance nodes (any order — will be sorted by ``seq``).
    label:
        Human-readable label for the query.
    watched_names:
        Names highlighted with a ★ marker (in-place, NOT reordered).
    watch_conditions:
        Optional dict mapping watched names to condition callbacks.
        When present, ★ only appears if ``condition(repr_value)``
        returns True.
    file:
        Output stream (default ``sys.stdout``).
    """
    out = file or sys.stdout
    s = _Style(_supports_color() if file is None else False)
    p = lambda *a, **kw: print(*a, **kw, file=out)  # noqa: E731
    conditions = watch_conditions or {}

    if not history:
        p(f"\n  {s.dim}[why]{s.reset} No provenance recorded for "
          f"{s.yellow}'{label}'{s.reset}.\n")
        return

    # Sort chronologically — watched names stay in correct position
    sorted_nodes = sorted(history, key=lambda n: n.seq)

    # ── Header ─────────────────────────────────────────────
    p()
    p(f"  {s.dim}{'═' * _W}{s.reset}")
    p(f"  {s.bold}{s.cyan}🔍 why{s.reset}{s.dim}:{s.reset} "
      f"Provenance for {s.bold}{s.yellow}'{label}'{s.reset}")
    p(f"  {s.dim}{'─' * _W}{s.reset}")

    # ── Events ─────────────────────────────────────────────
    for i, node in enumerate(sorted_nodes, 1):
        # Evaluate watch condition: ★ only if name is watched AND
        # condition passes (or no condition is set)
        is_w = node.var_name in watched_names
        if is_w and node.var_name in conditions:
            try:
                is_w = bool(conditions[node.var_name](node.repr_value))
            except Exception:
                is_w = False  # condition failed — don't highlight
        marker = f"{s.magenta}{s.bold}★{s.reset}" if is_w else f"{s.cyan}→{s.reset}"
        ns = f"{s.magenta}{s.bold}" if is_w else f"{s.green}{s.bold}"

        p(f"  {s.dim}{i:>3}{s.reset} {marker} "
          f"{ns}{node.var_name}{s.reset} = "
          f"{s.yellow}{node.repr_value}{s.reset}")

        short_file = os.path.basename(node.file)
        p(f"       {s.dim}at {short_file}:{node.line} in {node.func}(){s.reset}")

        # Source line preview
        src = _get_source_line(node.file, node.line)
        if src:
            p(f"       {s.dim}│ {s.reset}{s.cyan}{src}{s.reset}")

        if node.prev_object_id is not None:
            p(f"       {s.dim}(rebound — prev id: {node.prev_object_id}){s.reset}")

        if i < len(sorted_nodes):
            p(f"  {s.dim}    {'·' * 40}{s.reset}")

    # ── Footer ─────────────────────────────────────────────
    p(f"  {s.dim}{'─' * _W}{s.reset}")
    names_involved = sorted({n.var_name for n in sorted_nodes})
    p(f"  {s.bold}{len(sorted_nodes)}{s.reset} event(s) across: "
      f"{s.green}{', '.join(names_involved)}{s.reset}")

    if watched_names:
        active = watched_names & {n.var_name for n in sorted_nodes}
        if active:
            p(f"  {s.magenta}★ watched: {', '.join(sorted(active))}{s.reset}")

    p(f"  {s.dim}{'═' * _W}{s.reset}")
    p()


def render_timeline(
    nodes: Sequence[ProvenanceNode],
    *,
    file: object | None = None,
) -> None:
    """Compact timeline of recent events (for ``why.last()``)."""
    out = file or sys.stdout
    s = _Style(_supports_color() if file is None else False)
    p = lambda *a, **kw: print(*a, **kw, file=out)  # noqa: E731

    if not nodes:
        p(f"\n  {s.dim}[why]{s.reset} No events recorded.\n")
        return

    p()
    p(f"  {s.bold}{s.cyan}🕐 why{s.reset}{s.dim}:{s.reset} "
      f"Last {s.bold}{len(nodes)}{s.reset} events")
    p(f"  {s.dim}{'─' * _W}{s.reset}")

    for node in nodes:
        short_file = os.path.basename(node.file)
        seq = f"{s.dim}#{node.seq:<6}{s.reset}"
        name = f"{s.green}{s.bold}{node.var_name}{s.reset}"
        val = f"{s.yellow}{node.repr_value}{s.reset}"
        loc = f"{s.dim}{short_file}:{node.line}{s.reset}"
        p(f"  {seq} {name} = {val}  {loc}")

        # Source line preview (compact, single line)
        src = _get_source_line(node.file, node.line)
        if src:
            p(f"         {s.dim}│ {s.cyan}{src}{s.reset}")

    p(f"  {s.dim}{'─' * _W}{s.reset}")
    p()


def render_diff(
    result_a: ProvenanceResult,
    result_b: ProvenanceResult,
    *,
    file: object | None = None,
) -> None:
    """Side-by-side provenance comparison (for ``why.diff()``)."""
    out = file or sys.stdout
    s = _Style(_supports_color() if file is None else False)
    p = lambda *a, **kw: print(*a, **kw, file=out)  # noqa: E731

    p()
    p(f"  {s.bold}{s.cyan}🔀 why.diff{s.reset}{s.dim}:{s.reset} "
      f"{s.yellow}'{result_a.label}'{s.reset} vs "
      f"{s.yellow}'{result_b.label}'{s.reset}")
    p(f"  {s.dim}{'═' * _W}{s.reset}")

    nodes_a = result_a.timeline if result_a else []
    nodes_b = result_b.timeline if result_b else []

    if not nodes_a and not nodes_b:
        p(f"  {s.dim}No provenance for either value.{s.reset}")
    else:
        # Left side
        p(f"\n  {s.bold}{s.green}◀ '{result_a.label}'{s.reset} "
          f"({len(nodes_a)} events)")
        for i, node in enumerate(nodes_a, 1):
            short = os.path.basename(node.file)
            p(f"    {s.dim}{i}.{s.reset} {s.green}{node.var_name}{s.reset} = "
              f"{s.yellow}{node.repr_value}{s.reset}  "
              f"{s.dim}{short}:{node.line}{s.reset}")

        # Right side
        p(f"\n  {s.bold}{s.blue}▶ '{result_b.label}'{s.reset} "
          f"({len(nodes_b)} events)")
        for i, node in enumerate(nodes_b, 1):
            short = os.path.basename(node.file)
            p(f"    {s.dim}{i}.{s.reset} {s.blue}{node.var_name}{s.reset} = "
              f"{s.yellow}{node.repr_value}{s.reset}  "
              f"{s.dim}{short}:{node.line}{s.reset}")

        # Common objects
        ids_a = {n.object_id for n in nodes_a}
        ids_b = {n.object_id for n in nodes_b}
        common = ids_a & ids_b
        if common:
            p(f"\n  {s.dim}Shared object IDs: {len(common)}{s.reset}")

    p(f"  {s.dim}{'═' * _W}{s.reset}")
    p()


def render_status(
    enabled: bool,
    graph_size: int,
    watched_names: frozenset[str] | set[str],
    max_nodes: int,
    *,
    file: object | None = None,
) -> None:
    """Tracing status dashboard (for ``why.status()``)."""
    out = file or sys.stdout
    s = _Style(_supports_color() if file is None else False)
    p = lambda *a, **kw: print(*a, **kw, file=out)  # noqa: E731

    indicator = f"{s.green}●{s.reset}" if enabled else f"{s.red}○{s.reset}"
    state = f"{s.green}active{s.reset}" if enabled else f"{s.red}inactive{s.reset}"

    pct = (graph_size / max_nodes * 100) if max_nodes > 0 else 0
    bar_w = 20
    filled = int(pct / 100 * bar_w)
    bar = "█" * filled + "░" * (bar_w - filled)
    color = s.green if pct < 70 else (s.yellow if pct < 90 else s.red)

    p()
    p(f"  {s.bold}{s.cyan}📊 why.status{s.reset}")
    p(f"  {s.dim}{'─' * 40}{s.reset}")
    p(f"  {indicator} Tracing: {state}")
    p(f"  {s.dim}•{s.reset} Events: {s.bold}{graph_size}{s.reset} / {max_nodes}")
    p(f"  {s.dim}•{s.reset} Buffer: {color}{bar}{s.reset} {pct:.0f}%")

    if watched_names:
        p(f"  {s.magenta}★{s.reset} Watched: "
          f"{s.magenta}{', '.join(sorted(watched_names))}{s.reset}")
    else:
        p(f"  {s.dim}•{s.reset} Watched: {s.dim}(none){s.reset}")

    p(f"  {s.dim}{'─' * 40}{s.reset}")
    p()
