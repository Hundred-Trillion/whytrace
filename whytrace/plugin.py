"""
whytrace.plugin — Pytest plugin for automatic provenance on test failures.

When installed, this plugin automatically captures provenance data during
test execution and dumps causal chains for variables involved in failed
assertions.

Registration
------------
Registered as a ``pytest11`` entry point via ``pyproject.toml``:

    [project.entry-points.pytest11]
    whytrace = "whytrace.plugin"

Or use ``-p whytrace.plugin`` on the command line.

Usage
-----
Simply install ``whytrace`` with pytest (``pip install whytrace[dev]``).
When a test fails, the provenance report appears in the failure output::

    FAILED tests/test_example.py::test_foo
    --- whytrace: provenance for failed assertion ---
    ...
"""

from __future__ import annotations

import re
import sys
from typing import Any

import pytest


def pytest_configure(config: Any) -> None:
    """Register the why marker."""
    config.addinivalue_line(
        "markers", "why: enable provenance tracking for this test"
    )


def _extract_assertion_names(report: Any) -> set[str]:
    """Try to extract variable names from the failed assertion.

    Parses the traceback text for patterns like ``assert x == y`` and
    returns the names found.  Falls back to an empty set if parsing fails.
    """
    names: set[str] = set()
    try:
        longrepr_str = str(report.longrepr)
        # Look for "assert <expression>" lines
        for match in re.finditer(r"\bassert\s+(.+)", longrepr_str):
            expr = match.group(1)
            # Extract Python identifiers from the assert expression,
            # filtering out Python keywords and obvious noise
            _NOISE = frozenset({
                "True", "False", "None", "not", "and", "or", "is", "in",
                "assert", "if", "else", "for", "while", "with",
            })
            for ident in re.findall(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b", expr):
                if ident not in _NOISE:
                    names.add(ident)
    except Exception:
        pass
    return names


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: Any, call: Any) -> Any:
    """Hook into test result reporting.

    On a test failure during the 'call' phase, capture and display
    provenance for the last N events recorded during the test.
    Prioritizes variables that appear in the failed assertion.
    """
    outcome = yield
    report = outcome.get_result()

    if report.when != "call" or not report.failed:
        return

    # Don't auto-import whytrace if it was never used — that would
    # enable tracing mid-suite and surprise people.
    if "whytrace" not in sys.modules:
        return

    try:
        import os
        import whytrace as why

        # Get recent events
        nodes = why._graph.last_n(50)

        if not nodes:
            return

        # Try to extract assertion variable names for smarter filtering
        assertion_names = _extract_assertion_names(report)

        if assertion_names:
            # Prioritize nodes whose var_name matches assertion variables
            relevant = [n for n in nodes if n.var_name in assertion_names]
            other = [n for n in nodes if n.var_name not in assertion_names]
            # Show all relevant + up to 10 other recent events for context
            display_nodes = relevant + other[:10]
        else:
            # No assertion names extracted — show last 20
            display_nodes = list(nodes[-20:])

        if not display_nodes:
            return

        lines = []
        lines.append("")
        if assertion_names:
            lines.append(
                f"─── why: provenance for assertion vars "
                f"({', '.join(sorted(assertion_names))}) ───"
            )
        else:
            lines.append("─── why: provenance captured during test ───")

        for node in display_nodes:
            short_file = os.path.basename(node.file)
            marker = "★" if node.var_name in assertion_names else " "
            lines.append(
                f"  {marker} #{node.seq:<6} {node.var_name} = "
                f"{node.repr_value}  "
                f"{short_file}:{node.line} in {node.func}()"
            )

        lines.append("─" * 48)
        lines.append("")

        # Append to the longrepr section of the report
        if report.longrepr is not None:
            extra = "\n".join(lines)
            if hasattr(report.longrepr, "addsection"):
                report.longrepr.addsection("why provenance", extra)
            else:
                report.longrepr = str(report.longrepr) + "\n" + extra
    except Exception:
        # Plugin must never crash tests
        pass


@pytest.fixture(autouse=False)
def why_trace():
    """Fixture that enables ``whytrace`` tracing for a single test.

    Usage::

        def test_something(why_trace):
            x = compute()
            assert x == expected
            # If this fails, provenance is auto-captured
    """
    import whytrace as why
    why.clear()
    why.enable()
    yield why
    why.disable()
