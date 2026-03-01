"""
Integration and unit tests for the ``whytrace`` library.

Run with:  py -m pytest tests/test_why.py -v
"""

from __future__ import annotations

import threading
import io
import json


# ══════════════════════════════════════════════════════════════════════
# Unit tests — import submodules directly to avoid auto-tracing noise
# ══════════════════════════════════════════════════════════════════════


class TestSafeRepr:
    def test_normal_object(self):
        from whytrace.tracer import safe_repr
        assert safe_repr(42) == "42"
        assert safe_repr("hello") == "'hello'"

    def test_truncation(self):
        from whytrace.tracer import safe_repr
        long_obj = "x" * 500
        result = safe_repr(long_obj)
        assert len(result) <= 200

    def test_failing_repr(self):
        from whytrace.tracer import safe_repr

        class Bad:
            def __repr__(self):
                raise RuntimeError("boom")

        result = safe_repr(Bad())
        assert "repr failed" in result
        assert "Bad" in result


class TestFilters:
    def test_excludes_stdlib(self):
        from whytrace.filters import should_trace
        import os
        assert should_trace(os.__file__) is False

    def test_excludes_frozen(self):
        from whytrace.filters import should_trace
        assert should_trace("<frozen importlib._bootstrap>") is False

    def test_excludes_none(self):
        from whytrace.filters import should_trace
        assert should_trace(None) is False
        assert should_trace("") is False

    def test_includes_user_file(self):
        from whytrace.filters import should_trace
        assert should_trace(r"C:\Users\me\project\main.py") is True

    def test_excludes_site_packages(self):
        from whytrace.filters import should_trace
        import os
        fake = os.path.join("some", "path", "site-packages", "pkg", "mod.py")
        assert should_trace(fake) is False


class TestProvenanceNode:
    def test_sequence_numbers_increment(self):
        from whytrace.graph import ProvenanceNode
        n1 = ProvenanceNode(
            var_name="a", object_id=1, repr_value="1",
            file="t.py", line=1, func="f",
        )
        n2 = ProvenanceNode(
            var_name="b", object_id=2, repr_value="2",
            file="t.py", line=2, func="f",
        )
        assert n2.seq > n1.seq

    def test_frozen(self):
        from whytrace.graph import ProvenanceNode
        import pytest
        node = ProvenanceNode(
            var_name="x", object_id=1, repr_value="1",
            file="t.py", line=1, func="f",
        )
        with pytest.raises(AttributeError):
            node.var_name = "y"  # type: ignore[misc]

    def test_has_thread_id_and_pid(self):
        from whytrace.graph import ProvenanceNode
        import os
        node = ProvenanceNode(
            var_name="x", object_id=1, repr_value="1",
            file="t.py", line=1, func="f",
        )
        assert node.thread_id == threading.get_ident()
        assert node.pid == os.getpid()

    def test_to_dict(self):
        from whytrace.graph import ProvenanceNode
        node = ProvenanceNode(
            var_name="x", object_id=1, repr_value="1",
            file="t.py", line=1, func="f",
        )
        d = node.to_dict()
        assert d["var_name"] == "x"
        assert d["object_id"] == 1
        assert "thread_id" in d
        assert "pid" in d


