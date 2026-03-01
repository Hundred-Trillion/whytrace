# `whytrace` — Limitations & What We Did About Them

## Fixed in v0.3.0

| # | Limitation | Fix |
|---|---|---|
| 1 | **Wrapped `did()` wrong name** — `sys._getframe(1)` only goes up one frame, so helper wrappers show the wrapper's variable name | Added `depth=` parameter to `did()`, `explain()`, `explain_json()`, `did_if()`. Pass `depth=2` from a wrapper. |
| 2 | **Snapshot memory leak** — Long-lived generators/coroutines accumulate `_snapshots` entries since they never hit a `return` event | Added `MAX_SNAPSHOTS = 5000` cap with periodic cleanup every 500 `call` events. Oldest entries are evicted when the cap is exceeded. |
| 3 | **No conditional watch** — `watch("x")` blindly highlights everything | Added `when=` callback: `why.watch("x", when=lambda v: v > 100)`. |
| 4 | **Plugin captures noise** — dumped last 20 events regardless of relevance to the failure | Plugin now extracts variable names from the assertion traceback and prioritizes those events (marked with ★). |
| 5 | **`id()` reuse false chains** | Chain following validates `seq` ordering — only follows `prev_object_id` when target `seq` is strictly lower. |
| 6 | **Double `enable()` corruption** | Guard: `if _enabled: return` + trace saved inside lock. |
| 7 | **`None` returns dropped** | Removed the `if arg is not None:` guard. |
| 8 | **Exception events missing** | Added `"exception"` event handling, records `<exception:ErrorType>` nodes. |
| 9 | **Recursive tracing** | `should_trace()` excludes the `whytrace` package directory. |
| 10 | **Watched name reordering** | ★ markers applied in-place chronologically. No reordering. |
| 11 | **`current_seq()` consumed a number** | Replaced with `_last_seq` tracker — no gaps. |
| 12 | **Redundant `_is_why_internal`** | Removed. `should_trace()` already handles exclusion. |

---

## Can't Fix (Fundamental CPython Constraints)

### 1. Mutation is invisible

```python
x = [1, 2, 3]
x.append(4)  # id(x) hasn't changed — why sees nothing
```

**Why it can't be fixed:** `sys.settrace` only observes *rebinding* (`x = ...`), not in-place mutation. Detecting `.append()`, `.__setitem__()`, `.__setattr__()` would require wrapping every object in a proxy, which:
- Changes object identity (`x is original` → `False`)
- Breaks `isinstance`, `type()`, C-extension interop
- Has catastrophic performance implications
- Would need to be applied recursively to every object in every frame

There is no practical way to detect mutation transparently in CPython without modifying the interpreter itself or using `ctypes` memory watchpoints (fragile, platform-specific, and still not general).

### 2. `frame.f_locals` is a copy

```python
def closure():
    x = 1
    def inner():
        nonlocal x
        x = 2  # may not be visible via frame.f_locals
    inner()
```

**Why it can't be fixed:** CPython copies local variables into a fresh dict each time `frame.f_locals` is accessed. For closures and optimized frames (which use a C-level array, not a dict), the copy can be stale. Python 3.13 introduces `FrameLocalsProxy` which improves this, but we can't rely on it for 3.10–3.12 compatibility.

### 3. `id()` address recycling

```python
for _ in range(1000000):
    temp = SomeObject()  # id recycled after GC
```

**Why it can't be fully fixed:** CPython's allocator reuses memory addresses. We mitigate this with seq-ordering validation (only follow `prev_object_id` links where target `seq < current seq`), but in extreme high-churn scenarios, a recycled address can still match a stale graph entry if both happen within the 10k event buffer window. A `WeakValueDictionary` can't help because provenance tracks `id()` values, not object references — the whole point is to query *after* the object may have been rebound.

### 4. `sys.settrace` performance overhead

**Why it can't be fixed:** Every Python bytecode line triggers a C-level callback. The interpreter checks `frame.f_trace` on every line execution. There is no way to make this selective at the C level — you either trace all lines or none. This results in 2×–10× slowdown. `sys.monitoring` (Python 3.12+) offers per-event subscriptions but has a completely different API and doesn't provide `line`-level local variable diffing.

### 5. Module-level code not traced

```python
import whytrace as why  # installs sys.settrace here
x = 42           # this line is in the <module> frame, entered BEFORE settrace
why.did(x)       # no provenance for x
```

**Why it can't be fixed:** `sys.settrace` only fires for frames entered *after* the trace function is installed. The top-level `<module>` frame started before `import whytrace` executed. There is no way to retroactively attach a trace callback to an already-running frame in CPython.

---

## Can't Fix (Architectural / Design Trade-offs)

### 6. Existing threads not traced

Threads that were already running when `import whytrace` executes don't get `threading.settrace`. Only threads created *after* import are covered. Fixing this would require iterating `threading.enumerate()` and patching each thread's trace function, which is unsafe — you'd need to inject into another thread's execution context, which CPython doesn't expose.

### 7. Async/await gaps

Coroutines share frames and are multiplexed by the event loop. `sys.settrace` sees the frame events but can't distinguish which `asyncio.Task` is active. When the event loop switches between `await` points, provenance from different tasks gets interleaved. Fixing this properly would require hooking into `asyncio`'s task scheduler (`task_factory`, `contextvars`), which is a significant extension beyond `sys.settrace`.

### 8. Import-time side effect

`import whytrace` immediately enables tracing. This is by design — zero-setup is the whole point. But it means any code importing `whytrace` for type checking or as an optional dependency activates tracing. The `WHY_DISABLE=1` environment variable mitigates this, but the default is opt-out. Changing to opt-in would break the "just import and use" UX that makes `whytrace` useful.

### 9. Bounded storage (10k events)

Older events are silently evicted. In a long-running program, early assignments disappear. Increasing the buffer is trivial (`ProvenanceGraph(max_nodes=100000)`) but increases memory usage linearly. There's no compression scheme that preserves the ability to follow `prev_object_id` chains backward. The `checkpoint()` + `since=` API is the recommended solution: narrow the window to what you care about.

### 10. Single-process only

Each process has its own `ProvenanceGraph`. Multi-process provenance (via `multiprocessing`, `subprocess`, etc.) would need IPC to merge graphs across process boundaries. This is a fundamentally different architecture — it'd need shared memory or a central provenance server, which is overkill for a debugging tool.

### 11. `repr()` truncation

Values are capped at 200 characters. Large dicts, DataFrames, and nested structures get cut off. Storing full object state would require deep-copying every assignment (extremely expensive and memory-intensive). The current approach — store a `repr` snapshot — is the right trade-off for a debugging tool. Users who need full object state should use a dedicated profiler or data versioning tool.

### 12. No graph visualization

Text output gets hard to read for chains with 50+ events. Building a proper graph visualization (Graphviz, D3, HTML report) is valuable but orthogonal to the core library. `explain_json()` provides the raw data for anyone who wants to build a visualization layer on top.
