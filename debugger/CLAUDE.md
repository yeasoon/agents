# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

AutoScope Debug Agent is an AI-powered Python debugging tool that automatically instruments source code, isolates problem areas at runtime, and generates fix recommendations using an LLM.

## Running the Code

To run directly from the repo:

```bash
python3 usage_example.py
```

The default demo entry point is `usage_example.py`. It now prefers Moonshot Kimi via the `MOONSHOT_API_KEY` environment variable and can also run without an API key in heuristic-only mode.

To install the package locally:

```bash
python3 -m pip install -e .
autoscope-debugger --help
```

To build artifacts:

```bash
python3 -m pip wheel . -w dist --no-build-isolation
```

If `build` is installed in your environment, you can also run:

```bash
python3 -m build
```

## Architecture

### Core Components

**agent.py** - Main implementation with these key classes:

- `AutoScopeAgent` - Main entry point. Orchestrates the debug workflow:
  1. Parse source → build call graph → rank candidate functions (BFS from entry)
  2. Inject probes into top candidates via AST transformation
  3. Run instrumented code in sandboxed namespace → collect trace
  4. Ask LLM to analyze trace and identify anomalies
  5. Binary-search narrowing: eliminate confirmed-good functions and repeat
  6. Generate fix recommendations for identified issues

- `ProbeInjector` - AST transformer that injects `__probe.*` calls at function entry and exit points, including local state and return values.

- `ProbeRuntime` - Lightweight runtime injected into target module namespace. Receives probe calls and writes to session trace log.

- `SandboxedRunner` - Loads instrumented source as a module in isolated namespace using `importlib.util`, then calls the entry function.

- `CallGraphBuilder` - AST visitor that builds caller → [callees] map for ranking candidates.

### Data Structures

```python
@dataclass
class DebugSession:
    source_file: str
    entry_function: str
    error_description: str
    probes: list[Probe]        # Instrumentation points injected
    issues: list[Issue]        # Problems identified by LLM
    call_graph: dict           # fn -> [called fns]
    candidate_fns: list[str]   # Functions ranked by BFS from entry
    eliminated_fns: list[str]  # Confirmed-good functions to skip
    trace_log: list[dict]      # Runtime probe captures
```

### Probe Trace Format

Each trace entry is a dict with:
- `type`: "entry" | "exit" | "snapshot"
- `label`: "{function_name}:{probe_type}"
- `ts`: timestamp
- `data`: serialized probe payload including `state` and `return_value` when available

### LLM Interface Contract

The LLM client must implement:

```python
def complete(messages: list[dict]) -> str
# messages format: [{"role": "user"|"assistant", "content": "..."}]
```

### LLM Prompt Protocol

The agent sends trace data and expects responses in one of two formats:

**If root cause found:**
```
FOUND: <function_name>
ISSUE: <one-sentence description>
EXPECTED: <what the value should be>
ACTUAL: <what the value was>
CONFIDENCE: <0.0-1.0>
```

**If not found:**
```
NOT_FOUND
GOOD_FUNCTIONS: <comma-separated list of functions that look correct>
```

### Output

`DebugReport` provides both human-readable (`summary()`) and machine-readable (`to_dict()`) output containing identified issues with severity, location, and fix suggestions.

## Key Files

- **agent.py** - Core agent implementation (~690 lines)
- **example_target.py** - Deliberately buggy demo file (bug: `apply_discount` mutates dict in place)
- **usage_example.py** - Runnable demo using Moonshot Kimi's OpenAI-compatible API

## Dependencies

Only standard library modules are used (`ast`, `importlib.util`, `dataclasses`, `urllib`, etc.). The current implementation executes instrumented AST directly, so it works on Python 3.8+ without `astor`.