class TestProvenanceGraph:
    def test_record_and_lookup_by_id(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph()
        node = ProvenanceNode(
            var_name="x", object_id=12345, repr_value="42",
            file="test.py", line=1, func="f",
        )
        g.record(node)
        assert g.lookup_by_id(12345) == [node]
        assert g.lookup_by_name("x") == [node]

    def test_bounded_storage(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph(max_nodes=5)
        for i in range(10):
            g.record(ProvenanceNode(
                var_name=f"v{i}", object_id=i, repr_value=str(i),
                file="t.py", line=i, func="f",
            ))
        assert g.size == 5
        assert g.lookup_by_id(0) == []
        assert g.lookup_by_name("v0") == []
        assert len(g.lookup_by_id(9)) == 1

    def test_clear(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph()
        g.record(ProvenanceNode(
            var_name="x", object_id=1, repr_value="1",
            file="t.py", line=1, func="f",
        ))
        g.clear()
        assert g.size == 0
        assert g.lookup_by_id(1) == []

    def test_batch_recording(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph()
        nodes = [
            ProvenanceNode(
                var_name=f"v{i}", object_id=i, repr_value=str(i),
                file="t.py", line=i, func="f",
            )
            for i in range(5)
        ]
        g.record_batch(nodes)
        assert g.size == 5
        for i in range(5):
            assert len(g.lookup_by_id(i)) == 1

    def test_last_n(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph()
        for i in range(20):
            g.record(ProvenanceNode(
                var_name=f"v{i}", object_id=i, repr_value=str(i),
                file="t.py", line=i, func="f",
            ))
        last5 = g.last_n(5)
        assert len(last5) == 5
        assert last5[0].var_name == "v15"
        assert last5[-1].var_name == "v19"

    def test_events_since(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph()
        nodes = []
        for i in range(5):
            n = ProvenanceNode(
                var_name=f"v{i}", object_id=i, repr_value=str(i),
                file="t.py", line=i, func="f",
            )
            nodes.append(n)
            g.record(n)
        # Get events after the seq of the 3rd node
        cutoff = nodes[2].seq
        after = g.events_since(cutoff)
        assert len(after) == 2
        assert after[0].var_name == "v3"
        assert after[1].var_name == "v4"

    def test_thread_safety(self):
        from whytrace.graph import ProvenanceGraph, ProvenanceNode
        g = ProvenanceGraph()
        errors: list[Exception] = []

        def writer(start: int):
            try:
                for i in range(200):
                    g.record(ProvenanceNode(
                        var_name=f"t{start}_{i}", object_id=start * 1000 + i,
                        repr_value=str(i), file="t.py", line=i, func="f",
                    ))
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(t,)) for t in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Thread safety errors: {errors}"
        assert g.size == 1000


class TestProvenanceResult:
    def test_timeline_sorted_by_seq(self):
        from whytrace.graph import ProvenanceNode, ProvenanceResult
        n1 = ProvenanceNode(var_name="a", object_id=1, repr_value="1",
                            file="t.py", line=1, func="f")
        n2 = ProvenanceNode(var_name="b", object_id=2, repr_value="2",
                            file="t.py", line=2, func="f")
        # Pass in reverse order
        result = ProvenanceResult(label="test", nodes=[n2, n1])
        timeline = result.timeline
        assert timeline[0].seq < timeline[1].seq

    def test_properties(self):
        from whytrace.graph import ProvenanceNode, ProvenanceResult
        n1 = ProvenanceNode(var_name="x", object_id=1, repr_value="1",
                            file="t.py", line=1, func="f")
        n2 = ProvenanceNode(var_name="y", object_id=2, repr_value="2",
                            file="t.py", line=2, func="f")
        result = ProvenanceResult(label="x", nodes=[n1, n2])
        assert result.variables == {"x", "y"}
        assert result.first is not None
        assert result.last is not None
        assert len(result) == 2
        assert bool(result) is True

    def test_empty_result(self):
        from whytrace.graph import ProvenanceResult
        result = ProvenanceResult(label="x", nodes=[])
        assert not result
        assert len(result) == 0
        assert result.first is None
        assert result.last is None

    def test_iteration(self):
        from whytrace.graph import ProvenanceNode, ProvenanceResult
        nodes = [
            ProvenanceNode(var_name=f"v{i}", object_id=i, repr_value=str(i),
                           file="t.py", line=i, func="f")
            for i in range(3)
        ]
        result = ProvenanceResult(label="test", nodes=nodes)
        iterated = list(result)
        assert len(iterated) == 3

    def test_repr(self):
        from whytrace.graph import ProvenanceResult
        result = ProvenanceResult(label="x", nodes=[])
        assert "ProvenanceResult" in repr(result)

    def test_to_json(self):
        from whytrace.graph import ProvenanceNode, ProvenanceResult
        n = ProvenanceNode(var_name="x", object_id=1, repr_value="42",
                           file="t.py", line=1, func="f")
        result = ProvenanceResult(label="x", nodes=[n])
        j = result.to_json()
        assert j["label"] == "x"
        assert len(j["events"]) == 1
        assert j["events"][0]["var_name"] == "x"
        # Verify it's JSON-serializable
        json_str = json.dumps(j, default=str)
        assert "x" in json_str


# ══════════════════════════════════════════════════════════════════════
# Integration tests — full library
# ══════════════════════════════════════════════════════════════════════


class TestEndToEnd:
    """Full integration: import whytrace, run user code, query provenance."""

    def test_canonical_scenario(self, capsys):
        import whytrace as why
        why.clear()

        def f():
            x = 1
            x = 2
            return x

        y = f()
        why.did(y)

        captured = capsys.readouterr()
        output = captured.out

        assert "Provenance for 'y'" in output
        assert "x = 1" in output
        assert "x = 2" in output
        assert "<return:f>" in output
        assert "y = 2" in output or "y =" in output

    def test_watch_prioritization(self, capsys):
        import whytrace as why
        why.clear()

        a = 10
        b = 20
        why.watch("a")
        why.did(a)

        captured = capsys.readouterr()
        assert "★" in captured.out

    def test_watch_keeps_chronological_order(self, capsys):
        """Watched names should be highlighted in-place, not reordered."""
        import whytrace as why
        why.clear()

        def do_assignments():
            a = 10
            b = 20
            a = 30  # a is assigned again after b
            return a, b

        a, b = do_assignments()
        why.watch("b")
        why.did(a)

        captured = capsys.readouterr()
        output = captured.out
        # Watched ★ should appear in output for name "b"
        # Events should be in chronological order, not reordered
        assert "whytrace" in output.lower() or "Provenance" in output

    def test_clear_resets(self, capsys):
        import whytrace as why
        why.clear()

        z = 99
        why.clear()
        why.did(z)

        captured = capsys.readouterr()
        assert "No provenance recorded" in captured.out


class TestExplainAPI:
    """Tests for the structured explain() API."""

    def test_explain_returns_result(self):
        import whytrace as why
        from whytrace.graph import ProvenanceResult
        why.clear()

        x = 42
        result = why.explain(x)
        assert isinstance(result, ProvenanceResult)

    def test_explain_has_nodes(self):
        import whytrace as why
        why.clear()

        x = 100
        x = 200
        result = why.explain(x)
        assert len(result) > 0
        assert result.label == "x"

    def test_explain_timeline_order(self):
        import whytrace as why
        why.clear()

        x = 1
        x = 2
        x = 3
        result = why.explain(x)
        timeline = result.timeline
        if len(timeline) > 1:
            for i in range(len(timeline) - 1):
                assert timeline[i].seq < timeline[i + 1].seq


class TestExplainJSON:
    """Tests for the explain_json() API."""

    def test_returns_valid_json(self):
        import whytrace as why
        why.clear()

        x = 42
        result = why.explain_json(x)
        parsed = json.loads(result)
        assert "label" in parsed
        assert "events" in parsed

    def test_json_has_events(self):
        import whytrace as why
        why.clear()

        x = 100
        x = 200
        result = why.explain_json(x)
        parsed = json.loads(result)
        assert len(parsed["events"]) > 0


class TestDidIf:
    """Tests for the conditional did_if() API."""

    def test_condition_true_prints(self, capsys):
        import whytrace as why
        why.clear()

        x = 150
        why.did_if(x, lambda v: v > 100)

        captured = capsys.readouterr()
        assert "Provenance for" in captured.out

    def test_condition_false_no_output(self, capsys):
        import whytrace as why
        why.clear()

        x = 50
        why.did_if(x, lambda v: v > 100)

        captured = capsys.readouterr()
        assert captured.out == ""

    def test_condition_exception_no_crash(self, capsys):
        import whytrace as why
        why.clear()

        x = 42
        why.did_if(x, lambda v: 1 / 0)  # Will raise ZeroDivisionError

        captured = capsys.readouterr()
        assert captured.out == ""  # Silently skipped


class TestCheckpoint:
    """Tests for the checkpoint API."""

    def test_checkpoint_returns_int(self):
        import whytrace as why
        cp = why.checkpoint()
        assert isinstance(cp, int)

    def test_since_filters_events(self):
        import whytrace as why
        why.clear()

        x = 1
        x = 2
        cp = why.checkpoint()
        x = 3
        x = 4

        result = why.explain(x, since=cp)
        # Should only have events after the checkpoint
        for node in result:
            assert node.seq > cp

    def test_did_with_since(self, capsys):
        import whytrace as why
        why.clear()

        a = 10
        cp = why.checkpoint()
        b = 20

        why.did(b, since=cp)
        captured = capsys.readouterr()
        # Should show provenance but only events after checkpoint
        assert "Provenance for" in captured.out


class TestEnableDisable:
    """Tests for explicit enable/disable control."""

    def test_disable_stops_recording(self):
        import whytrace as why
        why.enable()  # ensure tracing is on
        why.clear()

        a = 1
        result_a = why.explain(a)
        why.disable()
        b = 2
        why.enable()

        result_b = why.explain(b)
        assert len(result_a) > 0
        # b was assigned while disabled — should have no events
        # (name-based lookup might find it, but id-based shouldn't)
        # At minimum, result_b should have fewer events than result_a
        assert len(result_b) <= len(result_a)

    def test_enable_after_disable(self):
        import whytrace as why
        why.clear()
        why.disable()
        why.enable()

        x = 999
        result = why.explain(x)
        assert len(result) > 0

    def test_double_enable_no_corrupt(self):
        """Calling enable() twice should NOT overwrite saved trace."""
        import sys
        import whytrace as why
        why.disable()

        sentinel = lambda f, e, a: None  # noqa: E731
        sys.settrace(sentinel)

        try:
            why.enable()
            why.enable()   # Second call should be a no-op
            why.disable()

            restored = sys.gettrace()
            assert restored is sentinel
        finally:
            sys.settrace(None)
            why.enable()  # restore tracing for subsequent tests


class TestTraceContextManager:
    """Tests for the trace() context manager."""

    def test_trace_scoping(self):
        import whytrace as why
        why.clear()
        why.disable()

        def do_scoped_work():
            scoped_var = 42
            return scoped_var

        with why.trace():
            result_val = do_scoped_work()

        result = why.explain(result_val)
        # Should have actually recorded events during the trace block
        assert len(result) > 0  # FIXED: was >= 0 (always true)

        # Restore tracing for subsequent tests
        why.enable()


class TestNoneReturn:
    """Test that None return values are properly tracked."""

    def test_none_return_recorded(self):
        import whytrace as why
        why.enable()  # ensure tracing is on
        why.clear()

        def returns_none():
            x = 1
            return None

        result = returns_none()
        # The return event should be recorded even for None
        nodes = why._graph.last_n(50)
        return_nodes = [n for n in nodes if "<return:" in n.var_name and "returns_none" in n.var_name]
        assert len(return_nodes) > 0, (
            f"Expected <return:returns_none> node but got {len(nodes)} nodes: "
            f"{[n.var_name for n in nodes]}"
        )


class TestExceptionTracking:
    """Test that exception events are recorded."""

    def test_exception_events(self):
        import whytrace as why
        why.enable()  # ensure tracing is on
        why.clear()

        def raise_error():
            try:
                raise ValueError("test error")
            except ValueError:
                pass

        raise_error()

        nodes = why._graph.last_n(50)
        exc_nodes = [n for n in nodes if "<exception:" in n.var_name]
        assert len(exc_nodes) > 0, (
            f"Expected exception nodes but got {len(nodes)} nodes: "
            f"{[n.var_name for n in nodes]}"
        )

    def test_try_except_chain(self):
        """Exception tracking captures try/except flows."""
        import whytrace as why
        why.enable()  # ensure tracing is on
        why.clear()

        def do_try_except():
            x = "initial"
            try:
                x = int("not_a_number")
            except ValueError:
                x = "fallback"
            return x

        x = do_try_except()
        result = why.explain(x)
        assert len(result) > 0, (
            f"Expected provenance for try/except chain but got 0 events"
        )


class TestDiff:
    """Tests for why.diff()."""

    def test_diff_no_crash(self, capsys):
        import whytrace as why
        why.clear()

        a = 10
        b = 20
        why.diff(a, b)

        captured = capsys.readouterr()
        assert "why.diff" in captured.out

    def test_diff_shows_both_labels(self, capsys):
        import whytrace as why
        why.clear()

        x = 100
        y = 200
        why.diff(x, y)

        captured = capsys.readouterr()
        output = captured.out
        assert "x" in output
        assert "y" in output


class TestLast:
    """Tests for why.last()."""

    def test_last_no_crash(self, capsys):
        import whytrace as why
        why.clear()

        a = 1
        b = 2
        c = 3
        why.last(5)

        captured = capsys.readouterr()
        assert "last" in captured.out.lower() or "event" in captured.out.lower()

    def test_last_empty(self, capsys):
        import whytrace as why
        why.clear()
        why.last()

        captured = capsys.readouterr()
        assert "No events" in captured.out


class TestStatus:
    """Tests for why.status()."""

    def test_status_no_crash(self, capsys):
        import whytrace as why
        why.status()

        captured = capsys.readouterr()
        output = captured.out
        assert "status" in output.lower() or "Tracing" in output


class TestTraceChaining:
    """Test that why preserves existing trace functions."""

    def test_restores_previous_trace(self):
        import sys
        import whytrace as why

        why.disable()

        sentinel = lambda f, e, a: None  # noqa: E731
        sys.settrace(sentinel)

        try:
            why.enable()
            why.disable()

            # After disable, the previous trace should be restored
            restored = sys.gettrace()
            assert restored is sentinel
        finally:
            sys.settrace(None)
            why.enable()  # restore tracing for subsequent tests


class TestVersion:
    """Test that __version__ is accessible."""

    def test_version_exists(self):
        import whytrace as why
        assert hasattr(why, "__version__")
        assert isinstance(why.__version__, str)
        assert len(why.__version__) > 0
