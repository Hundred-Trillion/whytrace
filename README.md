<p align="center">
  <h1 align="center">whytrace</h1>
  <p align="center">
    <strong>Why does this variable have this value?</strong>
  </p>
  <p align="center">
    <a href="https://www.python.org/downloads/"><img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue?logo=python&logoColor=white"></a>
    <a href="https://opensource.org/licenses/MIT"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green.svg"></a>
    <a href="https://github.com/Hundred-Trillion/whytrace"><img alt="GitHub" src="https://img.shields.io/badge/github-Hundred--Trillion%2Fwhytrace-black?logo=github"></a>
  </p>
</p>

---

`whytrace` is a zero-setup Python debugging tool. When you're staring at a variable wondering *"how did it end up with this value?"*, just call `why.did(x)` and get the full history — every assignment, every return, every rebinding — without a single print statement.

> **⚠️ Dev tool only.** Adds 2×–10× overhead via `sys.settrace`. Not for production.

## Table of Contents

- [Install](#install)
- [Quick Start](#quick-start)
- [Important: Wrap Code in Functions](#-important-wrap-code-in-functions)
- [API Guide](#api-guide)
- [Pytest Plugin](#pytest-plugin)
- [What It Catches vs What It Can't](#what-it-catches-vs-what-it-cant)
- [Environment Variables](#environment-variables)
- [Limitations](#limitations)
- [Comparison](#comparison)
- [License](#license)

---

## Install

```bash
# From source
git clone https://github.com/Hundred-Trillion/whytrace.git
cd whytrace
pip install -e .

# With dev dependencies (pytest)
pip install -e ".[dev]"
```

---

## Quick Start

```python
import whytrace as why

def process():
    x = 10
    x = x * 3
    x = x + 5
    return x

result = process()
why.did(result)  # "Why does result have this value?"
```

**Output:**

```
  ══════════════════════════════════════════════════════════════
  🔍 whytrace: Provenance for 'result'
  ──────────────────────────────────────────────────────────────
    1 → x = 10
       at example.py:4 in process()
       │ x = 10
      ········································
    2 → x = 30
       at example.py:5 in process()
       │ x = x * 3
       (rebound — prev id: ...)
      ········································
    3 → x = 35
       at example.py:6 in process()
       │ x = x + 5
       (rebound — prev id: ...)
      ········································
    4 → <return:process> = 35
       at example.py:7 in process()
       │ return x
      ········································
    5 → result = 35
       at example.py:9 in <module>()
       │ result = process()
  ──────────────────────────────────────────────────────────────
  5 event(s) across: <return:process>, result, x
  ══════════════════════════════════════════════════════════════
```

You see every step of how `result` became `35`.

---

## ⚠️ Important: Wrap Code in Functions

Python starts the `<module>` frame before `import whytrace` installs its tracer. **Top-level assignments can't be traced.** Always put your code inside a function:

```python
# ❌ Won't work
import whytrace as why
x = 42
why.did(x)  # "No provenance recorded"
```

```python
# ✅ Works
import whytrace as why

def main():
    x = 42
    why.did(x)  # Full history shown

main()
```

---

## API Guide

### `why.did(x)` — Print the causal chain

The main function. Pass any variable — it prints how it got its value.

```python
def calculate():
    price = 100
    tax = price * 0.2
    total = price + tax
    why.did(total)

calculate()
```

---

### `why.explain(x)` — Structured data (no printing)

Returns a `ProvenanceResult` you can inspect programmatically.

```python
result = why.explain(total)
print(result.label)       # "total"
print(len(result))        # number of events
for node in result:
    print(f"{node.var_name} = {node.repr_value}")
```

---

### `why.explain_json(x)` — JSON export

For logging, APIs, or piping to other tools.

```python
data = why.explain_json(total)
print(data)  # valid JSON string
```

---

### `why.did_if(x, condition)` — Conditional debugging

Only prints when the condition is met. Great for loops.

```python
for i in range(1000):
    x = compute(i)
    why.did_if(x, lambda v: v > 9000)  # only when x > 9000
```

---

### `why.watch("name")` — Highlight a variable

Marks a variable with ★ in all outputs.

```python
why.watch("price")       # always highlight
why.did(total)           # "price" events get ★

# With a condition — ★ only when it matters:
why.watch("score", when=lambda v: "0" in v)
```

---

### `why.diff(a, b)` — Compare two values

Side-by-side provenance comparison.

```python
a = route_a(50)
b = route_b(50)
why.diff(a, b)
```

---

### `why.last(n=10)` — Recent events timeline

Quick overview of what just happened.

```python
why.last()    # last 10 events
why.last(25)  # last 25
```

---

### `why.checkpoint()` + `since=` — Time filtering

Only see events after a point in time.

```python
cp = why.checkpoint()
# ... lots of code ...
why.did(x, since=cp)               # only new events
result = why.explain(x, since=cp)  # structured, filtered
```

---

### `why.trace()` — Scoped tracing

When auto-tracing is disabled:

```python
import os; os.environ["WHY_DISABLE"] = "1"
import whytrace as why

with why.trace():
    x = compute()

why.did(x)
```

---

### `why.status()` — Dashboard

```python
why.status()
# Shows: tracing on/off, buffer usage %, watched names
```

---

### Control Functions

```python
why.enable()    # start tracing (auto-called on import)
why.disable()   # pause tracing
why.clear()     # wipe all recorded data
```

---

### Wrapping in Helpers (`depth=`)

If you wrap `why.did()` in your own function, use `depth=2` so it resolves the *caller's* variable name:

```python
def my_debug(val):
    why.did(val, depth=2)

x = 42
my_debug(x)  # shows "x", not "val"
```

Works with `explain()`, `explain_json()`, and `did_if()` too.

---

## Pytest Plugin

Built-in. Automatically dumps provenance on test failures — no setup needed. The plugin activates when `whytrace` is installed.

```bash
pip install -e ".[dev]"
py -m pytest tests/ -v
```

Per-test fixture:

```python
def test_calculation(why_trace):
    result = complex_calculation(42)
    assert result == 100  # failure auto-dumps provenance
```

**Smart features:**
- Only activates if `whytrace` was already imported (won't surprise you)
- Extracts variable names from `assert` expressions and prioritizes them (★)
- Falls back to last 20 events if parsing fails

---

## What It Catches vs What It Can't

| ✅ Tracked | ❌ Not tracked |
|---|---|
| `x = 42` (assignment) | `x.append(1)` (in-place mutation) |
| `x = f()` (return values) | `obj.attr = 5` (attribute mutation) |
| `x = y + z` (rebinding) | `d["key"] = val` (dict mutation) |
| `raise ValueError(...)` (exceptions) | Async task context switches |
| Function calls, loops, branching | Top-level module code |

**Rule of thumb:** if Python creates a *new* object and binds a name to it → `why` sees it. If it mutates an existing object in-place → `why` doesn't (the `id()` hasn't changed).

---

## Environment Variables

| Variable | Effect |
|---|---|
| `WHY_DISABLE=1` | Don't auto-trace on import. Use `why.enable()` manually. |
| `NO_COLOR=1` | Disable colored output ([no-color.org](https://no-color.org/)). |
| `WHY_COLOR=1` | Force colors in non-TTY contexts. |

---

## Limitations

See [`LIMITATIONS.md`](LIMITATIONS.md) for the full deep-dive. Headlines:

- **Mutation invisible** — `id()` doesn't change on `.append()`, `.__setattr__()`, etc.
- **Module-level not traced** — `<module>` frame starts before `sys.settrace`
- **Performance** — 2×–10× overhead, dev-only
- **Existing threads** — only threads created after `import whytrace` are traced
- **Bounded storage** — last 10,000 events kept, older ones evicted

---

## Comparison

| Feature | `whytrace` | `print` | `pdb` | `PySnooper` |
|---|---|---|---|---|
| Zero setup | ✅ | ✅ | ✅ | ✅ |
| Automatic recording | ✅ | ❌ | ❌ | ❌ |
| Causal chain | ✅ | ❌ | ❌ | ❌ |
| Structured API | ✅ | ❌ | ❌ | ❌ |
| JSON export | ✅ | ❌ | ❌ | ❌ |
| Conditional debug | ✅ | ❌ | ✅ | ❌ |
| Checkpoint filtering | ✅ | ❌ | ❌ | ❌ |
| Exception tracking | ✅ | ❌ | ✅ | ✅ |
| Pytest plugin | ✅ | ❌ | ❌ | ❌ |
| Source preview | ✅ | ❌ | ✅ | ✅ |
| Thread-safe | ✅ | ❌ | ❌ | ✅ |
| No dependencies | ✅ | ✅ | ✅ | ❌ |
| Production-safe | ❌ | ✅ | ❌ | ❌ |

---

## License

MIT

---

<p align="center">
  Built by <a href="https://github.com/Hundred-Trillion"><strong>Hundred-Trillion</strong></a>
</p>
