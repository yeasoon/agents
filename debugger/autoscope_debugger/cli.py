"""Command-line entry point for the installed AutoScope package."""

import argparse
import json
from typing import Dict, List, Optional

from .llm import build_default_agent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autoscope-debugger",
        description="Run AutoScope against a failing Python command.",
    )
    parser.add_argument("--project-root", required=True, help="Project root to analyze.")
    parser.add_argument("--command", required=True, help="Failing command to replay.")
    parser.add_argument("--error-description", required=True, help="High-level bug description.")
    parser.add_argument("--cwd", help="Working directory used when replaying the command.")
    parser.add_argument("--entry-file", help="Optional entry file override relative to project root.")
    parser.add_argument("--entry-function", help="Optional entry function override.")
    parser.add_argument(
        "--output",
        choices=("summary", "json", "both"),
        default="both",
        help="Output format.",
    )
    parser.add_argument(
        "--heuristic",
        action="store_true",
        help="Disable LLM usage even if MOONSHOT_API_KEY is available.",
    )
    parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Extra environment variables for the replayed command.",
    )
    return parser


def parse_env_overrides(values: List[str]) -> Dict[str, str]:
    overrides: Dict[str, str] = {}
    for item in values:
        if "=" not in item:
            raise ValueError(f"Invalid --env value: {item!r}. Expected KEY=VALUE.")
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"Invalid --env value: {item!r}. KEY must not be empty.")
        overrides[key] = value
    return overrides


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    agent = build_default_agent(force_heuristic=args.heuristic, verbose=args.output != "json")
    report = agent.run(
        project_root=args.project_root,
        failing_command=args.command,
        error_description=args.error_description,
        command_cwd=args.cwd,
        command_env_overrides=parse_env_overrides(args.env),
        entry_file=args.entry_file,
        entry_function=args.entry_function,
        emit_progress=args.output != "json",
    )

    if args.output in {"summary", "both"}:
        print(report.summary())
    if args.output == "both":
        print("\nJSON report:")
    if args.output in {"json", "both"}:
        print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    return 0
