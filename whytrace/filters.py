"""
why.filters — Frame filtering for the tracer.

Determines which frames should be traced and which should be skipped.
Excludes standard library, site-packages, frozen modules, virtual
environments, and the ``why`` package itself to avoid noise and
infinite recursion.
"""

from __future__ import annotations

import os
import sysconfig

# ---------------------------------------------------------------------------
# Build exclusion prefixes once at import time
# ---------------------------------------------------------------------------

_EXCLUSION_PREFIXES: tuple[str, ...] = ()


def _build_exclusion_prefixes() -> tuple[str, ...]:
    """Compute path prefixes that identify non-user code."""
    prefixes: list[str] = []

    # Standard library paths
    paths = sysconfig.get_paths()
    for key in ("stdlib", "platstdlib", "purelib", "platlib"):
        val = paths.get(key)
        if val:
            prefixes.append(os.path.normcase(os.path.abspath(val)))

    # The why package itself — never trace our own code
    _this_dir = os.path.normcase(os.path.abspath(os.path.dirname(__file__)))
    prefixes.append(_this_dir)

    # Common virtual-environment / tool directories
    for env_var in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        env_path = os.environ.get(env_var)
        if env_path:
            prefixes.append(os.path.normcase(os.path.abspath(env_path)))

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for p in prefixes:
        if p not in seen:
            seen.add(p)
            unique.append(p)

    return tuple(unique)


_EXCLUSION_PREFIXES = _build_exclusion_prefixes()

# Substrings that indicate non-user code (checked after normcase)
_EXCLUSION_SUBSTRINGS: tuple[str, ...] = tuple(
    os.path.normcase(s)
    for s in (
        os.sep + ".tox" + os.sep,
        os.sep + ".nox" + os.sep,
        os.sep + "site-packages" + os.sep,
    )
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def should_trace(filename: str | None) -> bool:
    """Return True if *filename* belongs to user code that should be traced.

    Returns False for:
    - None / empty filenames
    - Frozen modules (``<frozen …>``)
    - Built-in modules (``<…>``)
    - Standard library
    - Site-packages / virtual environments
    - ``.tox`` / ``.nox`` directories
    - The ``why`` package itself
    """
    if not filename:
        return False

    # Frozen / built-in modules
    if filename.startswith("<"):
        return False

    normed = os.path.normcase(os.path.abspath(filename))

    for prefix in _EXCLUSION_PREFIXES:
        if normed.startswith(prefix):
            return False

    for sub in _EXCLUSION_SUBSTRINGS:
        if sub in normed:
            return False

    return True
