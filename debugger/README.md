# AutoScope Debugger

AutoScope Debugger is a command-driven binary-search debugger for Python projects. It runs the failing command, builds a user-code call graph, replays the command with temporary probes, and asks an LLM or a heuristic engine to narrow the most suspicious user-code location.

## Requirements

- Python 3.8+
- Optional: `MOONSHOT_API_KEY` for Kimi-based analysis

The debugger automatically loads `.env` from the current working directory first, then falls back to the package-local `.env` when running from the repo:

```env
MOONSHOT_API_KEY=your_key
KIMI_MODEL=kimi-k2.5
KIMI_BASE_URL=
MOONSHOT_BASE_URL=
AUTOSCOPE_LLM_TIMEOUT_SECONDS=15
```

If the Kimi request times out or fails, AutoScope now falls back to heuristic analysis for the rest of that run instead of hanging on every binary-search round.

## Build

Tested build command from the repo root:

```bash
cd /Users/yuxiongxiong/workspace/agents/debugger
python3 -m pip wheel . -w dist --no-build-isolation
```

If you already have the `build` package installed, you can also create both `sdist` and `wheel` with:

```bash
python3 -m build
```

## Install

Editable install for local development:

```bash
cd /Users/yuxiongxiong/workspace/agents/debugger
python3 -m pip install -e .
```

Optional OpenAI SDK support for Kimi's OpenAI-compatible endpoint:

```bash
python3 -m pip install -e .[kimi]
```

Install from a built wheel:

```bash
python3 -m pip install dist/autoscope_debugger-0.1.0-py3-none-any.whl
```

## CLI Usage

After installation, run:

```bash
autoscope-debugger \
  --project-root /Users/yuxiongxiong/workspace/agents/debugger/demo_project \
  --cwd /Users/yuxiongxiong/workspace/agents/debugger/demo_project \
  --command "python3 -m app.main ORDER-42" \
  --error-description "The order flow returns original_total=108.0, but it should remain 120.0 after discounting."
```

Output JSON only:

```bash
autoscope-debugger \
  --project-root /Users/yuxiongxiong/workspace/agents/debugger/demo_project \
  --cwd /Users/yuxiongxiong/workspace/agents/debugger/demo_project \
  --command "python3 -m app.main ORDER-42" \
  --error-description "The order flow returns original_total=108.0, but it should remain 120.0 after discounting." \
  --output json
```

Force heuristic mode even if a key exists:

```bash
autoscope-debugger \
  --project-root /Users/yuxiongxiong/workspace/agents/debugger/demo_project \
  --cwd /Users/yuxiongxiong/workspace/agents/debugger/demo_project \
  --command "python3 -m app.main ORDER-42" \
  --error-description "The order flow returns original_total=108.0, but it should remain 120.0 after discounting." \
  --heuristic
```

## Python API

```python
from autoscope_debugger import AutoScopeAgent

report = AutoScopeAgent().run(
    project_root="/Users/yuxiongxiong/workspace/agents/debugger/demo_project",
    failing_command="python3 -m app.main ORDER-42",
    command_cwd="/Users/yuxiongxiong/workspace/agents/debugger/demo_project",
    error_description=(
        "The order flow returns original_total=108.0, but it should remain "
        "120.0 after discounting."
    ),
)

print(report.summary())
```

## Tests

Run the built-in regression suite from the repo root:

```bash
cd /Users/yuxiongxiong/workspace/agents/debugger
python3 -m unittest discover -s tests -v
```

## Demo

Run the bundled example directly from the repo:

```bash
cd /Users/yuxiongxiong/workspace/agents/debugger
python3 usage_example.py
```
