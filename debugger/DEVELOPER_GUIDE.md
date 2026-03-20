# AutoScope Developer Guide

## Purpose

This guide is for engineers who need to quickly understand or modify the current stage-1 debugger without reverse-engineering the whole codebase first.

The current implementation is intentionally narrow:

- Input is a failing Python command
- Target is a Python project
- Search space is user-code function nodes
- Search strategy is binary search over an ordered call chain
- Output is a suspect function/file/line plus round-by-round evidence

It is not a general debugging platform yet.

## Current Flow

The stage-1 flow is:

1. Run the original failing command once and capture stdout, stderr, and exit code
2. Infer the entry file from the command
3. Infer the entry function from the file's `if __name__ == "__main__"` guard or a `main()` fallback
4. Parse all Python files under `project_root`
5. Build a project-level user-code call graph
6. Convert the graph into an ordered BFS chain starting from the entry node
7. Pick the middle node of the current search range
8. Replay the failing command with probes injected only into that node
9. Collect trace data for that replay round
10. Let either heuristics or the LLM decide `FOUND`, `GO_LEFT`, `GO_RIGHT`, or `UNSURE`
11. Shrink the search range and repeat
12. Emit a summary and a JSON report

## File Map

### `agent.py`

Main implementation. The most important sections are:

- `ProjectAnalyzer`
  - Parses files
  - Collects top-level functions
  - Tracks import aliases
  - Extracts calls per function
  - Tries to infer the runtime entry call from `__main__`

- `FunctionInstrumentor`
  - Injects probes into a selected function
  - Captures entry state, exit state, return value, and exceptions

- `ProjectImportHook`
  - Intercepts imports for project modules during replay
  - Compiles instrumented AST in memory
  - Avoids rewriting source files on disk

- `AutoScopeAgent.run(...)`
  - Orchestrates the full binary-search loop

- `_run_python_command_with_import_hook(...)`
  - Replays the failing command in-process
  - Installs the custom importer
  - Captures stdout/stderr and probe trace

### `usage_example.py`

Runnable example entrypoint.

- Uses heuristic mode if `MOONSHOT_API_KEY` is missing
- Uses Kimi if the key is present
- Demonstrates the command-driven workflow

### `demo_project/`

Cross-file fixture used to validate stage 1.

- `app/main.py`
  - Real failing command target
- `app/service.py`
  - Business orchestration
- `app/pricing.py`
  - Intentional bug

## How Binary Search Works Here

The search space is `ordered_chain`, which is currently a BFS ordering of user-code nodes starting from the inferred entry node.

Example:

```text
app/main.py:main
app/service.py:process_order
app/orders.py:fetch_order
app/pricing.py:apply_discount
app/validation.py:validate_order
```

Round behavior:

- If the middle node was never reached, the failing path likely diverged earlier, so we go left
- If the node raised an exception, we mark it as found
- If the node mutates input state suspiciously, we mark it as found
- If the node executed and returned normally, we go right

This is deliberately simple for phase 1.

## How Replay Works

Replay does not modify user source files on disk.

Instead:

1. The agent installs `ProjectImportHook` into `sys.meta_path`
2. Imported project modules are loaded through that hook
3. Only the selected node's file is recompiled with probes injected
4. The failing command is replayed with `runpy.run_module(...)` or `runpy.run_path(...)`
5. Probe output is stored in memory through `_autoscope_runtime`

This makes debugging faster and safer than writing temporary instrumented files.

## Supported Commands in Stage 1

Stage 1 only supports Python-based commands that can be mapped back to project files:

- `python -m package.module ...`
- `python3 -m package.module ...`
- `python script.py ...`

If the command is not Python-based, entry inference will fail by design.

## Typical Debugging Checklist

If the tool behaves unexpectedly, check these in order:

1. Did the original failing command actually fail?
2. Did entry-file inference point at the expected file?
3. Did entry-function inference choose the right function?
4. Does the call graph include the expected cross-file function edges?
5. Did the observed node produce trace rows during replay?
6. Did the replay path match the original command path?

## Common Failure Modes

### Entry file inferred incorrectly

Likely causes:

- unsupported command format
- wrapper shell script instead of direct Python command
- runtime launcher does not map cleanly to a Python module or script

### Entry function inferred incorrectly

Likely causes:

- complex `__main__` block
- indirect startup logic
- no obvious `main()` style function

### Node never reached during replay

Likely causes:

- search node is not on the real failing path
- command path is data-dependent
- replay environment differs from the original environment

### Call graph misses an edge

Likely causes:

- dynamic dispatch
- aliasing the current resolver does not understand
- ambiguous function names across files

## What To Change Next

If you continue to stage 2, the best extension points are:

- improve call-target resolution in `ProjectAnalyzer`
- enrich trace payloads in `FunctionInstrumentor`
- reduce replay traceback noise in `_run_python_command_with_import_hook(...)`
- make LLM decisions more stable in `_llm_analyse(...)`
- make the ordered chain closer to the real runtime path than plain BFS

## Quick Commands

Run the bundled demo:

```bash
cd /Users/yuxiongxiong/workspace/agents/debugger
python3 usage_example.py
```

Syntax check key files:

```bash
python3 -B - <<'PY'
import ast
from pathlib import Path
for path in [
    Path('agent.py'),
    Path('usage_example.py'),
    Path('demo_project/app/main.py'),
    Path('demo_project/app/service.py'),
    Path('demo_project/app/pricing.py'),
]:
    ast.parse(path.read_text())
    print(path, 'OK')
PY
```
