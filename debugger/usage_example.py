"""
usage_example.py
----------------
Run the AutoScope binary debugger against the bundled demo project.
"""

import json
from pathlib import Path

from autoscope_debugger.llm import build_default_agent


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    demo_root = root / "demo_project"
    # The debugger always starts from the real failing command instead of a hard-coded function call.
    command = "python3 -m app.main ORDER-42"

    report = build_default_agent(verbose=True).run(
        project_root=str(demo_root),
        failing_command=command,
        command_cwd=str(demo_root),
        error_description=(
            "The order flow returns original_total=108.0, but the original total "
            "should remain 120.0 after discounting."
        ),
    )

    print("\nSummary:")
    print(report.summary())
    print("\nJSON report:")
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
